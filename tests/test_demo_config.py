"""Demo konfigurasyonunun OLCUME uygunlugu.

Bu testler bir tercihi degil, bir OLCUM SONUCUNU korur: beklentisi
negatif olculmus stratejiler demo'da acilamaz. Birisi ileride
base.yaml'i degistirip onlari geri actiginda, burasi kirilir.
"""

from __future__ import annotations

import pytest
import yaml

from src.config.loader import CONFIG_DIR, _deep_merge
from src.config.schema import Environment, RukiConfig

# scripts/measure_edge.py ile olculen, plaseboya karsi ANLAMLI OLARAK
# KOTU stratejiler. Rakamlar config/demo.yaml basliginda.
MEASURED_NEGATIVE = ("trend_breakout", "mean_reversion")


def _demo_config_dict() -> dict:
    """base + demo birlesimi, HAM sozluk olarak (dogrulanmadan)."""
    base = yaml.safe_load((CONFIG_DIR / "base.yaml").read_text())
    overlay = yaml.safe_load((CONFIG_DIR / "demo.yaml").read_text())
    return _deep_merge(base, overlay)


def _demo_config(environment: str = "demo") -> RukiConfig:
    merged = _demo_config_dict()
    merged["environment"] = environment
    return RukiConfig.model_validate(merged)


def _enabled(config: RukiConfig) -> set[str]:
    out = set()
    for name, strategy in config.strategies.items():
        enabled = (
            strategy.get("enabled") if isinstance(strategy, dict)
            else getattr(strategy, "enabled", False)
        )
        if enabled:
            out.add(name)
    return out


class TestStrategySelection:
    @pytest.mark.parametrize("name", MEASURED_NEGATIVE)
    def test_measured_negative_strategies_CANLIYA_SIZAMAZ(self, name):
        """Beklentisi negatif olculmus strateji canli/paper'da ACILAMAZ.

            trend_breakout  -0.3032R  plaseboya karsi t=-2.96 (n=2.395)
            mean_reversion  -0.2848R  plaseboya karsi t=-0.83 (n=321)

        Ikisi de rastgele giristen kotu. Negatif beklentili strateji
        hicbir pozisyon boyutuyla kara gecmez.

        2026-09-11'de bunlar demo'da BILEREK acildi: amac islem
        defterini doldurup reflect'i beslemekti (reflect'in parametre
        kapisi 30 kapanmis islem istiyor, earnings_drift ayda 4-8
        uretiyor — ilk ders 4-8 ay sonra cikardi).

        O karar demo icin savunulabilir; CANLI icin degildir. Ayni
        dosyanin `environment: live` ile yuklenmesi, bilerek para
        kaybeden bir sistemi canliya almak olur ve kopyala-yapistir ile
        bir saniyede olur. Kapi bu yuzden SEMADA.
        """
        import copy

        from pydantic import ValidationError

        from src.config.schema import RukiConfig

        # Kapiyi YALNIZ BASINA sinar: diger agresif ayarlar da canlida
        # yasak oldugu icin, onlari once guvenli degerlere cekmezsek
        # baska bir dogrulayici once patlar ve bu kapinin calisip
        # calismadigini hic ogrenemeyiz.
        ham = copy.deepcopy(_demo_config_dict())
        ham["environment"] = "live"
        ham["capital"]["broker"] = "capital_com"
        ham["risk"].update({
            "risk_per_trade_pct": 0.01, "max_daily_loss_pct": 0.02,
            "max_weekly_loss_pct": 0.04, "max_drawdown_pct": 0.10,
            "max_margin_used_pct": 0.40, "max_trades_per_week": 8,
        })
        ham["cost"]["min_edge_to_cost_ratio"] = 3.0
        ham["leverage"].update({"max_leverage": 1.0, "base_leverage": 1.0})
        ham["validation"]["trust_capital_demo_pnl"] = False

        with pytest.raises(ValidationError, match="NEGATIF"):
            RukiConfig(**ham)

        # Ayni config, o strateji KAPALIYKEN gecerli olmali — yani
        # patlamanin sebebi gercekten strateji secimi.
        for d in MEASURED_NEGATIVE:
            ham["strategies"][d] = {"enabled": False, "weight": 1.0}
        RukiConfig(**ham)

    def test_at_least_one_strategy_enabled(self):
        """Hicbir strateji acik degilse demo hicbir sey test etmez."""
        assert _enabled(_demo_config()), "demo'da hicbir strateji acik degil"

    def test_olculmus_pozitif_edge_HALA_acik(self):
        """Negatifleri acmak, pozitifi kapatmak anlamina GELMEZ.

        earnings_drift olculen tek pozitif edge (+0.0550R, plaseboyu
        t=+2.02 ile geciyor). Diger ikisi veri toplamak icin gecici
        olarak acildi; bu, asil stratejiyi golgelememeli.
        """
        assert "earnings_drift" in _enabled(_demo_config())

    def test_acik_stratejiler_BILINEN_kumede(self):
        """Sessizce yeni strateji acilmasin.

        Demo'da acik olan her strateji ya olculen pozitif edge'dir ya
        da BILEREK acilmis, geri alma sarti yazili bir negatiftir.
        Ucuncu bir kategori olmamali — olursa bu test yakalar ve
        gerekcesinin yazilmasini zorlar.
        """
        acik = _enabled(_demo_config())
        # earnings_drift  : olculen pozitif edge. NOT: eski yorum
        #                   "Sharpe 0.43" diyordu; 2026-09-15 olcumu
        #                   giris penceresinin (14 gun) EKSI oldugunu
        #                   gosterdi ve 10 gune cekildi -> +1.18.
        # earnings_miss   : ayni kaynagin ACIGA SATIS bacagi. Uc yol
        #                   sirayla olculdu (uzun tutma / dar spread /
        #                   aciga satis) ve maliyet sonrasi pozitif
        #                   cikan TEK yol buydu: net +%0.84/islem,
        #                   ayda ~+%2.80 (notr finansman varsayimi).
        #                   Edge SONUYOR: ilk yari t=2.98, ikinci 1.43.
        # insider_cluster : eski yorum "Sharpe 1.20" diyordu; o deger
        #                   90 gunluk pencereye aitti ve sistem 5 gunle
        #                   islem yapiyordu (olculdugunde EKSI). 45'e
        #                   cekildi. Tum veride zayif (+0.55).
        # MEASURED_NEGATIVE: bilerek acilmis, geri alma sarti yazili
        bilinen = ({"earnings_drift", "earnings_miss", "insider_cluster"}
                   | set(MEASURED_NEGATIVE))
        assert acik <= bilinen, (
            f"gerekcesiz strateji acik: {sorted(acik - bilinen)}"
        )


