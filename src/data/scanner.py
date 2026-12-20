"""Genis tarama — Bolum 7.1'in KATMAN 1'i.

    KATMAN 1 — GENIS TARAMA
      Kaynak: ucretsiz veri (yfinance / Alpaca IEX)
      Kapsam: 300-500 sembol
      Frekans: 5 dakikada bir
      Cikti: skor sirali aday listesi
            |
            v en iyi 40
    KATMAN 2 — DAR TAKIP (Capital.com WS, 40 enstruman limiti)

NEDEN AYRI BIR MODUL:
  Bu mantik once orkestratöre gomuluydu ve orada test edilemiyordu.
  Tarama, sistemin GORDUGU her seyi belirler: buradaki bir hata,
  stratejilerin hic gormedigi firsatlar veya hep ayni sembollere
  takilma olarak ortaya cikar — ikisi de sessizdir.

BOLUM 7.1'IN SERT KURALI:
  "Acik pozisyonu olan semboller listeden ASLA dusmez."

  Gerekce: bir sembol listeden duserse akisi kesilir, fiyati bayatlar
  ve pozisyon KOR yonetilir. Bu kural aday skoru ne olursa olsun
  gecerlidir.

SKORLAMA FELSEFESI (Bolum 7.3 kural 2):
  Hacim MUTLAK degil GORELI kullanilir. "2 milyon lot" yanlis; "20
  gunluk ortalamanin 3 kati" dogru — IEX ornekleme hatasi oranda
  birbirini goturur, mutlak sayida goturmez.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from src.config.schema import UniverseConfig
from src.core.types import MarketContext

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ScanCandidate:
    """Taramadan cikan aday."""

    ticker: str
    score: float
    sector: str | None
    context: MarketContext
    is_pinned: bool = False
    """Acik pozisyon nedeniyle listede TUTULUYOR mu (Bolum 7.1)."""

    components: dict = field(default_factory=dict)

    def __lt__(self, other: ScanCandidate) -> bool:
        return self.score < other.score


@dataclass(frozen=True)
class ScanWeights:
    """Aday skorunun bilesenleri.

    Agirliklar TOPLAMI 1.0 olmak zorunda degil — skor mutlak degil
    SIRALAMA icin kullanilir. Ama bilesenler normalize edilir ki bir
    tanesi olceginden dolayi digerlerini ezmesin.
    """

    relative_volume: float = 0.40
    trend_strength: float = 0.30
    volatility: float = 0.15
    recent_move: float = 0.15


DEFAULT_WEIGHTS = ScanWeights()


def score_candidate(ctx: MarketContext, weights: ScanWeights = DEFAULT_WEIGHTS) -> tuple[float, dict]:
    """Bir sembolun ilgi cekiciligi.

    Skor bir TAHMIN DEGILDIR — hangi 40 sembolun canli izlenecegine
    karar veren bir siralama olcusudur. Sinyal uretimi tamamen ayri
    (strateji katmani); yuksek skorlu bir sembol pekala hicbir sinyal
    uretmeyebilir.

    Returns:
        (skor, bilesenler) — bilesenler tanilama icin.
    """
    rel_volume = ctx.feature("rel_volume") or 0.0
    adx = ctx.feature("adx") or 0.0
    atr_pct = ctx.feature("atr_pct") or 0.0
    ret5 = abs(ctx.feature("ret_5") or 0.0)

    # Her bilesen 0..1'e normalize edilir; aksi halde ADX (0-100) hacim
    # oranini (0-5) ezerdi.
    components = {
        "relative_volume": min(rel_volume / 3.0, 1.0),
        "trend_strength": min(adx / 50.0, 1.0),
        "volatility": min(atr_pct * 20.0, 1.0),
        "recent_move": min(ret5 * 10.0, 1.0),
    }
    score = (
        components["relative_volume"] * weights.relative_volume
        + components["trend_strength"] * weights.trend_strength
        + components["volatility"] * weights.volatility
        + components["recent_move"] * weights.recent_move
    )
    return score, components


class Scanner:
    """Genis tarama -> dar takip aday listesi."""

    def __init__(
        self,
        config: UniverseConfig,
        sectors: dict[str, str] | None = None,
        weights: ScanWeights = DEFAULT_WEIGHTS,
    ) -> None:
        self.config = config
        self.sectors = sectors or {}
        self.weights = weights

    def scan(
        self,
        contexts: dict[str, MarketContext],
        open_positions: set[str] | None = None,
        tradable: set[str] | None = None,
        strategy_interest: set[str] | None = None,
    ) -> list[ScanCandidate]:
        """Aday listesini uretir.

        Args:
            contexts: ticker -> karar baglami (tarama sonucu).
            open_positions: acik pozisyonu olan semboller — bunlar
                skorlarina BAKILMAKSIZIN listede kalir (Bolum 7.1).
            tradable: brokerda islem gorebilir semboller. Verilirse ve
                `require_tradable_epic` aciksa, disindakiler ELENIR —
                sinyal uretip emir gonderememek en pahali sessiz hatadir.
            strategy_interest: ACIK BIR STRATEJININ SINYAL URETTIGI
                semboller. Bunlar da sabitlenir.

        STRATEJI ILGISI NEDEN SABITLENIR:

          Skor fonksiyonu bir sembolun "ilgi cekiciligini" hacim, ADX,
          volatilite ve son hareketle olcer. Bunlarin hicbiri, acik olan
          stratejinin neye baktigiyla ilgili DEGILDIR.

          Olculen sonuc (2026-09-11): earnings_drift'in en guclu adayi
          ROST (SUE +4.89) skor siralamasinda 158/190'da kaldi, ilk
          40'a giremedi ve HIC DEGERLENDIRILMEDI. Sistem 195 sembolu
          tariyor, tek aktif stratejiyle ALAKASIZ olcutlerle 40'a
          indiriyor ve o stratejinin en iyi adayini hic gormuyordu.

          En kotu yani sessiz olmasiydi: ROST elenmedi, GORULMEDI —
          hicbir log satiri "bakmadim" demiyordu.

          Cozum tarayiciya kazanc bilgisi GOMMEK degil: cagiran taraf
          "hangi semboller bir strateji ilgisi cekiyor" bilgisini verir,
          tarayici onlari korur. Boylece kural gelecekteki her strateji
          icin de calisir.

        Returns:
            Skor sirali liste, en fazla `max_symbols_streamed` uzunlukta.
        """
        pinned_tickers = (open_positions or set()) | (strategy_interest or set())
        candidates: list[ScanCandidate] = []

        for ticker, ctx in contexts.items():
            is_pinned = ticker in pinned_tickers

            # ─── LIKIDITE VE FIYAT FILTRELERI ─────────────────────
            #
            # Bu filtreler config'te TANIMLIYDI ve HIC UYGULANMIYORDU.
            # Olculdu (2026-09-14): 740 sembollu evrende 272'si (%37)
            # kendi config'imizin esiklerini ihlal ediyordu —
            #     LESL 0.51 $ (esik 10 $)
            #     BARK gunluk 384.312 $ (esik 20.000.000 $, 52 kat alti)
            #
            # Boyle bir hissede spread devasadir ve maliyet edge'i yer.
            # Evren 195'ten 740'a cikarilinca bu gercek bir riske
            # donustu: eskiden liste elle secilmis buyuk
            # kapitalizasyonlardan olustugu icin filtre gereksiz
            # gorunuyordu.
            #
            # ACIK POZISYON ISTISNA: tuttugumuz bir sembol filtreye
            # takilsa bile izlenmeli, yoksa pozisyon kor yonetilir.
            if not is_pinned and not self._passes_liquidity(ctx):
                continue

            # Islem goremeyen sembol elenir — ama ACIK POZISYON ISTISNA:
            # pozisyonu yonetebilmek icin akisi surmeli.
            if (
                not is_pinned
                and self.config.require_tradable_epic
                and tradable is not None
                and ticker not in tradable
            ):
                continue

            score, components = score_candidate(ctx, self.weights)
            if score <= 0 and not is_pinned:
                continue

            candidates.append(
                ScanCandidate(
                    ticker=ticker,
                    score=score,
                    sector=self.sectors.get(ticker),
                    context=ctx,
                    is_pinned=is_pinned,
                    components=components,
                )
            )

        return self._select(candidates, pinned_tickers)

    def _passes_liquidity(self, ctx: MarketContext) -> bool:
        """Fiyat ve hacim esikleri (Bolum 3.3: spread asil dusman).

        Veri EKSIKSE sembol GECER. Ayrim kasitli: "olcemedim" ile
        "olctum, dusuk" ayni sey degildir ve eksik veriye dayanarak
        elemek, soguk onbellekte tum evreni susturur.
        """
        px = ctx.reference_price
        if px is not None and px > 0:
            if px < self.config.price_min_usd or px > self.config.price_max_usd:
                return False

        hacim = ctx.feature("dollar_volume_20")
        if hacim is not None and hacim > 0 and hacim < self.config.min_daily_volume_usd:
            return False
        return True

    def _select(
        self, candidates: list[ScanCandidate], pinned: set[str]
    ) -> list[ScanCandidate]:
        """Sabitlenmis semboller once, kalan kapasite skora gore.

        Sabitlenmisler limiti ASSA BILE hepsi tutulur: bir pozisyonu
        kor yonetmek, limit asmaktan daha tehlikelidir. Bu durum
        loglanir cunku WS limiti (40) brokerin sert kisitidir.
        """
        limit = self.config.max_symbols_streamed
        pinned_candidates = [c for c in candidates if c.is_pinned]
        rest = sorted((c for c in candidates if not c.is_pinned), reverse=True)

        if len(pinned_candidates) > limit:
            # SABITLENMIS SAYISI LIMITI ASARSA: hepsi tutulur.
            #
            # Acik pozisyonu kor yonetmek, limit asmaktan tehlikelidir;
            # strateji ilgisi ceken bir sembolu dusurmek ise bizi tam
            # da duzeltmeye calistigimiz kor noktaya geri goturur.
            # Broker aboneligi reddedebilir ve bu GORUNUR bir hatadir —
            # sessizce bakilmayan bir sembolden iyidir.
            log.error(
                "sabitlenmis sembol sayisi (%d) WS limitini (%d) asiyor — "
                "hepsi tutuluyor ama broker aboneligi reddedebilir",
                len(pinned_candidates), limit,
            )
            return pinned_candidates

        room = limit - len(pinned_candidates)
        return pinned_candidates + rest[:room]

    def summary(self, candidates: list[ScanCandidate], scanned: int) -> str:
        pinned = sum(1 for c in candidates if c.is_pinned)
        return (
            f"tarama: {scanned} sembol -> {len(candidates)} aday "
            f"(limit {self.config.max_symbols_streamed}"
            + (f", {pinned} sabitlenmis" if pinned else "")
            + ")"
        )
