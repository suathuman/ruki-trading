"""SEC XBRL temel veri — KAZANC SURPRIZI olcumu icin.

NEDEN GEREKLI:
  Onceki olay calismasi "8-K var mi" diye sordu ve hicbir sey bulamadi.
  Ama PEAD (post-earnings announcement drift) literaturu suruklemenin
  olayin VARLIGINA degil, SURPRIZIN BUYUKLUGUNE kosullu oldugunu
  soyluyor. Beklendigi gibi gelen bir kazanc aciklamasinda surukleme
  beklenmez; beklentiyi asan veya altinda kalan aciklamada beklenir.

  Yani onceki test, olgunun kosullandigi degiskeni hic olcmedi.

NEDEN ANALIST TAHMINI GEREKMIYOR:
  Bernard & Thomas'in (1989) orijinal PEAD calismasi analist tahmini
  KULLANMAZ; MEVSIMSEL RASTGELE YURUYUS modelini kullanir:

      beklenen EPS(q) = gerceklesen EPS(q-4)      # gecen yilin ayni ceyregi
      surpriz         = EPS(q) - EPS(q-4)
      SUE             = surpriz / std(surpriz, son 8 ceyrek)

  Bu model ucretsiz veriyle kurulabilir: SEC XBRL sirketlerin
  raporladigi EPS'i acik API'den verir. Analist tahmini (ucretli) daha
  iyi bir beklenti olcusudur ama SUE, literaturde belgelenmis ve
  yeterli bir vekildir.

KAYNAK: https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/us-gaap/{tag}.json
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

import numpy as np

from src.data.news.base import RateLimiter

log = logging.getLogger(__name__)

XBRL_CONCEPT_URL = (
    "https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/us-gaap/{tag}.json"
)
SEC_RATE_PER_SECOND = 8.0

# Sirketler EPS'i farkli etiketlerle raporlayabilir; sirayla denenir.
EPS_TAGS = (
    "EarningsPerShareDiluted",
    "EarningsPerShareBasicAndDiluted",
    "EarningsPerShareBasic",
)

# Ceyreklik donem uzunlugu (gun). Kumulatif (YTD) kayitlari elemek icin.
QUARTER_MIN_DAYS = 80
QUARTER_MAX_DAYS = 100

# SUE patlamasina karsi korumalar (bkz. compute_surprises).
SIGMA_FLOOR_ABS = 0.01
SIGMA_FLOOR_RATIO = 0.02
SUE_CLIP = 10.0


@dataclass(frozen=True)
class QuarterlyEps:
    """Tek bir ceyregin raporlanan EPS'i."""

    ticker: str
    fiscal_year: int
    fiscal_period: str  # Q1..Q4
    period_start: date
    period_end: date
    filed: date
    eps: float
    form: str

    @property
    def key(self) -> tuple[int, str]:
        return (self.fiscal_year, self.fiscal_period)


@dataclass
class EarningsSurprise:
    """Mevsimsel rastgele yuruyus modeline gore kazanc surprizi."""

    ticker: str
    fiscal_year: int
    fiscal_period: str
    period_end: date
    filed: date
    eps: float
    eps_year_ago: float
    surprise: float
    """EPS(q) - EPS(q-4). Mutlak sayi, sirketler arasi karsilastirilamaz."""
    sue: float
    """Standartlastirilmis surpriz. Sirketler arasi KARSILASTIRILABILIR."""
    history_size: int

    @property
    def is_positive(self) -> bool:
        return self.sue > 0

    @property
    def magnitude(self) -> float:
        return abs(self.sue)


