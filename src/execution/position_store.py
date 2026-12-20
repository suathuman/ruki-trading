"""Acik pozisyonlarin KALICI kaydi — yeniden baslatmayi olaysizlastirir.

NEDEN VAR: pozisyonlar yalnizca surec belleginde yasiyordu. Her yeniden
baslatma (cokme, makine reboot'u, launchd kickstart) sistemin kendi
pozisyonlarini unutmasi demekti. Ardindan sirayla:

    mutabakat brokerdeki pozisyonu "ghost_position" olarak gorur
        -> kritik alarm
        -> sistem kendini duraklatir
        -> BIR INSANIN gelip elle temizlemesini bekler

2026-09-09'da bu uc kez yasandi ve uc kez elle duzeltildi. Otonom
calismasi beklenen bir sistemde en pahali ariza budur: sistem
"bozuk" degildir, yalnizca DURUR ve kimse fark etmezse gunlerce durur.

TASARIM: broker HANGI pozisyonun acik oldugunun tek dogru kaynagidir;
bu depo ise NEDEN acildigini saklar. Ikisi yeniden baslatmada
birlestirilir (bkz. `Orchestrator._recover_positions`). Depo brokerin
yerine gecmeye CALISMAZ — gecmeye calissaydi iki dogru kaynak olur ve
hangisinin dogru oldugu sorusu geri gelirdi.
"""

from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy import select

from src.core.types import Direction, Rationale, Signal
from src.config.schema import Regime
from src.db.models import Direction as DBDirection
from src.db.models import Position
from src.db.session import session_scope
from src.utils.timeutils import now_utc

log = logging.getLogger(__name__)


def signal_to_snapshot(signal: Signal) -> dict:
    """Sinyalin yeniden kurulabilir ozeti.

    Tam nesne degil, YETERLI alanlar saklanir: pozisyonu yonetmek ve
    islem defterini dogru yazmak icin gerekenler. `history` gibi agir
    alanlar disarida kalir — pozisyon basina bir DataFrame saklamak
    depoyu kullanilamaz hale getirirdi.
    """
    return {
        "ticker": signal.ticker,
        "direction": signal.direction.value,
        "entry_price": signal.entry_price,
        "stop_price": signal.stop_price,
        "target_price": signal.target_price,
        "confidence": signal.confidence,
        "strategy": signal.strategy,
        "strategy_version": signal.strategy_version,
        "regime": signal.regime.value,
        "max_holding_days": signal.max_holding_days,
        "trail_atr": signal.trail_atr,
        "expected_return_pct": signal.expected_return_pct,
        "features": dict(signal.features or {}),
        "neden_calismali": signal.rationale.neden_calismali,
        "neden_yanilmis_olurum": signal.rationale.neden_yanilmis_olurum,
        "ts": signal.ts.isoformat(),
    }


def snapshot_to_signal(snap: dict) -> Signal | None:
    """Ozetten sinyali geri kurar. Bozuk kayit None doner.

    None donmesi kaybedilen bir pozisyon ANLAMINA GELMEZ: cagiran,
    brokerin bildirdigi pozisyonu yine sahiplenir, yalnizca gerekcesi
    eksik olur. Pozisyonu YONETMEMEK, gerekcesiz yonetmekten kotudur.
    """
    try:
        return Signal(
            ticker=snap["ticker"],
            direction=Direction(snap["direction"]),
            entry_price=float(snap["entry_price"]),
            stop_price=float(snap["stop_price"]),
            target_price=float(snap["target_price"]),
            confidence=float(snap["confidence"]),
            strategy=snap["strategy"],
            strategy_version=snap["strategy_version"],
            rationale=Rationale(
                snap.get("neden_calismali", "kayit disi"),
                snap.get("neden_yanilmis_olurum", "kayit disi"),
            ),
            ts=datetime.fromisoformat(snap["ts"]),
            regime=Regime(snap["regime"]),
            features=snap.get("features") or {},
            max_holding_days=snap.get("max_holding_days"),
            trail_atr=snap.get("trail_atr"),
            expected_return_pct=snap.get("expected_return_pct"),
        )
    except (KeyError, ValueError, TypeError) as exc:
        log.warning("pozisyon sinyal ozeti okunamadi: %s", exc)
        return None


class PositionStore:
    """`positions` tablosunun acik pozisyon gorunumu."""

    def save(self, position, epic: str | None = None) -> None:  # noqa: ANN001 — PaperPosition
        """Acik pozisyonu yazar (deal id'ye gore upsert).

        HATA YUTULUR ve loglanir: kalicilik yazamamak islemi geri
        almak icin sebep degildir. Pozisyon brokerde zaten var; burada
        patlayip ana donguyu dusurmek, tek bir DB hiccup'ini islem
        sistemi arizasina cevirirdi.
        """
        try:
            with session_scope() as session:
                row = self._find(session, position.broker_deal_id, position.signal.ticker)
                if row is None:
                    row = Position(
                        ticker=position.signal.ticker,
                        opened_at=position.entry_ts,
                    )
                    session.add(row)
                row.epic = epic or row.epic
                row.direction = DBDirection(position.signal.direction.value)
                row.size = position.size
                row.entry_price = position.entry_price
                row.stop = position.stop
                row.target = position.target
                row.broker_deal_id = position.broker_deal_id
                row.is_open = True
                row.last_synced_at = now_utc()
                row.signal_snapshot = signal_to_snapshot(position.signal)
        except Exception as exc:  # noqa: BLE001
            log.warning("%s pozisyonu kaydedilemedi: %s", position.signal.ticker, exc)

    def mark_closed(self, ticker: str, broker_deal_id: str | None = None) -> None:
        try:
            with session_scope() as session:
                row = self._find(session, broker_deal_id, ticker)
                if row is not None:
                    row.is_open = False
                    row.last_synced_at = now_utc()
        except Exception as exc:  # noqa: BLE001
            log.warning("%s pozisyonu kapali isaretlenemedi: %s", ticker, exc)

    def load_open(self) -> dict[str, dict]:
        """Acik kayitlari deal id -> {ticker, epic, snapshot} olarak doner.

        Deal id'si olmayan kayitlar ticker ile anahtarlanir: eski veya
        eksik kayitlarin tamamen kaybolmasindansa, eslesme sansi
        birakmak yeglenir.
        """
        out: dict[str, dict] = {}
        try:
            with session_scope() as session:
                rows = session.scalars(select(Position).where(Position.is_open.is_(True))).all()
                for row in rows:
                    key = row.broker_deal_id or f"ticker:{row.ticker}"
                    out[key] = {
                        "ticker": row.ticker,
                        "epic": row.epic,
                        "sector": (row.signal_snapshot or {}).get("sector"),
                        "snapshot": row.signal_snapshot or {},
                        "opened_at": row.opened_at,
                    }
        except Exception as exc:  # noqa: BLE001
            log.warning("acik pozisyon kayitlari okunamadi: %s", exc)
        return out

    @staticmethod
    def _find(session, broker_deal_id: str | None, ticker: str):  # noqa: ANN001, ANN205
        if broker_deal_id:
            row = session.scalar(
                select(Position).where(Position.broker_deal_id == broker_deal_id)
            )
            if row is not None:
                return row
        return session.scalar(
            select(Position).where(Position.ticker == ticker, Position.is_open.is_(True))
        )
