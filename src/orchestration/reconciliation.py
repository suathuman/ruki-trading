"""Mutabakat ve dolum fiyatlama yardimcilari (tasima: davranis degisikligi yok)."""

from __future__ import annotations

import logging

from src.execution.fx_bridge import FxBridge
from src.monitoring.metrics import REGISTRY

log = logging.getLogger("ruki")


class ReconciliationMixin:
    """Mutabakat ve dolum fiyatlama yardimcilari (tasima: davranis degisikligi yok)."""

    def _refresh_account_currency(self) -> None:
        """Hesap para birimini brokerden ogrenir ve kur koprusune bildirir.

        Baslangicta USD varsayiliyor. Demo hesabi CHF cikti; varsayimi
        duzeltmeden calismak, tum pozisyon boyutlarini kur farki kadar
        yanlis hesaplardi.

        Bir kez basarili olduktan sonra tekrar sorulmaz — hesap para
        birimi degismez.
        """
        if getattr(self, "_currency_known", False):
            return
        try:
            account = self.broker.get_account()
        except Exception as exc:  # noqa: BLE001
            log.debug("hesap para birimi okunamadi: %s", exc)
            return

        currency = (getattr(account, "currency", None) or "").upper()
        if not currency:
            return

        if currency != self.fx.account_currency:
            log.info(
                "hesap para birimi: %s (varsayilan %s degistirildi)",
                currency, self.fx.account_currency,
            )
            self.notifier.send(
                f"Hesap para birimi {currency}. Enstrumanlar farkli para "
                f"biriminde ise pozisyon boyutu kurla cevrilir.",
                source="fx",
            )
        self.fx = FxBridge(account_currency=currency)
        self._currency_known = True

    def _classify_closed_trade(self, position, record) -> None:  # noqa: ANN001
        """Kapanan her islemi SINIFLANDIRIR ve deftere yazar.

        KULLANICI TALEBI: "her alim satimdan sonra kendine analiz
        yapsin — neyi iyi yapti, neden hata yapti, sonra kendini
        gelistirsin."

        Ilk ikisi burada yapilir. UCUNCUSU KASITLI OLARAK YAPILMAZ.

        ─── NEDEN TEK ISLEMDEN PARAMETRE DEGISMEZ ────────────────────

        Bolum 17.6: "Ruki'nin kendi islemlerinden cikardigi ders,
        YouTube'dan cikardigi ders kadar supheyle karsilanir."

        Config `single_trade_influence: 0` diyor ve bu bir ihtiyat
        degil, ARITMETIK: olculen kazanma orani %51.2. Yani her iki
        islemden biri zaten kaybediyor. Tek bir kaybi "hata" sayip
        ayar degistirmek, gurultuye gore ayar degistirmektir — ve
        gurultu her seferinde baska yone isaret eder.

        Degisiklik kapisi 30 kapanmis islem (`min_cases_for_param_change`)
        ve o kapiyi `reflect` acar, orkestrator degil.

        ─── O HALDE BURADA NE OLUYOR ─────────────────────────────────

        Her islem A-E arasinda siniflandirilir ve gerekcesi deftere
        yazilir:
            A strateji mantigi  B rejim  C yurutme
            D boyutlandirma     E dogru karar kotu sonuc
        Siniflandirma BIRIKIR; 30 islem dolunca `reflect` oruntuyu
        arar. Tek islem bir veri noktasidir, bir ders degil.

        A kategorisi tek islemle ATANMAZ (taxonomy.py) — strateji
        mantigi hakkinda tek islemden cikarim yapmak tam olarak
        yasaklanan seydir.
        """
        if self.trade_store is None:
            return
        try:
            from src.reflect.taxonomy import ClassificationInputs, classify

            size_info = getattr(getattr(position, "risk_decision", None), "size", None)
            siniflandirma = classify(ClassificationInputs(
                trade=record,
                realized_slippage_usd=abs(position.entry_slippage * position.size),
                modeled_slippage_usd=float(position.spread_cost or 0.0),
                was_partial_fill=bool(getattr(position, "is_partial", False)),
                regime_at_entry=position.signal.regime.value,
                strategy_active_regimes={
                    r.value for st in self.strategies
                    if st.name == position.signal.strategy
                    for r in st.active_regimes()
                },
                risk_pct_used=(
                    float(getattr(size_info, "risk_account", 0.0) or 0.0)
                    / self.paper.state.equity
                    if self.paper.state.equity > 0 else 0.0
                ),
                risk_pct_limit=self.config.risk.risk_per_trade_pct,
            ))
            self.trade_store.record_classification(
                position.broker_deal_id, position.signal.ticker, siniflandirma,
            )
            log.info(
                "ISLEM ANALIZI %s: %s — %s",
                position.signal.ticker, siniflandirma.category.value,
                siniflandirma.rationale[:120],
            )
        except Exception as exc:  # noqa: BLE001 — analiz hatasi islemi bozmaz
            log.warning("%s islem analizi yapilamadi: %s", position.signal.ticker, exc)

    def _apply_reconcile_corrections(self, discrepancies, broker_positions) -> list[str]:  # noqa: ANN001
        """Otomatik duzeltilebilir uyusmazliklari giderir.

        TEK DOGRU KAYNAK BROKERDIR (Bolum 20.3): yerel defter ona
        uydurulur, tersi degil. Bu yuzden burasi brokere HICBIR emir
        gondermez — yalnizca yerel kaydi gerceklige esitler.

        Yalnizca `auto_correctable` isaretli olanlar islenir. Yon
        uyusmazligi ve stop'suz pozisyon kasten disaridadir: onlar
        sistemin durumu hakkinda temelden yanildigi anlamina gelir ve
        kill switch'e gider.
        """
        from src.execution.reconciler import DiscrepancyKind

        applied: list[str] = []
        local_by_deal = {
            p.broker_deal_id: (ticker, p)
            for ticker, p in self.paper.state.positions.items()
            if p.broker_deal_id
        }
        broker_by_deal = {p.broker_deal_id: p for p in broker_positions if p.broker_deal_id}

        for d in discrepancies:
            if not d.auto_correctable:
                continue
            entry = local_by_deal.get(d.identifier)
            if entry is None:
                continue
            ticker, position = entry

            if d.kind is DiscrepancyKind.MISSING_POSITION:
                # Brokerda yok -> bracket dolmus. Yerel defteri kapat,
                # brokere DOKUNMA (skip_broker): var olmayan bir deal'i
                # kapatmaya calismak en iyi ihtimalle hata doner.
                #
                # CIKIS FIYATI BROKERDEN SORULUR, TAHMIN EDILMEZ.
                #
                # Ilk surumde "bilmiyoruz, kotumser davranalim" diye
                # STOP fiyati yaziliyordu. Canlida olculdu ve YANLISTI:
                # DELL gercekte 508.55'ten kapanmisti, defter onu
                # 437.59'dan yazdi — PnL -56.45 yerine -173.70, 3.1 kat.
                #
                # Asil tehlike de bu degildi: HEDEF dolan bir islem de
                # stoptan yazilacakti, yani KAZANAN islem deftere
                # KAYBEDEN olarak gececekti. "Kotumser" olmak, sistematik
                # olarak yanlis olmanin mazereti degil — ozellikle o
                # defteri kalibrasyon ve `reflect` okuyorken.
                #
                # Broker TEK DOGRU KAYNAKTIR (Bolum 20.3) ve gerceklesen
                # sonucu zaten tutuyor.
                exit_price, kaynak = self._realized_exit_price(position)
                record = self.paper.close_position(
                    ticker, reason="broker", price=exit_price, skip_broker=True,
                )
                if record is not None:
                    REGISTRY.increment("reconcile_auto_closed")
                    applied.append(
                        f"{ticker} yerelde kapatildi (brokerda yok); "
                        f"cikis {exit_price:.2f} [{kaynak}], PnL {record.pnl_usd:+.2f}"
                    )

            elif d.kind is DiscrepancyKind.SIZE_MISMATCH:
                bpos = broker_by_deal.get(d.identifier)
                if bpos is None:
                    continue
                # Kismi dolum veya kismi kapanma: brokerdeki boyut dogrudur.
                onceki = position.size
                position.size = bpos.size
                if self.position_store is not None:
                    self.position_store.save(position, getattr(bpos, "epic", None))
                REGISTRY.increment("reconcile_size_synced")
                applied.append(
                    f"{ticker} boyut brokerla esitlendi: {onceki:.4f} -> {bpos.size:.4f}"
                )

        return applied

    def _broker_entry_price(self, ticker: str, deal_id: str | None) -> float | None:
        """Onayinda seviye olmayan giris dolumunun brokerdeki gercek fiyati.

        Yalnizca deal id ESLESIRSE fiyat dondurur: ayni epic'te baska bir
        pozisyonun fiyatini almak, olculmemis bir fiyati olculmus gibi
        yazmaktir. Bulunamazsa None — cagiran sinyal fiyatina duser ve
        kayma gozlemini ATLAR.
        """
        if not deal_id:
            return None
        for p in self.broker.get_positions():
            if p.broker_deal_id == deal_id and p.entry_price:
                return float(p.entry_price)
        log.warning("%s giris fiyati brokerde bulunamadi (deal %s)", ticker, deal_id)
        return None

    def _realized_exit_price(self, position) -> tuple[float, str]:  # noqa: ANN001
        """Kapanmis pozisyonun cikis fiyati ve o fiyatin NEREDEN geldigi.

        Sira, guvenilirlik sirasidir:

          1. BROKERIN GERCEKLESEN PnL'i — tek dogru kaynak. Hesap para
             biriminde gelir, enstruman birimine cevrilir ve ondan
             ima edilen cikis fiyati turetilir:

                 cikis = giris + (pnl_enstruman / (adet * yon))

          2. CANLI KOTASYON — broker gecmisi vermiyorsa en yakin
             tahmin. Stop'tan cok daha iyidir.

          3. GIRIS FIYATI — hicbir sey bilinmiyorsa. PnL sifir yazilir;
             bu, uydurma bir kar veya zarar yazmaktan durusttur.

        Donen ikinci deger kaynagi ADLANDIRIR: islem defterine bakan
        biri, o satirin olculmus mu tahmin mi oldugunu gorebilmeli.
        """
        deal_id = getattr(position, "broker_deal_id", None)
        size = float(getattr(position, "size", 0.0) or 0.0)
        entry = float(getattr(position, "entry_price", 0.0) or 0.0)
        sign = position.signal.direction.sign

        if deal_id and size > 0 and entry > 0:
            try:
                trade = self.broker.get_closed_trade(deal_id)
            except Exception as exc:  # noqa: BLE001
                log.warning("%s kapanis kaydi okunamadi: %s", position.signal.ticker, exc)
                trade = None
            if trade is not None:
                pnl = trade.pnl_account_ccy
                # Hesap -> enstruman para birimi. Kur bilinmiyorsa
                # cevirmek yerine bu kaynagi ATLA: yanlis kur, yanlis
                # PnL demektir ve sessizdir.
                rate = self._instrument_fx_rate(trade.currency)
                if rate is not None:
                    return entry + (pnl * rate) / (size * sign), "broker gerceklesen"
                log.warning(
                    "%s kapanis PnL'i %s biriminde ama kur bilinmiyor — atlandi",
                    position.signal.ticker, trade.currency,
                )

        # 2) CANLI KOTASYON. Broker gecmisi vermediyse en yakin tahmin
        #    budur; stop fiyatindan kiyasla cok daha iyidir.
        info = self.instruments.get(position.signal.ticker)
        if self.stream is not None and info is not None:
            quote = self.stream.cache.get(info.epic)
            if quote is not None and quote.bid and quote.ask:
                return (quote.bid + quote.ask) / 2.0, "canli kotasyon (tahmin)"

        # 3) HICBIR SEY BILINMIYOR. Giris fiyati yazilir, yani PnL sifir.
        #    Uydurma bir kar ya da zarar yazmaktan durusttur ve islem
        #    defterindeki kaynak etiketi bunu gorunur kilar.
        return entry, "bilinmiyor (PnL sifir yazildi)"

    def _instrument_fx_rate(self, account_currency: str) -> float | None:
        """1 hesap birimi kac enstruman birimi eder.

        `FxBridge` hesap para birimini zaten biliyor (broker baglanirken
        `_refresh_account_currency` ile ayarlanir). Brokerin bildirdigi
        para birimi ondan FARKLIYSA cevirmiyoruz: bu, hesap biriminin
        degistigi ama koprunun haberdar olmadigi anlamina gelir ve o
        durumda uydurma bir kur, uydurma bir PnL demektir.
        """
        instrument_ccy = self.config.capital.trading_currency
        if account_currency and account_currency.upper() != self.fx.account_currency:
            log.warning(
                "brokerin bildirdigi para birimi (%s) kopruden (%s) farkli — cevrilmedi",
                account_currency, self.fx.account_currency,
            )
            return None
        try:
            return self.fx.rate(instrument_ccy)
        except Exception as exc:  # noqa: BLE001
            log.debug("kur alinamadi (%s): %s", instrument_ccy, exc)
            return None
