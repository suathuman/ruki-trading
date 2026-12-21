"""Tarihsel endeks bilesenleri — SURVIVORSHIP BIAS'IN GIDERILMESI.

NEDEN BU MODUL VAR:
  `config/universe.yaml` BUGUNUN buyuk kapitalizasyonlu hisselerinden
  olusuyor. Gecmise dogru bakildiginda bu evren, hayatta kalanlardan
  ibaret: kotu giden sirketler endeksten dustu ve listede yok.

  Bunun olculen buyuklugu su: bu evrende RASTGELE bir long giris +
  ATR takip stopu +0.0144R uretiyor (bkz. analysis/edge_lab). Yani
  "hicbir sey yapmayan" bir strateji bile karli gorunuyor. Bu tabani
  gormeyen her olcum, kendi bias'ini edge saniyor.

  Bolum 15.2 bu tuzagi acikca listeliyor:
    "Survivorship — Delisted semboller veri setinde OLMALI"

COZUM (ucretsiz):
  Wikipedia'nin "List of S&P 500 companies" sayfasinin GECMIS
  REVIZYONLARI. Sayfanin 2020'deki hali, 2020'deki bilesen listesini
  verir. Revizyonlari tarayarak point-in-time uyelik yeniden kurulur.

  Kaynak sinirlari durustce: Wikipedia resmi bir endeks saglayicisi
  degildir; liste gecikmeli veya eksik guncellenmis olabilir. Ama
  alternatif (ucretli veri) Bolum 3.1'in sifir maliyet kuralini bozar
  ve bu yaklasim bias'in BUYUK kismini giderir — hepsini degil.
"""

from __future__ import annotations

import io
import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import pandas as pd

from src.data.news.base import RateLimiter

log = logging.getLogger(__name__)

WIKI_API = "https://en.wikipedia.org/w/api.php"
WIKI_OLDID = "https://en.wikipedia.org/w/index.php"
SP500_PAGE = "List of S&P 500 companies"

# Wikipedia otomatik erisime izin verir ama makul hiz ve gercek bir
# User-Agent bekler (SEC ile ayni ilke).
WIKI_RATE_PER_SECOND = 1.0

_TICKER_RE = re.compile(r"^[A-Z][A-Z.\-]{0,6}$")


@dataclass
class MembershipSnapshot:
    """Belirli bir tarihteki endeks uyeligi."""

    as_of: date
    tickers: set[str]
    revision_id: int | None = None

    def __len__(self) -> int:
        return len(self.tickers)


@dataclass
class IndexHistory:
    """Zaman icinde endeks uyeligi ve turetilen point-in-time evren."""

    snapshots: list[MembershipSnapshot] = field(default_factory=list)

    def add(self, snapshot: MembershipSnapshot) -> None:
        self.snapshots.append(snapshot)
        self.snapshots.sort(key=lambda s: s.as_of)

    @property
    def all_tickers(self) -> set[str]:
        """Herhangi bir anda endekste bulunmus TUM semboller.

        Backtest evreni budur: dusenler dahil. Yalnizca bugunku uyeleri
        kullanmak, tanimi geregi survivorship bias uretir.
        """
        out: set[str] = set()
        for snapshot in self.snapshots:
            out |= snapshot.tickers
        return out

    @property
    def current(self) -> set[str]:
        return self.snapshots[-1].tickers if self.snapshots else set()

    @property
    def survivors(self) -> set[str]:
        """Bastan sona endekste kalanlar."""
        if len(self.snapshots) < 2:
            return self.current
        out = set(self.snapshots[0].tickers)
        for snapshot in self.snapshots[1:]:
            out &= snapshot.tickers
        return out

    @property
    def dropped(self) -> set[str]:
        """Bir noktada endekste olup SONRA dusenler.

        Bu kume, survivorship bias'in ta kendisidir: bugunku listeye
        bakan bir sistem bu sirketleri HIC gormez.
        """
        return self.all_tickers - self.current

    def members_at(self, when: date) -> set[str]:
        """Verilen tarihte endekste olan semboller (en yakin onceki snapshot)."""
        eligible = [s for s in self.snapshots if s.as_of <= when]
        if not eligible:
            return self.snapshots[0].tickers if self.snapshots else set()
        return eligible[-1].tickers

    def was_member(self, ticker: str, when: date) -> bool:
        return ticker in self.members_at(when)

    def summary(self) -> str:
        if not self.snapshots:
            return "endeks gecmisi bos"
        first, last = self.snapshots[0], self.snapshots[-1]
        dropped = self.dropped
        return "\n".join([
            f"Endeks gecmisi: {len(self.snapshots)} anlik goruntu, "
            f"{first.as_of} -> {last.as_of}",
            f"  bugunku uye        : {len(self.current)}",
            f"  hic uye olmus TUM  : {len(self.all_tickers)}",
            f"  DUSENLER           : {len(dropped)}  <- survivorship bias'in kaynagi",
            f"  bastan sona kalan  : {len(self.survivors)}",
            f"  bias buyuklugu     : evrenin %{100 * len(dropped) / max(len(self.all_tickers), 1):.1f}'i "
            "bugunku listede GORUNMUYOR",
        ])


