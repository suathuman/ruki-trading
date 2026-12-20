"""Enstruman sinifi taramasi — 10-15x/ay hedefi nerede mumkun?

SORU: "Bir yolunu bul, tum sistemleri arastir."

Bu modul o soruyu ciddiye alir ve ARITMETIK olarak cevaplar. Her
enstruman sinifi icin hesaplanan sey ayni:

    Hedefe ulasmak icin gereken kaldirac ve edge nedir?
    O parametrelerle bir ay hayatta kalma olasiligi nedir?
    Ve ONEMLISI: 12 ay UST USTE hayatta kalma olasiligi nedir?

SON SORU BELIRLEYICIDIR:
  Tek bir ayda 15x yapmak SANS ile mumkundur. Bileşik bir plan ise her
  ay tekrar etmeyi gerektirir. p olasilikla bir ayi gecen bir sistem,
  12 ayi p^12 olasilikla gecer. p=0.5 bile 12 ayda %0.02'ye duser.

  Yani "ayda 15x" bir GETIRI hedefi degil, bir HAYATTA KALMA
  problemidir ve zorlugu ussel olarak artar.

NEDEN BU BIR GORUS DEGIL:
  Ayda 15x bileşik, 12 ayda 2.6x10^17 $ eder — dunyadaki tum borsalarin
  ~2000 kati. Bu, herhangi bir stratejinin degil, PARANIN kendisinin
  siniridir. Bir edge ne kadar iyi olursa olsun, piyasanin tasiyabilecegi
  buyuklukten fazlasini uretemez.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np


@dataclass(frozen=True)
class InstrumentClass:
    """Bir enstruman sinifinin gercek parametreleri."""

    name: str
    max_leverage: float
    """Perakende musteri icin ulasilabilir maksimum kaldirac."""

    typical_daily_vol: float
    """Tipik gunluk volatilite (fiyat hareketi)."""

    round_trip_cost_pct: float
    """Gidis-donus islem maliyeti (spread + komisyon + slipaj)."""

    liquidation_threshold: float
    """Pozisyonun tasfiye edildigi aleyhte hareket orani."""

    accessible: bool
    """2.000 $ perakende hesapla erisilebilir mi?"""

    notes: str = ""

    @property
    def effective_daily_vol(self) -> float:
        """Kaldiracli gunluk volatilite — hesabin gunluk salinimi."""
        return self.typical_daily_vol * self.max_leverage

    @property
    def daily_liquidation_probability(self) -> float:
        """Bir gunde tasfiye olasiligi (normal yaklasimla).

        Kaldirac arttikca tasfiye esigi fiyat hareketine yaklasir.
        Bu, 'yuksek kaldirac = hizli kazanc' sezgisinin neden yaniltici
        oldugunu gosterir: ayni kaldirac hizli KAYBI da getirir.
        """
        if self.typical_daily_vol <= 0:
            return 0.0
        # Tasfiye, 1/kaldirac kadar aleyhte hareket demektir.
        move_to_liquidation = self.liquidation_threshold / self.max_leverage
        z = move_to_liquidation / self.typical_daily_vol
        from scipy import stats

        return float(stats.norm.sf(z))  # tek kuyruk


# Gercek piyasa parametreleri. Kaldirac degerleri perakende
# duzenlemelerine gore (ESMA/FINMA benzeri rejimler).
INSTRUMENTS: list[InstrumentClass] = [
    InstrumentClass(
        name="Hisse (nakit, kaldiracsiz)",
        max_leverage=1.0, typical_daily_vol=0.015, round_trip_cost_pct=0.0024,
        liquidation_threshold=1.0, accessible=True,
        notes="Bolum 5'in varsayilani. Tasfiye yok; kayip sinirli.",
    ),
    InstrumentClass(
        name="Hisse CFD (perakende)",
        max_leverage=5.0, typical_daily_vol=0.015, round_trip_cost_pct=0.005,
        liquidation_threshold=0.5, accessible=True,
        notes="Bolum 21.1: tek hisse CFD tavani tipik 5:1.",
    ),
    InstrumentClass(
        name="Endeks CFD",
        max_leverage=20.0, typical_daily_vol=0.010, round_trip_cost_pct=0.0015,
        liquidation_threshold=0.5, accessible=True,
        notes="Daha yuksek kaldirac ama daha dusuk volatilite — carpim benzer.",
    ),
    InstrumentClass(
        name="Forex majör CFD",
        max_leverage=30.0, typical_daily_vol=0.006, round_trip_cost_pct=0.0006,
        liquidation_threshold=0.5, accessible=True,
        notes="En yuksek duzenlenmis kaldirac, en dusuk volatilite.",
    ),
    InstrumentClass(
        name="Hisse opsiyonu (alici)",
        max_leverage=15.0, typical_daily_vol=0.06, round_trip_cost_pct=0.03,
        liquidation_threshold=1.0, accessible=True,
        notes=(
            "Gomulu kaldirac yuksek, kayip primle sinirli. AMA maliyet %3 "
            "gidis-donus (genis spread) ve zaman degeri her gun erir."
        ),
    ),
    InstrumentClass(
        name="Kripto surekli (100x)",
        max_leverage=100.0, typical_daily_vol=0.04, round_trip_cost_pct=0.0012,
        liquidation_threshold=0.9, accessible=True,
        notes=(
            "10-15x/ay'in ARITMETIK olarak mumkun oldugu tek yer. Bedeli: "
            "tasfiye esigi fiyatin %0.9'u — gunluk volatilitenin coku onun ustunde."
        ),
    ),
]


@dataclass
class TargetAnalysis:
    """Bir enstruman sinifinda hedefin fizibilitesi."""

    instrument: InstrumentClass
    target_multiple: float
    trades_per_month: int
    required_per_trade: float
    required_move_pct: float
    """Kaldirac uygulandiktan sonra gereken FIYAT hareketi."""
    move_vs_daily_vol: float
    """Gereken hareket, gunluk volatilitenin kac kati."""
    cost_drag_pct: float
    monthly_survival: float
    annual_survival: float
    required_risk_fraction: float = 0.0
    """Hedefe ulasmak icin islem basina riske edilmesi gereken ozkaynak orani."""
    max_risk_fraction: float = 0.0
    """Kaldiracla ulasilabilecek maksimum risk fraksiyonu."""

    @property
    def is_reachable(self) -> bool:
        """Gereken risk fraksiyonu kaldiracla ULASILABILIR mi?

        Bu yalnizca 'aritmetik olarak erisilebilir' demektir; hayatta
        kalinabilir demek DEGILDIR. Ikisi ayri sorulardir ve ikincisi
        `annual_survival` ile olculur.
        """
        return (
            np.isfinite(self.required_risk_fraction)
            and self.required_risk_fraction <= 1.0
            and self.required_risk_fraction <= self.max_risk_fraction * 2
        )

    @property
    def is_sustainable(self) -> bool:
        """12 ay ust uste tekrar edilebilir mi?

        Bileşik bir PLAN, her ay tekrar etmeyi gerektirir. %50 ihtimalle
        bir ayi gecen sistem, 12 ayi %0.02 ihtimalle gecer.
        """
        return self.annual_survival >= 0.5

    def render(self) -> str:
        if not self.is_reachable:
            verdict = "ULASILAMAZ"
        elif self.is_sustainable:
            verdict = "SURDURULEBILIR"
        else:
            verdict = "ULASILIR AMA SURDURULEMEZ"
        fraction = (
            f"%{self.required_risk_fraction * 100:>5.1f}"
            if np.isfinite(self.required_risk_fraction) else "  ---"
        )
        return (
            f"  {self.instrument.name:<28} kaldirac {self.instrument.max_leverage:>4.0f}x  "
            f"gereken risk/islem {fraction}  "
            f"1 ay %{self.monthly_survival * 100:>5.1f}  "
            f"12 ay %{self.annual_survival * 100:>6.2f}  {verdict}"
        )


def analyse_instrument(
    instrument: InstrumentClass,
    target_multiple: float = 15.0,
    trades_per_month: int = 34,
    win_rate: float = 0.55,
    reward_risk: float = 2.0,
    n_paths: int = 20_000,
) -> TargetAnalysis:
    """Bir enstruman sinifinda hedefin ne gerektirdigini hesaplar.

    KAZANMA ORANI DAHIL EDILIR — bu kritik. Ilk yazimda her islemin
    DETERMINISTIK olarak gerekli getiriyi verdigi varsayilmisti; o
    varsayimla hisse CFD'si "mumkun" gorunuyordu. Gercekte islemlerin
    yarisi kaybeder ve kazananlarin kaybi da telafi etmesi gerekir:

        beklenen_getiri = f x (p x R - (1-p))

    Bu, gereken RISK FRAKSIYONUNU (f) buyutur ve iflas olasiligini
    ussel olarak artirir.
    """
    required_per_trade = target_multiple ** (1 / trades_per_month) - 1

    # Maliyet her islemde odenir; brut getiri onu da karsilamali.
    gross_needed = required_per_trade + instrument.round_trip_cost_pct

    # Islem basina beklenti, RISK BIRIMI cinsinden.
    edge_per_unit_risk = win_rate * reward_risk - (1 - win_rate)
    if edge_per_unit_risk <= 0:
        required_fraction = float("inf")
    else:
        required_fraction = gross_needed / edge_per_unit_risk

    # Gereken risk fraksiyonu, kaldiracla ulasilabilir mi?
    # Stop mesafesi tipik gunluk volatilite kadar varsayilir.
    max_fraction = instrument.max_leverage * instrument.typical_daily_vol
    required_move = required_fraction * instrument.typical_daily_vol
    move_vs_vol = (
        required_fraction if np.isfinite(required_fraction) else 999.0
    )

    # HAYATTA KALMA — Monte Carlo, gercek bahis dizisi.
    # Analitik yaklasim yetersiz: fraksiyonel bahiste iflas, tek bir
    # olaydan degil ARDISIK kayiplardan gelir.
    monthly_survival = _simulate_survival(
        win_rate, reward_risk, min(required_fraction, 1.0),
        trades_per_month, n_paths,
    )
    annual_survival = monthly_survival ** 12

    return TargetAnalysis(
        instrument=instrument,
        target_multiple=target_multiple,
        trades_per_month=trades_per_month,
        required_per_trade=required_per_trade,
        required_move_pct=required_move,
        move_vs_daily_vol=move_vs_vol,
        cost_drag_pct=instrument.round_trip_cost_pct * trades_per_month,
        monthly_survival=monthly_survival,
        annual_survival=annual_survival,
        required_risk_fraction=required_fraction,
        max_risk_fraction=max_fraction,
    )


def _simulate_survival(
    win_rate: float, reward_risk: float, fraction: float,
    n_trades: int, n_paths: int, ruin_threshold: float = 0.2,
) -> float:
    """Bir ay boyunca hesabin ayakta kalma olasiligi (Monte Carlo)."""
    if fraction <= 0 or not np.isfinite(fraction):
        return 0.0
    rng = np.random.default_rng(7)
    equity = np.ones(n_paths)
    alive = np.ones(n_paths, dtype=bool)
    for _ in range(n_trades):
        wins = rng.random(n_paths) < win_rate
        delta = np.where(wins, fraction * reward_risk, -fraction)
        equity[alive] *= 1 + delta[alive]
        alive &= equity > ruin_threshold
    return float(alive.mean())


def survey(
    target_multiple: float = 15.0, trades_per_month: int = 34
) -> list[TargetAnalysis]:
    return [
        analyse_instrument(i, target_multiple, trades_per_month) for i in INSTRUMENTS
    ]


def compound_survival(
    monthly_success_probability: float, months: int = 12
) -> float:
    """Bileşik plan, HER AY tekrar etmeyi gerektirir.

    Bu, "ayda 15x" hedefinin en yanilticiv yanidir: tek bir ayi sansla
    gecmek mumkun, ama plan 12 ay ust uste tekrarlamayi varsayar ve
    olasilik USSEL olarak duser.
    """
    return monthly_success_probability ** months


def render_survey(analyses: list[TargetAnalysis], target: float, subtitle: str = "") -> str:
    lines = [
        "═" * 100,
        f"ENSTRUMAN TARAMASI — aylik {target:.0f}x hedefi nerede mumkun?",
        "═" * 100,
        "",
        "  " + subtitle,
        "",
    ]
    lines += [a.render() for a in analyses]
    lines += [
        "",
        "─" * 100,
        "  'Gereken risk/islem': hedefe ulasmak icin her islemde riske edilecek ozkaynak orani.",
        "  ULASILIR olmak SURDURULEBILIR olmak DEGILDIR — bileşik plan her ay tekrar ister.",
    ]
    sustainable = [a for a in analyses if a.is_reachable and a.is_sustainable]
    reachable = [a for a in analyses if a.is_reachable and not a.is_sustainable]

    if sustainable:
        lines += ["", "  12 AY SURDURULEBILIR OLANLAR:"]
        for a in sustainable:
            lines += [f"    {a.instrument.name} — {a.instrument.notes}"]
    else:
        lines += [
            "",
            "  HICBIR ENSTRUMANDA 12 AY SURDURULEBILIR DEGIL.",
        ]

    if reachable:
        lines += ["", "  ULASILIR AMA SURDURULEMEZ (tek ay sansla, 12 ay hayir):"]
        for a in reachable:
            lines += [
                f"    {a.instrument.name}: 1 ay %{a.monthly_survival * 100:.1f} -> "
                f"12 ay %{a.annual_survival * 100:.4f}",
                f"      {a.instrument.notes}",
            ]
    return "\n".join(lines)


# ----------------------------------------------------------------------
# BELIRLEYICI KARSILASTIRMA
# ----------------------------------------------------------------------

def edge_sensitivity(
    target_multiple: float = 15.0, trades_per_month: int = 34
) -> str:
    """Hedefin ENSTRUMANA degil EDGE'e bagli oldugunu gosterir.

    Bu, tum taramanin vardigi sonuctur. Kaldirac bir CARPANDIR: var olan
    bir edge'i buyutur. Edge sifirsa, hicbir kaldirac onu pozitife
    cevirmez — maliyetler yuzunden negatife cevirir.

    Yani "hangi enstrumanda 15x mumkun" sorusu yanlis sorudur. Dogru
    soru: "islem basina ne kadar edge gerekiyor ve o edge var mi?"
    """
    scenarios = [
        ("OLCULEN (earnings_drift, gercek)", 0.53, 1.06),
        ("IYI bir sistem", 0.55, 1.50),
        ("COK IYI bir sistem", 0.55, 2.00),
        ("DUNYA CAPINDA (Medallion sinifi)", 0.60, 2.00),
    ]
    gross = target_multiple ** (1 / trades_per_month) - 1 + 0.005

    lines = [
        "═" * 86,
        f"BELIRLEYICI: aylik {target_multiple:.0f}x, EDGE'e gore gereken risk",
        "═" * 86,
        "",
        "  Kaldirac bir CARPANDIR, kaynak degil. Var olan edge'i buyutur.",
        "  Edge yoksa buyutulecek bir sey de yoktur.",
        "",
        f"  {'Senaryo':<36} {'kazanma':>8} {'R':>6} {'gereken risk/islem':>20}",
        "  " + "─" * 74,
    ]
    for name, p, r in scenarios:
        edge = p * r - (1 - p)
        if edge <= 0:
            verdict, frac_s = "EDGE YOK", "  imkansiz"
        else:
            frac = gross / edge
            if frac > 1.0:
                verdict = "IMKANSIZ (>%100 risk)"
            elif frac > 0.25:
                verdict = "IFLAS KESIN"
            elif frac > 0.10:
                verdict = "cok riskli"
            else:
                verdict = "makul"
            frac_s = f"%{frac * 100:>8.1f}"
        lines.append(f"  {name:<36} {p:>7.0%} {r:>6.2f} {frac_s:>20}  {verdict}")

    lines += [
        "",
        "  " + "─" * 74,
        "  Kelly sinirini asan her risk oraninin uzun vadeli buyume orani",
        "  NEGATIFTIR. %25 ustu risk, pozitif edge'le bile hesabi sifirlar.",
        "",
        "  SONUC: Ayda 15x'i mumkun kilan bir ENSTRUMAN yok. Onu mumkun",
        "  kilacak sey islem basina ~%9 net edge olurdu — bu, olculen",
        "  edge'in 90 katidir ve boyle bir edge kamuya acik veriyle",
        "  bulunmus degildir.",
        "═" * 86,
    ]
    return "\n".join(lines)


# ----------------------------------------------------------------------
# YAPICI CEVAP: TAVAN NEREDE?
# ----------------------------------------------------------------------

def growth_ceiling(
    win_rate: float, reward_risk: float, trades_per_month: int = 34,
    cost_pct: float = 0.0024,
) -> dict:
    """Verili bir edge ile ULASILABILIR maksimum aylik carpan.

    Bu, "15x nasil yapariz" sorusunun cevaplanabilir halidir: bir edge
    verildiginde, onu en hizli buyuten bahis orani KELLY oranidir ve
    bundan daha hizli buyuten baska bir oran YOKTUR. Kelly'nin ustune
    cikmak buyume oranini DUSURUR (ve iflasi kesinlestirir).

    Yani asagidaki sayi bir tercih degil, bir TAVANDIR.
    """
    import math

    # Maliyet, kazanan islemin getirisinden dusulur.
    net_r = reward_risk - cost_pct / max(win_rate, 1e-9)
    edge = win_rate * net_r - (1 - win_rate)
    if edge <= 0 or net_r <= 0:
        return {
            "kelly_fraction": 0.0, "monthly_multiple": 1.0,
            "half_kelly_monthly": 1.0, "edge_per_trade": edge,
            "viable": False,
        }

    kelly = win_rate - (1 - win_rate) / net_r
    kelly = max(0.0, min(kelly, 1.0))

    def growth(f: float) -> float:
        """Islem basina logaritmik buyume."""
        if f <= 0 or f >= 1:
            return 0.0
        return win_rate * math.log(1 + f * net_r) + (1 - win_rate) * math.log(1 - f)

    return {
        "kelly_fraction": kelly,
        "edge_per_trade": edge,
        "monthly_multiple": math.exp(growth(kelly) * trades_per_month),
        "half_kelly_monthly": math.exp(growth(kelly / 2) * trades_per_month),
        "viable": True,
    }


def render_ceiling(trades_per_month: int = 34) -> str:
    scenarios = [
        ("OLCULEN — earnings_drift", 0.53, 1.06),
        ("Iyi bir sistem", 0.55, 1.50),
        ("Cok iyi bir sistem", 0.55, 2.00),
        ("Dunya capinda (Medallion)", 0.60, 2.00),
        ("Fantezi (var olmayan)", 0.70, 3.00),
    ]
    lines = [
        "=" * 86,
        "TAVAN — verili edge ile ULASILABILIR maksimum aylik carpan",
        "=" * 86,
        "",
        "  Kelly orani, bir edge'i EN HIZLI buyuten bahis oranidir.",
        "  Ustune cikmak buyumeyi DUSURUR. Yani bu bir tercih degil, tavandir.",
        "",
        f"  {'Senaryo':<28} {'Kelly':>7} {'tam Kelly':>12} {'yari Kelly':>12} {'12 ayda':>14}",
        "  " + "-" * 78,
    ]
    for name, p, r in scenarios:
        c = growth_ceiling(p, r, trades_per_month)
        if not c["viable"]:
            lines.append(f"  {name:<28} {'--':>7} {'EDGE YOK':>12}")
            continue
        annual = c["half_kelly_monthly"] ** 12
        lines.append(
            f"  {name:<28} %{c['kelly_fraction'] * 100:>5.1f} "
            f"{c['monthly_multiple']:>11.3f}x {c['half_kelly_monthly']:>11.3f}x "
            f"{annual:>13,.1f}x"
        )
    lines += [
        "",
        "  " + "-" * 78,
        "  'yari Kelly' pratikte kullanilan oradir: buyumenin %75'ini verir,",
        "  dusus derinliginin yarisiyla. Tam Kelly'de %50 dusus NORMALDIR.",
        "",
        "  BU TABLONUN ASIL SOYLEDIGI (dikkatli okuyun):",
        "",
        "  Ust satirlarin absurtlugu bir HATA degil, bir ISPATTIR. Eger",
        "  %55/R=2.0 bir edge ayda 34 kez, birbirinden bagimsiz olarak",
        "  tekrarlanabilseydi, yilda 16 TRILYON kat ederdi. Kimse bunu",
        "  yapmiyor. Demek ki o varsayim gercek degil:",
        "",
        "    - ya edge geriye donuk uydurulmustur (overfit),",
        "    - ya zamanla erir (alfa cursumesi),",
        "    - ya islemler bagimsiz degildir (ayni riske 34 kez girmek",
        "      34 bagimsiz bahis DEGIL, 1 buyuk bahistir),",
        "    - ya da kapasite sinirlidir (buyudukce edge kaybolur).",
        "",
        "  Gercekte olculebilen tek satir EN USTTEKIDIR: %53/1.06, ki o da",
        "  placebo'yu t=+2.13 ile geciyor ve Bonferroni'yi GECMIYOR.",
        "  Onun tavani: ayda 1.10x, yilda 3.2x.",
        "",
        "  Yani 15x'in onundeki engel kaldirac, enstruman ya da cesaret",
        "  degil: ELIMIZDE O KADAR EDGE YOK. Ve olmadigini varsaymak,",
        "  demo hesapta bile yanlis bir sistem insa ettirir.",
        "=" * 86,
    ]
    return "\n".join(lines)
