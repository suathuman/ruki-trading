"""Form 4 — iceriden islemler (SEC, ucretsiz).

NEDEN BU SINYAL ARANIYOR:
  `target_seeker` gosterdi ki hedefe giden tek yol BAGIMSIZ sinyal ve
  bagimsizlik farkli MEKANIZMA ister. Muhasebe anomalileri denendi ve
  gecmedi; ustelik birbirleriyle 0.18 korele ciktilar.

  Iceriden islemler tamamen baska bir mekanizmadan gelir: BILGI
  ASIMETRISI. Yonetici, sirketin gelecegini disaridan hic kimsenin
  bilemeyecegi kadar iyi bilir. Bu, ne fiyat serisinden ne bilancodan
  turetilebilecek bir bilgidir — yani bagimsizlik sansi yuksek.

LITERATUR:
  Lakonishok & Lee (2001), Jeng, Metrick & Zeckhauser (2003):
  iceriden ALIMLAR anlamli anormal getiri onceler; SATISLAR
  oncelemez. Sebep asimetriktir ve onemlidir:

    ALIM  : bir yonetici kendi parasiyla hisse aliyorsa bunu tek bir
            sebeple yapar — ucuz oldugunu dusunuyordur.
    SATIS : cesitlendirme, vergi, ev alimi, bosanma, opsiyon vadesi...
            onlarca sebebi vardir ve cogu sirketle ilgisizdir.

  Bu yuzden modul SATISLARI SINYAL SAYMAZ. Bu bir tercih degil,
  olculmus bir asimetridir.

HANGI ISLEMLER SAYILIR:
  Islem kodu P = acik piyasada ALIM (open market purchase). Yalnizca
  bu sayilir. Ozellikle DISLANANLAR:
    A = odul/hibe (sirket veriyor, kisi almiyor)
    M = opsiyon kullanimi (fiyat karari degil, vade karari)
    F = vergi icin hisse kesintisi (otomatik)
    G = hediye
  Bunlari alim saymak, sinyali tamamen gurultuye bogar — cunku
  odul ve opsiyon kullanimi ALIM'lardan cok daha siktir.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date
from xml.etree import ElementTree

log = logging.getLogger(__name__)

ARCHIVE_URL = "https://www.sec.gov/Archives/edgar/data/{cik}/{accession}/{document}"

# Yalnizca ACIK PIYASA ALIMI. Digerleri kasten disarida.
OPEN_MARKET_BUY = "P"
OPEN_MARKET_SELL = "S"

# Sinyal degeri olmayan, otomatik/mekanik islem kodlari.
MECHANICAL_CODES = frozenset({"A", "M", "F", "G", "C", "E", "H", "I", "L", "U", "W", "Z"})


@dataclass(frozen=True)
class InsiderTransaction:
    """Form 4'ten tek bir islem."""

    ticker: str
    cik: str
    insider_name: str
    is_director: bool
    is_officer: bool
    is_ten_percent_owner: bool
    officer_title: str
    transaction_code: str
    transaction_date: date
    filed_date: date
    shares: float
    price_per_share: float
    shares_owned_after: float

    @property
    def value_usd(self) -> float:
        return self.shares * self.price_per_share

    @property
    def is_open_market_buy(self) -> bool:
        return self.transaction_code == OPEN_MARKET_BUY

    @property
    def is_mechanical(self) -> bool:
        """Fiyat karari icermeyen otomatik islem."""
        return self.transaction_code in MECHANICAL_CODES

    @property
    def ownership_increase_pct(self) -> float:
        """Alimin, kisinin mevcut pozisyonuna gore buyuklugu.

        Mutlak dolar tutarindan daha bilgilendiricidir: 1 M$ alim bir
        CEO icin kucuk, bir bagimsiz yonetim kurulu uyesi icin devasa
        olabilir. Literaturdeki "conviction" olcusu budur.
        """
        before = self.shares_owned_after - self.shares
        if before <= 0:
            return 1.0  # sifirdan pozisyon acmak en guclu sinyaldir
        return self.shares / before

    @property
    def is_senior(self) -> bool:
        """CEO/CFO gibi ust duzey mi?

        Literatur, ust duzey yoneticilerin alimlarinin daha
        bilgilendirici oldugunu gosterir — sirketin tamamini gorurler.
        """
        title = self.officer_title.lower()
        return any(
            key in title
            for key in ("chief executive", "ceo", "chief financial", "cfo", "president")
        )


def _text(node, path: str, default: str = "") -> str:  # noqa: ANN001
    """XML'den deger okur; Form 4 degerleri <value> icinde sarmalanir."""
    if node is None:
        return default
    found = node.find(path)
    if found is None:
        return default
    value = found.find("value")
    raw = (value.text if value is not None else found.text) or ""
    return raw.strip()


