"""Hedef arayici — "aylik 10-15x icin EN AZ risk seviyesi nedir?"

KULLANICI TALEBI (birebir):
    "kesinlikle ayda 10x-15x carpma araliginda sistemi calistiricaksin
     ama bunun icin en az risk seviyesini bir sekilde bul olustur ve
     entegre et"

Bu modul o soruyu tam olarak sorulduğu gibi cozer. Iki bagimsiz
cevap uretir ve ikisi de gereklidir:

  1. GEREKEN SHARPE  — hedefe ulasmak icin stratejinin ne kadar iyi
     olmasi gerektigi. Risk ayarindan BAGIMSIZDIR.
  2. EN AZ RISK      — o hedefe ulasma olasiligini maksimize eden
     bahis orani ve o oranin iflas olasiligi.

TEMEL DENKLEM (Thorp, "The Kelly Criterion in Blackjack, Sports
Betting and the Stock Market"; ayrica Chan, Quantitative Trading):

    g = r + S² / 2

  g : Kelly'de ulasilabilen maksimum logaritmik buyume orani (yillik)
  S : yillik Sharpe orani
  r : risksiz faiz

  Buyume, Sharpe'in KARESIYLE artar. Bu iyi haber gibi gorunur ama
  tersi de dogrudur: hedefi buyutmek gereken Sharpe'i karekok kadar
  buyutur, ve Sharpe kolay artan bir sey degildir.

  Hedeften gereken Sharpe'a cevirme:
      yillik carpan = M^12  (M = aylik carpan)
      g = 12 · ln(M)
      S = sqrt(2 · 12 · ln M) = sqrt(24 · ln M)

NEDEN BU SAYI TARTISILAMAZ:
  Sharpe, stratejinin kendisinin bir ozelligidir — kaldiracla
  DEGISMEZ. Kaldirac hem getiriyi hem volatiliteyi ayni oranda
  buyutur, oran sabit kalir. Yani "daha agresif olalim" demek
  Sharpe'i degistirmez, sadece g'yi Kelly'nin uzagina tasir ve
  DUSURUR.

  Bu yuzden gereken Sharpe, bir risk tercihi degil bir GIRIS
  BILETIDIR. O Sharpe yoksa hedef, hicbir risk seviyesinde ve hicbir
  enstrumanda ulasilabilir degildir.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np

# Dunyadaki en iyi belgelenmis sistemler — kiyas noktalari.
# Kaynaklar arastirma notlarinda; hepsi kamuya acik.
BENCHMARKS: list[tuple[str, float]] = [
    ("Iyi bir perakende algo (net)", 1.0),
    ("Kurumsal esik (bunun altina bakilmaz)", 2.0),
    ("Ust duzey kantitatif fon", 3.0),
    ("Belgelenmis HFT firmasi", 4.3),
    ("HFT market making (spread yakalama)", 5.0),
]

TRADING_DAYS_PER_YEAR = 252


@dataclass(frozen=True)
class SharpeRequirement:
    """Bir hedefin gerektirdigi Sharpe orani."""

    monthly_multiple: float
    annual_multiple: float
    required_sharpe: float
    """Kelly'de, TAM kaldiracla gereken yillik Sharpe."""

    required_sharpe_half_kelly: float
    """Yari Kelly'de gereken Sharpe (pratikte kullanilan oran)."""

    @property
    def best_known_sharpe(self) -> float:
        return max(s for _, s in BENCHMARKS)

    @property
    def multiple_of_best_known(self) -> float:
        return self.required_sharpe / self.best_known_sharpe

    @property
    def is_within_human_achievement(self) -> bool:
        """Gereken Sharpe, bugune kadar BASARILMIS olanin icinde mi?"""
        return self.required_sharpe <= self.best_known_sharpe


def sharpe_for_target(
    monthly_multiple: float, risk_free: float = 0.04
) -> SharpeRequirement:
    """Aylik hedef carpandan gereken yillik Sharpe oranini bulur.

    Bu fonksiyon bir tahmin yapmaz; g = r + S²/2 denklemini S icin
    cozer. Sonuc, o hedefin ulasilabilir olup olmadigina dair
    TARTISILAMAZ bir olcuttur.
    """
    if monthly_multiple <= 1.0:
        return SharpeRequirement(monthly_multiple, monthly_multiple**12, 0.0, 0.0)

    annual_growth = 12 * math.log(monthly_multiple)
    excess = max(annual_growth - risk_free, 0.0)
    required = math.sqrt(2 * excess)

    # Yari Kelly'de buyume g = (3/8)·S² olur (f=S/2σ icin).
    # Ayni g'yi yakalamak icin gereken Sharpe daha yuksektir.
    required_half = math.sqrt(excess / 0.375) if excess > 0 else 0.0

    return SharpeRequirement(
        monthly_multiple=monthly_multiple,
        annual_multiple=monthly_multiple ** 12,
        required_sharpe=required,
        required_sharpe_half_kelly=required_half,
    )