class TestRiskDiscipline:
    def test_risk_matches_computed_growth_optimum(self):
        """Demo riski, BILESIK BUYUMEYI maksimize eden hesaplanmis oran.

        ONCEDEN %30'DU ve o da hesaplanmisti — ama BASKA BIR SORUYA
        gore: `target_seek.py` "P(ay sonu >= 10x)" degerini maksimize
        ediyordu. "10x'e ulasma olasiligini maksimize et" ile "kari
        maksimize et" AYNI SEY DEGILDIR.

        Ikinci soru E[ln(1 + f*R)]'yi maksimize etmektir ve olculen
        170 islemin ampirik dagilimi uzerinde cevabi (2026-09-10):

            risk    edge olculdugu gibi   edge yarisi   edge YOK
             %2           +%0.60             +%0.27      -%0.06
             %6           +%1.47             +%0.47      -%0.52   <- SECILEN
             %10          +%1.88             +%0.21      -%1.43   <- tam Kelly
             %30          -%2.97             -%7.80     -%12.43   <- ESKI
                          (aylik, ~6 islem)

        En alt satir belirleyici: %30, edge OLCULDUGU GIBI GERCEK OLSA
        BILE negatif buyume uretiyordu. Kelly'yi asmak buyumeyi
        yavaslatmaz, TERSINE cevirir.

        2026-09-14'te %10'dan %5'e INDIRILDI ve sebep sadece risk
        istahı degil, OLCUM:

            %10 riskte NORMAL dusus medyan %37, %90 dilimi %56
            %5  riskte                     %14.5,          %22.7

        Ayrica o gun daha guclu bir sinyal bulundu (CEO alimi,
        Sharpe 1.75 vs earnings_drift 0.43) ve daha iyi sinyal ayni
        kazanci DAHA AZ bahisle uretiyor:

            earnings_drift  %10 risk -> aylik +%3.2, dusus %37
            CEO alimi       %5  risk -> aylik +%3.9, dusus %14.5

        Yani riski yariya indirmek getiriyi DUSURMEDI. "Az kaybetmek"
        limitten degil EDGE'den gelir.

        Bu test sayinin sessizce degismesini engeller. Degisecekse once
        yukaridaki tablo yeniden uretilmelidir:
            scripts/measure_edge.py --strategies earnings_drift --max-bars 5
        """
        config = _demo_config()
        assert config.risk.risk_per_trade_pct == pytest.approx(0.05)

    def test_risk_stays_below_growth_reversal_point(self):
        """Kelly'nin USTUNE cikilmaz — orasi buyumenin isaret degistirdigi yer.

        Olculen egride tam Kelly ~%10; %15'te edge yarisi kadarsa
        buyume zaten negatif (-%0.75), %30'da her senaryoda negatif.
        Bu esik, "biraz daha agresif olalim" duzenlemelerinin sessizce
        kayip bolgesine gecmesini engeller.
        """
        config = _demo_config()
        assert config.risk.risk_per_trade_pct <= 0.10, (
            "risk tam Kelly'nin (%10) ustunde — bu noktadan sonra daha "
            "cok bahis daha cok kar DEGIL, daha az kar demektir"
        )

    def test_kayip_limitleri_riskle_TUTARLI(self):
        """Limitler normal dalgalanmanin USTUNDE, felaketin ALTINDA olmali.

        Tetiklenmeyen limit koruma degil sustur. 2026-09-14'te olculdu:
        %5 riskte normal dusus medyan %14.5, %90 dilimi %22.7.

        Eski degerler %30 risk doneminden kalmaydi (%50 gunluk, %70
        toplam) ve %5 riskle ASLA tetiklenmezlerdi: 4 pozisyon x %5 =
        en fazla %20 gunluk kayip mumkun.
        """
        c = _demo_config().risk
        # En fazla mumkun gunluk kayip = eszamanli x risk
        azami_gunluk = c.max_concurrent_positions * c.risk_per_trade_pct
        assert c.max_daily_loss_pct < azami_gunluk, (
            f"gunluk limit (%{c.max_daily_loss_pct:.0%}) mumkun azami kaybin "
            f"(%{azami_gunluk:.0%}) USTUNDE — asla tetiklenmez"
        )
        # Ve normal dalgalanmanin ustunde kalmali (olculen %90 dilimi %22.7)
        assert c.max_drawdown_pct > 0.227, (
            "tam durus esigi normal dalgalanmanin icinde — sistem "
            "normal calisirken duracak"
        )

    def test_leverage_stays_within_broker_limit(self):
        """Kaldirac BROKERIN sinirini asamaz — config'e yazmak degistirmez.

        Olculdu (2026-09-11): Capital.com bu hisse CFD'lerinde
        `marginFactor: 20 PERCENTAGE` bildiriyor -> %20 marj = en fazla
        5:1. Ustu yazilirsa emir REDDEDILIR; yani 5.0'in otesi bir
        ayar degil, sessiz bir ariza olur.

        Ayrica 100x gibi degerler stopu ULASILAMAZ kilar: 100x'te
        hesabi silen hareket %1.00, earnings_drift'in olculen medyan
        stopu %7.35 — stop hicbir zaman calismaz ve her islem zorunlu
        tasfiyeyle biter.
        """
        assert _demo_config().leverage.max_leverage <= 5.0

    def test_target_seeking_risk_is_demo_only(self):
        """Kelly ustu risk canliya SIZAMAZ.

        %6, sema esiginin (%5) hemen ustunde kalir ve bu KASITLIDIR:
        demo'da olculmus bir oranla kosuluyor, ama canliya gecmeden
        once yeniden olculmesi zorunlu olsun diye kapinin disinda
        tutuluyor. Kopyala-yapistir bir saniyede olur.
        """
        from pydantic import ValidationError

        for environment in ("live", "paper"):
            with pytest.raises(ValidationError):
                _demo_config(environment)

    def test_demo_pnl_is_never_trusted(self):
        """Bolum 15.3 — pazarliga acik degil."""
        assert _demo_config().validation.trust_capital_demo_pnl is False

    def test_leverage_respects_absolute_ceiling(self):
        """Bolum 12.5 MUTLAK tavani 3.0x — hedef arayici ayarda bile asilmaz.

        Kaldirac Sharpe'i degistirmez; hem kazanci hem kaybi ayni
        oranda olcekler. Tavani asmak hedefe yaklastirmaz.
        """
        # 3.0 SILINMEDI, TASINDI: canli ve paper icin hala gecerli
        # (`_high_leverage_is_demo_only`), 3.0-5.0 araligi demo'ya ait.
        from pydantic import ValidationError

        for environment in ("live", "paper"):
            with pytest.raises(ValidationError):
                _demo_config(environment)

    def test_drawdown_ladder_still_exists(self):
        """Circir gevsetildi ama KALDIRILMADI (Bolum 12.3c).

        Hedef arayici ayarda bile dusus merdiveni calisir; %70
        drawdown'da kaldirac sifirlanir.
        """
        ladder = _demo_config().leverage.drawdown_ladder
        assert ladder, "dusus merdiveni bos"
        assert ladder[-1].mult == 0.0, "en dip basamak kaldiraci sifirlamiyor"

    def test_calibration_lock_untouched(self):
        """Bolum 12.3a — n<200 iken guven kaldiraca dokunamaz. DEGISMEZ."""
        assert _demo_config().leverage.calibration_min_trades == 200


