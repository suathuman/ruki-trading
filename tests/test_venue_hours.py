"""Mekan islem saatleri.

GERCEK OLAY: demo'ya test emri gonderildi ve reddedildi —
    "Rejected. AAPL is currently closed. Timetable in place: UTC;
     Mon 21:00 - 00:00; Tue 08:00 - 00:00; ... Fri 08:00 - 21:00"

Bu, borsa takvimimizin bilmedigi bir kisittir: emri gonderdigimiz yer
borsa degil CFD saglayicisidir ve saatleri farklidir. Ozellikle
PAZARTESI: mekan 21:00'a kadar kapali, oysa ABD seansi 13:30'da acilir.
O kapi olmadan her Pazartesi tum emirler reddedilir.
"""

from __future__ import annotations

from datetime import datetime, time, timezone

import pytest

from src.execution.venue_hours import (
    TradingWindow, VenueHours, parse_opening_hours,
)

# Capital.com'un AAPL icin bildirdigi gercek takvim.
AAPL_HOURS = {
    "mon": ["21:00 - 00:00"],
    "tue": ["08:00 - 00:00"],
    "wed": ["08:00 - 00:00"],
    "thu": ["08:00 - 00:00"],
    "fri": ["08:00 - 21:00"],
    "sat": [],
    "sun": [],
    "zone": "UTC",
}


def _utc(year, month, day, hour, minute=0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=timezone.utc)


class TestParsing:
    def test_parses_real_capital_com_payload(self):
        hours = parse_opening_hours(AAPL_HOURS)
        assert hours.is_known
        assert hours.zone == "UTC"
        assert len(hours.windows) == 5  # hafta ici, hafta sonu bos

    def test_missing_payload_is_permissive(self):
        """Saat bilgisi YOKSA kapali sayilmaz.

        Bilmedigimiz bir seyi 'kapali' saymak sistemi hic islem
        yapmaz hale getirirdi; brokerin reddi zaten son sozdur.
        """
        for payload in (None, {}, {"zone": "UTC"}, "bozuk"):
            hours = parse_opening_hours(payload)
            assert hours.is_open(_utc(2026, 9, 7, 15))

    def test_broken_range_skipped_not_raised(self):
        hours = parse_opening_hours({"mon": ["bozuk", "21:00 - 00:00"]})
        assert len(hours.windows) == 1


class TestMondayGap:
    """Planin en kritik detayi."""

    def test_monday_us_session_is_CLOSED_at_venue(self):
        """Pazartesi ABD seansi boyunca mekan KAPALI.

        Borsa takvimimiz "acik" der; mekan "kapali" der. Kazanan
        mekandir, cunku emri o kabul eder.
        """
        hours = parse_opening_hours(AAPL_HOURS)
        # 2026-09-07 Pazartesi. ABD seansi 13:30-20:00 UTC.
        for hour in (14, 15, 17, 19):
            assert not hours.is_open(_utc(2026, 9, 7, hour)), (
                f"Pazartesi {hour}:00 UTC'de mekan acik gorunuyor; "
                "gercekte 21:00'a kadar kapali."
            )

    def test_monday_evening_opens(self):
        hours = parse_opening_hours(AAPL_HOURS)
        assert hours.is_open(_utc(2026, 9, 7, 21, 30))
        assert hours.is_open(_utc(2026, 9, 7, 23, 59))

    def test_tuesday_us_session_is_open(self):
        hours = parse_opening_hours(AAPL_HOURS)
        assert hours.is_open(_utc(2026, 9, 8, 15))


class TestMidnightSpanning:
    def test_session_ending_at_midnight_does_not_leak_into_next_day(self):
        """"08:00 - 00:00" gece yarisinda BITER, ertesi gune tasmaz."""
        hours = parse_opening_hours(AAPL_HOURS)
        # Sali seansi Carsamba 00:00'da biter.
        assert hours.is_open(_utc(2026, 9, 8, 23, 59))
        assert not hours.is_open(_utc(2026, 9, 9, 1))

    def test_spans_midnight_detection(self):
        assert TradingWindow(0, time(21, 0), time(0, 0)).spans_midnight
        assert not TradingWindow(4, time(8, 0), time(21, 0)).spans_midnight


class TestWeekend:
    @pytest.mark.parametrize("day,hour", [(5, 15), (6, 15), (6, 21)])
    def test_weekend_closed(self, day, hour):
        """2026-09-05 Cumartesi, 09-06 Pazar."""
        hours = parse_opening_hours(AAPL_HOURS)
        assert not hours.is_open(_utc(2026, 9, day, hour))

    def test_friday_closes_at_21(self):
        hours = parse_opening_hours(AAPL_HOURS)
        assert hours.is_open(_utc(2026, 9, 4, 20, 59))
        assert not hours.is_open(_utc(2026, 9, 4, 21, 1))


class TestNextOpen:
    def test_finds_next_opening(self):
        """"Ne kadar bekleyecegiz" sorusu cevaplanabilmeli."""
        hours = parse_opening_hours(AAPL_HOURS)
        # Pazar 15:00 -> Pazartesi 21:00
        following = hours.next_open(_utc(2026, 9, 6, 15))
        assert following is not None
        assert following.weekday() == 0
        assert following.hour == 21

    def test_unknown_hours_returns_none(self):
        assert VenueHours(()).next_open(_utc(2026, 9, 6, 15)) is None


class TestDescribe:
    def test_human_readable(self):
        text = parse_opening_hours(AAPL_HOURS).describe()
        assert "Pzt" in text and "21:00" in text
        assert "Cum" in text

    def test_unknown(self):
        assert "yok" in VenueHours(()).describe()
