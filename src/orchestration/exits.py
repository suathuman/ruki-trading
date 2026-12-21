"""Cikis metotlari (tasima: davranis degisikligi yok)."""

from __future__ import annotations

import logging
from datetime import datetime

from src.execution.broker_base import OrderStatus
from src.monitoring.metrics import REGISTRY
from src.orchestration.constants import (
    _TIME_EXIT_REALERT_SECONDS,
    _TIME_EXIT_RETRY_SECONDS,
)

log = logging.getLogger("ruki")


class ExitsMixin:
    """Cikis metotlari (tasima: davranis degisikligi yok)."""

    def _close_expired_positions(self, now: datetime) -> None:
        """Tutma penceresi dolan pozisyonlari kapatir (Bolum 9.3).

        Backtest motoruyla AYNI kural: sinyalin kendi
        `max_holding_days` degeri gecerlidir; sinyal bir sey
        soylemiyorsa pozisyona DOKUNULMAZ.

        Neden "soylemiyorsa dokunulmaz": kurtarilmis pozisyonlarin
        (`_recovery_signal`) `max_holding_days` degeri BOS birakilir,
        cunku o pozisyonun hangi tezle acildigi bilinmiyor. Bilmedigimiz
        bir tez icin uydurma bir sure koymak, pozisyonu keyfi bir anda
        kapatmak olur.
        """
        for ticker in list(self._time_exit_failed):
            if ticker not in self.paper.state.positions:
                del self._time_exit_failed[ticker]
                self._time_exit_alerted.pop(ticker, None)
        for ticker, position in list(self.paper.state.positions.items()):
            signal = getattr(position, "signal", None)
            limit = getattr(signal, "max_holding_days", None) if signal else None
            if limit is None or limit <= 0:
                continue

            entry_ts = getattr(position, "entry_ts", None)
            if entry_ts is None:
                continue

            held_days = (now - entry_ts).total_seconds() / 86400
            if held_days < float(limit):
                continue

            son = self._time_exit_failed.get(ticker)
            # Negatif fark = saat geri adim atti; o durumda bastirma, hemen dene.
            if son is not None and 0 <= (now - son).total_seconds() < _TIME_EXIT_RETRY_SECONDS:
                continue

            try:
                record = self.paper.close_position(ticker, reason="time")
            except Exception as exc:  # noqa: BLE001 — bir cikis tum dongu dusurmez
                self._time_exit_failed[ticker] = now
                son_alarm = self._time_exit_alerted.get(ticker)
                # Alarm ilk hatada, sonra hata surdukce en fazla 6 saatte bir; arasi loga.
                if son_alarm is None or not (
                    0 <= (now - son_alarm).total_seconds() < _TIME_EXIT_REALERT_SECONDS
                ):
                    self._time_exit_alerted[ticker] = now
                    self.notifier.critical(
                        f"{ticker} sure bazli cikisi basarisiz: {exc}",
                        source="time_exit",
                    )
                else:
                    log.warning("%s sure cikisi hala basarisiz: %s", ticker, exc)
                continue
            self._time_exit_failed.pop(ticker, None)
            self._time_exit_alerted.pop(ticker, None)

            if record is None:
                continue

            REGISTRY.increment("time_exits")
            log.info(
                "SURE CIKISI %s — %.1f gun tutuldu (limit %.1f), PnL %+.2f $",
                ticker, held_days, float(limit), record.pnl_usd,
            )

    def _maintain_trailing_stops(self, now: datetime) -> None:
        """Acik pozisyonlarin stoplarini ATR takibine gore ilerletir.

        UC KURAL:
          1. Stop ASLA geri cekilmez. Geri cekilebilen bir "takip"
             stop, kayip buyudukce riski genisletmektir.
          2. Yerel durum ancak broker ONAYLADIKTAN sonra guncellenir.
             Tersi, gerceklesmemis bir korumaya guvenmek olurdu.
          3. Basarisizlik SESSIZ GECILMEZ; alarm defterine duser.
        """
        positions = list(self.paper.state.positions.items())
        if not positions:
            return

        for ticker, position in positions:
            signal = getattr(position, "signal", None)
            if signal is None or getattr(signal, "trail_atr", None) is None:
                continue

            context = self._build_context(ticker, now)
            if context is None:
                continue

            atr = float(context.decision.get("atr_14") or 0.0)
            price = float(context.reference_price or 0.0)
            if atr <= 0 or price <= 0:
                continue

            new_stop = self._trailed_stop(position, signal, price, atr)
            if new_stop is None:
                continue

            # Daha once REDDEDILEN degere yeterince yakinsa deneme.
            # Esik ATR'nin %10'u: fiyat gercekten hareket ettiginde
            # yeni stop bundan fazla ilerler ve deneme kendiliginden
            # yeniden yapilir.
            son_red = self._rejected_stops.get(ticker)
            if son_red is not None and abs(new_stop - son_red) < atr * 0.10:
                continue

            deal_id = getattr(position, "broker_deal_id", None)
            if not deal_id:
                # Broker tarafinda kimlik yoksa guncelleme yapilamaz;
                # yerel stopu tek basina ilerletmek, var olmayan bir
                # korumaya guvenmektir.
                continue

            try:
                accepted = self.broker.update_stop(deal_id, new_stop)
            except Exception as exc:  # noqa: BLE001
                self.notifier.critical(
                    f"{ticker} takip stopu guncellenemedi: {exc}",
                    source="trailing",
                )
                continue

            if accepted:
                self._rejected_stops.pop(ticker, None)
                # ALAN ADI `stop`, `stop_price` DEGIL.
                #
                # `Signal.stop_price` ile `PaperPosition.stop` farkli
                # adlar tasiyor ve burasi yanlisini kullaniyordu. Kod
                # BUGUNE KADAR HIC CALISMADI: earnings_drift
                # `trail_atr` tanimlamaz, o yuzden dongu her seferinde
                # `continue` ediyordu. trend_breakout ilk pozisyonunu
                # acinca (2026-09-14 17:16) yol ilk kez yurudu,
                # AttributeError firlatti ve KILL SWITCH'i tetikledi —
                # yani tek bir yanlis alan adi tum sistemi durdurdu.
                position.stop = new_stop
                if self.position_store is not None:
                    self.position_store.save(
                        position, self.instruments.epic_for(ticker),
                    )
                REGISTRY.increment("trailing_stop_updates")
            else:
                # ─── REDDEDILEN DEGER HATIRLANIR ──────────────────
                #
                # Broker'in "hayir"i bir cevaptir; ayni degeri her
                # tikte yeniden sormak onu cevap saymamaktir.
                #
                # Olculdu (2026-09-14 17:25): ESTC icin istenen stop
                # 84.6987, giris 84.58 — girisin %0.14 ustunde. Broker
                # minimum stop mesafesi kuraliyla reddetti ve sistem
                # ayni degeri 5 saniyede bir yeniden denedi: dakikada
                # 12 bosuna broker cagrisi ve ayni uyari tekrar tekrar.
                #
                # Artik reddedilen deger kaydedilir ve stop ANLAMLI
                # olcude ilerlemeden tekrar denenmez. Fiyat gercekten
                # hareket ettiginde yeni deger zaten farkli olur ve
                # deneme kendiliginden yeniden yapilir.
                self._rejected_stops[ticker] = new_stop
                self.notifier.warning(
                    f"{ticker} takip stopunu broker reddetti "
                    f"(istenen {new_stop:.4f}) — pozisyon ESKI stopla duruyor. "
                    f"Stop anlamli olcude ilerlemeden tekrar denenmeyecek.",
                    source="trailing",
                )

    def _flatten(self) -> str:
        results = self.orders.flatten_all()
        for ticker in list(self.paper.state.positions):
            try:
                self.paper.close_position(ticker, "manual")
            except Exception:  # noqa: BLE001 — brokerda acik kalan pozisyon tum akisi dusurmez
                log.exception("%s flatten sonrasi yerel kapanis basarisiz", ticker)
        kapanan = sum(1 for r in results if r.status is OrderStatus.FILLED)
        msg = f"{kapanan} pozisyon piyasa emriyle kapatildi."
        if kapanan < len(results):
            msg += f" {len(results) - kapanan} pozisyon kapatilamadi/dogrulanamadi — brokeri kontrol et."
        return msg

    def _on_kill(self, event) -> None:  # noqa: ANN001
        """Kill switch tetiklendiginde Bolum 11.7'nin sirasi uygulanir."""
        self.notifier.critical(f"KILL SWITCH: {event}")
        try:
            for order in self.broker.get_working_orders():
                self.broker.cancel_order(order.broker_order_id)
            basarisiz = []
            for position in self.broker.get_positions():
                result = self.broker.close_position(position.broker_deal_id)
                if getattr(result, "status", None) is not OrderStatus.FILLED:
                    basarisiz.append(
                        f"{position.ticker}: {getattr(result, 'reject_reason', None) or 'dolmadi'}"
                    )
            if basarisiz:
                self.notifier.critical(
                    "kill switch: kapatilamayan pozisyon(lar) — brokeri MANUEL kontrol et: "
                    + "; ".join(basarisiz)
                )
        except Exception:  # noqa: BLE001
            log.exception("kill switch temizligi kismen basarisiz — MANUEL KONTROL GEREKLI")
            self.notifier.critical(
                "kill switch temizligi basarisiz — brokeri MANUEL kontrol et"
            )
