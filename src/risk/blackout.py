"""Karartma kurallari (Bolum 11.4).

"Bu kurallar tek basina hesap kurtarir."

Hepsinin ortak mantigi: bilgi asimetrisinin veya likidite bosluğunun en
yuksek oldugu anlarda islem YAPMAMAK. Kazanc aciklamasi bir kumar,
makro veri yayini bir kumar, seans acilisinin ilk dakikalari fiyat
kesfinin en gurultulu ani.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from src.config.schema import BlackoutConfig
from src.data.calendar import MarketCalendar
from src.utils.timeutils import ensure_utc


@dataclass(frozen=True)
class BlackoutReason:
    code: str
    message: str


# Kod sabitleri: raporlarda ve testlerde string yerine bunlar kullanilir.
EARNINGS = "earnings_window"
MACRO = "macro_window"
SESSION_OPEN = "session_open"
SESSION_CLOSE = "session_close"
MARKET_CLOSED = "market_closed"
HALTED = "symbol_halted"
WIDE_SPREAD = "wide_spread"
STALE_DATA = "stale_data"


class BlackoutChecker:
    """Bir sembol + an icin tum karartma kurallarini uygular."""

    def __init__(self, cfg: BlackoutConfig, calendar: MarketCalendar) -> None:
        self.cfg = cfg
        self.calendar = calendar

    def check(
        self,
        ticker: str,
        ts: datetime,
        is_halted: bool = False,
        spread_ratio: float | None = None,
        max_spread_multiple: float = 3.0,
        data_age_seconds: float | None = None,
        max_staleness_seconds: float = 5.0,
        require_open_session: bool = True,
        feed_silence_seconds: float | None = None,
        max_quote_age_seconds: float | None = None,
    ) -> list[BlackoutReason]:
        """Yeni pozisyon acmayi engelleyen tum sebepler.

        Bos liste = engel yok. Liste doluysa pozisyon ACILMAZ; bu kurallar
        risk motorunun ilk kapisidir ve hicbir strateji bunlari atlayamaz.
        """
        ts = ensure_utc(ts)
        reasons: list[BlackoutReason] = []

        # --- seans kurallari ---
        session = self.calendar.session_for(ts)
        if session is None:
            if require_open_session:
                reasons.append(BlackoutReason(MARKET_CLOSED, "borsa kapali"))
        else:
            from_open = session.minutes_from_open(ts)
            to_close = session.minutes_to_close(ts)
            if from_open < self.cfg.session_open_minutes:
                reasons.append(BlackoutReason(
                    SESSION_OPEN,
                    f"seansin ilk {self.cfg.session_open_minutes} dakikasi "
                    f"(acilistan {from_open:.1f} dk) — fiyat kesfi gurultulu",
                ))
            # `<=` KASITLI — `<` degil.
            #
            # from_open SIFIRDAN YUKARI sayar, to_close SIFIRA INER.
            # Ikisinde de `<` kullanmak asimetri uretir:
            #
            #   acilis : from_open in [0,5)  -> 13:30..13:34 = 5 dk  DOGRU
            #   kapanis: to_close  in [0,10) -> 19:51..19:59 = 9 dk  EKSIK
            #
            # 19:50'de to_close tam 10'dur ve "son 10 dakika"nin ILK
            # dakikasidir; `<` onu disarida birakip tam da kacinmak
            # istedigimiz pencerede pozisyon actiriyordu.
            if to_close <= self.cfg.session_close_minutes:
                reasons.append(BlackoutReason(
                    SESSION_CLOSE,
                    f"seansin son {self.cfg.session_close_minutes} dakikasi "
                    f"(kapanisa {to_close:.1f} dk)",
                ))

        # --- kazanc penceresi: 2 gun once - 1 gun sonra ---
        for event in self.calendar.events_within(
            ts,
            before=timedelta(days=self.cfg.earnings_days_before),
            after=timedelta(days=self.cfg.earnings_days_after),
            ticker=ticker,
        ):
            if event.kind == "earnings" and event.ticker == ticker:
                reasons.append(BlackoutReason(
                    EARNINGS,
                    f"{ticker} kazanc aciklamasi {event.at_utc:%Y-%m-%d %H:%M} UTC — "
                    f"pencere -{self.cfg.earnings_days_before}g/+{self.cfg.earnings_days_after}g",
                ))

        # --- makro penceresi: 30 dk once - 15 dk sonra, TUM semboller ---
        for event in self.calendar.events_within(
            ts,
            before=timedelta(minutes=self.cfg.macro_minutes_before),
            after=timedelta(minutes=self.cfg.macro_minutes_after),
        ):
            if event.kind == "macro":
                reasons.append(BlackoutReason(
                    MACRO,
                    f"makro olay '{event.name}' {event.at_utc:%H:%M} UTC — "
                    f"pencere -{self.cfg.macro_minutes_before}dk/+{self.cfg.macro_minutes_after}dk",
                ))

        # --- enstruman durumu ---
        if is_halted:
            reasons.append(BlackoutReason(HALTED, f"{ticker} islem durdurulmus — dokunma"))

        if spread_ratio is not None and spread_ratio > max_spread_multiple:
            reasons.append(BlackoutReason(
                WIDE_SPREAD,
                f"spread normalin {spread_ratio:.1f} kati > {max_spread_multiple:.1f} — "
                "maliyet edge'i yer",
            ))

        # ─── IKI AYRI SORU, IKI AYRI ESIK ─────────────────────────────
        #
        # Onceden tek bir kontrol vardi: sembolun son kotasyonu 5
        # saniyeden eskiyse islem yok. Bu, IKI FARKLI DURUMU ayni
        # sayiyordu:
        #
        #     besleme olu          -> fiyati BILMIYORUZ
        #     sembol tick uretmedi -> fiyat DEGISMEDI
        #
        # Ikincisi bilginin yoklugu degil, BILGININ KENDISIDIR.
        # Capital.com akisi yalnizca fiyat degisince mesaj gonderir;
        # hareket etmeyen bir hisse mesaj uretmez.
        #
        # OLCULDU (2026-09-11): akis saglikliydi (39 abonelik ayakta,
        # kopmalar 30 sn'de toparliyordu) ama dusuk hacimli semboller
        # dakikalarca tick uretmiyordu — CMCSA 2004 sn, SPG 1443 sn,
        # STZ 1326 sn. O gun uretilen redlerin 189'u bu yuzdendi ve
        # sistem tek islem acamadi.
        #
        # Simdi ayrilar:
        #   BESLEME NABZI (butun sembollerden gelen herhangi bir mesaj)
        #     -> sikidir. Susarsa fiyati gercekten bilmiyoruz.
        #   SEMBOL KOTASYON YASI
        #     -> gevsektir. Besleme canliysa, tick uretmeyen bir
        #        sembolun son kotasyonu HALA PIYASADIR. Yine de
        #        sinirsiz degil: hizli bir harekette tick GELIRDI, o
        #        yuzden cok eski bir kotasyon yine supheli.
        if feed_silence_seconds is not None and feed_silence_seconds > max_staleness_seconds:
            reasons.append(BlackoutReason(
                STALE_DATA,
                f"BESLEME {feed_silence_seconds:.1f} sn sessiz > {max_staleness_seconds:.0f} sn "
                "— hicbir sembolden mesaj gelmiyor",
            ))

        if data_age_seconds is not None:
            # Geriye donuk uyum: ust sinir verilmezse eski davranis.
            limit = (
                max_quote_age_seconds if max_quote_age_seconds is not None
                else max_staleness_seconds
            )
            if data_age_seconds > limit:
                reasons.append(BlackoutReason(
                    STALE_DATA,
                    f"{'kotasyon' if max_quote_age_seconds else 'veri'} "
                    f"{data_age_seconds:.1f} sn eski > {limit:.0f} sn",
                ))

        return reasons

    def is_blacked_out(self, *args, **kwargs) -> bool:
        return bool(self.check(*args, **kwargs))
