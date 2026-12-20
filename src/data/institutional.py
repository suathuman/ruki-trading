"""13F kurumsal pozisyonlar — dorduncu bagimsiz veri kaynagi.

NEDEN BU KAYNAK:
  Simdiye kadar uc kaynak denendi: bilanco (degerleme), Form 4 (iceriden
  bilgi), FINRA (kisa akis). Hicbiri Bonferroni'yi gecmedi ve aralarindaki
  korelasyon 0.189 cikti — portfoy Sharpe tavani 0.99.

  13F farkli bir sey olcer: PROFESYONEL SERMAYENIN NEREYE AKTIGI. Bir
  hedge fonun bir pozisyonu ucte iki artirmasi, ne bilancoda ne iceriden
  islemlerde ne de kisa akista gorunur.

IKI SINYAL URETILIR:
  1. KURUMSAL BIRIKIM — pozisyon tutan fon sayisindaki ve toplam hisse
     sayisindaki ceyreklik degisim.
  2. KURUMSAL OPSIYON YONU — 13F, PUTCALL alaniyla opsiyon pozisyonlarini
     da raporlar. Put/call dengesi, kurumsal korunma ya da yonlu bahis
     gostergesidir.

UC CIDDI SINIR — BUNLARI BILMEDEN 13F YORUMLANAMAZ:

  1. GECIKME: 13F, ceyrek bitiminden 45 GUN sonra yayinlanir. Yani
     gordugumuz pozisyonlar 45-135 gunluk. Fon coktan cikmis olabilir.
     Bu modul `filed_date` kullanir, donem sonunu DEGIL — o gecikmeyi
     yok saymak backtest'i tamamen uydurma yapar.

  2. YALNIZCA UZUN TARAF: 13F kisa pozisyonlari raporlamaz. "Fon bu
     hisseyi aldi" gorunen sey, bir cift islemin yalnizca yarisi
     olabilir (long/short esli, arbitraj, donusturulebilir hedge).

  3. CUSIP ESLEMESI: 13F menkul kiymetleri CUSIP ile tanimlar; CUSIP
     lisansli bir veridir ve ucretsiz ticker eslemesi yoktur. Bu modul
     eslemeyi SEC sirket ADLARINDAN kesfeder, sonra CUSIP ile kesin
     eslesme yapar. Isim eslemesi bir kez yapilir ve dogrulanir.
"""

from __future__ import annotations

import logging
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

log = logging.getLogger(__name__)

DATASET_BASE = "https://www.sec.gov/files/structureddata/data/form-13f-data-sets"

# Sirket adi normalizasyonunda atilan sonekler. "APPLE INC" ile
# "APPLE COMPUTER INC" ayni sirket; "3M CO" ile "3M COMPANY" da oyle.
NAME_SUFFIXES = (
    "INCORPORATED", "CORPORATION", "COMPANY", "LIMITED", "HOLDINGS",
    "HOLDING", "GROUP", "INC", "CORP", "CO", "LTD", "PLC", "LP", "LLC",
    "SA", "NV", "AG", "TRUST", "THE", "CLASS", "CL", "COM", "NEW",
    # Kurulus eyaleti sonekleri — 13F'te cok yaygin ("BERKSHIRE HATHAWAY DEL").
    "DEL", "DE", "MD", "NY", "NJ", "PA", "OH", "CA", "TX",
)

# 13F'te hisse senedi OLMAYAN menkul kiymetler. Ayni ihracci adi altinda
# tahvil, donusturulebilir ve imtiyazli kayitlar bulunur; bunlar
# ayiklanmazsa "APPLE" adi bes farkli CUSIP'e eslesir ve BELIRSIZ sayilip
# atilir. Olculdu: 1.119 sembolun 801'i tam bu yuzden atlaniyordu.
NON_EQUITY_CLASS_MARKERS = (
    "NOTE", "BOND", "DEB", "CVT", "CONV", "SUB", "SR ", "PFD", "PREF",
    "WT", "WARRANT", "RIGHT", "UNIT",
)

MIN_HOLDERS_FOR_SIGNAL = 5
"""Bu sayidan az fon tutan hissede degisim gurultuudur."""


def is_equity_class(title_of_class: str) -> bool:
    """13F satiri ADI GECEN sirketin HISSESI mi?

    Ayni ihracci adi altinda tahvil ("NOTE 3.25% 2029"), donusturulebilir
    ve imtiyazli kayitlar da bulunur. Bunlari ayiklamak sart: aksi halde
    bir sirket adi birden fazla CUSIP'e eslesir, belirsiz sayilir ve
    tamamen atilir.
    """
    upper = (title_of_class or "").upper()
    return not any(marker in upper for marker in NON_EQUITY_CLASS_MARKERS)