class SecFundamentals:
    """SEC XBRL'den ceyreklik EPS ceker."""

    def __init__(self, user_agent: str | None = None, session=None, env: dict | None = None) -> None:  # noqa: ANN001
        e = os.environ if env is None else env
        ua = user_agent or e.get("EDGAR_USER_AGENT")
        if not ua or "@" not in ua:
            from src.data.news.edgar import EdgarUserAgentMissing

            raise EdgarUserAgentMissing(
                "EDGAR_USER_AGENT tanimli degil veya e-posta icermiyor."
            )
        self.user_agent = ua
        self._session = session
        self._limiter = RateLimiter(SEC_RATE_PER_SECOND)

    def _http(self):  # noqa: ANN202
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    def _get(self, url: str):  # noqa: ANN202
        self._limiter.acquire()
        return self._http().get(
            url,
            headers={"User-Agent": self.user_agent, "Accept-Encoding": "gzip, deflate"},
            timeout=30,
        )

    def quarterly_eps(self, ticker: str, cik: str) -> list[QuarterlyEps]:
        """Bir sirketin ceyreklik EPS gecmisi.

        KUMULATIF KAYITLAR ELENIR: SEC XBRL ayni ceyrek icin hem ceyreklik
        hem yil-basindan-bugune (YTD) deger dondurur. Ikisini ayirmadan
        surpriz hesaplamak, Q3'te 9 aylik rakami ceyreklik saniр tamamen
        yanlis bir SUE uretir.
        """
        for tag in EPS_TAGS:
            resp = self._get(XBRL_CONCEPT_URL.format(cik=str(cik).zfill(10), tag=tag))
            if resp.status_code != 200:
                continue
            records = self._parse(ticker, resp.json())
            if records:
                return records
        log.info("%s icin ceyreklik EPS bulunamadi", ticker)
        return []

    def _parse(self, ticker: str, payload: dict) -> list[QuarterlyEps]:
        units = payload.get("units", {})
        rows = units.get("USD/shares") or next(iter(units.values()), [])

        seen: dict[tuple, QuarterlyEps] = {}
        for row in rows:
            start_raw, end_raw = row.get("start"), row.get("end")
            if not start_raw or not end_raw:
                continue
            try:
                start = date.fromisoformat(start_raw)
                end = date.fromisoformat(end_raw)
                filed = date.fromisoformat(row["filed"])
            except (ValueError, KeyError):
                continue

            # Ceyreklik mi, kumulatif mi?
            span = (end - start).days
            if not (QUARTER_MIN_DAYS <= span <= QUARTER_MAX_DAYS):
                continue

            value = row.get("val")
            fy, fp = row.get("fy"), row.get("fp")
            if value is None or fy is None or not fp:
                continue
            if not str(fp).startswith("Q"):
                continue

            record = QuarterlyEps(
                ticker=ticker, fiscal_year=int(fy), fiscal_period=str(fp),
                period_start=start, period_end=end, filed=filed,
                eps=float(value), form=str(row.get("form", "")),
            )
            # KIMLIK = EKONOMIK DONEM, mali yil etiketi DEGIL.
            #
            # Ayni donem SEC XBRL'de birden fazla kez gorunur: bir 10-Q,
            # gecen yilin ayni ceyregini karsilastirma olarak da tasir ve
            # SEC bunu DOSYALAMANIN mali yiliyla etiketler. Ornek (AAPL):
            #   donem 2024-12-29..2025-03-29  ->  "2025-Q2" (filed 2025-05)
            #   ayni donem                    ->  "2026-Q2" (filed 2026-05)
            #
            # (fy, fp, end) ile tekillestirmek bunlari AYRI kayit sayar,
            # ceyrek dizisini bozar ve "4 kayit geri = gecen yil"
            # varsayimini gecersiz kilar — SUE hic hesaplanamaz.
            #
            # EN ERKEN dosyalama alinir: piyasa bilgiyi o an ogrenir.
            existing = seen.get((start, end))
            if existing is None or record.filed < existing.filed:
                seen[(start, end)] = record

        return sorted(seen.values(), key=lambda r: r.period_end)


