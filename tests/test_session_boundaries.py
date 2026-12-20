"""Seans sinirlari — acilis ve kapanis KACIRILMAMALI.

Kullanici ozellikle sordu: "borsanin acilis kapanis saatlerini
kesinlikle kacirmasin."

Iki gercek kusur bulundu ve burada kilitleniyor:

  1. KAPANIS KARARTMASI BIR DAKIKA EKSIKTI.
     `to_close < 10` kullaniliyordu. 19:50'de to_close TAM 10'dur ve
     "son 10 dakika"nin ILK dakikasidir; `<` onu disarida birakiyor,
     tam da kacinmak istedigimiz pencerede pozisyon actiriyordu.

     Asimetri sinsiydi: from_open sifirdan YUKARI, to_close sifira
     INER. Ayni operatorle ikisi ayni sonucu vermez.

  2. ACILISTA 4 DAKIKAYA KADAR GECIKME.
     Tarama sabit 5 dakikalik aralikla calisiyordu ve bu aralik seans
     acilisina gore rastgele bir faza oturuyordu. Gunun en likit
     dakikalari kacabiliyordu.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from src.data.calendar import MarketCalendar
from src.risk.blackout import BlackoutChecker

# 2026-09-08 Sali, normal islem gunu. ABD seansi 13:30-20:00 UTC.
OPEN = datetime(2026, 9, 8, 13, 30, tzinfo=timezone.utc)
CLOSE = datetime(2026, 9, 8, 20, 0, tzinfo=timezone.utc)


@pytest.fixture
def checker(config) -> BlackoutChecker:
    return BlackoutChecker(config.blackouts, MarketCalendar())


def _codes(checker: BlackoutChecker, ts: datetime) -> set[str]:
    return {r.code for r in checker.check(ticker="AAPL", ts=ts)}


class TestOpenBlackout:
    def test_covers_exactly_configured_minutes(self, checker, config):
        """Acilis karartmasi TAM olarak yapilandirilan dakika kadar."""
        window = config.blackouts.session_open_minutes
        for minute in range(window):
            ts = OPEN + timedelta(minutes=minute)
            assert "session_open" in _codes(checker, ts), f"{ts:%H:%M} korumasiz"

    def test_first_tradeable_minute(self, checker, config):
        ts = OPEN + timedelta(minutes=config.blackouts.session_open_minutes)
        assert "session_open" not in _codes(checker, ts)

    def test_open_minute_itself_blocked(self, checker):
        """Acilis dakikasinin KENDISI karartmada olmali."""
        assert "session_open" in _codes(checker, OPEN)


class TestCloseBlackout:
    def test_covers_exactly_configured_minutes(self, checker, config):
        """Kapanis karartmasi TAM olarak yapilandirilan dakika kadar.

        Bu test bir dakika eksik kapsamayi yakalar — bulunan hata.
        """
        window = config.blackouts.session_close_minutes
        for minute in range(1, window + 1):
            ts = CLOSE - timedelta(minutes=minute)
            assert "session_close" in _codes(checker, ts), (
                f"{ts:%H:%M} korumasiz — kapanisa {minute} dk kala "
                f"(pencere {window} dk olmali)"
            )

    def test_first_blackout_minute_is_exactly_window_before_close(self, checker, config):
        """Karartma, kapanistan TAM pencere kadar once baslamali.

        19:50'de to_close = 10.0. `to_close < 10` bunu KACIRIR;
        `<=` yakalar. Bir dakikalik fark, gunun en genis spread'li
        dakikalarindan birinde pozisyon acmak demekti.
        """
        window = config.blackouts.session_close_minutes
        start = CLOSE - timedelta(minutes=window)
        assert "session_close" in _codes(checker, start), (
            f"{start:%H:%M} karartmada degil — bir dakika eksik kapsama"
        )

    def test_minute_before_window_is_tradeable(self, checker, config):
        """Pencere disi tam olarak islem yapilabilir olmali (fazla genis degil)."""
        window = config.blackouts.session_close_minutes
        ts = CLOSE - timedelta(minutes=window + 1)
        assert "session_close" not in _codes(checker, ts)


class TestAsymmetryGuard:
    def test_open_and_close_windows_have_equal_coverage(self, checker, config):
        """Iki pencere de yapilandirildigi kadar dakika kapsamali.

        from_open yukari, to_close asagi sayar; ayni operatorle ikisi
        ayni sonucu VERMEZ. Bu test o asimetriyi yakalar.
        """
        open_covered = sum(
            1 for m in range(config.blackouts.session_open_minutes + 2)
            if "session_open" in _codes(checker, OPEN + timedelta(minutes=m))
        )
        close_covered = sum(
            1 for m in range(1, config.blackouts.session_close_minutes + 3)
            if "session_close" in _codes(checker, CLOSE - timedelta(minutes=m))
        )
        assert open_covered == config.blackouts.session_open_minutes
        assert close_covered == config.blackouts.session_close_minutes


class TestForcedScanOnOpen:
    """Islem penceresi acilinca tarama ZORLANMALI."""

    def test_orchestrator_tracks_tradeable_transition(self):
        source = (
            __import__("pathlib").Path(__file__).resolve().parents[1]
            / "src" / "orchestrator.py"
        ).read_text()
        assert "_was_tradeable" in source, (
            "gecis takibi yok — acilis taramasi 4 dakikaya kadar gecikir"
        )
        assert "just_opened" in source

    def test_blackout_helper_uses_same_thresholds(self, config):
        """Yardimci, karartma kontrolüyle AYNI esikleri kullanmali.

        Farkli esik kullanmak, taramanin karartma bitmeden ya da
        bittikten cok sonra tetiklenmesine yol acardi.
        """
        source = (
            __import__("pathlib").Path(__file__).resolve().parents[1]
            / "src" / "orchestrator.py"
        ).read_text()
        marker = source.index("def _in_session_blackout")
        segment = source[marker : marker + 900]
        assert "session_open_minutes" in segment
        assert "session_close_minutes" in segment
        # Kapanista `<=` kullanilmali — blackout.py ile ayni.
        assert "<= self.config.blackouts.session_close_minutes" in segment
