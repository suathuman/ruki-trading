"""SEC EDGAR toplayicisi (Bolum 7.4, Katman 0).

Iki sert kural var ve ikisi de ihlal edilirse SEC IP engeller:
  1. User-Agent header ZORUNLU ve gercek iletisim bilgisi icermeli.
  2. ~10 istek/saniye ustune cikilmaz.

Bu yuzden User-Agent yoksa modul CALISMAYI REDDEDER — varsayilan bir
deger uydurup SEC'in erisimi kesmesini beklemek yerine.
"""

from __future__ import annotations

import logging
import os
import re
from datetime import datetime
from xml.etree import ElementTree

from src.data.news.base import NewsCollector, RateLimiter, RawNews
from src.utils.timeutils import UTC, ensure_utc

log = logging.getLogger(__name__)

EDGAR_RSS = "https://www.sec.gov/cgi-bin/browse-edgar"
EDGAR_RATE_PER_SECOND = 8.0  # 10'un altinda guvenli pay

# Fiyatı hareket ettirme potansiyeli olan form tipleri (Bolum 7.4).
MATERIAL_FORMS = {"8-K", "10-Q", "10-K", "SC 13D", "SC 13G", "4", "S-1", "424B4"}

_TICKER_RE = re.compile(r"\(([A-Z]{1,5})\)")


class EdgarUserAgentMissing(RuntimeError):
    pass


class EdgarCollector(NewsCollector):
    source_name = "edgar"

    def __init__(
        self,
        user_agent: str | None = None,
        session=None,  # noqa: ANN001
        forms: set[str] | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        e = os.environ if env is None else env
        ua = user_agent or e.get("EDGAR_USER_AGENT")
        if not ua or "@" not in ua:
            raise EdgarUserAgentMissing(
                "EDGAR_USER_AGENT tanimli degil veya e-posta icermiyor. SEC bu header'i "
                "zorunlu kilar; eksik istek engellenir. Ornek: 'Ad Soyad ad@ornek.com'"
            )
        self.user_agent = ua
        self.forms = forms or MATERIAL_FORMS
        self._limiter = RateLimiter(EDGAR_RATE_PER_SECOND)
        self._session = session

    def _http(self):  # noqa: ANN202
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    def _get(self, url: str, params: dict | None = None):  # noqa: ANN202
        self._limiter.acquire()
        return self._http().get(
            url,
            params=params,
            headers={"User-Agent": self.user_agent, "Accept-Encoding": "gzip, deflate"},
            timeout=20,
        )

    def fetch(self, since: datetime | None = None) -> list[RawNews]:
        """Son dosyalamalari cek (tum sirketler, materyal form tipleri)."""
        out: list[RawNews] = []
        for form in sorted(self.forms):
            try:
                out.extend(self._fetch_form(form, since))
            except Exception as exc:  # noqa: BLE001 — bir form tipi tum akisi durdurmaz
                log.warning("EDGAR %s cekilemedi: %s", form, exc)
        return out

    def _fetch_form(self, form: str, since: datetime | None) -> list[RawNews]:
        resp = self._get(
            EDGAR_RSS,
            params={
                "action": "getcompany",
                "type": form,
                "dateb": "",
                "owner": "include",
                "count": "40",
                "output": "atom",
            },
        )
        if resp.status_code != 200:
            log.warning("EDGAR %s HTTP %s", form, resp.status_code)
            return []
        return self._parse_atom(resp.text, form, since)

    def _parse_atom(self, text: str, form: str, since: datetime | None) -> list[RawNews]:
        ns = {"a": "http://www.w3.org/2005/Atom"}
        try:
            root = ElementTree.fromstring(text)
        except ElementTree.ParseError as exc:
            log.warning("EDGAR atom ayristirilamadi: %s", exc)
            return []

        items: list[RawNews] = []
        for entry in root.findall("a:entry", ns):
            title = (entry.findtext("a:title", default="", namespaces=ns) or "").strip()
            updated = entry.findtext("a:updated", default="", namespaces=ns)
            link_el = entry.find("a:link", ns)
            link = link_el.get("href") if link_el is not None else None
            entry_id = entry.findtext("a:id", default=link or title, namespaces=ns)

            published = _parse_iso(updated)
            if published is None:
                continue
            if since is not None and published < ensure_utc(since):
                continue

            items.append(
                RawNews(
                    external_id=f"edgar:{entry_id}",
                    source=self.source_name,
                    published_at=published,
                    headline=title,
                    tickers=_TICKER_RE.findall(title),
                    url=link,
                    form_type=form,
                )
            )
        return items

    def company_submissions(self, cik: str) -> dict:
        """Bir sirketin submissions API kaydi (10 haneye sifir doldurulur)."""
        padded = str(cik).zfill(10)
        resp = self._get(f"https://data.sec.gov/submissions/CIK{padded}.json")
        if resp.status_code != 200:
            return {}
        return resp.json()


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