def compute_surprises(
    records: list[QuarterlyEps], min_history: int = 6
) -> list[EarningsSurprise]:
    """Mevsimsel rastgele yuruyusle SUE hesaplar (Bernard & Thomas 1989).

        surpriz = EPS(q) - EPS(q-4)
        SUE     = surpriz / std(son `min_history` surpriz)

    Args:
        min_history: standart sapma icin gereken minimum gecmis surpriz
            sayisi. Az gecmisle hesaplanan std gurultulu olur ve SUE
            anlamsiz buyur/kucur.

    Onemli: std hesabinda YALNIZCA GECMIS surprizler kullanilir
    (look-ahead yok) — o anda bilinmeyen gelecek surprizler dahil edilmez.
    """
    by_end = sorted(records, key=lambda r: r.period_end)
    surprises: list[EarningsSurprise] = []
    history: list[float] = []

    # Gecen yilin ayni ceyregi TARIHE gore bulunur, "4 kayit geri" diye
    # degil: ceyrek atlanmis veya mali yil degismisse indeks aritmetigi
    # sessizce yanlis ceyregi eslestirir.
    for record in by_end:
        year_ago = _match_year_ago(by_end, record)
        if year_ago is None:
            continue

        surprise = record.eps - year_ago.eps

        if len(history) >= min_history:
            sigma = float(np.std(history[-12:], ddof=1))

            # SIGMA TABANI — SUE patlamasini onler.
            #
            # Cok istikrarli bir kazanc serisinde gecmis surprizlerin
            # standart sapmasi sifira yaklasir ve SUE = surpriz/sigma
            # absurt buyur (olculen: bir onlugun ortalama SUE'su 315.863).
            # Bu, olcum degil ARTEFAKTTIR ve en ust onlugu tamamen
            # gurultuyle doldurur.
            #
            # Taban, EPS olcegine baglanir: sirketten sirkete EPS
            # buyuklugu cok degistigi icin mutlak bir taban (or. 0.01)
            # kucuk EPS'li sirketlerde cok gevsek, buyuklerde cok siki
            # olurdu.
            scale = max(abs(record.eps), abs(year_ago.eps), 0.01)
            sigma_floor = max(SIGMA_FLOOR_ABS, SIGMA_FLOOR_RATIO * scale)
            if sigma < sigma_floor:
                history.append(surprise)
                continue

            sue = surprise / sigma
            # Kalan uc degerler de kirpilir: gercek veride |SUE| > 10
            # neredeyse her zaman veri sorunudur, sinyal degil.
            sue = float(np.clip(sue, -SUE_CLIP, SUE_CLIP))
            surprises.append(
                EarningsSurprise(
                    ticker=record.ticker,
                    fiscal_year=record.fiscal_year,
                    fiscal_period=record.fiscal_period,
                    period_end=record.period_end,
                    filed=record.filed,
                    eps=record.eps,
                    eps_year_ago=year_ago.eps,
                    surprise=surprise,
                    sue=sue,
                    history_size=len(history),
                )
            )
        history.append(surprise)

    return surprises


def _match_year_ago(
    records: list[QuarterlyEps], record: QuarterlyEps, tolerance_days: int = 25
) -> QuarterlyEps | None:
    """Gecen yilin AYNI ceyregi (donem sonuna ~365 gun uzaklikta)."""
    target = record.period_end.toordinal() - 365
    best: QuarterlyEps | None = None
    best_gap = tolerance_days + 1
    for candidate in records:
        if candidate.period_end >= record.period_end:
            continue
        gap = abs(candidate.period_end.toordinal() - target)
        if gap < best_gap:
            best, best_gap = candidate, gap
    return best


