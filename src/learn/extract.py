"""Hipotez cikarimi (Bolum 16.2 adim 2).

  "Videodan OGRENMIYORUZ; videodan TEST EDILECEK HIPOTEZ cikariyoruz.
   Deger izlemede degil, DOGRULAMADA."

Her iddia makine-test edilebilir bir spec'e cevrilir:

    {
      "isim": "boga bayragi kirilimi",
      "giris": "20 mumda >%5 yukselis sonrasi azalan hacimle 5-15 mum
                sikisma, sikisma tepesi hacim teyidiyle kirilir",
      "cikis": "2xATR hedef VEYA sikisma dibi stop",
      "zaman_dilimi": "15dk",
      "iddia_edilen_basari": 0.70,
      "kaynak": "...",
      "kaynak_turu": "youtube_caption | kitap | akademik"
    }

v1'de LLM YOK (Bolum 18): cikarim kural + kalip tabanlidir. Yakalanamayan
iddia sessizce atlanir — uydurulmaz. Bolum 10.1'in ruhu burada da
gecerlidir: bilmedigini uydurmak, bilmemekten kotudur.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from src.learn.ingest import SourceDocument

# --- iddia edilen basari orani kaliplari ---
_SUCCESS_PATTERNS = [
    re.compile(r"(\d{1,3})\s*%\s*(?:of the time|win rate|accuracy|success|isabet)", re.I),
    re.compile(r"(?:win rate|accuracy|success rate|isabet oran[iı])\s*(?:of|:)?\s*(\d{1,3})\s*%", re.I),
    re.compile(r"works?\s+(\d{1,3})\s*%", re.I),
]

# --- zaman dilimi kaliplari ---
_TIMEFRAME_PATTERNS = [
    (re.compile(r"\b(\d+)[\s-]*min(?:ute)?\b", re.I), lambda m: f"{m.group(1)}m"),
    (re.compile(r"\b(\d+)[\s-]*hour\b", re.I), lambda m: f"{m.group(1)}h"),
    (re.compile(r"\bdaily\b|\bgunluk\b", re.I), lambda m: "1d"),
    (re.compile(r"\bweekly\b|\bhaftalik\b", re.I), lambda m: "1w"),
]

# --- taninan formasyon / kurulum adlari ---
# Bolum 16.1: "5.000 video izlesen ~80 farkli fikir cikar. Hepsi zaten
# Bulkowski, Murphy, Elder, Al Brooks kitaplarinda yazili."
KNOWN_SETUPS = {
    "bull flag": "boga bayragi",
    "bear flag": "ayi bayragi",
    "head and shoulders": "omuz bas omuz",
    "double top": "cift tepe",
    "double bottom": "cift dip",
    "cup and handle": "fincan kulp",
    "ascending triangle": "yukselen ucgen",
    "descending triangle": "alcalan ucgen",
    "breakout": "kirilim",
    "pullback": "geri cekilme",
    "moving average crossover": "hareketli ortalama kesisimi",
    "golden cross": "altin kesisim",
    "death cross": "olum kesisimi",
    "rsi divergence": "rsi uyumsuzlugu",
    "gap fill": "bosluk doldurma",
    "opening range breakout": "acilis araligi kirilimi",
    "vwap bounce": "vwap sekmesi",
    "支撑": "destek",
}

# --- giris/cikis cumlesi isaretcileri ---
_ENTRY_MARKERS = re.compile(
    r"\b(?:buy|enter|long|short|entry|go long|go short|al[iı]m|giri[sş])\b", re.I
)
_EXIT_MARKERS = re.compile(
    r"\b(?:sell|exit|target|take profit|stop loss|stop|hedef|[cç][iı]k[iı][sş])\b", re.I
)


@dataclass
class HypothesisSpec:
    """Makine-test edilebilir hipotez (Bolum 16.2 adim 2 formati)."""

    isim: str
    giris: str
    cikis: str
    zaman_dilimi: str
    kaynak: str
    kaynak_turu: str
    iddia_edilen_basari: float | None = None
    ham_metin: str = ""
    guven: float = 0.0  # cikarimin kendi guveni, iddianin degil
    metadata: dict = field(default_factory=dict)

    @property
    def is_testable(self) -> bool:
        """Detektor uretilebilecek kadar bilgi var mi?

        Giris kosulu olmayan bir "hipotez" test edilemez; onu havuza
        almak, dogrulanamayacak bir sey uzerinde zaman harcamaktir.
        """
        return bool(self.giris.strip()) and bool(self.isim.strip())

    def as_dict(self) -> dict:
        return {
            "isim": self.isim,
            "giris": self.giris,
            "cikis": self.cikis,
            "zaman_dilimi": self.zaman_dilimi,
            "iddia_edilen_basari": self.iddia_edilen_basari,
            "kaynak": self.kaynak,
            "kaynak_turu": self.kaynak_turu,
        }


def extract_claimed_success(text: str) -> float | None:
    """Iddia edilen basari oranini bulur.

    Bolum 16.1'in uyarisi: "SAYILAR UYDURMA". TradingView'da omuz-bas-omuz
    icin %85 iddiasi yaygin; akademik literatur ise maliyetlerden sonra
    cogunun buharlastigini soyluyor. Bu yuzden iddia edilen oran
    KAYDEDILIR ama HICBIR SEKILDE kullanilmaz — yalnizca test sonucuyla
    karsilastirmak icin saklanir.
    """
    for pattern in _SUCCESS_PATTERNS:
        match = pattern.search(text)
        if match:
            value = int(match.group(1))
            if 1 <= value <= 100:
                return value / 100.0
    return None


def extract_timeframe(text: str, default: str = "1d") -> str:
    for pattern, formatter in _TIMEFRAME_PATTERNS:
        match = pattern.search(text)
        if match:
            return formatter(match)
    return default


def find_setups(text: str) -> list[tuple[str, str]]:
    """Metinde gecen taninan kurulumlar: (ingilizce, turkce)."""
    lowered = text.lower()
    return [(en, tr) for en, tr in KNOWN_SETUPS.items() if en in lowered]


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]


def extract_from_document(
    doc: SourceDocument, context_sentences: int = 2
) -> list[HypothesisSpec]:
    """Bir kaynaktan hipotez spec'leri cikarir.

    Yontem: taninan bir kurulum adi geciyorsa, cevresindeki cumlelerden
    giris ve cikis kosullarini toplar. Giris kosulu bulunamazsa spec
    URETILMEZ — yariм yamalak bir hipotez, dogrulama hattini bosuna
    mesgul eder.
    """
    sentences = _sentences(doc.content)
    if not sentences:
        return []

    out: list[HypothesisSpec] = []
    seen: set[str] = set()

    for i, sentence in enumerate(sentences):
        setups = find_setups(sentence)
        if not setups:
            continue

        window = sentences[max(0, i - context_sentences) : i + context_sentences + 1]
        context = " ".join(window)

        entry_parts = [s for s in window if _ENTRY_MARKERS.search(s)]
        exit_parts = [s for s in window if _EXIT_MARKERS.search(s)]
        if not entry_parts:
            continue  # giris kosulu yoksa test edilemez

        for en_name, tr_name in setups:
            if tr_name in seen:
                continue
            seen.add(tr_name)
            out.append(
                HypothesisSpec(
                    isim=tr_name,
                    giris=" ".join(entry_parts)[:600],
                    cikis=" ".join(exit_parts)[:600] or "belirtilmemis — varsayilan ATR hedef/stop",
                    zaman_dilimi=extract_timeframe(context),
                    kaynak=doc.url or doc.source_id,
                    kaynak_turu=doc.source_type.value,
                    iddia_edilen_basari=extract_claimed_success(context),
                    ham_metin=context[:1000],
                    guven=0.6 if exit_parts else 0.4,
                    metadata={"setup_en": en_name, "document_title": doc.title},
                )
            )

    return [spec for spec in out if spec.is_testable]


def extract_all(documents: list[SourceDocument]) -> list[HypothesisSpec]:
    specs: list[HypothesisSpec] = []
    for doc in documents:
        specs.extend(extract_from_document(doc))
    return specs
