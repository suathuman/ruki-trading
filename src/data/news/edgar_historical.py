"""Tarihsel SEC EDGAR dosyalama toplayicisi.

Neden ayri bir modul (edgar.py zaten var):
  `edgar.py` RSS akisindan CANLI dosyalamalari toplar — canli islem icin
  dogru arac, ama backtest icin ise yaramaz cunku RSS yalnizca son
  dosyalamalari verir.

  Bu modul `data.sec.gov/submissions/` API'sini kullanir ve bir sirketin
  TUM dosyalama gecmisini getirir. Bolum 2.1'in tezi ("ikinci dalga")
  ancak boyle test edilebilir: olayin ne zaman oldugunu tarihsel olarak
  bilmeden, sonrasindaki suruklenme olculemez.

8-K ITEM KODLARI — bu modulun asil degeri:
  Bir 8-K "materyal olay" demektir ama HANGI olay oldugunu item kodu
  soyler. 2.02 (kazanc) ile 5.02 (yonetici ayrilisi) tamamen farkli
  fiyat tepkileri uretir; ikisini ayni kovaya koymak sinyali gurultuye
  cevirir.

Hukuki: SEC User-Agent'i ZORUNLU kilar ve ~10 istek/saniye sinirlar.
Ikisi de burada zorlanir (bkz. edgar.py'deki EdgarUserAgentMissing).
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import lru_cache

from src.data.news.base import RateLimiter
from src.utils.timeutils import UTC

log = logging.getLogger(__name__)

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
SUBMISSIONS_EXTRA_URL = "https://data.sec.gov/submissions/{filename}"

EDGAR_RATE_PER_SECOND = 8.0  # SEC siniri 10/sn; guvenli pay


# --- 8-K item kodlari (SEC Form 8-K talimatlari) -------------------------
#
# Fiyat etkisi acisindan siniflandirildi. `direction_hint` yalnizca bir
# ON KABULdur; gercek yon fiyat teyidiyle belirlenir (Bolum 9.2:
# news_reaction haber + hacim + FIYAT TEYIDI arar).
ITEM_CATALOG: dict[str, tuple[str, float, float]] = {
    # kod: (aciklama, onem 0..1, yon_ipucu -1..+1)
    "1.01": ("materyal sozlesme imzalandi", 0.55, +0.2),
    "1.02": ("materyal sozlesme feshedildi", 0.55, -0.3),
    "1.03": ("iflas veya konkordato", 0.95, -0.9),
    "2.01": ("varlik alimi/satimi tamamlandi", 0.65, +0.2),
    "2.02": ("FINANSAL SONUCLAR (kazanc aciklamasi)", 0.85, 0.0),
    "2.03": ("mali yukumluluk dogdu", 0.45, -0.2),
    "2.04": ("hizlandirilmis borc yukumlulugu", 0.70, -0.5),
    "2.05": ("yeniden yapilanma maliyetleri", 0.55, -0.3),
    "2.06": ("varlik deger dususu", 0.65, -0.5),
    "3.01": ("kotasyon kurallarina uyumsuzluk", 0.70, -0.6),
    "3.03": ("hissedar haklarinda degisiklik", 0.40, -0.1),
    "4.01": ("bagimsiz denetci degisikligi", 0.55, -0.3),
    "4.02": ("ONCEKI FINANSALLARA GUVENILEMEZ (restatement)", 0.90, -0.8),
    "5.01": ("kontrol degisikligi", 0.75, +0.2),
    "5.02": ("ust yonetim degisikligi", 0.55, -0.2),
    "5.03": ("ana sozlesme degisikligi", 0.25, 0.0),
    "5.07": ("hissedar oylamasi sonuclari", 0.20, 0.0),
    "7.01": ("Reg FD aciklamasi", 0.45, 0.0),
    "8.01": ("diger olaylar", 0.35, 0.0),
    "9.01": ("finansal tablolar ve ekler", 0.10, 0.0),
}

# Bu formlar tek baslarina materyal kabul edilir.
MATERIAL_FORMS = {"8-K", "10-Q", "10-K", "SC 13D", "4", "424B4", "S-1"}


@dataclass(frozen=True)
class Filing:
    """Tek bir SEC dosyalamasi."""

    ticker: str
    cik: str
    form: str
    filing_date: date
    accession: str
    items: tuple[str, ...] = ()
    report_date: date | None = None
    acceptance_datetime: datetime | None = None
    primary_document: str | None = None

    @property
    def item_codes(self) -> tuple[str, ...]:
        """Normalize edilmis item kodlari ('2.02' gibi)."""
        out = []
        for raw in self.items:
            code = raw.strip().split()[0] if raw.strip() else ""
            if code and code in ITEM_CATALOG:
                out.append(code)
        return tuple(out)

    @property
    def is_earnings(self) -> bool:
        """Item 2.02 = finansal sonuclar."""
        return "2.02" in self.item_codes

    @property
    def importance(self) -> float:
        """Dosyalamanin onem skoru (item kodlarindan turetilir).

        Birden fazla item varsa EN YUKSEK onem alinir, toplanmaz: uc
        rutin item bir kazanc aciklamasindan onemli olmamali.
        """
        if self.form != "8-K":
            return {"10-Q": 0.50, "10-K": 0.45, "SC 13D": 0.80, "4": 0.30,
                    "424B4": 0.60, "S-1": 0.40}.get(self.form, 0.20)
        codes = self.item_codes
        if not codes:
            return 0.30
        return max(ITEM_CATALOG[c][1] for c in codes)

    @property
    def direction_hint(self) -> float:
        """Yon on kabulu. TEK BASINA islem actirmaz.

        Bolum 9.2: news_reaction haber skoru + hacim patlamasi + FIYAT
        TEYIDI arar. Bu deger yalnizca ilk iki bilesenin girdisidir.
        """
        codes = self.item_codes
        if not codes:
            return 0.0
        weighted = [(ITEM_CATALOG[c][1], ITEM_CATALOG[c][2]) for c in codes]
        total_w = sum(w for w, _ in weighted) or 1.0
        return sum(w * d for w, d in weighted) / total_w

    @property
    def description(self) -> str:
        codes = self.item_codes
        if not codes:
            return f"{self.form} dosyalamasi"
        return "; ".join(ITEM_CATALOG[c][0] for c in codes)

    @property
    def timestamp_utc(self) -> datetime:
        """Dosyalamanin UTC zaman damgasi.

        Kabul zamani (acceptanceDateTime) varsa o kullanilir — piyasa
        kapaninda yapilan bir dosyalama, ertesi gun fiyatlanir ve bu
        ayrim backtest'te onemlidir.
        """
        if self.acceptance_datetime is not None:
            return self.acceptance_datetime
        return datetime(
            self.filing_date.year, self.filing_date.month, self.filing_date.day, tzinfo=UTC
        )


class EdgarHistorical:
    """Tarihsel EDGAR dosyalama toplayicisi."""

    def __init__(self, user_agent: str | None = None, session=None, env: dict | None = None) -> None:  # noqa: ANN001
        e = os.environ if env is None else env
        ua = user_agent or e.get("EDGAR_USER_AGENT")
        if not ua or "@" not in ua:
            from src.data.news.edgar import EdgarUserAgentMissing

            raise EdgarUserAgentMissing(
                "EDGAR_USER_AGENT tanimli degil veya e-posta icermiyor. "
                "SEC bu header'i zorunlu kilar; eksik istek engellenir."
            )
        self.user_agent = ua
        self._session = session
        self._limiter = RateLimiter(EDGAR_RATE_PER_SECOND)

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

    # ------------------------------------------------------------------

    @lru_cache(maxsize=1)  # noqa: B019
    def ticker_to_cik(self) -> dict[str, str]:
        """Ticker -> CIK eslemesi (10 haneye sifir doldurulmus)."""
        resp = self._get(SEC_TICKERS_URL)
        if resp.status_code != 200:
            log.error("company_tickers.json alinamadi: HTTP %s", resp.status_code)
            return {}
        return {
            str(row["ticker"]).upper(): str(row["cik_str"]).zfill(10)
            for row in resp.json().values()
        }

    def fetch_filings(
        self,
        ticker: str,
        forms: set[str] | None = None,
        since: date | None = None,
        include_history: bool = True,
    ) -> list[Filing]:
        """Bir sembolun dosyalama gecmisi.

        Args:
            include_history: True ise `files` bloğundaki eski dosyalar da
                cekilir. submissions JSON'u yalnizca son ~1000 dosyalamayi
                dogrudan verir; gerisi ayri dosyalardadir. Uzun gecmis
                icin bu SART.
        """
        cik = self.ticker_to_cik().get(ticker.upper())
        if cik is None:
            log.info("%s icin CIK bulunamadi", ticker)
            return []

        resp = self._get(SUBMISSIONS_URL.format(cik=cik))
        if resp.status_code != 200:
            log.warning("%s submissions HTTP %s", ticker, resp.status_code)
            return []
        payload = resp.json()

        wanted = forms or MATERIAL_FORMS
        out = self._parse_block(ticker, cik, payload.get("filings", {}).get("recent", {}), wanted, since)

        if include_history:
            for extra in payload.get("filings", {}).get("files", []) or []:
                filename = extra.get("name")
                if not filename:
                    continue
                # Eski dosya penceresi tamamen `since` oncesindeyse atla.
                if since is not None and extra.get("filingTo"):
                    try:
                        if date.fromisoformat(extra["filingTo"]) < since:
                            continue
                    except ValueError:
                        pass
                extra_resp = self._get(SUBMISSIONS_EXTRA_URL.format(filename=filename))
                if extra_resp.status_code != 200:
                    continue
                out.extend(self._parse_block(ticker, cik, extra_resp.json(), wanted, since))

        out.sort(key=lambda f: f.filing_date)
        return out

    def _parse_block(
        self, ticker: str, cik: str, block: dict, wanted: set[str], since: date | None
    ) -> list[Filing]:
        forms = block.get("form") or []
        if not forms:
            return []
        dates = block.get("filingDate") or []
        accessions = block.get("accessionNumber") or []
        items = block.get("items") or [""] * len(forms)
        report_dates = block.get("reportDate") or [""] * len(forms)
        acceptances = block.get("acceptanceDateTime") or [""] * len(forms)
        primary = block.get("primaryDocument") or [""] * len(forms)

        out: list[Filing] = []
        for i, form in enumerate(forms):
            if form not in wanted:
                continue
            filing_date = _parse_date(dates[i] if i < len(dates) else None)
            if filing_date is None or (since is not None and filing_date < since):
                continue
            raw_items = items[i] if i < len(items) else ""
            out.append(
                Filing(
                    ticker=ticker.upper(),
                    cik=cik,
                    form=form,
                    filing_date=filing_date,
                    accession=accessions[i] if i < len(accessions) else "",
                    items=tuple(x.strip() for x in str(raw_items).split(",") if x.strip()),
                    report_date=_parse_date(report_dates[i] if i < len(report_dates) else None),
                    acceptance_datetime=_parse_datetime(
                        acceptances[i] if i < len(acceptances) else None
                    ),
                    primary_document=primary[i] if i < len(primary) else None,
                )
            )
        return out


@dataclass
class EventCalendar:
    """Sembol basina olay takvimi — backtest'in okudugu yapi.

    Tarih -> o gun olan dosyalamalar. Backtest her mumda "bugun bir olay
    var mi" diye sorar; sozluk erisimi O(1) oldugu icin 200 sembol x 6
    yil taramasi pratik kalir.
    """

    by_ticker: dict[str, dict[date, list[Filing]]] = field(default_factory=dict)

    def add(self, filing: Filing) -> None:
        self.by_ticker.setdefault(filing.ticker, {}).setdefault(filing.filing_date, []).append(filing)

    def add_many(self, filings: list[Filing]) -> None:
        for f in filings:
            self.add(f)

    def on(self, ticker: str, day: date) -> list[Filing]:
        return self.by_ticker.get(ticker, {}).get(day, [])

    def earnings_dates(self, ticker: str) -> set[date]:
        """Item 2.02 tarihleri — kazanc karartmasinin (Bolum 11.4) girdisi."""
        return {
            day
            for day, filings in self.by_ticker.get(ticker, {}).items()
            if any(f.is_earnings for f in filings)
        }

    @property
    def tickers(self) -> list[str]:
        return sorted(self.by_ticker)

    def stats(self) -> dict:
        total = sum(len(v) for days in self.by_ticker.values() for v in days.values())
        earnings = sum(len(self.earnings_dates(t)) for t in self.by_ticker)
        return {
            "semboller": len(self.by_ticker),
            "olay_gunleri": sum(len(d) for d in self.by_ticker.values()),
            "dosyalama": total,
            "kazanc_olayi": earnings,
        }


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
