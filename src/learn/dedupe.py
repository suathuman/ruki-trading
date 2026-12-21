"""Kanonik hipotez kumeleme (Bolum 16.2 adim 3).

  "5.000 video -> ~80-150 kanonik hipotez (ayni fikrin 40 farkli adi tek
   kayda iner)"

Bolum 16.1'in gozlemi: "5.000 video izlesen ~80 farkli fikir cikar.
Hepsi zaten Bulkowski, Murphy, Elder, Al Brooks kitaplarinda yazili."

Tekillestirme sadece bir verimlilik meselesi degil, ISTATISTIKSEL bir
zorunluluktur: ayni hipotezi 40 farkli adla test etmek, coklu test
sayacini (n_trials) yapay olarak sisirir ve Deflated Sharpe esigini
gereksiz yere yukseltir — yani gercek edge'leri de eler.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field

from src.learn.extract import HypothesisSpec

# Ayni fikrin farkli adlari — kanonik ada indirgenir.
SYNONYM_GROUPS: dict[str, set[str]] = {
    "boga bayragi": {"boga bayragi", "boga flamasi", "yukselen bayrak", "bull pennant", "boga pennant"},
    "ayi bayragi": {"ayi bayragi", "ayi flamasi", "alcalan bayrak", "bear pennant"},
    "kirilim": {"kirilim", "breakout", "direnc kirilimi", "seviye kirilimi", "donchian kirilimi"},
    "geri cekilme": {"geri cekilme", "pullback", "throwback", "retest", "geri test"},
    "hareketli ortalama kesisimi": {
        "hareketli ortalama kesisimi", "altin kesisim", "olum kesisimi",
        "ema kesisimi", "sma kesisimi", "ma crossover",
    },
    "ortalamaya donus": {"ortalamaya donus", "mean reversion", "asiri satim", "asiri alim", "bant sekmesi"},
    "momentum": {"momentum", "goreli guc", "relative strength", "trend takibi"},
    "uyumsuzluk": {"uyumsuzluk", "rsi uyumsuzlugu", "macd uyumsuzlugu", "divergence"},
    "bosluk stratejisi": {"bosluk doldurma", "gap fill", "gap and go", "bosluk kirilimi"},
    "acilis araligi": {"acilis araligi kirilimi", "opening range breakout", "orb"},
}

_TR_FOLD = str.maketrans({
    "ı": "i", "İ": "i", "ğ": "g", "Ğ": "g", "ş": "s", "Ş": "s",
    "ç": "c", "Ç": "c", "ö": "o", "Ö": "o", "ü": "u", "Ü": "u",
})


def _fold(text: str) -> str:
    """Kucuk harf + Turkce->ASCII katlama (ı/İ->i, ğ->g, ş->s, ç->c, ö->o, ü->u),
    sonra NFKD ile birlestirici isaretler atilir. Hem girdiye hem alias'lara
    uygulanir; boylece "Boğa Bayrağı" == "boga bayragi"."""
    text = unicodedata.normalize("NFKD", (text or "").translate(_TR_FOLD).lower())
    return "".join(ch for ch in text if not unicodedata.combining(ch))


# Kelime -> kanonik ad haritasi (tek seferde kurulur; anahtarlar katlanmis).
_CANONICAL_LOOKUP: dict[str, str] = {
    _fold(alias): canonical for canonical, aliases in SYNONYM_GROUPS.items() for alias in aliases
}

# Alias'in sonuna gelebilen KUCUK ek kumesi (katlanmis halde): Ingilizce coğul
# (s, es), Turkce coğul (lar, ler), iyelik/belirtme (i, u, in, un) ve "-li/-lu"
# ("momentumlu"). Bilerek kucuk tutuldu: her ek yeni bir yanlis pozitif yolu
# acar; "orb" -> "forbes"/"absorb"/"sorbet" ONEK/ICERIK oldugundan eslesmez
# (basta (?<!\w) zorunlu), "orbit" gibi eslesmeyen ekler de kabul edilmez.
_SUFFIX = r"(?:es|s|lar|ler|lu|li|in|un|i|u)?"

# Alias'lar kelime siniri ile eslesir. `cleaned` katlanmis, noktalamasiz, tek
# bosluklu.
_ALIAS_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(rf"(?<!\w){re.escape(alias)}{_SUFFIX}(?!\w)"), canonical)
    for alias, canonical in sorted(_CANONICAL_LOOKUP.items(), key=lambda kv: (-len(kv[0]), kv[0]))
]

_STOPWORDS = {"ve", "ile", "bir", "the", "and", "with", "for", "of", "a", "an"}


@dataclass
class CanonicalHypothesis:
    """Ayni fikrin tum varyantlarini tasiyan tek kayit."""

    canonical_key: str
    isim: str
    variants: list[HypothesisSpec] = field(default_factory=list)

    @property
    def occurrence_count(self) -> int:
        """Kac farkli kaynakta gecti.

        DIKKAT: bu sayi bir KANIT DEGILDIR. Bolum 16.1'in secilim
        yanliligi uyarisi: "Kimse 'sistemim %60 kaybettirdi' videosu
        cekmiyor." Bir fikrin cok tekrarlanmasi dogru oldugunu degil,
        POPULER oldugunu gosterir. Yalnizca onceliklendirme icin.
        """
        return len(self.variants)

    @property
    def source_types(self) -> set[str]:
        return {v.kaynak_turu for v in self.variants}

    @property
    def has_academic_source(self) -> bool:
        """Akademik kaynak varsa once test edilir — kaliteli kanit onceligi."""
        return "academic_paper" in self.source_types

    @property
    def claimed_success_range(self) -> tuple[float, float] | None:
        """Iddia edilen basari oranlarinin araligi.

        Genis bir aralik (ornegin %55-%90) tek basina bir uyaridir:
        ayni formasyon icin herkesin farkli sayi soylemesi, sayilarin
        olculmedigini gosterir (Bolum 16.1: "Sayilar uydurma").
        """
        claims = [v.iddia_edilen_basari for v in self.variants if v.iddia_edilen_basari is not None]
        return (min(claims), max(claims)) if claims else None

    @property
    def primary(self) -> HypothesisSpec:
        """En bilgi dolu varyant (detektor uretimi bunun uzerinden yapilir)."""
        return max(self.variants, key=lambda v: (v.guven, len(v.giris) + len(v.cikis)))

    def as_dict(self) -> dict:
        claims = self.claimed_success_range
        return {
            "canonical_key": self.canonical_key,
            "isim": self.isim,
            "varyant_sayisi": self.occurrence_count,
            "kaynak_turleri": sorted(self.source_types),
            "iddia_edilen_basari_araligi": list(claims) if claims else None,
            "spec": self.primary.as_dict(),
        }


def normalise_name(name: str) -> str:
    """Adi kanonik anahtara indirger."""
    cleaned = re.sub(r"[^\w\s]", " ", (name or "").lower())
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    folded = re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", _fold(name or ""))).strip()
    if folded in _CANONICAL_LOOKUP:
        return _CANONICAL_LOOKUP[folded]
    # Farkli gruplardan birden fazla alias eslesirse METINDE ILK GECEN kazanir;
    # ayni konumda baslayanlar arasinda en uzunu (ornegin "opening range
    # breakout" > "breakout" degil, zaten daha erken basladigi icin).
    best: tuple[int, int, str] | None = None
    for alias, canonical in _ALIAS_PATTERNS:  # uzun alias once -> esitlikte deterministik
        m = alias.search(folded)
        if m is None:
            continue
        cand = (m.start(), -(m.end() - m.start()), canonical)
        if best is None or cand[:2] < best[:2]:
            best = cand
    if best is not None:
        return best[2]
    tokens = [t for t in cleaned.split() if t not in _STOPWORDS]
    return " ".join(sorted(tokens)) or cleaned


def token_similarity(a: str, b: str) -> float:
    """Jaccard benzerligi — ayni fikrin farkli ifadelerini yakalar."""
    ta = {t for t in re.split(r"\W+", (a or "").lower()) if t and t not in _STOPWORDS}
    tb = {t for t in re.split(r"\W+", (b or "").lower()) if t and t not in _STOPWORDS}
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def deduplicate(
    specs: list[HypothesisSpec], similarity_threshold: float = 0.6
) -> list[CanonicalHypothesis]:
    """Hipotezleri kanonik kumelere indirger.

    Iki asamali: once bilinen es anlamlilar (kesin eslesme), sonra
    kalanlar icin giris kosulu benzerligi. Ikinci asama muhafazakar:
    esik yuksek tutulur, cunku farkli iki hipotezi birlestirmek onlari
    ayri test etmemekten daha kotudur.
    """
    clusters: dict[str, CanonicalHypothesis] = {}

    for spec in specs:
        key = normalise_name(spec.isim)
        if key in clusters:
            clusters[key].variants.append(spec)
            continue

        # Zaten var olan bir kumeye yeterince benziyor mu?
        merged = False
        # Bilinen kanonik hipotezler (SYNONYM_GROUPS) giris benzerligiyle ASLA
        # birlestirilmez: ayni cumleden cikan farkli kurulumlar ayni `giris`i
        # paylasir (Jaccard 1.0) ve birlesirse n_trials yapay olarak kuculur.
        # Sadece iki taraf da taninmayan (serbest) ad ise bulanik birlestirme.
        for existing_key, existing in clusters.items():
            if key in SYNONYM_GROUPS or existing_key in SYNONYM_GROUPS:
                continue
            if token_similarity(spec.giris, existing.primary.giris) >= similarity_threshold:
                existing.variants.append(spec)
                merged = True
                break
        if not merged:
            clusters[key] = CanonicalHypothesis(canonical_key=key, isim=spec.isim, variants=[spec])

    # Akademik kaynakli ve cok tekrarlanan hipotezler once test edilir.
    return sorted(
        clusters.values(),
        key=lambda c: (c.has_academic_source, c.occurrence_count),
        reverse=True,
    )


def dedupe_summary(clusters: list[CanonicalHypothesis], input_count: int) -> str:
    lines = [
        f"TEKILLESTIRME: {input_count} ham iddia -> {len(clusters)} kanonik hipotez",
        "─" * 66,
    ]
    for c in clusters[:15]:
        claims = c.claimed_success_range
        claim_text = ""
        if claims:
            if claims[1] - claims[0] > 0.15:
                claim_text = (
                    f"  iddia %{claims[0] * 100:.0f}-%{claims[1] * 100:.0f} "
                    "← genis aralik: sayilar olculmemis"
                )
            else:
                claim_text = f"  iddia %{claims[0] * 100:.0f}"
        academic = " [akademik kaynak]" if c.has_academic_source else ""
        lines.append(f"  {c.isim:<28s} {c.occurrence_count:3d} varyant{academic}{claim_text}")
    if len(clusters) > 15:
        lines.append(f"  ... ve {len(clusters) - 15} hipotez daha")
    return "\n".join(lines)