@dataclass
class SurpriseBook:
    """Sembol + tarih -> kazanc surprizi."""

    by_ticker: dict[str, list[EarningsSurprise]] = field(default_factory=dict)

    def add_many(self, surprises: list[EarningsSurprise]) -> None:
        for s in surprises:
            self.by_ticker.setdefault(s.ticker, []).append(s)

    def nearest(self, ticker: str, when: date, window_days: int = 5) -> EarningsSurprise | None:
        """Verilen tarihe en yakin, `window_days` icinde DOSYALANMIS surpriz.

        Dosyalama tarihi (filed) kullanilir, donem sonu degil: piyasa
        bilgiyi dosyalama aninda ogrenir.
        """
        for s in self.by_ticker.get(ticker, []):
            if abs((s.filed - when).days) <= window_days:
                return s
        return None

    @property
    def all(self) -> list[EarningsSurprise]:
        return [s for rows in self.by_ticker.values() for s in rows]

    def sue_deciles(self) -> list[float]:
        """Tum SUE degerlerinin decile sinirlari — kesitsel siralama icin."""
        values = [s.sue for s in self.all if np.isfinite(s.sue)]
        if len(values) < 20:
            return []
        return [float(np.percentile(values, p)) for p in range(10, 100, 10)]

    def stats(self) -> dict:
        rows = self.all
        values = [s.sue for s in rows if np.isfinite(s.sue)]
        return {
            "semboller": len(self.by_ticker),
            "surprizler": len(rows),
            "medyan_sue": float(np.median(values)) if values else 0.0,
            "pozitif_oran": float(np.mean([v > 0 for v in values])) if values else 0.0,
        }


# ----------------------------------------------------------------------
# Diskten yukleme — TEK YER
# ----------------------------------------------------------------------

DEFAULT_SURPRISES_PATH = (
    Path(__file__).resolve().parents[2] / "data" / "earnings_surprises.json"
)


def load_surprises(path: Path | None = None) -> list[EarningsSurprise]:
    """Kaydedilmis kazanc surprizlerini okur.

    NEDEN KUTUPHANEDE, BETIKTE DEGIL:
      Bu yukleyici once `scripts/run_pead_study.py` icindeydi ve
      backtest tarafi oradan import ediyordu. Orkestrator ise HIC
      yuklemiyordu — `src/` bir betikten import edemeyecegi icin.

      Sonuc sessiz bir kirilmaydi: earnings_drift, `sue` olmadan
      hicbir sinyal uretmez. Backtest'te SUE vardi, canlida yoktu.
      Sistem bir ay doner, tek islem acmaz ve bu "sinyal cikmadi"
      diye okunurdu.

      Ayni kodun her yerde ayni davranmasi (Bolum 9.3) yalnizca
      strateji kodu icin degil, ona verilen VERI icin de gecerli.
      Bu yuzden yukleyici tek yerde ve her iki taraf da onu cagirir.
    """
    target = path or DEFAULT_SURPRISES_PATH
    if not target.exists():
        raise FileNotFoundError(
            f"{target} yok. Once `ruki download_fundamentals` calistirin."
        )

    payload = json.loads(target.read_text(encoding="utf-8"))
    rows = payload.get("surprizler", []) if isinstance(payload, dict) else payload

    out: list[EarningsSurprise] = []
    for row in rows:
        try:
            out.append(
                EarningsSurprise(
                    ticker=row["ticker"],
                    fiscal_year=int(row.get("fiscal_year") or 0),
                    fiscal_period=str(row.get("fiscal_period") or ""),
                    period_end=date.fromisoformat(row["period_end"]),
                    filed=date.fromisoformat(row["filed"]),
                    eps=row["eps"], eps_year_ago=row["eps_year_ago"],
                    surprise=row["surprise"], sue=row["sue"],
                    history_size=int(row.get("history_size") or 0),
                )
            )
        except (KeyError, ValueError, TypeError):
            # Bozuk satir tum dosyayi dusurmez.
            continue
    return out


def load_surprise_book(path: Path | None = None) -> SurpriseBook:
    """Yuklenmis ve aranabilir surpriz kitabi."""
    book = SurpriseBook()
    book.add_many(load_surprises(path))
    return book
