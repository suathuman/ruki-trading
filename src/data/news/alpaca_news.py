"""Alpaca News (Benzinga kaynakli) — anahtar gelince aktiflesir.

Bolum 7.4 Katman 1. Anahtar yoksa `is_available` False doner ve haber
katmani sessizce Katman 0'a (EDGAR + teller) duser.
"""

from __future__ import annotations

import logging
from datetime import datetime

from src.data.historical import alpaca_credentials
from src.data.news.base import NewsCollector, RateLimiter, RawNews
from src.utils.timeutils import UTC, ensure_utc, now_utc

log = logging.getLogger(__name__)

NEWS_URL = "https://data.alpaca.markets/v1beta1/news"
MAX_PAGES = 50  # sayfalama ust siniri (sonsuz token dongusune karsi)


class AlpacaNewsCollector(NewsCollector):
    source_name = "alpaca_news"

    def __init__(self, session=None, env: dict[str, str] | None = None) -> None:  # noqa: ANN001
        self._env = env
        self._session = session
        self._limiter = RateLimiter(3.0)

    @property
    def is_available(self) -> bool:
        return alpaca_credentials(self._env) is not None

    def fetch(self, since: datetime | None = None, symbols: list[str] | None = None) -> list[RawNews]:
        creds = alpaca_credentials(self._env)
        if creds is None:
            return []

        import requests

        key, secret = creds
        http = self._session or requests.Session()
        start = ensure_utc(since) if since else now_utc().replace(hour=0, minute=0, second=0, microsecond=0)
        params: dict = {
            "start": start.isoformat().replace("+00:00", "Z"),
            "limit": 50,
            "include_content": "true",
            "sort": "desc",
        }
        if symbols:
            params["symbols"] = ",".join(symbols)

        out: list[RawNews] = []
        page_token = None
        try:
            for _page in range(MAX_PAGES):
                if page_token:
                    params["page_token"] = page_token
                self._limiter.acquire()
                resp = http.get(
                    NEWS_URL,
                    params=params,
                    headers={"APCA-API-KEY-ID": key, "APCA-API-SECRET-KEY": secret},
                    timeout=20,
                )
                if resp.status_code != 200:
                    log.warning("alpaca news HTTP %s: %s", resp.status_code, resp.text[:200])
                    break
                payload = resp.json()
                if not (payload.get("news") or []) and payload.get("next_page_token"):
                    log.warning("alpaca news: bos sayfa + next_page_token, duruyor")
                    break
                for item in payload.get("news", []) or []:
                    published = _parse(item.get("created_at"))
                    if published is None:
                        continue
                    out.append(
                        RawNews(
                            external_id=f"alpaca:{item.get('id')}",
                            source=self.source_name,
                            published_at=published,
                            headline=item.get("headline", ""),
                            body=item.get("content") or item.get("summary"),
                            url=item.get("url"),
                            tickers=list(item.get("symbols") or []),
                        )
                    )
                page_token = payload.get("next_page_token")
                if not page_token or len(out) >= 200:
                    break
            else:
                log.warning("alpaca news: %d sayfa siniri asildi, kesiliyor", MAX_PAGES)
        except Exception as exc:  # noqa: BLE001
            log.warning("alpaca news cekilemedi: %s", exc)
        return out


def _parse(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt.astimezone(UTC) if dt.tzinfo else dt.replace(tzinfo=UTC)