def sharpe_from_edge(
    win_rate: float, reward_risk: float, trades_per_month: int = 34
) -> float:
    """Islem bazli edge'den yillik Sharpe orani.

    Islem basina Sharpe = ortalama / standart sapma. Yillik Sharpe,
    bunun islem sayisinin karekoku ile carpimidir:

        S_yillik = S_islem · sqrt(N)

    BU FORMUL FREKANS SORUSUNUN CEVABIDIR: daha sik islem Sharpe'i
    artirir ama yalnizca KAREKOK hizinda ve yalnizca islemler
    BAGIMSIZSA. Maliyet ise DOGRUSAL artar. Iki egri kesisir ve
    optimum frekans oradadir — `optimal_frequency()` onu bulur.
    """
    mean = win_rate * reward_risk - (1 - win_rate)
    variance = (
        win_rate * (reward_risk - mean) ** 2
        + (1 - win_rate) * (-1 - mean) ** 2
    )
    if variance <= 0:
        return 0.0
    per_trade = mean / math.sqrt(variance)
    return per_trade * math.sqrt(trades_per_month * 12)


def optimal_frequency(
    edge_pct_at_reference: float = 0.01245,
    reference_holding_days: float = 5.0,
    cost_pct: float = 0.0024,
    cost_gate_multiple: float = 3.0,
) -> dict:
    """Frekans-maliyet sinirini DIFUZYON OLCEKLEMESIYLE cozer.

    SORU: "Daha sik islem yaparsak hedefe ulasir miyiz?"

    ILK YAZIMDA YAPTIGIM HATA: islem basina edge'i frekanstan bagimsiz
    saydim. O varsayimla ayda 2000 islem 1939x veriyordu — saçma bir
    sonuc, ve saçmaligi varsayimin yanlisligindandir.

    DOGRU MODEL:
      Fiyat bir difuzyon sureci gibi hareket eder; T gunluk pencerede
      beklenen hareket sigma·sqrt(T) ile olceklenir. Yani pozisyonu
      YARI SURE tutarsaniz hareketin yarisini degil, 1/sqrt(2)'sini
      (~%71) yakalarsiniz.

          edge(T) = edge_ref · sqrt(T / T_ref)

      Maliyet ise her gidis-donuste AYNI kalir — suredan bagimsizdir.

          net(T) = edge_ref · sqrt(T / T_ref) - maliyet

    SONUC BU ASIMETRIDE:
      Edge karekok hizinda kuculur, maliyet sabit kalir. Yani frekansi
      artirmak edge/maliyet oranini DUSURUR. Bir esikten sonra net
      edge negatife doner ve daha fazla islem daha fazla ZARAR eder.

      Bu, "Sharpe sqrt(N) ile artar" argumaninin neden gecmedigidir:
      o formul islem basina edge'in SABIT kalmasini varsayar. Kalmaz.

    Returns:
        Her tutma suresi icin net edge, maliyet orani ve maliyet
        kapisini (Bolum 13) gecip gecmedigi.
    """
    holdings = [10.0, 5.0, 2.0, 1.0, 0.5, 0.25, 0.1, 0.05, 0.02]
    curve = []
    best = None

    for days in holdings:
        gross = edge_pct_at_reference * math.sqrt(days / reference_holding_days)
        net = gross - cost_pct
        ratio = gross / cost_pct if cost_pct > 0 else float("inf")
        passes_gate = ratio >= cost_gate_multiple
        trades_per_month = 21.0 / days

        # Aylik brut buyume: net edge × islem sayisi (kaldiracsiz, kaba).
        monthly = (1 + net) ** trades_per_month if net > 0 else 0.0

        entry = {
            "holding_days": days,
            "trades_per_month": trades_per_month,
            "gross_edge_pct": gross,
            "net_edge_pct": net,
            "cost_ratio": ratio,
            "passes_cost_gate": passes_gate,
            "monthly_multiple": monthly,
        }
        curve.append(entry)
        if passes_gate and (best is None or monthly > best["monthly_multiple"]):
            best = entry

    return {"best": best, "curve": curve}


