"""Kitlesel backtest ve hipotez yargilama (Bolum 16.2 adim 5-8).

    [5] KITLESEL BACKTEST — 20 yil x 3.000 sembol x tum rejimler, TAM
        MALIYET DAHIL
    [6] ISTATISTIKSEL YARGILAMA — ornek >= 200, PF > 1.3, Deflated Sharpe
    [7] HAYATTA KALANLAR -> aday strateji -> walk-forward -> shadow mode
    [8] REDDEDILENLER -> rejected_hypotheses.jsonl (gerekcesiyle)

Bolum 16.4'un durust beklentisi burada uygulanir: "150 hipotezden 3-8
tanesi hayatta kalir. Bu DOGRU sonuctur, basarisizlik degil. 150'sini de
geciren bir sistem, KIRIK bir sistemdir."

Bu yuzden `validate_all` yuksek hayatta kalma oranini bir BASARI degil,
bir UYARI olarak raporlar.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from src.config.schema import CostConfig, LearnConfig
from src.cost.model import CostModel
from src.core.types import Direction
from src.features.indicators import decision_frame
from src.learn.detector_gen import Detector
from src.learn.statistics import (
    HypothesisVerdict,
    judge_hypothesis,
    sharpe_stats,
    trial_variance_from_sharpes,
)
from src.utils.timeutils import now_utc

log = logging.getLogger(__name__)

REJECTED_ARCHIVE = Path(__file__).resolve().parents[2] / "data" / "rejected_hypotheses.jsonl"


@dataclass
class DetectorBacktest:
    """Bir detektorun kitlesel backtest sonucu."""

    detector: Detector
    returns: list[float] = field(default_factory=list)
    gross_returns: list[float] = field(default_factory=list)
    n_signals: int = 0
    n_symbols: int = 0
    total_cost_pct: float = 0.0

    @property
    def sample_size(self) -> int:
        return len(self.returns)

    @property
    def profit_factor(self) -> float:
        wins = sum(r for r in self.returns if r > 0)
        losses = -sum(r for r in self.returns if r < 0)
        if losses <= 0:
            return 999.0 if wins > 0 else 0.0
        return wins / losses

    @property
    def gross_profit_factor(self) -> float:
        """Maliyet ONCESI profit factor.

        Bolum 16.1'in bulgusuyla karsilastirmak icin: literatur, bircok
        formasyonun marjinal getiri sundugunu ve bunlarin ISLEM
        MALIYETLERINDEN SONRA AYAKTA KALMAYABILECEGINI soyluyor. Brut ve
        net PF farki, bu buharlasmayi olcer.
        """
        wins = sum(r for r in self.gross_returns if r > 0)
        losses = -sum(r for r in self.gross_returns if r < 0)
        if losses <= 0:
            return 999.0 if wins > 0 else 0.0
        return wins / losses

    @property
    def sharpe(self) -> float:
        return sharpe_stats(self.returns).sharpe

    @property
    def costs_killed_edge(self) -> bool:
        """Brut kârli ama net zararli mi?"""
        return self.gross_profit_factor > 1.0 >= self.profit_factor


def backtest_detector(
    detector: Detector,
    data: dict[str, pd.DataFrame],
    cost_model: CostModel,
    holding_bars: int = 5,
    stop_atr: float = 1.75,
    target_atr: float = 3.0,
    max_signals_per_symbol: int = 200,
) -> DetectorBacktest:
    """Bir detektoru tum sembollerde kosar.

    Basit ama DURUST bir yurutme modeli:
      - Giris: tetiklenmeden sonraki mumun acilisi
      - Cikis: stop, hedef veya `holding_bars` sonra kapanis
      - Maliyet: TAM maliyet modeli (spread + slipaj + finansman)

    Amac bir strateji uretmek degil, hipotezin BILGI TASIYIP TASIMADIGINI
    olcmek. Bu yuzden model kasitli olarak sade ve tum hipotezler icin
    ayni tutulur — karsilastirilabilirlik bundan gelir.
    """
    result = DetectorBacktest(detector=detector)
    sign = 1 if detector.direction == "long" else -1

    for ticker, frame in data.items():
        if frame is None or len(frame) < 260:
            continue
        decision = decision_frame(frame)
        mask = detector.scan(decision)
        if not mask.any():
            continue

        result.n_symbols += 1
        indices = np.where(mask.to_numpy())[0]
        opens = frame["open"].to_numpy()
        highs = frame["high"].to_numpy()
        lows = frame["low"].to_numpy()
        closes = frame["close"].to_numpy()
        atrs = decision["atr_14"].to_numpy()

        taken = 0
        last_exit = -1
        for i in indices:
            if i <= 0 or i >= len(frame) - 1 or i < last_exit or taken >= max_signals_per_symbol:
                continue
            atr = atrs[i]
            if not np.isfinite(atr) or atr <= 0:
                continue

            entry = opens[i]
            if entry <= 0:
                continue
            stop = entry - sign * stop_atr * atr
            target = entry + sign * target_atr * atr

            exit_price = closes[min(i + holding_bars, len(frame) - 1)]
            exit_index = min(i + holding_bars, len(frame) - 1)
            for j in range(i, min(i + holding_bars + 1, len(frame))):
                hit_stop = lows[j] <= stop if sign > 0 else highs[j] >= stop
                hit_target = highs[j] >= target if sign > 0 else lows[j] <= target
                # Kotumser: ayni mumda ikisi de vurulduysa STOP once.
                if hit_stop:
                    exit_price, exit_index = stop, j
                    break
                if hit_target:
                    exit_price, exit_index = target, j
                    break

            gross = sign * (exit_price - entry) / entry
            holding_days = max(1, exit_index - i)
            cost = cost_model.round_trip(
                notional=1.0,  # birim nominal -> maliyet dogrudan yuzde olur
                price=entry,
                direction=Direction.LONG if sign > 0 else Direction.SHORT,
                atr=atr,
                holding_days=holding_days,
            )
            net = gross - cost.total_usd

            result.gross_returns.append(gross)
            result.returns.append(net)
            result.total_cost_pct += cost.total_usd
            result.n_signals += 1
            taken += 1
            last_exit = exit_index

    return result


@dataclass
class ValidationReport:
    verdicts: list[HypothesisVerdict] = field(default_factory=list)
    backtests: dict[str, DetectorBacktest] = field(default_factory=dict)
    n_hypotheses_tested: int = 0
    trial_variance: float = 0.0

    @property
    def survivors(self) -> list[HypothesisVerdict]:
        return [v for v in self.verdicts if v.passed]

    @property
    def survival_rate(self) -> float:
        return len(self.survivors) / self.n_hypotheses_tested if self.n_hypotheses_tested else 0.0

    def render(self) -> str:
        lines = [
            "═" * 74,
            "HIPOTEZ DOGRULAMA RAPORU (Bolum 16.2 adim 5-8)",
            "═" * 74,
            f"  Test edilen hipotez : {self.n_hypotheses_tested}",
            f"  Hayatta kalan       : {len(self.survivors)}",
            f"  Hayatta kalma orani : %{self.survival_rate * 100:.1f}",
            f"  Coklu test varyansi : {self.trial_variance:.6f}",
            "─" * 74,
        ]

        for v in self.verdicts[:20]:
            status = "HAYATTA" if v.passed else "reddedildi"
            bt = self.backtests.get(v.name)
            cost_note = ""
            if bt and bt.costs_killed_edge:
                cost_note = f"  ← brut PF {bt.gross_profit_factor:.2f}, MALIYETLER EDGE'I YEDI"
            lines.append(
                f"  {v.name:<26s} n={v.sample_size:<5d} PF={v.profit_factor:<6.2f} "
                f"{status}{cost_note}"
            )
            if not v.passed and v.rejection_reason:
                lines.append(f"      → {v.rejection_reason[:90]}")

        lines.append("─" * 74)

        # Bolum 16.4: yuksek hayatta kalma orani bir UYARIDIR.
        if self.n_hypotheses_tested >= 20:
            if self.survival_rate > 0.15:
                lines.append(
                    f"  UYARI: hayatta kalma orani %{self.survival_rate * 100:.0f} — COK YUKSEK. "
                    "Bolum 16.4: '150'sini de geciren bir sistem KIRIK bir sistemdir.' "
                    "Coklu test duzeltmesi veya maliyet modeli kontrol edilmeli."
                )
            elif self.survival_rate == 0.0:
                lines.append(
                    "  Hicbir hipotez gecmedi. Bu beklenen bir sonuc olabilir "
                    "(Bolum 16.4: 150'den 3-8), ama ornek buyuklugu de kontrol edilmeli."
                )
            else:
                lines.append(
                    f"  {len(self.survivors)} hipotez hayatta kaldi -> walk-forward -> shadow mode "
                    "(Bolum 16.2 adim 7). Hicbiri dogrudan canliya gitmez."
                )
        lines.append("═" * 74)
        return "\n".join(lines)


def validate_all(
    detectors: list[Detector],
    data: dict[str, pd.DataFrame],
    cost_config: CostConfig,
    learn_config: LearnConfig,
    archive_path: Path | None = None,
) -> ValidationReport:
    """Tum detektorleri kos, yargila, reddedilenleri arsivle.

    KRITIK: `n_trials` = test edilen TUM hipotez sayisi. Bu sayiyi dusuk
    vermek, coklu test duzeltmesini etkisizlestirmek demektir — sistemin
    kendi kendini kandirmasinin en kolay yolu (Bolum 16.3).
    """
    cost_model = CostModel(cost_config)
    report = ValidationReport(n_hypotheses_tested=len(detectors))

    # 1) Hepsini kos.
    for detector in detectors:
        bt = backtest_detector(detector, data, cost_model)
        report.backtests[detector.name] = bt

    # 2) Coklu test olcegini HAVUZDAN olc (bkz. statistics.expected_max_sharpe).
    sharpes = [bt.sharpe for bt in report.backtests.values() if bt.sample_size >= 2]
    report.trial_variance = trial_variance_from_sharpes(sharpes)

    # 3) Yargila.
    for detector in detectors:
        bt = report.backtests[detector.name]
        report.verdicts.append(
            judge_hypothesis(
                name=detector.name,
                returns=bt.returns,
                profit_factor=bt.profit_factor,
                n_trials=len(detectors),
                variance_of_trials=report.trial_variance,
                min_sample=learn_config.min_sample_per_hypothesis,
                min_profit_factor=learn_config.min_profit_factor,
            )
        )

    # 4) Reddedilenleri arsivle (Bolum 16.5).
    archive_rejections(
        [v for v in report.verdicts if not v.passed], report.backtests, archive_path
    )
    return report


def archive_rejections(
    rejected: list[HypothesisVerdict],
    backtests: dict[str, DetectorBacktest] | None = None,
    path: Path | None = None,
) -> int:
    """Reddedilenler arsivi (Bolum 16.5).

      "Zamanla en degerli varlik."

    Neden degerli: bir hipotez "maliyetler edge'i yiyor" diye
    reddedildiyse, spreadler daraldiginda veya daha likit enstrumanlarda
    TEKRAR TEST EDILEBILIR. Bu bilgi kaybolursa ayni hipotez yillar sonra
    sifirdan test edilir.
    """
    target = path or REJECTED_ARCHIVE
    target.parent.mkdir(parents=True, exist_ok=True)
    today = str(date.today())

    written = 0
    with target.open("a", encoding="utf-8") as fh:
        for verdict in rejected:
            record = verdict.as_rejection_record(today)
            bt = (backtests or {}).get(verdict.name)
            if bt is not None:
                record["brut_profit_factor"] = round(bt.gross_profit_factor, 4)
                record["sinyal_sayisi"] = bt.n_signals
                record["sembol_sayisi"] = bt.n_symbols
                if bt.costs_killed_edge:
                    record["red_sebebi"] = "maliyetler edge'i yiyor"
                    record["tekrar_test_edilebilir_kosul"] = (
                        "spread < %0.05 olan enstrumanlarda veya daha uzun tutma suresiyle"
                    )
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            written += 1
    return written


def load_rejections(path: Path | None = None) -> list[dict]:
    """Arsivi okur — ayni hipotezi tekrar test etmeden once bakilir."""
    target = path or REJECTED_ARCHIVE
    if not target.exists():
        return []
    out = []
    for line in target.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line:
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError:
                log.warning("arsivde bozuk satir atlandi")
    return out