def strip_jurisdiction(raw: str) -> str:
    """SEC sirket adlarindaki yetki alani ekini atar.

    SEC adlari sik sik "/XX/" tasir ve bu 13F'te YOKTUR:
        "WELLS FARGO & COMPANY/MN"  -> "WELLS FARGO & COMPANY"
        "ARM HOLDINGS PLC /UK"      -> "ARM HOLDINGS PLC"
        "BANK OF MONTREAL /CAN/"    -> "BANK OF MONTREAL"

    Atilmazsa "MN", "UK" birer kelime gibi normalize edilir ve eslesme
    imkansiz hale gelir.
    """
    return re.sub(r"\s*/[A-Z]{2,3}/?\s*$", "", (raw or "").strip(), flags=re.I)


def normalise_name(raw: str) -> str:
    """Sirket adini eslestirilebilir bicime getirir.

    "Apple Inc."           -> "APPLE"
    "3M CO"                -> "3M"
    "ALPHABET INC CLASS A" -> "ALPHABET A"
    "ALPHABET INC CL A"    -> "ALPHABET A"     (13F'in yazimi)

    HISSE SINIFI KORUNUR (son ornekteki "A"). Bu kasitlidir: Alphabet
    A ve C sinifi FARKLI CUSIP'lerdir ve birlestirmek iki ayri menkul
    kiymeti tek sayardi.

    Gurultu kelimeleri BASTAN SONA her yerden atilir, yalnizca sondan
    degil. Ilk yazimda sondan atiliyordu ve "ALPHABET INC CLASS A"
    sonunda "A" ile karsilasinca duruyor, INC/CLASS hic temizlenmiyordu.

    Normalizasyon MUKEMMEL DEGILDIR ve olmasi da gerekmez: amaci
    CUSIP'i KESFETMEK. Kesfedildikten sonra tum eslesme CUSIP
    uzerinden kesin olarak yapilir. Belirsiz kalanlar zaten atilir.
    """
    text = re.sub(r"[^A-Z0-9 ]", " ", strip_jurisdiction(raw).upper())
    words = [w for w in text.split() if w and w not in NAME_SUFFIXES]
    return " ".join(words)


@dataclass(frozen=True)
class Holding:
    """Bir fonun bir hissedeki pozisyonu."""

    cusip: str
    issuer: str
    manager_cik: str
    shares: float
    value_usd: float
    put_call: str
    """"" (hisse), "PUT" veya "CALL"."""
    period_end: date
    filed_date: date

    @property
    def is_shares(self) -> bool:
        return not self.put_call

    @property
    def is_put(self) -> bool:
        return self.put_call.upper() == "PUT"

    @property
    def is_call(self) -> bool:
        return self.put_call.upper() == "CALL"


@dataclass
class QuarterSnapshot:
    """Bir ceyregin, CUSIP basina toplanmis kurumsal pozisyonu."""

    period_end: date
    filed_date: date
    """Bu ceyregin verisinin BILINEBILIR oldugu tarih (medyan sunum).

    13F 45 gun gecikmeyle yayinlanir; bu tarihten once veri yoktur.
    """
    holders: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    shares: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    value: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    puts: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    calls: dict[str, float] = field(default_factory=lambda: defaultdict(float))


def accumulation_score(
    current: QuarterSnapshot, previous: QuarterSnapshot, cusip: str
) -> float | None:
    """Kurumsal birikim: fon sayisi ve hisse sayisindaki degisim.

    Iki bileseni birlestirir cunku ikisi farkli sey soyler:
      - fon sayisi artisi : YENI ilgi (genis taban)
      - hisse sayisi artisi: mevcut tutanlarin GUVENI (derinlik)

    Tek basina hisse sayisi yanilticidir: tek bir dev fonun pozisyonu
    ikiye katlamasi, elli fonun cikmasini maskeleyebilir.
    """
    previous_holders = previous.holders.get(cusip, 0)
    current_holders = current.holders.get(cusip, 0)
    if max(previous_holders, current_holders) < MIN_HOLDERS_FOR_SIGNAL:
        return None

    previous_shares = previous.shares.get(cusip, 0.0)
    current_shares = current.shares.get(cusip, 0.0)
    if previous_shares <= 0:
        return None

    holder_change = (current_holders - previous_holders) / max(previous_holders, 1)
    share_change = (current_shares - previous_shares) / previous_shares

    # Asiri degerler kirpilir: kucuk tabanli hisselerde oranlar patlar.
    holder_change = max(-1.0, min(1.0, holder_change))
    share_change = max(-1.0, min(1.0, share_change))
    return 0.5 * holder_change + 0.5 * share_change