def _float(node, path: str) -> float:  # noqa: ANN001
    raw = _text(node, path)
    if not raw:
        return 0.0
    try:
        return float(raw)
    except ValueError:
        return 0.0


def _flag(node, path: str) -> bool:  # noqa: ANN001
    raw = _text(node, path).lower()
    return raw in ("1", "true")


def _date(raw: str) -> date | None:
    if not raw:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def parse_form4(xml_text: str, ticker: str, filed: date) -> list[InsiderTransaction]:
    """Form 4 XML'ini islemlere cevirir.

    Bozuk veya beklenmedik bicimdeki belge BOS liste dondurur ve akisi
    kesmez: EDGAR'da 20 yillik belge var ve bicim zamanla degisti.
    Tek bir bozuk belge yuzunden tum toplamayi durdurmak, hatanin
    kendisinden pahaliya patlar.
    """
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError:
        return []

    issuer = root.find("issuer")
    cik = _text(issuer, "issuerCik")
    symbol = _text(issuer, "issuerTradingSymbol") or ticker

    owner = root.find("reportingOwner")
    name = _text(owner, "reportingOwnerId/rptOwnerName")
    relationship = owner.find("reportingOwnerRelationship") if owner is not None else None

    is_director = _flag(relationship, "isDirector")
    is_officer = _flag(relationship, "isOfficer")
    is_ten_pct = _flag(relationship, "isTenPercentOwner")
    title = _text(relationship, "officerTitle")

    out: list[InsiderTransaction] = []
    for txn in root.findall(".//nonDerivativeTransaction"):
        code = _text(txn, "transactionCoding/transactionCode")
        when = _date(_text(txn, "transactionDate"))
        if not code or when is None:
            continue

        amounts = txn.find("transactionAmounts")
        shares = _float(amounts, "transactionShares")
        price = _float(amounts, "transactionPricePerShare")
        if shares <= 0:
            continue

        post = txn.find("postTransactionAmounts")
        owned_after = _float(post, "sharesOwnedFollowingTransaction")

        out.append(
            InsiderTransaction(
                ticker=symbol.upper(), cik=cik, insider_name=name,
                is_director=is_director, is_officer=is_officer,
                is_ten_percent_owner=is_ten_pct, officer_title=title,
                transaction_code=code, transaction_date=when, filed_date=filed,
                shares=shares, price_per_share=price,
                shares_owned_after=owned_after,
            )
        )
    return out


@dataclass
class InsiderBook:
    """Toplanmis iceriden islemler, sinyal uretimi icin."""

    transactions: list[InsiderTransaction]

    def buys(self) -> list[InsiderTransaction]:
        """Yalnizca acik piyasa ALIMLARI — sinyal tasiyan tek grup."""
        return [t for t in self.transactions if t.is_open_market_buy]

    def cluster_score(
        self, ticker: str, when: date, window_days: int = 90,
        min_value_usd: float = 25_000.0,
    ) -> dict | None:
        """KUME ALIMI skoru.

        Literaturdeki en guclu bulgu tek bir alim degil, KUME alimidir:
        ayni donemde BIRDEN FAZLA yoneticinin alim yapmasi. Tek bir
        kisinin alimi kisisel olabilir; uc kisinin ayni ceyrekte alim
        yapmasi ortak bir bilgiye isaret eder.

        Returns:
            None: bu tarihte anlamli alim yok.
            dict: alici sayisi, toplam tutar, ust duzey var mi.
        """
        window_start = date.fromordinal(when.toordinal() - window_days)
        relevant = [
            t for t in self.buys()
            if t.ticker == ticker
            and window_start <= t.filed_date <= when
            and t.value_usd >= min_value_usd
        ]
        if not relevant:
            return None

        buyers = {t.insider_name for t in relevant}
        return {
            "ticker": ticker,
            "as_of": when,
            "n_buyers": len(buyers),
            "n_transactions": len(relevant),
            "total_value_usd": sum(t.value_usd for t in relevant),
            "has_senior": any(t.is_senior for t in relevant),
            "mean_ownership_increase": (
                sum(t.ownership_increase_pct for t in relevant) / len(relevant)
            ),
            # Kume gucu: alici sayisi asil belirleyici (literatur).
            "score": len(buyers) + (1.0 if any(t.is_senior for t in relevant) else 0.0),
        }

    def stats(self) -> dict:
        codes: dict[str, int] = {}
        for t in self.transactions:
            codes[t.transaction_code] = codes.get(t.transaction_code, 0) + 1
        buys = self.buys()
        return {
            "total": len(self.transactions),
            "open_market_buys": len(buys),
            "open_market_sells": sum(
                1 for t in self.transactions if t.transaction_code == OPEN_MARKET_SELL
            ),
            "mechanical": sum(1 for t in self.transactions if t.is_mechanical),
            "by_code": dict(sorted(codes.items(), key=lambda kv: -kv[1])),
            "tickers": len({t.ticker for t in buys}),
        }