def render_frequency(cost_pct: float = 0.0024, label: str = "") -> str:
    """Frekans sinirini tablo olarak gosterir."""
    result = optimal_frequency(cost_pct=cost_pct)
    lines = [
        f"  {label}  (gidis-donus maliyet %{cost_pct * 100:.3f})",
        f"    {'tutma':>8} {'islem/ay':>9} {'brut edge':>10} {'net edge':>10} "
        f"{'edge/mal':>9} {'3x kapi':>8} {'aylik':>10}",
        "    " + "-" * 70,
    ]
    for e in result["curve"]:
        gate = "GECER" if e["passes_cost_gate"] else "kalir"
        monthly = f"{e['monthly_multiple']:>9.3f}x" if e["monthly_multiple"] > 0 else "   ZARAR"
        lines.append(
            f"    {e['holding_days']:>7.2f}g {e['trades_per_month']:>9.0f} "
            f"%{e['gross_edge_pct'] * 100:>8.3f} %{e['net_edge_pct'] * 100:>8.3f} "
            f"{e['cost_ratio']:>8.2f}x {gate:>8} {monthly}"
        )
    best = result["best"]
    if best:
        lines.append(
            f"    -> Maliyet kapisini gecen en hizli frekans: "
            f"{best['trades_per_month']:.0f} islem/ay ({best['holding_days']:.2f} gun tutma), "
            f"aylik {best['monthly_multiple']:.3f}x"
        )
    else:
        lines.append("    -> HICBIR frekans maliyet kapisini gecmiyor.")
    return "\n".join(lines)


@dataclass
class RiskSearchResult:
    """Bir hedef icin EN AZ risk seviyesi aramasinin sonucu."""

    target_multiple: float
    best_fraction: float
    """Hedefe ulasma olasiligini MAKSIMIZE eden risk orani."""
    hit_probability: float
    ruin_probability: float
    median_outcome: float
    minimum_viable_fraction: float | None
    """Hedefe %1'den fazla sansla ulasan EN DUSUK risk orani."""

    @property
    def is_target_reachable(self) -> bool:
        """Hedef, herhangi bir risk seviyesinde anlamli olasilikla mumkun mu?"""
        return self.hit_probability >= 0.05


def minimum_risk_for_target(
    target_multiple: float, win_rate: float, reward_risk: float,
    trades_per_month: int = 34, cost_pct: float = 0.0024,
    paths: int = 40_000, ruin_at: float = 0.30, seed: int = 23,
) -> RiskSearchResult:
    """Hedefe ulasmak icin GEREKEN EN AZ riski arar.

    Kullanicinin istedigi budur: "en az risk seviyesini bir sekilde bul."

    Arama, risk oranini 0.5%'ten 90%'a tarar ve her seviye icin
    P(ay sonu >= hedef) olcer. Iki sayi dondurur:

      - hedefe ulasma sansini MAKSIMIZE eden oran
      - hedefe %1 sansla ulasan EN DUSUK oran ("en az risk")

    ONEMLI: bu fonksiyon hedefin ULASILABILIR oldugunu VARSAYMAZ.
    Edge yetersizse en iyi olasilik da sifira yakin cikar ve
    `is_target_reachable` False doner. Bu bir hata degil, cevaptir.
    """
    rng = np.random.default_rng(seed)
    net_r = reward_risk - cost_pct / max(win_rate, 1e-9)

    fractions = np.concatenate([
        np.arange(0.005, 0.10, 0.005),
        np.arange(0.10, 0.95, 0.025),
    ])

    best_fraction = 0.0
    best_hit = 0.0
    best_ruin = 1.0
    best_median = 0.0
    minimum_viable: float | None = None

    for f in fractions:
        equity = np.ones(paths)
        ruined = np.zeros(paths, dtype=bool)
        for _ in range(trades_per_month):
            wins = rng.random(paths) < win_rate
            delta = np.where(wins, f * net_r, -f)
            equity = np.where(ruined, equity, equity * (1 + delta))
            ruined |= equity <= ruin_at

        hit = float((equity >= target_multiple).mean())
        if hit > best_hit:
            best_hit = hit
            best_fraction = float(f)
            best_ruin = float(ruined.mean())
            best_median = float(np.median(equity))
        if minimum_viable is None and hit >= 0.01:
            minimum_viable = float(f)

    return RiskSearchResult(
        target_multiple=target_multiple,
        best_fraction=best_fraction,
        hit_probability=best_hit,
        ruin_probability=best_ruin,
        median_outcome=best_median,
        minimum_viable_fraction=minimum_viable,
    )


# ----------------------------------------------------------------------
# TEK GERCEK YOL: BAGIMSIZ SINYAL SAYISI
# ----------------------------------------------------------------------

