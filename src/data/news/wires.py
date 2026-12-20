"""Basin bulteni telleri: Business Wire / GlobeNewswire / PR Newswire.

Bolum 7.4 notu: Business Wire, Reg FD nedeniyle 2000'de finansal
kuruluslara 15 dakika onceden dagitim uygulamasini bitirdi. "Gizli erken
erisim" diye bir sey yok; fark tamamen altyapida. Bu yuzden bu kaynaklar
hiz avantaji degil, KAPSAM avantaji icin var.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime

from src.data.news.base import NewsCollector, RateLimiter, RawNews
from src.utils.timeutils import UTC, ensure_utc

log = logging.getLogger(__name__)

WIRE_FEEDS: dict[str, str] = {
    "businesswire": "https://feed.businesswire.com/rss/home/?rss=G1QFDERJXkJeEFpRVQ==",
    "globenewswire": "https://www.globenewswire.com/RssFeed/orgclass/1/feedTitle/GlobeNewswire%20-%20News%20about%20Public%20Companies",
    "prnewswire": "https://www.prnewswire.com/rss/news-releases-list.rss",
}

# "(NASDAQ: AAPL)" / "(NYSE:XOM)" kaliplarini yakalar — tellerin standardi.
_EXCHANGE_TICKER_RE = re.compile(
    r"\((?:NASDAQ|NYSE|NYSE American|AMEX|OTC|TSX)[:\s]+([A-Z][A-Z.\-]{0,5})\)", re.IGNORECASE
)


class WireCollector(NewsCollector):
    """Tek bir tel RSS akisini toplar."""

    def __init__(self, name: str, url: str | None = None, rate_per_second: float = 1.0) -> None:
        if url is None and name not in WIRE_FEEDS:
            raise ValueError(f"bilinmeyen tel {name!r}; bilinenler: {list(WIRE_FEEDS)}")
        self.source_name = name
        self.url = url or WIRE_FEEDS[name]
        self._limiter = RateLimiter(rate_per_second)

    def fetch(self, since: datetime | None = None) -> list[RawNews]:
        import feedparser

        self._limiter.acquire()
        try:
            parsed = feedparser.parse(self.url)
        except Exception as exc:  # noqa: BLE001 — bir telin dusmesi akisi durdurmaz
            log.warning("%s RSS cekilemedi: %s", self.source_name, exc)
            return []

        if getattr(parsed, "bozo", False) and not parsed.entries:
            log.warning("%s RSS bos/bozuk: %s", self.source_name, getattr(parsed, "bozo_exception", ""))
            return []

        out: list[RawNews] = []
        for entry in parsed.entries:
            published = _entry_time(entry)
            if published is None:
                continue
            if since is not None and published < ensure_utc(since):
                continue
            title = getattr(entry, "title", "") or ""
            summary = getattr(entry, "summary", None)
            out.append(
                RawNews(
                    external_id=f"{self.source_name}:{getattr(entry, 'id', None) or getattr(entry, 'link', title)}",
                    source=self.source_name,
                    published_at=published,
                    headline=title,
                    body=summary,
                    url=getattr(entry, "link", None),
                    tickers=extract_tickers(f"{title} {summary or ''}"),
                )
            )
        return out


def extract_tickers(text: str) -> list[str]:
    """Metinden borsa kodu cikarir. Yanlis pozitif pahaliya patlamaz —
    haber skoru zaten fiyat teyidi olmadan islem actirmaz (Bolum 9.2)."""
    found = {m.upper() for m in _EXCHANGE_TICKER_RE.findall(text or "")}
    return sorted(found)


def all_wire_collectors(names: list[str] | None = None) -> list[WireCollector]:
    return [WireCollector(n) for n in (names or list(WIRE_FEEDS))]


def _entry_time(entry) -> datetime | None:  # noqa: ANN001
    import calendar

    for attr in ("published_parsed", "updated_parsed"):
        struct = getattr(entry, attr, None)
        if struct:
            return datetime.fromtimestamp(calendar.timegm(struct), tz=UTC)
    return None
