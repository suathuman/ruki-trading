"""Mutabakat (Bolum 14.3).

Her 60 saniyede:
    yerel_pozisyonlar   == broker_pozisyonlari ?
    yerel_acik_emirler  == broker_acik_emirler ?

Uyusmazlikta sira:
    kritik alarm -> yeni islem durur -> BROKERIN HALI DOGRU
    KABUL EDILIR -> yerel durum duzeltilir -> otomatik duzeltilemezse
    kill switch.

"Bu modul olmadan sistem er ya da gec 'hayalet pozisyon' ile calisir."

Neden broker dogru kabul edilir: para orada. Yerel kayit bir goruslerdir;
brokerin kaydi gercekliktir. Yerel kaydi dogru sanip brokerinkini
duzeltmeye calismak, olmayan bir pozisyonu kapatmaya calismak demektir.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import Enum

from src.core.types import Direction
from src.execution.broker_base import Broker, BrokerError, BrokerPosition
from src.risk.killswitch import KillSwitch
from src.utils.timeutils import now_utc

log = logging.getLogger(__name__)

# Boyut karsilastirmasinda kayan nokta toleransi.
SIZE_TOLERANCE = 1e-6


class DiscrepancyKind(str, Enum):
    GHOST_POSITION = "ghost_position"        # brokerda var, yerelde yok
    MISSING_POSITION = "missing_position"    # yerelde var, brokerda yok
    SIZE_MISMATCH = "size_mismatch"
    DIRECTION_MISMATCH = "direction_mismatch"
    MISSING_STOP = "missing_stop"            # brokerda stop'suz pozisyon
    ORPHAN_ORDER = "orphan_order"


@dataclass(frozen=True)
class Discrepancy:
    kind: DiscrepancyKind
    identifier: str
    local: str | None
    broker: str | None
    message: str
    auto_correctable: bool

    def __str__(self) -> str:
        return f"[{self.kind.value}] {self.message}"


@dataclass
class LocalPosition:
    """Yerel pozisyon kaydinin mutabakata giren yuzu."""

    broker_deal_id: str | None
    ticker: str
    epic: str
    direction: Direction
    size: float
    entry_price: float
    stop_price: float | None


@dataclass
class ReconcileReport:
    discrepancies: list[Discrepancy] = field(default_factory=list)
    broker_positions: int = 0
    local_positions: int = 0
    corrected: list[str] = field(default_factory=list)
    kill_switch_triggered: bool = False
    error: str | None = None
    unrealized_by_deal: dict[str, float] | None = None
    """deal_id -> brokerin bildirdigi acik PnL (hesap birimi). None = broker
    okunamadi (bilinmiyor); {} = okundu, bildirilen yok."""

    @property
    def is_clean(self) -> bool:
        return not self.discrepancies and self.error is None

    @property
    def requires_manual(self) -> bool:
        return any(not d.auto_correctable for d in self.discrepancies)

    def summary(self) -> str:
        if self.error:
            return f"mutabakat basarisiz: {self.error}"
        if self.is_clean:
            return f"mutabakat temiz ({self.broker_positions} pozisyon)"
        lines = [f"MUTABAKAT UYUSMAZLIGI ({len(self.discrepancies)} adet):"]
        lines += [f"  - {d}" for d in self.discrepancies]
        if self.corrected:
            lines.append(f"  otomatik duzeltilen: {', '.join(self.corrected)}")
        return "\n".join(lines)


class Reconciler:
    """Yerel durumu brokerin haliyle esitler."""

    def __init__(
        self,
        broker: Broker,
        kill_switch: KillSwitch,
        on_alert: Callable[[str], None] | None = None,
    ) -> None:
        self.broker = broker
        self.kill = kill_switch
        self._on_alert = on_alert
        self.trading_halted = False

    def reconcile(
        self,
        local_positions: list[LocalPosition],
        apply_corrections: Callable[[list[Discrepancy], list[BrokerPosition]], list[str]] | None = None,
    ) -> ReconcileReport:
        """Tek bir mutabakat turu."""
        try:
            broker_positions = self.broker.get_positions()
        except BrokerError as exc:
            report = ReconcileReport(error=str(exc))
            self._alert(f"mutabakat icin broker okunamadi: {exc}")
            self.kill.on_reconcile_mismatch(f"broker okunamadi: {exc}")
            report.kill_switch_triggered = True
            return report

        discrepancies = self._compare(local_positions, broker_positions)
        report = ReconcileReport(
            discrepancies=discrepancies,
            broker_positions=len(broker_positions),
            local_positions=len(local_positions),
        )
        report.unrealized_by_deal = {
            p.broker_deal_id: float(u)
            for p in broker_positions
            if (u := getattr(p, "unrealized_pnl", None)) is not None
        }

        if not discrepancies:
            # --- KENDILIGINDEN DUZELEN UYUSMAZLIK, KENDILIGINDEN ACILIR ---
            #
            # YAKALANAN GERCEK ARIZA (2026-09-09 ve 2026-09-10):
            # Capital.com emri "pending" donup SONRADAN doluyor. Arada
            # bir mutabakat turu gecerse pozisyon brokerde vardir,
            # yerelde yoktur -> `ghost_position`. Zincir suydu:
            #
            #   1. emir gec dolar -> mutabakat ghost_position gorur
            #   2. kill.pause() -> YENI POZISYON YOK
            #   3. bir sonraki turda `adopt_position` hayaleti
            #      sahiplenir -> uyusmazlik ORTADAN KALKAR
            #   4. ama pause'u kimse kaldirmaz
            #
            # `clear_halt` MANUEL ve orkestrator onu hic cagirmiyordu.
            # Sonuc: GECICI ve KENDI KENDINI DUZELTEN bir uyusmazlik,
            # KALICI bir durus uretiyordu. Olculdu — 9 Eylul 18:51'den
            # 10 Eylul 20:54'e kadar 2.875 kez "RED [paused]"; sistem
            # bir gun boyunca tek pozisyon acamadi ve hicbir hata
            # vermedi.
            #
            # Bu, bu projenin kendi notlarinda tekrar tekrar yazdigi en
            # pahali ariza turudur: sistem BOZUK DEGILDIR, yalnizca
            # DURUR ve kimse fark etmezse gunlerce durur. Ustelik tam
            # da buna karsi korumasi gereken bilesende olur.
            #
            # KILL SWITCH'I EZMEZ: duzeltilemeyen bir uyusmazlik zaten
            # kill switch'i devreye sokar ve `KillSwitch.resume()`
            # devredeyken CALISMAZ (bkz. killswitch.py). Yani burasi
            # yalnizca gecici uyusmazligin biraktigi pause'u kaldirir,
            # gercek bir arizayi ortmez.
            if self.trading_halted:
                self.trading_halted = False
                self.kill.resume()
                log.warning(
                    "mutabakat temiz — onceki uyusmazlik kendiliginden duzeldi, "
                    "islem durdurmasi kaldirildi"
                )
                # BILGI olarak gonderilir, KRITIK olarak DEGIL.
                #
                # `_alert` her seyi CRITICAL yazar ve kritik alarmlar
                # bu projede INSAN ONAYI bekler (alerts.py: "zaman
                # gecmesi bir alarmi cozmez"). Iyi haberi o kuyruga
                # koymak, kuyrugun isini bozar: onay bekleyen liste
                # dolunca gercek bir alarm icinde kaybolur.
                #
                # Olculdu (2026-09-11): bu satir yuzunden "sistem
                # duzeldi" mesaji onaylanmamis kritik alarm sayisini
                # 3'ten 4'e cikardi ve ucus oncesi kontrolu dusurdu.
                self._notify_info(
                    "Mutabakat tekrar temiz: gecici uyusmazlik giderildi, "
                    "yeni pozisyonlar acildi."
                )
            return report

        # 1) Kritik alarm
        self._alert(report.summary())
        # 2) Yeni islem durur
        self.trading_halted = True
        self.kill.pause()

        # 3) Otomatik duzeltme (broker dogru kabul edilir)
        if apply_corrections is not None:
            auto = [d for d in discrepancies if d.auto_correctable]
            if auto:
                report.corrected = apply_corrections(auto, broker_positions)

        # 4) Duzeltilemeyen kaldiysa kill switch
        if report.requires_manual:
            detail = "; ".join(str(d) for d in discrepancies if not d.auto_correctable)
            self.kill.on_reconcile_mismatch(detail)
            report.kill_switch_triggered = True

        return report

    def _compare(
        self, local: list[LocalPosition], broker: list[BrokerPosition]
    ) -> list[Discrepancy]:
        out: list[Discrepancy] = []
        by_id = {p.broker_deal_id: p for p in broker if p.broker_deal_id}
        local_by_id = {p.broker_deal_id: p for p in local if p.broker_deal_id}

        # Brokerda var, yerelde yok = HAYALET POZISYON.
        for deal_id, bpos in by_id.items():
            if deal_id in local_by_id:
                continue
            out.append(Discrepancy(
                DiscrepancyKind.GHOST_POSITION, deal_id, None,
                f"{bpos.ticker} {bpos.direction.value} {bpos.size}",
                f"brokerda kayitli olmayan pozisyon: {bpos.ticker} {bpos.direction.value} "
                f"{bpos.size} @ {bpos.entry_price} (deal {deal_id})",
                auto_correctable=True,  # yerele eklenebilir
            ))

        # Yerelde var, brokerda yok.
        for deal_id, lpos in local_by_id.items():
            if deal_id in by_id:
                continue
            out.append(Discrepancy(
                DiscrepancyKind.MISSING_POSITION, deal_id,
                f"{lpos.ticker} {lpos.direction.value} {lpos.size}", None,
                f"yerelde acik gorunen pozisyon brokerda YOK: {lpos.ticker} (deal {deal_id}) — "
                "muhtemelen stop/hedef tetiklendi",
                auto_correctable=True,  # yerelde kapatilabilir
            ))

        # Ikisinde de var: boyut / yon / stop kontrolu.
        for deal_id in set(by_id) & set(local_by_id):
            bpos, lpos = by_id[deal_id], local_by_id[deal_id]
            if abs(bpos.size - lpos.size) > SIZE_TOLERANCE:
                out.append(Discrepancy(
                    DiscrepancyKind.SIZE_MISMATCH, deal_id, str(lpos.size), str(bpos.size),
                    f"{bpos.ticker} boyut uyusmuyor: yerel {lpos.size} vs broker {bpos.size} "
                    "(kismi dolum veya kismi kapanma)",
                    auto_correctable=True,
                ))
            if bpos.direction is not lpos.direction:
                # Yon uyusmazligi ASLA otomatik duzeltilmez: ters pozisyon,
                # sistemin durumu hakkinda temelden yanildigi anlamina gelir.
                out.append(Discrepancy(
                    DiscrepancyKind.DIRECTION_MISMATCH, deal_id,
                    lpos.direction.value, bpos.direction.value,
                    f"{bpos.ticker} YON UYUSMAZLIGI: yerel {lpos.direction.value} vs "
                    f"broker {bpos.direction.value} — otomatik duzeltilmez",
                    auto_correctable=False,
                ))
            if not bpos.has_stop:
                # Bolum 24: her pozisyonun broker tarafinda stop'u var.
                out.append(Discrepancy(
                    DiscrepancyKind.MISSING_STOP, deal_id, str(lpos.stop_price), "yok",
                    f"{bpos.ticker} brokerda STOP'SUZ — korumasiz pozisyon, otomatik duzeltilmez",
                    auto_correctable=False,
                ))

        return out

    def _notify_info(self, message: str) -> None:
        """Bilgi duzeyinde haber — onay kuyruguna DUSMEZ.

        Bu sinifin tek disari kanali (`_on_alert`) KRITIK alarm
        defterine gider ve orasi insan onayi bekleyen bir kuyruktur.
        Iyi haber oraya yazilmaz; log yeterlidir. Durumu merak eden
        `ruki status`a bakar.
        """
        log.info(message)

    def _alert(self, message: str) -> None:
        log.critical(message)
        if self._on_alert:
            try:
                self._on_alert(message)
            except Exception:  # noqa: BLE001 — alarm hatasi mutabakati bozmaz
                log.exception("mutabakat alarmi gonderilemedi")

    def clear_halt(self, operator_note: str) -> None:
        """Uyusmazlik giderildikten sonra islemi tekrar acar. MANUEL."""
        if not operator_note.strip():
            raise ValueError("islem durdurmayi kaldirmak icin operator notu zorunlu")
        log.warning("mutabakat durdurmasi kaldirildi: %s", operator_note)
        self.trading_halted = False
        self.kill.resume()