def portfolio_sharpe(
    individual_sharpe: float, n_signals: int, correlation: float = 0.0
) -> float:
    """k adet sinyalden olusan portfoyun Sharpe orani.

        S_portfoy = S · sqrt( k / (1 + (k-1)·rho) )

    rho = 0 (tam bagimsiz) ise S·sqrt(k): sinyal sayisiyla karekok
    hizinda buyur. Bu, "daha fazla sinyal" stratejisinin dayanagidir.

    AMA rho > 0 ise bir TAVAN vardir ve k -> sonsuz icin:

        S_max = S / sqrt(rho)

    Yani korelasyonlu sinyaller ne kadar cok eklenirse eklensin
    portfoy Sharpe'i bu tavani asamaz. Bu, cok-stratejili fonlarin
    neden korelasyona takintili oldugunun matematigidir: 50 tane
    %30 korelasyonlu sinyal, 3 tane bagimsiz sinyalden daha kotudur.
    """
    if n_signals < 1:
        return 0.0
    denominator = 1 + (n_signals - 1) * correlation
    if denominator <= 0:
        return 0.0
    return individual_sharpe * math.sqrt(n_signals / denominator)


def signals_needed(
    target_sharpe: float, individual_sharpe: float, correlation: float = 0.0,
    max_signals: int = 500,
) -> int | None:
    """Hedef Sharpe'a ulasmak icin gereken sinyal sayisi.

    Returns:
        Gereken sinyal sayisi, ya da korelasyon tavani yuzunden
        ULASILAMIYORSA None. None donmesi bir hata degil, cevaptir:
        o korelasyon seviyesinde hedef sonsuz sinyalle bile
        ulasilamaz.
    """
    if individual_sharpe <= 0:
        return None
    if correlation > 0:
        ceiling = individual_sharpe / math.sqrt(correlation)
        if ceiling <= target_sharpe:
            return None
    for k in range(1, max_signals + 1):
        if portfolio_sharpe(individual_sharpe, k, correlation) >= target_sharpe:
            return k
    return None


def render_signal_path(
    individual_sharpe: float = 1.80, targets: tuple[float, ...] = (2.0, 5.0, 10.0, 15.0)
) -> str:
    """Hedefe giden tek gecerli yolun haritasi.

    Bu tablo, "ne yapmaliyiz" sorusunun tek somut cevabidir: risk
    ayari, kaldirac ve enstruman degistirmek hedefi kipirdatmiyor;
    BAGIMSIZ SINYAL SAYISI kipirdatiyor — ama yalnizca korelasyon
    dusukse.
    """
    lines = [
        "=" * 92,
        "TEK GERCEK YOL — kac tane BAGIMSIZ sinyal gerekiyor?",
        "=" * 92,
        "",
        f"  Tek sinyalin Sharpe'i: {individual_sharpe:.2f} (olculen earnings_drift)",
        "",
        "    S_portfoy = S · sqrt( k / (1 + (k-1)·rho) )",
        "",
        "  rho = sinyaller arasi ortalama korelasyon. rho > 0 ise tavan:",
        "    S_max = S / sqrt(rho)   —   k ne kadar buyurse buyusun asilmaz.",
        "",
        f"  {'hedef':>9} {'Sharpe':>8} {'rho=0.00':>10} {'rho=0.05':>10} "
        f"{'rho=0.10':>10} {'rho=0.20':>10} {'rho=0.30':>10}",
        "  " + "-" * 74,
    ]
    for target in targets:
        need = sharpe_for_target(target).required_sharpe
        cells = []
        for rho in (0.0, 0.05, 0.10, 0.20, 0.30):
            k = signals_needed(need, individual_sharpe, rho)
            cells.append(f"{k:>10}" if k else f"{'ULASILMAZ':>10}")
        lines.append(f"  {target:>8.1f}x {need:>8.2f} " + " ".join(cells))

    lines += [
        "",
        "  " + "-" * 74,
        "  KORELASYON TAVANLARI (bu Sharpe'in ustune cikilamaz):",
    ]
    for rho in (0.05, 0.10, 0.20, 0.30):
        ceiling = individual_sharpe / math.sqrt(rho)
        monthly = math.exp((0.04 + ceiling**2 / 2) / 12)
        lines.append(
            f"    rho={rho:.2f} -> Sharpe tavani {ceiling:>5.2f}  "
            f"(aylik {monthly:>5.2f}x)"
        )
    lines += [
        "",
        "  OKUNUS:",
        "    Sinyaller arasi korelasyon %20 ise, KAC TANE eklerseniz",
        "    ekleyin portfoy Sharpe'i 4.02'yi gecmez — yani aylik 2.0x.",
        "    Gercekten bagimsiz (rho<0.05) sinyaller bulmak, cok sayida",
        "    benzer sinyal bulmaktan kat kat degerlidir.",
        "",
        "    Ayni hisse evreninde, ayni zaman diliminde, ayni fiyat",
        "    verisinden turetilen sinyaller BAGIMSIZ DEGILDIR. Bagimsizlik",
        "    farkli VERI KAYNAGI ve farkli EKONOMIK MEKANIZMA ister.",
        "=" * 92,
    ]
    return "\n".join(lines)
