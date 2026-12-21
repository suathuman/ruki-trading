"""Ruki config semalari (Bolum 23).

Her deger pydantic ile dogrulanir. Amac: yanlis bir config degeriyle
sistemin ayaga kalkip gercek parayla sacmalamasini imkansiz kilmak.
Sinir ihlali = baslangicta ValidationError, calisma aninda surpriz degil.
"""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class Environment(str, Enum):
    """Ortam. Bolum 20.2: yanlis host = gercek parayla test."""

    PAPER = "paper"
    DEMO = "demo"
    LIVE = "live"

    @property
    def is_real_money(self) -> bool:
        return self is Environment.LIVE


class BrokerName(str, Enum):
    MOCK = "mock"
    CAPITAL_COM = "capital_com"
    ALPACA = "alpaca"


class Regime(str, Enum):
    """Bolum 8.3 — cogu botun oldugu yer."""

    TREND = "trend"
    RANGE = "range"
    HIGH_VOL = "high_vol"
    CRISIS = "crisis"


class StrictModel(BaseModel):
    """Bilinmeyen alan = hata. Config'e yazip tutmadigini sanmak yasak."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class CapitalConfig(StrictModel):
    initial_equity_usd: float = Field(gt=0)
    broker: BrokerName
    base_currency: str = Field(min_length=3, max_length=3)
    trading_currency: str = Field(min_length=3, max_length=3)
    sleeve_a_pct: float = Field(ge=0, le=1)
    sleeve_b_pct: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def _sleeves_sum_to_one(self) -> CapitalConfig:
        total = self.sleeve_a_pct + self.sleeve_b_pct
        if abs(total - 1.0) > 1e-9:
            raise ValueError(f"sleeve_a_pct + sleeve_b_pct == 1.0 olmali, {total} bulundu")
        return self


# Bu esigin USTU "hedef arayici" bolgedir: yalnizca demo'da yuklenebilir
# ve Kelly'nin cok uzerindedir (yani uzun vadeli buyumeyi DUSURUR).
# Detay: src/analysis/target_seeker.py
TARGET_SEEKING_RISK_THRESHOLD = 0.05


class RiskConfig(StrictModel):
    """Bolum 11.2 sert limitleri. Bu sinifta hicbir deger 'oneri' degil.

    TAVANLAR NEDEN GENIS:
      Field kisitlari, "hedef arayici" demo profilinin (islem basina %30)
      yuklenebilmesi icin genistir. Bu bir gevseme DEGILDIR: canli ve
      paper ortamlarinin gercek tavanlari `_aggressive_settings_are_demo_only`
      icinde cok daha dardir (islem basina %2) ve orada zorlanir.

      Yani genis olan yalnizca DEMO'nun tavanidir; canliya giden yol
      hala %2'de kapalidir.
    """

    risk_per_trade_pct: float = Field(gt=0, le=0.50)
    max_daily_loss_pct: float = Field(gt=0, le=0.60)
    max_weekly_loss_pct: float = Field(gt=0, le=0.80)
    max_drawdown_pct: float = Field(gt=0, le=0.95)
    max_concurrent_positions: int = Field(ge=1, le=20)
    max_margin_used_pct: float = Field(gt=0, le=1.0)
    max_positions_per_sector: int = Field(ge=1, le=10)
    max_trades_per_week: int = Field(ge=1, le=200)
    atr_stop_multiple: float = Field(ge=0.5, le=10.0)
    default_margin_rate: float = Field(gt=0, le=1.0)
    min_stop_distance_pct: float = Field(gt=0, le=0.5)
    max_correlation_for_new: float = Field(ge=0, le=1.0)

    @model_validator(mode="after")
    def _limits_are_ordered(self) -> RiskConfig:
        # Gunluk limit haftaligi asamaz, haftalik da toplam drawdown'i.
        # Bu siralama bozulursa sistem "gun kapandi" demeden hafta kapanir.
        if self.risk_per_trade_pct > self.max_daily_loss_pct:
            raise ValueError("risk_per_trade_pct > max_daily_loss_pct: tek islem gunu kapatir")
        if self.max_daily_loss_pct > self.max_weekly_loss_pct:
            raise ValueError("max_daily_loss_pct > max_weekly_loss_pct")
        if self.max_weekly_loss_pct > self.max_drawdown_pct:
            raise ValueError("max_weekly_loss_pct > max_drawdown_pct")
        return self


class DrawdownRung(StrictModel):
    """Bolum 12.3c circir mekanizmasi basamagi."""

    dd: float = Field(ge=0, le=1.0)
    mult: float = Field(ge=0, le=1.0)


class LeverageConfig(StrictModel):
    # ─── SERT TAVAN 3.0 -> 5.0: OLCULEN DIS SINIR ──────────────────
    #
    # Bolum 12.5 "Ruki 3.0x'i asmaz" diyordu ve 3.0 bir TERCIHTI.
    # 5.0 ise tercih degil, BROKERIN SINIRI: Capital.com bu hisse
    # CFD'lerinde `marginFactor: 20 PERCENTAGE` bildiriyor (olculdu
    # 2026-09-11, DELL ve ROST) -> %20 marj = en fazla 5:1. Ustu
    # config'e yazilsa bile emir reddiyle sonuclanir.
    #
    # Yani yeni tavan olculmus bir gercek, eskisi bir karardi.
    #
    # YASAK KALDIRILMADI, TASINDI — bu dosyadaki maliyet kapisiyla
    # ayni idiom: 3.0 ustu yalnizca DEMO'da yuklenebilir
    # (`_high_leverage_is_demo_only`), canli zaten 1.0'da kapali
    # (`_cross_section_invariants`).
    #
    # NEDEN 100x DEGIL (kullanici sordu): brokerin vermemesi bir yana,
    # 100x'te hesabi silen hareket %1.00'dir; earnings_drift'in OLCULEN
    # medyan stop mesafesi %7.35, yani 7.3 kat uzakta. Stop hicbir
    # zaman calismaz ve her islem zorunlu tasfiyeyle biter. Stopun
    # ulasilabilir oldugu azami kaldirac medyan sinyalde 13.6x'tir.
    max_leverage: float = Field(ge=1.0, le=5.0)
    base_leverage: float = Field(ge=1.0, le=5.0)
    confidence_band: tuple[float, float]
    vol_target_annual: float = Field(gt=0, le=1.0)
    calibration_min_trades: int = Field(ge=0)
    drawdown_ladder: list[DrawdownRung] = Field(min_length=1)
    increase_cadence_days: int = Field(ge=1)
    increase_requires_manual_approval: bool
    decrease_immediate: bool

    @field_validator("confidence_band")
    @classmethod
    def _band_is_narrow(cls, v: tuple[float, float]) -> tuple[float, float]:
        lo, hi = v
        if not (0 < lo <= 1.0 <= hi):
            raise ValueError("confidence_band lo <= 1.0 <= hi olmali")
        if hi > 2.0:
            raise ValueError("confidence_band ust siniri 2.0'i asamaz (Bolum 12.2: dar bant)")
        return v

    @model_validator(mode="after")
    def _ladder_is_monotonic(self) -> LeverageConfig:
        dds = [r.dd for r in self.drawdown_ladder]
        mults = [r.mult for r in self.drawdown_ladder]
        if dds != sorted(dds):
            raise ValueError("drawdown_ladder dd'ye gore artan sirada olmali")
        if mults != sorted(mults, reverse=True):
            raise ValueError("drawdown_ladder mult azalan olmali: circir sadece asagi ceker")
        if self.base_leverage > self.max_leverage:
            raise ValueError("base_leverage > max_leverage")
        if not self.decrease_immediate:
            # Bolum 12.4 asimetri kurali pazarlik konusu degil.
            raise ValueError("decrease_immediate false olamaz (Bolum 12.4)")
        return self


class BlackoutConfig(StrictModel):
    """Bolum 11.4 — 'bu kurallar tek basina hesap kurtarir'."""

    earnings_days_before: int = Field(ge=0)
    earnings_days_after: int = Field(ge=0)
    macro_minutes_before: int = Field(ge=0)
    macro_minutes_after: int = Field(ge=0)
    session_open_minutes: int = Field(ge=0)
    session_close_minutes: int = Field(ge=0)


class UniverseConfig(StrictModel):
    max_symbols_scanned: int = Field(ge=1, le=2000)
    max_symbols_streamed: int = Field(ge=1, le=40)  # Capital.com WS sert limiti
    price_min_usd: float = Field(gt=0)
    price_max_usd: float = Field(gt=0)
    min_daily_volume_usd: float = Field(ge=0)
    exclude: list[str] = Field(default_factory=list)
    require_tradable_epic: bool = True

    @model_validator(mode="after")
    def _price_range_valid(self) -> UniverseConfig:
        if self.price_min_usd >= self.price_max_usd:
            raise ValueError("price_min_usd >= price_max_usd")
        return self


class SignalsConfig(StrictModel):
    confluence_threshold: float = Field(gt=0, le=1.0)
    require_llm_approval: bool
    max_signals_per_day: int = Field(ge=0)


class CostConfig(StrictModel):
    min_edge_to_cost_ratio: float = Field(gt=0.0)
    """Edge'in maliyetin kac kati olmasi gerektigi (Bolum 13.2: 3.0).

    TABAN 1.0'DAN 0'A INDIRILDI ama bu bir gevseme DEGIL, ayrimin
    dogru yere tasinmasidir:

      >= 1.0  edge maliyeti karsiliyor.
      <  1.0  KARSILAMIYOR — maliyet sonrasi beklenti NEGATIF.

    1.0 altini sema seviyesinde yasaklamak, o bolgenin demo'da bile
    kurulamamasi demekti. Oysa mesru tek bir kullanimi var: slipaj
    OLCULMEDEN maliyet bilinemez, slipaji olcmek icin emir gondermek
    gerekir ve kapi kapaliyken hic emir gitmez — sistem kendi
    girdisini asla ogrenemez.

    O yuzden yasak kaldirilmadi, TASINDI: `_loss_making_cost_gate_is_demo_only`
    1.0 altini yalnizca demo'da yuklenebilir kilar ve
    `_aggressive_settings_are_demo_only` canli/paper'i 2.0'da tutar.
    Sema artik "hangi sayilar mumkun"u degil, "hangi ortamda hangi
    sayi mumkun"u soyluyor.
    """
    slippage_model: Literal["atr_based", "fixed", "spread_multiple"]
    track_realized_slippage: bool
    strategy_penalty_threshold: float = Field(gt=1.0)
    penalty_weeks_to_disable: int = Field(ge=1)
    default_spread_pct: float = Field(ge=0, le=0.1)
    overnight_financing_annual: float = Field(ge=0, le=1.0)
    borrow_fee_annual: float = Field(ge=0, le=1.0)
    fx_conversion_pct: float = Field(ge=0, le=0.1)


class DataConfig(StrictModel):
    primary: Literal["yfinance", "alpaca_free", "alpaca_sip"]
    backup: Literal["yfinance", "alpaca_free", "finnhub_free"]
    max_staleness_seconds: float = Field(gt=0)
    """BESLEME NABZI esigi: butun sembollerden gelen HERHANGI bir
    mesaj bu kadar sure gelmezse besleme olu sayilir. Sikidir."""

    max_quote_age_seconds: float = Field(gt=0, default=900.0)
    """TEK SEMBOLUN kotasyon yasi ust siniri. Gevsektir ve kasitli.

    Kotasyon tabanli bir akista bir sembolun tick uretmemesi "fiyat
    degismedi" demektir — bilginin yoklugu degil, bilginin kendisi.
    Olculdu (2026-09-11): akis saglikliyken CMCSA 2004 sn, SPG 1443 sn
    tick uretmemisti; 5 saniyelik tek esik o gun 189 red uretti ve
    sistem tek islem acamadi.

    Sinirsiz da birakilmaz: hizli bir harekette tick GELIRDI, o yuzden
    cok eski bir kotasyon yine supheli."""
    max_spread_multiple: float = Field(gt=1.0)
    max_price_deviation_pct: float = Field(gt=0, le=1.0)
    scan_interval_seconds: int = Field(ge=30)
    news_sources: list[str] = Field(default_factory=list)


class ExecutionConfig(StrictModel):
    preferred_horizon: Literal["intraday", "swing", "position"]
    order_type: Literal["market", "limit", "marketable_limit"]
    bracket_required: bool
    cfd_only: bool
    reconcile_interval_seconds: int = Field(ge=10, le=300)
    max_order_retries: int = Field(ge=0, le=5)
    marketable_limit_offset_pct: float = Field(ge=0, le=0.05)

    @model_validator(mode="after")
    def _bracket_is_mandatory(self) -> ExecutionConfig:
        # Bolum 2.3 anti-hedef: "Stop loss'suz pozisyon" koda ASLA girmeyecek.
        if not self.bracket_required:
            raise ValueError("bracket_required false olamaz (Bolum 11.6: stopsuz pozisyon yasak)")
        return self


class ValidationConfig(StrictModel):
    trust_capital_demo_pnl: bool
    own_paper_engine_required: bool
    min_paper_trades: int = Field(ge=1)
    max_backtest_paper_divergence: float = Field(gt=0, le=1.0)
    max_paper_live_divergence: float = Field(gt=0, le=1.0)

    @model_validator(mode="after")
    def _demo_pnl_never_trusted(self) -> ValidationConfig:
        # Bolum 15.3: demo dolumlari deterministik, slipaj yok sayiliyor.
        if self.trust_capital_demo_pnl:
            raise ValueError("trust_capital_demo_pnl true olamaz (Bolum 15.3)")
        return self


class ReflectConfig(StrictModel):
    min_cases_for_param_change: int = Field(ge=1)
    min_trades_to_kill_strategy: int = Field(ge=1)
    min_trades_to_reweight: int = Field(ge=1)
    param_change_cadence_days: int = Field(ge=1)
    single_trade_influence: int = Field(ge=0, le=0)  # Bolum 17.6: ASLA, sadece 0

    @model_validator(mode="after")
    def _cadence_is_slow_enough(self) -> ReflectConfig:
        # Bolum 17.6: "Son 10 islemin sonucuna gore degisiklik yasak."
        if self.param_change_cadence_days < 28:
            raise ValueError("param_change_cadence_days >= 28 olmali (Bolum 17.6)")
        return self


class LearnConfig(StrictModel):
    enabled: bool
    min_sample_per_hypothesis: int = Field(ge=1)
    min_profit_factor: float = Field(gt=1.0)
    multiple_testing_correction: Literal["deflated_sharpe", "bonferroni", "benjamini_hochberg"]

    @model_validator(mode="after")
    def _correction_required(self) -> LearnConfig:
        # Bolum 16.3: 500 hipotezde saf sansla ~25 tanesi "harika" gorunur.
        if self.min_sample_per_hypothesis < 200:
            raise ValueError("min_sample_per_hypothesis >= 200 olmali (Bolum 16.2 adim 6)")
        return self


class StrategyEntry(StrictModel):
    enabled: bool
    weight: float = Field(ge=0, le=2.0)

    params: dict[str, float | int | bool | str] = Field(default_factory=dict)
    """Strateji parametre gecersiz kilmalari.

    Onceden config parametre GECIREMIYORDU; stratejiler her ortamda
    varsayilanlariyla calisiyordu. Demo'da tesisati sinamak icin bir
    parametreyi gevsetmek istendiginde tek yol kodu degistirmekti —
    yani olculen strateji ile calisan strateji arasinda ayrim
    kalmiyordu.

    Burada verilen degerler yalnizca ILGILI ORTAMIN config'inde
    gecerlidir; kod varsayilani OLCULEN degerdir ve degismez.
    """


class MonitoringConfig(StrictModel):
    daily_report_time: str
    weekly_report_day: str
    watchdog_timeout_seconds: int = Field(ge=10, le=600)


# Beklentisi NEGATIF olculmus stratejiler (scripts/measure_edge.py).
# Yalnizca demo'da acilabilirler — bkz.
# `_measured_negative_strategies_are_demo_only`.
#
# BU LISTE BIR GORUS DEGIL OLCUM SONUCUDUR ve olcumle degisir:
# bir strateji pozitif beklenti gosterdiginde buradan CIKARILIR.
MEASURED_NEGATIVE_STRATEGIES: frozenset[str] = frozenset({
    "trend_breakout",   # -0.3032R, plaseboya karsi t=-2.96 (n=2.395)
    "mean_reversion",   # -0.2848R, plaseboya karsi t=-0.83 (n=321)
})


class RukiConfig(StrictModel):
    """Kok config. Uygulamanin tek dogruluk kaynagi."""

    environment: Environment
    system_name: str
    timezone_display: str
    capital: CapitalConfig
    risk: RiskConfig
    leverage: LeverageConfig
    blackouts: BlackoutConfig
    universe: UniverseConfig
    signals: SignalsConfig
    cost: CostConfig
    data: DataConfig
    execution: ExecutionConfig
    validation: ValidationConfig
    reflect: ReflectConfig
    learn: LearnConfig
    strategies: dict[str, StrategyEntry]
    monitoring: MonitoringConfig

    def unreachable_drawdown_rungs(self) -> list[DrawdownRung]:
        """`risk.max_drawdown_pct` TAM DURUSUNDAN sonra kalan merdiven basamaklari.

        Bir basamak, bir onceki basamagin `dd`'sinden BUYUK drawdown'larda
        gecerlidir. O alt sinir zaten tam durus esigine ulasmissa basamak
        hic devreye giremez: kill switch ondan once sistemi durdurur.
        Hata degildir (daha siki olan kazanir), ama config'i okuyan birine
        yalan soyler — bu yuzden baslangicta uyari olarak raporlanir.
        """
        dead: list[DrawdownRung] = []
        lower = 0.0
        for rung in self.leverage.drawdown_ladder:
            if lower >= self.risk.max_drawdown_pct:
                dead.append(rung)
            lower = rung.dd
        return dead

    @model_validator(mode="after")
    def _aggressive_settings_are_demo_only(self) -> RukiConfig:
        """Agresif parametreler CANLI ve PAPER ortamlarinda reddedilir.

        Gerekce: "demo'da agresif davranalim" mesru bir taleptir — demo'da
        para riski yoktur. Ama o config dosyasinin bir gun `environment:
        live` ile yuklenmesi felakettir ve bu, kopyala-yapistir ile bir
        saniyede olur.

        Bu yuzden sinir config dosyasina degil, SEMAYA konuyor: agresif
        degerler yalnizca demo ortaminda gecerlidir. Canlida ayni dosya
        ValidationError ile reddedilir — sessizce kabul edilmez.
        """
        if self.environment is Environment.DEMO:
            return self  # demo'da tavan Field kisitlaridir

        limits = {
            "risk.risk_per_trade_pct": (self.risk.risk_per_trade_pct, 0.02),
            "risk.max_daily_loss_pct": (self.risk.max_daily_loss_pct, 0.05),
            "risk.max_drawdown_pct": (self.risk.max_drawdown_pct, 0.15),
            "risk.max_concurrent_positions": (self.risk.max_concurrent_positions, 5),
            "risk.max_margin_used_pct": (self.risk.max_margin_used_pct, 0.50),
            "risk.max_trades_per_week": (self.risk.max_trades_per_week, 15),
            "cost.min_edge_to_cost_ratio": (-self.cost.min_edge_to_cost_ratio, -2.0),
        }
        breaches = [
            f"{name}={abs(value):g} (canlı/paper tavani {abs(cap):g})"
            for name, (value, cap) in limits.items()
            if value > cap
        ]
        if breaches:
            raise ValueError(
                f"{self.environment.value} ortaminda agresif parametreler yasak: "
                + "; ".join(breaches)
                + ". Bu degerler yalnizca demo icindir (config/demo_aggressive.yaml)."
            )
        return self

    @model_validator(mode="after")
    def _measured_negative_strategies_are_demo_only(self) -> RukiConfig:
        """Beklentisi NEGATIF olculmus strateji yalnizca demo'da acilir.

        Bu kapi 2026-09-11'de eklendi ve sebebi somut: o gun
        `trend_breakout` ve `mean_reversion` demo'da BILEREK acildi
        (islem defterini doldurup reflect'i besleyebilmek icin).
        Ikisinin de olculen beklentisi negatif ve ikisi de plasebodan
        kotu:

            trend_breakout  -0.3032R  plaseboya karsi t=-2.96
            mean_reversion  -0.2848R  plaseboya karsi t=-0.83
            (15dk, 197 sembol, n=2.395 ve 321)

        O karar demo icin savunulabilir — para riski yok ve ogrenilecek
        sey stratejinin degeri degil tesisatin calisip calismadigi.
        Ama ayni dosyanin bir gun `environment: live` ile yuklenmesi,
        BILEREK para kaybeden bir sistemi canliya almak olur ve bu
        kopyala-yapistir ile bir saniyede olur.

        Bu yuzden sinir config'e degil SEMAYA konuyor — bu dosyadaki
        diger agresif ayarlarla ayni idiom.

        KAPSAM YALNIZCA LIVE, PAPER DAHIL DEGIL — ve ayrim kasitli:
        PAPER bizim kendi simulasyon motorumuzdur ve bir stratejinin
        negatif oldugunu OLCTUGUMUZ yer orasidir. Paper'da yasaklamak,
        olcumu yapan araci olcecegi seyden mahrum birakmak olurdu.
        Tehlike gercek para; o da yalnizca live'dadir.

        LISTE OLCUMLE BUYUR: bir strateji burada ise, `measure_edge.py`
        onu negatif olctugu icindir. Pozitif olctugunde listeden CIKAR.
        """
        if self.environment is not Environment.LIVE:
            return self

        acik = {
            name for name, entry in self.strategies.items()
            if getattr(entry, "enabled", False)
        }
        ihlal = sorted(acik & MEASURED_NEGATIVE_STRATEGIES)
        if ihlal:
            raise ValueError(
                f"CANLI ortamda olculen beklentisi NEGATIF strateji acilamaz: "
                f"{', '.join(ihlal)}. Bunlar demo'da veri toplamak, paper'da ise "
                "olculmek icin acilir. Canliya almak icin once measure_edge.py'de "
                "pozitif beklenti gostermeleri gerekir."
            )
        return self

    @model_validator(mode="after")
    def _high_leverage_is_demo_only(self) -> RukiConfig:
        """3.0x ustu kaldirac YALNIZCA demo.

        Sert tavan brokerin sinirina (5.0) cekildi, ama Bolum 12.5'in
        3.0'lik karari SILINMEDI — canli ve paper icin YERINDE DURUYOR.
        Aradaki bolge (3.0-5.0) demo'ya ait: orada para riski yok ve
        brokerin gercek sinirinin ne yaptigi ancak orada ogrenilir.

        Canli zaten `_cross_section_invariants` ile 1.0'da kapalidir;
        bu kapi PAPER'i da korur ve "demo dosyasi yanlislikla paper'a
        yuklendi" senaryosunu sessiz olmaktan cikarir.
        """
        if self.leverage.max_leverage <= 3.0:
            return self
        if self.environment is not Environment.DEMO:
            raise ValueError(
                f"max_leverage={self.leverage.max_leverage:g} (3.0 ustu) yalnizca "
                f"DEMO'da yuklenebilir; {self.environment.value} reddedildi. "
                "Bolum 12.5'in 3.0 karari canli/paper icin gecerlidir."
            )
        return self

    @model_validator(mode="after")
    def _target_seeking_risk_is_demo_only(self) -> RukiConfig:
        """Kelly ustu ("hedef arayici") risk seviyeleri SADECE demo.

        Bu, `_aggressive_settings_are_demo_only`den ayri bir kapidir ve
        kasten ayridir: oradaki tavanlar "agresif ama savunulabilir"
        bolgeyi ayirir; burasi ise MATEMATIKSEL OLARAK KAYIP bolgesini
        ayirir.

        Islem basina %5 ustu risk, olculen edge'le Kelly oraninin
        (%8.5) uzerindedir ve Kelly'yi asmak uzun vadeli buyumeyi
        DUSURUR — daha hizli degil, daha yavas ve daha riskli buyutur.
        Boyle bir ayar yalnizca "hedefe ulasma olasiligini olcmek"
        icin, para riski olmayan demo'da anlamlidir.
        """
        if self.risk.risk_per_trade_pct <= TARGET_SEEKING_RISK_THRESHOLD:
            return self
        if self.environment is not Environment.DEMO:
            raise ValueError(
                f"risk_per_trade_pct={self.risk.risk_per_trade_pct:.0%} "
                f"({TARGET_SEEKING_RISK_THRESHOLD:.0%} ustu) yalnizca DEMO'da "
                f"yuklenebilir; {self.environment.value} reddedildi. Bu seviye "
                "Kelly oraninin uzerindedir ve uzun vadeli buyumeyi dusurur."
            )
        return self

    @model_validator(mode="after")
    def _loss_making_cost_gate_is_demo_only(self) -> RukiConfig:
        """Maliyet sonrasi NEGATIF beklenti SADECE demo'da kurulabilir.

        `min_edge_to_cost_ratio < 1.0`, "edge maliyeti karsilamiyor"
        demektir: beklenen brut kazanc pozitif olsa bile maliyet dusunce
        net beklenti EKSIYE doner. Boyle bir ayarla calisan sistem uzun
        vadede kaybetmek uzere calisir.

        Neden tamamen yasak degil: slipaj maliyetin en buyuk kalemi ve
        bir OLCUM DEGIL, varsayim (ATR'nin %5'i). Gercek slipaji
        ogrenmenin tek yolu emir gondermektir; kapi 3.0'da dururken
        earnings_drift hic emir gonderemez ve slipaj SONSUZA KADAR
        olculmez. Demo hesabinda para riski yoktur, dolayisiyla
        "kaybederek olcmek" mesru bir secimdir.

        Canli veya paper'da ayni ayar mesru DEGILDIR ve buraya
        kopyala-yapistir ile gelmesi en pahali hata sinifidir.
        """
        if self.cost.min_edge_to_cost_ratio >= 1.0:
            return self
        if self.environment is not Environment.DEMO:
            raise ValueError(
                f"min_edge_to_cost_ratio={self.cost.min_edge_to_cost_ratio} "
                f"(1.0 altı) yalnizca DEMO'da yuklenebilir; "
                f"{self.environment.value} reddedildi. 1.0 altinda edge "
                "maliyeti karsilamaz — maliyet sonrasi beklenti negatiftir."
            )
        return self

    @model_validator(mode="after")
    def _cross_section_invariants(self) -> RukiConfig:
        # Canli ortamda mock broker = sessizce hicbir sey yapmayan sistem.
        if self.environment is Environment.LIVE and self.capital.broker is BrokerName.MOCK:
            raise ValueError("live ortamda broker=mock olamaz")
        # Paper ortami gercek brokera emir gondermemeli.
        if self.environment is Environment.PAPER and self.capital.broker is not BrokerName.MOCK:
            raise ValueError("paper ortaminda broker=mock olmali (kendi paper motorumuz)")
        # Bolum 12.5: Faz 4 canliya kaldiracli cikilmaz.
        if self.environment is Environment.LIVE and self.leverage.max_leverage > 1.0:
            raise ValueError(
                "live ortamda max_leverage > 1.0 yasak — Faz 5 kapisi gecilmeden kaldirac acilmaz"
            )
        return self

    @property
    def enabled_strategies(self) -> dict[str, StrategyEntry]:
        return {k: v for k, v in self.strategies.items() if v.enabled}