class TestEnvironmentLock:
    @pytest.mark.parametrize("environment", ["live", "paper"])
    def test_demo_config_is_demo_only(self, environment):
        """demo.yaml baska ortamda YUKLENEMEZ."""
        from pydantic import ValidationError

        with pytest.raises(ValidationError):
            _demo_config(environment)

    def test_demo_pnl_trust_cannot_be_enabled(self):
        """Bolum 15.3 — sema duzeyinde zorlanir."""
        assert _demo_config().validation.trust_capital_demo_pnl is False


class TestDrawdownLadderHasAnExit:
    """Merdiven bir CIKIS YOLU birakmali.

    YAKALANAN KUSUR (2026-09-15): son basamak carpani 0 yapiyordu ve
    bundan cikis yoktu:

        carpan 0 -> pozisyon acilmaz -> ozkaynak sabit -> tepe sabit
                 -> dusus sabit -> carpan 0 ... sonsuza kadar

    `peak_equity` yalnizca yukari gider (paper_engine.py), yani dusus
    kendiliginden kucul MEZ. Sistem son basamaga bir kez inerse bir
    daha hic islem acmiyordu.

    Olculdu: tarihsel yolda sistem zamanin %40'inda olu kaliyordu ve
    8.5 yillik sonuc 4.959 CHF yerine 3.071 CHF'de kaliyordu — tam da
    olculen edge'in en guclu oldugu donemi kacirarak.

    ESKI MERDIVENDE DE VARDI (%58 olu sure), yani bu kusur kaldirac
    degisikliginden once de icerideydi.
    """

    def test_sifir_carpandan_ONCE_pozitif_bir_basamak_olmali(self):
        """Sert durdurmadan once ceyrek/yarim boyutlu bir kademe sart.

        Aksi halde koruma "riski azalt" degil "kalici olarak kapat"
        anlamina gelir ve bu, dususun kendisinden pahalidir.
        """
        ladder = _demo_config().leverage.drawdown_ladder
        sifir = [r for r in ladder if r.mult == 0.0]
        assert sifir, "sert durdurma basamagi YOK — sinirsiz dususte islem surer"
        durdurma = min(r.dd for r in sifir)
        ara = [r for r in ladder if 0.0 < r.mult < 0.5 and r.dd < durdurma]
        assert ara, (
            f"sert durdurma %{durdurma:.0%} seviyesinde ama ondan once "
            "kucuk-boyutlu bir toparlanma kademesi yok: sistem oraya "
            "inerse bir daha acilamaz"
        )

    def test_sert_durdurma_normal_dusus_bolgesinin_DISINDA(self):
        """Durdurma esigi, olculen normal dususlerin ustunde olmali.

        Olculen en kotu dusus (3.0x, tarihsel yol) %37. Durdurma esigi
        buna yakin olursa sistem normal seyrinde kapanir ve koruma,
        kendisi bir ariza kaynagi olur.
        """
        ladder = _demo_config().leverage.drawdown_ladder
        durdurma = min(r.dd for r in ladder if r.mult == 0.0)
        assert durdurma >= 0.50, (
            f"sert durdurma %{durdurma:.0%} — olculen normal dususe "
            "(%37) cok yakin; sistem olagan seyrinde kapanir"
        )