def option_skew(snapshot: QuarterSnapshot, cusip: str) -> float | None:
    """Kurumsal opsiyon yonu: (call - put) / (call + put).

    +1 = yalnizca call, -1 = yalnizca put, 0 = dengeli.

    DIKKAT — YORUM TEK YONLU DEGILDIR:
      Kurumsal put pozisyonu ASAGI BAHIS olabilir ama KORUNMA da
      olabilir; ikisi 13F'te ayirt edilemez. Bu yuzden bu sinyalin
      isareti bir hipotezdir, veriden turetilmis bir gercek degil.
      Olcum onu dogrulayacak ya da reddedecek.
    """
    puts = snapshot.puts.get(cusip, 0.0)
    calls = snapshot.calls.get(cusip, 0.0)
    total = puts + calls
    if total <= 0:
        return None
    return (calls - puts) / total


def build_cusip_map(
    issuer_names: dict[str, set[str]],
    company_names: dict[str, str],
    holder_counts: dict[str, int] | None = None,
) -> dict[str, str]:
    """ticker -> CUSIP eslemesi, sirket adlarindan.

    Args:
        issuer_names: normalize edilmis 13F adi -> {o adla gorulmus CUSIP'ler}
        company_names: ticker -> SEC sirket adi

    Returns:
        ticker -> CUSIP. Yalnizca TEK bir CUSIP'e eslesen adlar alinir;
        birden fazla CUSIP'e eslesen ad BELIRSIZDIR ve atlanir (farkli
        hisse sinifi, farkli ihrac). Belirsiz eslemeyi zorlamak, yanlis
        sirketin verisini kullanmak demektir.
    """
    out: dict[str, str] = {}
    ambiguous = 0
    exact = prefix = 0

    for ticker, name in company_names.items():
        key = normalise_name(name)
        if not key:
            continue

        cusips = issuer_names.get(key)
        if cusips:
            chosen = _disambiguate(cusips, holder_counts)
            if chosen is None:
                ambiguous += 1
                continue
            out[ticker] = chosen
            exact += 1
            continue

        # ONEK ESLEMESI. 13F adlari sik sik ek tasir ("APPLE COMPUTER",
        # "BERKSHIRE HATHAWAY DEL"). Tam eslesme bunlari kaciririr.
        #
        # TEKLIK SARTI: onek birden fazla ihracciya uyuyorsa ESLEME
        # YAPILMAZ. "AMERICAN" gibi genel bir onek onlarca sirkete uyar
        # ve zorlamak yanlis sirketin verisini kullanmak demektir.
        matches = {
            c for other, cusip_set in issuer_names.items()
            if other.startswith(key + " ") or key.startswith(other + " ")
            for c in cusip_set
        }
        if matches:
            chosen = _disambiguate(matches, holder_counts)
            if chosen is None:
                ambiguous += 1
            else:
                out[ticker] = chosen
                prefix += 1

    log.info(
        "CUSIP eslemesi: %d tam, %d onek, %d belirsiz (atlandi)",
        exact, prefix, ambiguous,
    )
    return out


def _disambiguate(
    cusips: set[str], holder_counts: dict[str, int] | None
) -> str | None:
    """Birden fazla CUSIP arasindan ANA hisseyi secer.

    Olcut: en cok fon tarafindan tutulan. Bir sirketin adi altinda
    birden fazla kayit kaldiysa (farkli hisse sinifi, eski ihrac),
    kurumsal sermayenin ezici cogunlugu ana sinifta olur.

    Karar verilemiyorsa None doner — zorlamak yanlis sirketin/menkul
    kiymetin verisini kullanmak demektir ve sessizce yanlis sonuc uretir.
    """
    if len(cusips) == 1:
        return next(iter(cusips))
    if not holder_counts:
        return None

    ranked = sorted(cusips, key=lambda c: holder_counts.get(c, 0), reverse=True)
    best, second = ranked[0], ranked[1]
    best_count = holder_counts.get(best, 0)
    second_count = holder_counts.get(second, 0)

    if best_count == 0:
        return None
    # Ana sinif belirgin sekilde one cikmali; baraj basa bassa secim
    # yapilmaz. (2 kat esigi kasitli olarak muhafazakar.)
    if best_count >= max(2 * second_count, MIN_HOLDERS_FOR_SIGNAL):
        return best
    return None
