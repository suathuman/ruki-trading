"""Kendiliginden duzelen uyusmazlik, kendiliginden acilir.

YAKALANAN GERCEK ARIZA (2026-09-09 ve tekrar 2026-09-10):
  Capital.com emri "pending" donup SONRADAN doluyor. Arada bir
  mutabakat turu gecerse pozisyon brokerde vardir, yerelde yoktur —
  `ghost_position`. Zincir suydu:

      1. emir gec dolar        -> mutabakat ghost_position gorur
      2. kill.pause()          -> YENI POZISYON YOK
      3. sonraki turda adopt   -> uyusmazlik ORTADAN KALKAR
      4. pause'u KIMSE KALDIRMAZ

  `Reconciler.clear_halt` MANUEL bir metottur ve orkestrator onu hic
  cagirmiyordu. Sonuc: GECICI ve KENDI KENDINI DUZELTEN bir uyusmazlik,
  KALICI bir durus uretiyordu.

  OLCULDU: 9 Eylul 18:51'den 10 Eylul 20:54'e kadar loglarda 2.875 kez
  "RED [paused]". Sistem bir gun boyunca tek pozisyon acamadi, hicbir
  hata vermedi ve saglikli gorundu. Kullaniciya yansimasi: "2 alim
  yapmis, ikisi de zararda."

  Ustelik bu, tam da bu arizaya karsi koruma yazan bilesenin kendi
  icinde oldu.

KURAL: mutabakat tekrar TEMIZ donduyse, gecici uyusmazligin biraktigi
duraklama kalkar. Kill switch bundan ETKILENMEZ — duzeltilemeyen bir
uyusmazlik zaten kill switch'i devreye sokar ve `KillSwitch.resume()`
devredeyken calismaz.
"""

from __future__ import annotations

from src.core.types import Direction
from src.execution.reconciler import LocalPosition, Reconciler
from src.risk.killswitch import KillSwitch


class _BrokerPos:
    def __init__(self, ticker="TJX", deal="deal-9", size=38.2, entry=126.35, stop=120.0):  # noqa: ANN001
        self.ticker = ticker
        self.epic = ticker
        self.size = size
        self.entry_price = entry
        self.stop_price = stop
        self.take_profit = entry * 1.1
        self.broker_deal_id = deal
        self.direction = Direction.LONG

    @property
    def has_stop(self) -> bool:
        return self.stop_price is not None and self.stop_price > 0


class _Broker:
    """Brokerdeki pozisyonlari test icinde degistirilebilir tutar."""

    name = "test"

    def __init__(self, positions):  # noqa: ANN001
        self.positions = positions

    def get_positions(self):  # noqa: ANN201
        return self.positions


def _local(bpos) -> LocalPosition:  # noqa: ANN001
    return LocalPosition(
        broker_deal_id=bpos.broker_deal_id,
        ticker=bpos.ticker,
        epic=bpos.epic,
        direction=bpos.direction,
        size=bpos.size,
        entry_price=bpos.entry_price,
        stop_price=bpos.stop_price,
    )


def test_hayalet_pozisyon_duraklatir():
    """Once arizanin kendisi: gec dolan emir islemi durdurur."""
    bpos = _BrokerPos()
    kill = KillSwitch()
    rec = Reconciler(_Broker([bpos]), kill)

    report = rec.reconcile(local_positions=[])  # yerelde HENUZ yok

    assert not report.is_clean
    assert kill.is_paused, "hayalet pozisyon islemi durdurmadi"


def test_hayalet_sahiplenilince_duraklama_kalkar():
    """ASIL DUZELTME: uyusmazlik giderilince pause KENDILIGINDEN kalkar."""
    bpos = _BrokerPos()
    kill = KillSwitch()
    rec = Reconciler(_Broker([bpos]), kill)

    rec.reconcile(local_positions=[])
    assert kill.is_paused

    # Bir sonraki tur: pozisyon sahiplenildi, yerel durum brokerla ayni.
    report = rec.reconcile(local_positions=[_local(bpos)])

    assert report.is_clean
    assert not kill.is_paused, (
        "uyusmazlik giderildi ama duraklama surdu — gecici bir ariza "
        "kalici bir durusa donusuyor"
    )
    assert not rec.trading_halted


def test_temiz_mutabakat_bos_yere_alarm_uretmez():
    """Hic duraklamamis bir sistemde temiz tur sessizdir."""
    bpos = _BrokerPos()
    kill = KillSwitch()
    alerts: list[str] = []
    rec = Reconciler(_Broker([bpos]), kill, on_alert=alerts.append)

    report = rec.reconcile(local_positions=[_local(bpos)])

    assert report.is_clean
    assert not alerts, "temiz mutabakat gereksiz alarm uretti"