class WikipediaIndexHistory:
    """Wikipedia revizyonlarindan point-in-time endeks uyeligi kurar."""

    def __init__(self, user_agent: str | None = None, session=None) -> None:  # noqa: ANN001
        self.user_agent = user_agent or "Ruki Research (research tool)"
        self._session = session
        self._limiter = RateLimiter(WIKI_RATE_PER_SECOND)

    def _http(self):  # noqa: ANN202
        if self._session is None:
            import requests

            self._session = requests.Session()
        return self._session

    def _get(self, url: str, params: dict | None = None):  # noqa: ANN202
        self._limiter.acquire()
        return self._http().get(
            url, params=params, headers={"User-Agent": self.user_agent}, timeout=30
        )

    def revision_at(self, when: date, page: str = SP500_PAGE) -> tuple[int, datetime] | None:
        """Verilen tarihten ONCEKI en yakin revizyon."""
        resp = self._get(
            WIKI_API,
            params={
                "action": "query",
                "prop": "revisions",
                "titles": page,
                "rvlimit": 1,
                "rvstart": f"{when.isoformat()}T00:00:00Z",
                "rvdir": "older",
                "rvprop": "ids|timestamp",
                "format": "json",
            },
        )
        if resp.status_code != 200:
            log.warning("wikipedia revizyon sorgusu HTTP %s", resp.status_code)
            return None
        pages = resp.json().get("query", {}).get("pages", {})
        for payload in pages.values():
            revisions = payload.get("revisions") or []
            if revisions:
                revision = revisions[0]
                stamp = datetime.fromisoformat(revision["timestamp"].replace("Z", "+00:00"))
                return int(revision["revid"]), stamp
        return None

    def members_from_revision(self, revision_id: int) -> set[str]:
        """Bir revizyondaki bilesen tablosunu ayristirir."""
        resp = self._get(WIKI_OLDID, params={"oldid": revision_id})
        if resp.status_code != 200:
            log.warning("wikipedia revizyon %s HTTP %s", revision_id, resp.status_code)
            return set()

        # flavor="lxml": varsayilan ["lxml","bs4"] tablo bulamayinca bs4+html5lib
        # yedegine duser; html5lib kurulu degilse ImportError ValueError gibi
        # yakalanmaz ve "tablo yok" durumu cokme olur (temiz kurulumda goruldu).
        try:
            tables = pd.read_html(io.StringIO(resp.text), flavor="lxml")
        except ValueError:
            log.warning("revizyon %s icinde tablo bulunamadi", revision_id)
            return set()

        # Bilesen tablosu: en cok satiri olan ve sembol sutunu tasiyan.
        best: set[str] = set()
        for table in tables:
            columns = [str(c) for c in table.columns]
            symbol_col = next(
                (c for c in columns if c.lower() in ("symbol", "ticker", "ticker symbol")), None
            )
            if symbol_col is None or len(table) < 100:
                continue
            candidates = {
                str(v).strip().upper().replace(".", "-")
                for v in table[symbol_col].dropna()
            }
            valid = {t for t in candidates if _TICKER_RE.match(t.replace("-", "."))}
            if len(valid) > len(best):
                best = valid
        return best

    def build(
        self,
        start: date,
        end: date | None = None,
        step_days: int = 180,
        page: str = SP500_PAGE,
    ) -> IndexHistory:
        """Belirli araliklarla anlik goruntu alarak gecmisi kurar.

        Args:
            step_days: iki anlik goruntu arasi gun. 180 (yarim yil)
                pratik bir denge: endeks yilda ~20-25 degisiklik yasar,
                yarim yillik cozunurluk dusenlerin neredeyse tamamini
                yakalar ve Wikipedia'yi gereksiz yormaz.
        """
        history = IndexHistory()
        current = start
        final = end or date.today()

        while current <= final:
            revision = self.revision_at(current, page)
            if revision is None:
                log.warning("%s icin revizyon bulunamadi", current)
                current += timedelta(days=step_days)
                continue

            revision_id, stamp = revision
            members = self.members_from_revision(revision_id)
            if members:
                history.add(
                    MembershipSnapshot(as_of=current, tickers=members, revision_id=revision_id)
                )
                log.info(
                    "%s: %d uye (revizyon %s, %s)",
                    current, len(members), revision_id, stamp.date(),
                )
            else:
                log.warning("%s: uye ayristirilamadi (revizyon %s)", current, revision_id)
            current += timedelta(days=step_days)

        return history
