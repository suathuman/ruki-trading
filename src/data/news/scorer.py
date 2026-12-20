"""Kural tabanli haber skorlama (Bolum 7.4, 18: v1'de LLM YOK).

Cikti iki sayidir:
  direction  -1..+1  : haberin yonu
  importance  0..1   : fiyati hareket ettirme potansiyeli

Tasarim ilkesi (Bolum 10.1): emin olmadiginda SIFIR don. Her habere bir
skor uretmeye zorlanan sistem gurultuye islem acar. Bilinmeyen bir
manset importance=0 alir ve news_reaction stratejisini hic tetiklemez.

Onemli sinir: bu skor TEK BASINA islem actirmaz. news_reaction
stratejisi haber skoru + hacim patlamasi + FIYAT TEYIDI arar (Bolum 9.2).
Haber ikinci dalgayi yakalamak icin bir baglamdir, bir emir degil.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

# --- kaynak guvenilirligi ---------------------------------------------------
# Katman 0 (kaynagin kendisi) > Katman 1 (agregator) > Katman 5 (teyit).
# Bolum 7.4: bir haber Google News'e dustugunde fiyat coktan tepki vermistir.
SOURCE_WEIGHT: dict[str, float] = {
    "edgar": 1.00,
    "businesswire": 0.90,
    "globenewswire": 0.85,
    "prnewswire": 0.85,
    "alpaca_news": 0.75,
    "finnhub": 0.65,
    "google_news": 0.25,
    "yahoo": 0.25,
}
DEFAULT_SOURCE_WEIGHT = 0.4

# --- form tipi agirliklari (EDGAR) -----------------------------------------
FORM_WEIGHT: dict[str, float] = {
    "8-K": 0.85,      # materyal olay — asil hedef
    "SC 13D": 0.80,   # aktivist pay alimi
    "4": 0.55,        # iceriden islem
    "10-Q": 0.50,
    "10-K": 0.40,
    "SC 13G": 0.35,   # pasif pay
    "S-1": 0.45,
    "424B4": 0.60,    # fiyatlandirilmis halka arz/ikincil — sulandirma
}


@dataclass(frozen=True)
class Keyword:
    pattern: str
    direction: float   # -1..+1
    importance: float  # 0..1 katki
    label: str


# Kaliplar kasitli olarak DAR. Genis kalip = yanlis pozitif = gurultuye islem.
KEYWORDS: list[Keyword] = [
    # --- guclu pozitif ---
    Keyword(r"\bfda approval\b|\bapproved by the fda\b", +0.9, 0.95, "fda_onayi"),
    Keyword(r"\bacquire[sd]?\b.{0,40}\bpremium\b|\bto be acquired\b|\bmerger agreement\b", +0.85, 0.90, "satin_alma"),
    Keyword(r"\braises? (?:full[- ]year |fy)?guidance\b|\bguidance (?:raised|increased)\b", +0.75, 0.80, "beklenti_yukseltme"),
    Keyword(r"\bbeats? (?:on )?(?:earnings|estimates|expectations)\b|\bexceeded expectations\b", +0.65, 0.70, "beklenti_asimi"),
    Keyword(r"\bphase 3\b.{0,30}\b(?:success|met|positive)\b|\bmet (?:its )?primary endpoint\b", +0.80, 0.85, "faz3_basari"),
    Keyword(r"\b(?:share|stock) (?:re)?purchase program\b|\bbuyback\b", +0.45, 0.50, "geri_alim"),
    Keyword(r"\bdividend (?:increase|raised|hike)\b", +0.40, 0.40, "temettu_artisi"),
    Keyword(r"\bcontract award(?:ed)?\b|\bwins? \$?\d+(?:\.\d+)? ?(?:million|billion) contract\b", +0.55, 0.55, "ihale"),
    # --- guclu negatif ---
    Keyword(r"\bbankruptcy\b|\bchapter 11\b|\bgoing concern\b", -0.95, 0.95, "iflas"),
    Keyword(r"\bsec investigation\b|\bdoj (?:probe|investigation)\b|\bsubpoena\b", -0.80, 0.85, "sorusturma"),
    Keyword(r"\bcuts? (?:full[- ]year |fy)?guidance\b|\bguidance (?:cut|lowered|reduced)\b", -0.80, 0.85, "beklenti_dusurme"),
    Keyword(r"\bmisses? (?:on )?(?:earnings|estimates|expectations)\b|\bfell short of\b", -0.65, 0.70, "beklenti_altinda"),
    Keyword(r"\brecall(?:s|ed)?\b.{0,30}\b(?:vehicles?|products?|units?)\b", -0.55, 0.60, "geri_cagirma"),
    Keyword(r"\bclinical (?:hold|failure)\b|\bfailed to meet (?:its )?primary endpoint\b", -0.85, 0.90, "klinik_basarisizlik"),
    Keyword(r"\brestat(?:e|es|ed|ement) (?:of )?(?:its )?financial\b|\baccounting irregularit", -0.85, 0.90, "muhasebe"),
    Keyword(r"\b(?:ceo|cfo) (?:resign|steps down|departure)\b", -0.50, 0.60, "ust_yonetim_ayrilik"),
    Keyword(r"\bdilut\w+ offering\b|\bpublic offering of\b.{0,30}\bshares\b|\bat[- ]the[- ]market offering\b", -0.60, 0.65, "sulandirma"),
    Keyword(r"\bdowngrade[ds]?\b|\bcut to (?:sell|underweight|underperform)\b", -0.40, 0.35, "not_dusurme"),
    Keyword(r"\bdelisting\b|\bnotice of noncompliance\b", -0.75, 0.70, "kotasyon_riski"),
    # --- notr ama onemli (yon 0, importance yuksek) ---
    Keyword(r"\btrading halt(?:ed)?\b|\bhalted for news\b", 0.0, 0.90, "islem_durdurma"),
    Keyword(r"\bstock split\b", 0.0, 0.35, "split"),
]

_COMPILED = [(re.compile(k.pattern, re.IGNORECASE), k) for k in KEYWORDS]


@dataclass(frozen=True)
class NewsScore:
    direction: float
    importance: float
    matched: list[str] = field(default_factory=list)
    rationale: dict = field(default_factory=dict)

    @property
    def is_actionable(self) -> bool:
        """Bir stratejinin bakmaya deger bulacagi esik."""
        return self.importance >= 0.5 and abs(self.direction) >= 0.3


def score_news(
    headline: str,
    body: str | None = None,
    source: str | None = None,
    form_type: str | None = None,
) -> NewsScore:
    """Bir haberi kural tabanli skorla.

    Mansete govdeden daha fazla agirlik verilir: basin bulteninin govdesi
    genellikle boilerplate hukuki metindir ve anahtar kelimeleri baglamsiz
    tetikler.
    """
    head = headline or ""
    text_body = (body or "")[:2000]

    hits: list[tuple[Keyword, float]] = []
    for rx, kw in _COMPILED:
        if rx.search(head):
            hits.append((kw, 1.0))
        elif rx.search(text_body):
            hits.append((kw, 0.5))  # govdedeki eslesme yari agirlikta

    if not hits:
        # Bilmiyoruz. Sifir donmek, uydurmaktan iyidir (Bolum 10.1).
        return NewsScore(0.0, 0.0, [], {"reason": "eslesen kural yok"})

    # Yon: importance x konum agirligi ile agirlikli ortalama.
    weights = [kw.importance * pos for kw, pos in hits]
    total_w = sum(weights) or 1.0
    direction = sum(kw.direction * w for (kw, _), w in zip(hits, weights, strict=True)) / total_w

    # Onem: en gucluyu al, ikinci sinyalleri sonmeyen bir katkiyla ekle.
    # Toplama yapmiyoruz; 3 zayif kural bir 8-K'dan onemli olmamali.
    ranked = sorted((kw.importance * pos for kw, pos in hits), reverse=True)
    importance = ranked[0]
    for extra in ranked[1:3]:
        importance += extra * 0.15
    importance = min(importance, 1.0)

    src_w = SOURCE_WEIGHT.get((source or "").lower(), DEFAULT_SOURCE_WEIGHT)
    form_w = FORM_WEIGHT.get(form_type or "", 0.0)
    # Form tipi onemi asagi cekmez, yalnizca yukari destekler.
    importance = min(1.0, importance * src_w * (1.0 + 0.3 * form_w))

    return NewsScore(
        direction=round(max(-1.0, min(1.0, direction)), 4),
        importance=round(importance, 4),
        matched=[kw.label for kw, _ in hits],
        rationale={
            "source_weight": src_w,
            "form_weight": form_w,
            "hit_count": len(hits),
            "headline_hits": sum(1 for _, pos in hits if pos == 1.0),
        },
    )


def score_raw(news) -> NewsScore:  # noqa: ANN001
    """`RawNews` nesnesini skorlar."""
    return score_news(news.headline, news.body, news.source, news.form_type)
