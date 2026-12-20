"""SEC XBRL'den keyfi muhasebe kalemi cekme.

`fundamentals.py` yalnizca ceyreklik EPS ceker (PEAD icin). Bu modul
ayni altyapiyi genellestirir: herhangi bir XBRL etiketi, hem donemsel
(gelir tablosu) hem anlik (bilanco) kalemler icin.

NEDEN AYRI BIR MODUL:
  PEAD bir TEPKI anomalisidir — piyasanin yeni bilgiye yavas tepki
  vermesinden dogar, gunler surer. Buradaki kalemler ise DEGERLEME
  anomalilerini besler: tahakkuklar, varlik buyumesi, hisse ihraci.
  Bunlar aylar-yillar surer ve TAMAMEN FARKLI bir mekanizmadan gelir.

  Bu ayrim onemlidir cunku hedefe giden tek yol BAGIMSIZ sinyaldir
  (bkz. target_seeker.render_signal_path). Ayni fiyat serisinden
  turetilen iki gosterge bagimsiz degildir; farkli mekanizmadan gelen
  iki anomali olabilir.

IKI TIP KALEM — KARISTIRILMASI OLUMCUL:
  DONEMSEL (duration): gelir, net kar, nakit akisi. `start` ve `end`
      tarihi vardir. Ceyreklik ve YTD kayitlar KARISIR; ayirmadan
      kullanmak Q3'te 9 aylik rakami ceyreklik sanmaktir.
  ANLIK (instant): varliklar, hisse sayisi, ozkaynak. Yalnizca `end`
      tarihi vardir ve bir AN'i gosterir.

  Bu modul ikisini tip duzeyinde ayirir; `PeriodFact` ve `InstantFact`
  birbirine donusmez.

LOOK-AHEAD DISIPLINI:
  Her kaydin `filed` (SEC'e sunulma) tarihi tutulur ve karar aninda
  YALNIZCA o tarihe kadar sunulmus veriler kullanilabilir. Mali yil
  sonu 31 Aralik olan bir bilanco Mart'ta yayinlanir; Ocak'ta onu
  bilmek imkansizdir. `visible_at()` bunu zorlar.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import date

from src.data.news.base import RateLimiter

log = logging.getLogger(__name__)

XBRL_CONCEPT_URL = (
    "https://data.sec.gov/api/xbrl/companyconcept/CIK{cik}/us-gaap/{tag}.json"
)
SEC_RATE_PER_SECOND = 8.0

# Anomali basina denenecek etiketler. SEC XBRL'de ayni kavram farkli
# sirketlerde farkli etiketle raporlanir; sirayla denenir.
CONCEPT_TAGS: dict[str, tuple[str, ...]] = {
    "net_income": ("NetIncomeLoss", "ProfitLoss"),
    "operating_cash_flow": (
        "NetCashProvidedByUsedInOperatingActivities",
        "NetCashProvidedByUsedInOperatingActivitiesContinuingOperations",
    ),
    "assets": ("Assets",),
    "shares_outstanding": (
        "CommonStockSharesOutstanding",
        "EntityCommonStockSharesOutstanding",
        "WeightedAverageNumberOfDilutedSharesOutstanding",
    ),
    "revenue": (
        "Revenues",
        "RevenueFromContractWithCustomerExcludingAssessedTax",
        "SalesRevenueNet",
    ),
    "cogs": ("CostOfGoodsAndServicesSold", "CostOfRevenue", "CostOfGoodsSold"),
    "equity": ("StockholdersEquity",),
}

# Donemsel mi anlik mi? Karistirilmasi anlamsiz sonuc uretir.
INSTANT_CONCEPTS = frozenset({"assets", "shares_outstanding", "equity"})


@dataclass(frozen=True)
class PeriodFact:
    """Bir donemi kapsayan kalem (gelir, nakit akisi)."""

    ticker: str
    concept: str
    value: float
    period_start: date
    period_end: date
    filed: date
    fiscal_year: int
    form: str

    @property
    def duration_days(self) -> int:
        return (self.period_end - self.period_start).days

    @property
    def is_annual(self) -> bool:
        """Yillik mi (yaklasik 365 gun) yoksa ceyreklik/YTD mi?"""
        return 330 <= self.duration_days <= 400

    @property
    def is_quarterly(self) -> bool:
        return 80 <= self.duration_days <= 100


@dataclass(frozen=True)
class InstantFact:
    """Bir ani gosteren kalem (varlik, hisse sayisi)."""

    ticker: str
    concept: str
    value: float
    as_of: date
    filed: date
    fiscal_year: int
    form: str


@dataclass
class FactBook:
    """Bir sirketin cekilmis tum kalemleri, look-ahead korumali."""

    ticker: str
    periods: dict[str, list[PeriodFact]] = field(default_factory=dict)
    instants: dict[str, list[InstantFact]] = field(default_factory=dict)

    def annual_periods(self, concept: str) -> list[PeriodFact]:
        """Yalnizca YILLIK donemler, bitis tarihine gore sirali.

        Ceyreklik ve YTD kayitlar ELENIR: varlik buyumesi gibi yillik
        anomalilerde ceyreklik bir rakami yillikla karsilastirmak
        tamamen uydurma bir buyume orani uretir.
        """
        return sorted(
            (f for f in self.periods.get(concept, []) if f.is_annual),
            key=lambda f: f.period_end,
        )

    def instants_sorted(self, concept: str) -> list[InstantFact]:
        return sorted(self.instants.get(concept, []), key=lambda f: f.as_of)

    def visible_at(self, when: date) -> FactBook:
        """`when` tarihinde SUNULMUS olan kayitlarla sinirli bir kopya.

        Bu, look-ahead'e karsi tek savunmadir. Mali yil sonu degil,
        SEC'e SUNULMA tarihi belirleyicidir: 31 Aralik bilancosu
        genelde Subat-Mart'ta yayinlanir ve Ocak'ta bilinemez.
        """
        return FactBook(
            ticker=self.ticker,
            periods={
                c: [f for f in facts if f.filed <= when]
                for c, facts in self.periods.items()
            },
            instants={
                c: [f for f in facts if f.filed <= when]
                for c, facts in self.instants.items()
            },
        )

    def latest_annual(self, concept: str, before: date | None = None) -> PeriodFact | None:
        facts = self.annual_periods(concept)
        if before:
            facts = [f for f in facts if f.filed <= before]
        return facts[-1] if facts else None

    def latest_instant(self, concept: str, before: date | None = None) -> InstantFact | None:
        facts = self.instants_sorted(concept)
        if before:
            facts = [f for f in facts if f.filed <= before]
        return facts[-1] if facts else None


class XbrlFacts:
    """SEC XBRL companyconcept API istemcisi.

    EDGAR, gercek bir e-posta iceren User-Agent SART kosar (SEC'in
    kendi kurali). Anahtar gerekmez ama kimliksiz erisim engellenir.
    """

    def __init__(self, user_agent: str | None = None, session=None, env: dict | None = None) -> None:  # noqa: ANN001
        e = os.environ if env is None else env
        ua = user_agent or e.get("EDGAR_USER_AGENT")
        if not ua or "@" not in ua:
            from src.data.news.edgar import EdgarUserAgentMissing

            raise EdgarUserAgentMissing(
                "EDGAR_USER_AGENT tanimli degil veya e-posta icermiyor. "
                "SEC bunu zorunlu kilar; kimliksiz erisim engellenir."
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

    def fetch(self, ticker: str, cik: str, concepts: list[str] | None = None) -> FactBook:
        """Bir sirketin istenen kalemlerini ceker."""
        book = FactBook(ticker=ticker)
        for concept in concepts or list(CONCEPT_TAGS):
            tags = CONCEPT_TAGS.get(concept)
            if not tags:
                log.warning("bilinmeyen kavram: %s", concept)
                continue
            for tag in tags:
                resp = self._get(
                    XBRL_CONCEPT_URL.format(cik=str(cik).zfill(10), tag=tag)
                )
                if resp.status_code != 200:
                    continue
                if concept in INSTANT_CONCEPTS:
                    facts = self._parse_instant(ticker, concept, resp.json())
                    if facts:
                        book.instants[concept] = facts
                        break
                else:
                    facts = self._parse_period(ticker, concept, resp.json())
                    if facts:
                        book.periods[concept] = facts
                        break
        return book

    @staticmethod
    def _rows(payload: dict) -> list[dict]:
        units = payload.get("units", {})
        # USD birimi tercih edilir; hisse sayilari 'shares' altindadir.
        return units.get("USD") or units.get("shares") or next(iter(units.values()), [])

    def _parse_period(self, ticker: str, concept: str, payload: dict) -> list[PeriodFact]:
        """Donemsel kayitlari ayristirir ve TEKILLESTIRIR.

        Ayni ekonomik donem birden cok kez raporlanir (ilk beyan,
        duzeltme, sonraki yilin karsilastirma sutunu). Tekillestirme
        anahtari (start, end) olmalidir; mali yila gore tekillestirmek
        ayni donemi farkli yillarda ayri kayit sanar.

        Cakisma halinde EN ERKEN sunulan kazanir: karar aninda gorulen
        odur, sonradan duzeltilmis rakam degil.
        """
        seen: dict[tuple[date, date], PeriodFact] = {}
        for row in self._rows(payload):
            start_raw, end_raw, filed_raw = row.get("start"), row.get("end"), row.get("filed")
            value = row.get("val")
            if not start_raw or not end_raw or not filed_raw or value is None:
                continue
            try:
                start = date.fromisoformat(start_raw)
                end = date.fromisoformat(end_raw)
                filed = date.fromisoformat(filed_raw)
            except ValueError:
                continue

            fact = PeriodFact(
                ticker=ticker, concept=concept, value=float(value),
                period_start=start, period_end=end, filed=filed,
                fiscal_year=int(row.get("fy") or end.year),
                form=str(row.get("form") or ""),
            )
            existing = seen.get((start, end))
            if existing is None or fact.filed < existing.filed:
                seen[(start, end)] = fact
        return sorted(seen.values(), key=lambda f: f.period_end)

    def _parse_instant(self, ticker: str, concept: str, payload: dict) -> list[InstantFact]:
        seen: dict[date, InstantFact] = {}
        for row in self._rows(payload):
            end_raw, filed_raw = row.get("end"), row.get("filed")
            value = row.get("val")
            if not end_raw or not filed_raw or value is None:
                continue
            try:
                as_of = date.fromisoformat(end_raw)
                filed = date.fromisoformat(filed_raw)
            except ValueError:
                continue

            fact = InstantFact(
                ticker=ticker, concept=concept, value=float(value),
                as_of=as_of, filed=filed,
                fiscal_year=int(row.get("fy") or as_of.year),
                form=str(row.get("form") or ""),
            )
            existing = seen.get(as_of)
            if existing is None or fact.filed < existing.filed:
                seen[as_of] = fact
        return sorted(seen.values(), key=lambda f: f.as_of)