def form4_document_url(cik: str, accession: str, document: str) -> str:
    """Form 4 XML belgesinin EDGAR arsiv adresi.

    XSL ONEKI SOYULUR — bu ince ama olumlu bir ayrinti:
      submissions JSON'u `primaryDocument` olarak genelde
      "xslF345X06/form4.xml" verir. Bu, insan icin uretilmis HTML
      render'idir; XML gibi gorunen adi vardir ama icerigi HTML'dir
      ve XML ayristiricisi ondan SIFIR islem cikarir — hata da
      vermez, sessizce bos doner.

      Ham XML ayni dizinde, oneksiz durur. Bu satir olmadan tum
      Form 4 toplamasi sessizce bos sonuc uretir.
    """
    clean = document
    if "/" in clean:
        # "xslF345X06/form4.xml" -> "form4.xml"
        clean = clean.rsplit("/", 1)[-1]
    return ARCHIVE_URL.format(
        cik=str(cik).lstrip("0"),
        accession=re.sub(r"[^0-9]", "", accession),
        document=clean,
    )


# ----------------------------------------------------------------------
# VERI TEMIZLIGI — SEC dosyalamalarindaki bicim hatalari
# ----------------------------------------------------------------------

# Gercekci hisse fiyati araligi. Ust sinir BRK.A'yi (~700.000 $)
# kapsayacak sekilde genis tutuldu.
MIN_PLAUSIBLE_PRICE = 0.01
MAX_PLAUSIBLE_PRICE = 1_000_000.0

# Tek bir iceriden kisinin acik piyasa alimi icin ust sinir. Gercek
# hayattaki en buyuk ornekler birkac yuz milyon dolar mertebesindedir.
MAX_PLAUSIBLE_VALUE = 500_000_000.0

# Bildirilen fiyat, o gunun piyasa fiyatindan en fazla bu kadar sapabilir.
MAX_PRICE_DEVIATION = 0.5


def is_plausible(row: dict) -> bool:
    """Kayit, bicim hatasi olmadan makul mu?

    NEDEN GEREKLI (olculen):
      SEC toplu veri setinde 246.622 alimin toplami 40 KATRILYON dolar
      cikti — dunyadaki tum servetin ~400 katı. Sebep, dosyalayanlarin
      alan karistirmasi:

        REEMF: 244.383.591 hisse @ 29.326.030 $/hisse
        GOBI :  20.000.000 hisse @ 200.000.000 $/hisse

      Bunlar veri degil, form doldurma hatasi. Temizlenmezse 236 bozuk
      kayit (toplamin %0.1'i) tum tutar bazli siralamayi ele gecirir.

      SEC bu alanlari DOGRULAMAZ; dosyalayan ne yazdiysa o yayinlanir.
    """
    price = row.get("price", 0.0)
    value = row.get("value_usd", 0.0)
    shares = row.get("shares", 0.0)
    return (
        MIN_PLAUSIBLE_PRICE <= price <= MAX_PLAUSIBLE_PRICE
        and 0 < value <= MAX_PLAUSIBLE_VALUE
        and shares > 0
    )


def validate_against_market(
    rows: list[dict], price_lookup, max_deviation: float = MAX_PRICE_DEVIATION,
) -> tuple[list[dict], dict]:
    """Bildirilen fiyati GERCEK piyasa fiyatiyla karsilastirir.

    Aralik filtresi kaba hatalari yakalar ama daha ince olanlari
    kaciririr: 45 $'lik bir hisseyi 4.50 $ yazmak "makul" gorunur.
    Piyasa fiyatiyla karsilastirmak bunu da yakalar.

    Args:
        price_lookup: (ticker, date) -> kapanis fiyati | None

    Returns:
        (temiz satirlar, istatistik)
    """
    from datetime import date as date_type

    clean: list[dict] = []
    stats = {"total": len(rows), "implausible": 0, "price_mismatch": 0, "unverified": 0}

    for row in rows:
        if not is_plausible(row):
            stats["implausible"] += 1
            continue

        try:
            when = date_type.fromisoformat(row["trans_date"])
        except (KeyError, ValueError):
            stats["implausible"] += 1
            continue

        market = price_lookup(row["ticker"], when)
        if market is None or market <= 0:
            # Fiyat verisi yoksa kayit ATILMAZ ama isaretlenir: evrenimiz
            # disindaki sirketler dogrulanamaz, bu onlarin hatali oldugu
            # anlamina gelmez.
            stats["unverified"] += 1
            clean.append(row)
            continue

        deviation = abs(row["price"] / market - 1)
        if deviation > max_deviation:
            stats["price_mismatch"] += 1
            continue
        clean.append(row)

    stats["clean"] = len(clean)
    return clean, stats