def test_otomatik_acilma_KRITIK_alarm_uretmez():
    """Iyi haber, onay bekleyen kuyruga DUSMEZ.

    YAKALANAN KUSUR (2026-09-11): otomatik acilma mesaji `_alert` ile
    gonderiliyordu ve o her seyi CRITICAL yazar. Kritik alarmlar bu
    projede INSAN ONAYI bekler (alerts.py: "zaman gecmesi bir alarmi
    cozmez"), yani "sistem duzeldi" haberi onay kuyrugunu dolduruyordu.

    Olculdu: bu satir onaylanmamis kritik alarm sayisini 3'ten 4'e
    cikardi ve ucus oncesi kontrolu dusurdu. Haftada birkac kez bagiran
    bir kuyruk, operatoru gormezden gelmeye egitir ve GERCEK bir alarm
    da orada kaybolur.
    """
    bpos = _BrokerPos()
    kill = KillSwitch()
    broker = _Broker([bpos])
    alerts: list[str] = []
    rec = Reconciler(broker, kill, on_alert=alerts.append)

    rec.reconcile(local_positions=[])          # hayalet -> kritik alarm (dogru)
    kritik_sonrasi = len(alerts)
    assert kritik_sonrasi == 1, "uyusmazlik kritik alarm uretmedi"

    rec.reconcile(local_positions=[_local(bpos)])   # duzeldi -> acilma
    assert not kill.is_paused

    assert len(alerts) == kritik_sonrasi, (
        "otomatik acilma kritik alarm kuyruguna yazdi — iyi haber "
        "insan onayi bekleyen listeye dusmemeli"
    )


def test_kill_switch_devredeyken_duraklama_KALKMAZ():
    """Otomatik acilma, gercek bir arizayi ORTMEZ.

    Duzeltilemeyen uyusmazlik kill switch'i devreye sokar. Sonraki tur
    temiz gelse bile sistem acilmamalidir — kill switch yalnizca
    operator notuyla, elle sifirlanir.
    """
    bpos = _BrokerPos()
    kill = KillSwitch()
    rec = Reconciler(_Broker([bpos]), kill)

    # Brokerda STOP'SUZ pozisyon: duzeltilemez -> kill switch.
    bpos.stop_price = None
    report = rec.reconcile(local_positions=[_local(bpos)])
    assert report.kill_switch_triggered
    assert kill.is_engaged

    # Ariza "duzelmis" gorunse bile kill switch acilmaz.
    bpos.stop_price = 120.0
    rec.reconcile(local_positions=[_local(bpos)])

    assert kill.is_engaged, "kill switch otomatik acildi — bu bir guvenlik ihlali"
    assert kill.blocks_new_positions


# ── Bracket dolumu: yerel defter brokera uydurulur ───────────────────
#
# YAKALANAN UCUNCU KUSUR (2026-09-11):
#   `Reconciler` uyusmazliklari `auto_correctable=True` diye
#   isaretliyordu ama orkestrator `apply_corrections` fonksiyonunu HIC
#   gecirmiyordu — yani isaret hicbir sey ifade etmiyordu.
#
#   Sonucu GARANTI bir kilitlenmeydi: her pozisyonun brokerda bracket'i
#   var. Stop veya hedef doldugunda pozisyon brokerda kapanir, yerelde
#   ACIK kalir -> `missing_position`. Duzeltme calismadigi icin
#   uyusmazlik her turda tekrar gorulur, `kill.pause()` her turda
#   yeniden cagrilir ve sistem BIR DAHA HIC pozisyon acamaz.
#
#   Yani ILK STOP/HEDEF DOLUMU sistemi kalici olarak durduruyordu —
#   9 Eylul kilidinin ayni ailesinden ikinci bir kapi.

def test_brokerda_kapanan_pozisyon_yerelde_de_kapanir():
    """`missing_position` duzeltilir ve mutabakat temizlenir."""
    bpos = _BrokerPos()
    kill = KillSwitch()
    broker = _Broker([bpos])
    rec = Reconciler(broker, kill)

    yerel = [_local(bpos)]
    kapatilanlar: list[str] = []

    def duzelt(discrepancies, broker_positions):  # noqa: ANN001
        # Orkestratorun yaptigi sey: yerel defteri brokera uydur.
        for d in discrepancies:
            if d.kind.value == "missing_position":
                yerel.clear()
                kapatilanlar.append(d.identifier)
        return [f"{i} yerelde kapatildi" for i in kapatilanlar]

    # Bracket doldu: broker artik pozisyonu bildirmiyor.
    broker.positions = []
    report = rec.reconcile(local_positions=yerel, apply_corrections=duzelt)

    assert not report.is_clean
    assert report.corrected, "otomatik duzeltme calismadi"
    assert kapatilanlar == [bpos.broker_deal_id]
    assert kill.is_paused, "duzeltme turunda duraklama beklenir"

    # SONRAKI TUR: artik iki taraf da bos -> temiz -> duraklama kalkar.
    report2 = rec.reconcile(local_positions=yerel, apply_corrections=duzelt)
    assert report2.is_clean
    assert not kill.is_paused, (
        "bracket dolumu duzeltildi ama sistem duraklamis kaldi — "
        "ilk stop/hedef sistemi kalici olarak durduruyor"
    )


def test_duzeltme_baglanmazsa_kilit_SURER():
    """Regresyon koruması: `apply_corrections` verilmezse kilit kalicidir.

    Bu test arizanin KENDISINI belgeler. Orkestrator bu fonksiyonu
    gecirmeyi birakirsa, asagidaki dongu geri gelir.
    """
    bpos = _BrokerPos()
    kill = KillSwitch()
    broker = _Broker([])          # bracket dolmus
    rec = Reconciler(broker, kill)
    yerel = [_local(bpos)]        # yerel defter hala acik saniyor

    for _ in range(3):
        report = rec.reconcile(local_positions=yerel)  # duzeltme YOK
        assert not report.is_clean

    assert kill.is_paused, "duzeltilmeyen uyusmazlik duraklamayi surdurmeli"
