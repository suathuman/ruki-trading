"""Alarm defteri testleri.

Telegram kaldirildi; bu defter tek bildirim kanali. Buradaki bir hata
"alarm ciktı ama kimse gormedi" demektir — otonom bir sistemde en
pahali hata sinifi.
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from src.monitoring.alerts import DEDUPE_WINDOW, Alert, AlertLog, Severity
from src.utils.timeutils import now_utc


@pytest.fixture
def book(tmp_path) -> AlertLog:
    return AlertLog(tmp_path / "alerts.jsonl", echo=False)


class TestPersistence:
    def test_alert_survives_restart(self, tmp_path):
        """Alarm KALICI olmali — surec olunce kaybolmamali.

        Otonom sistemde alarm gece cikar, insan sabah bakar.
        """
        path = tmp_path / "a.jsonl"
        AlertLog(path, echo=False).critical("besleme oldu")
        assert len(AlertLog(path, echo=False).pending()) == 1

    def test_unwritable_path_does_not_raise(self, tmp_path):
        """Defter yazilamiyorsa sistem CALISMAYA DEVAM ETMELI.

        Bildirim altyapisinin arizasi, islem sisteminin durmasi icin
        bir sebep degildir.
        """
        book = AlertLog(tmp_path / "yok" / "olmayan" / "a.jsonl", echo=False)
        (tmp_path / "yok").write_text("bu bir dosya, klasor degil")
        assert book.critical("bir sey oldu") is True


class TestAcknowledgement:
    def test_critical_needs_attention_until_acknowledged(self, book):
        book.critical("kill switch")
        assert len(book.pending()) == 1
        assert book.acknowledge_all() == 1
        assert book.pending() == []

    def test_time_alone_does_not_clear_an_alert(self, book):
        """Zaman gecmesi bir alarmi COZMEZ.

        Yalnizca insan onayi temizler; aksi halde "eskidi, gecti"
        mantigi kritik bir arizayi sessizce kapatirdi.
        """
        book.critical("mutabakat bozuk")
        alerts = book._read_all()
        alerts[0].ts = now_utc() - timedelta(days=30)
        book._write_all(alerts)
        assert len(book.pending()) == 1

    def test_warnings_never_block(self, book):
        """Uyari ve bilgi onay BEKLEMEZ — yalnizca kritikler."""
        book.warning("spread genis")
        book.send("gunluk rapor")
        assert book.pending() == []


class TestDeduplication:
    def test_repeat_merges_and_counts(self, book):
        """Ayni alarm birlestirilir ama SAYAC GORUNUR KALIR.

        Bastirmak degil birlestirmek: "besleme 400 kez koptu" bilgisi
        kaybolmamali.
        """
        for _ in range(5):
            book.critical("besleme oldu", source="feed")
        pending = book.pending()
        assert len(pending) == 1
        assert pending[0].count == 5

    def test_different_alerts_not_merged(self, book):
        book.critical("besleme oldu", source="feed")
        book.critical("mutabakat bozuk", source="reconciler")
        assert len(book.pending()) == 2

    def test_acknowledged_alert_starts_new_entry(self, book):
        """Onaylanmis bir alarm tekrar cikarsa YENI kayit acilir.

        Sayaci artirmak, insanin gordugu ve kapattigi bir olayin
        yeniden oldugunu gizlerdi.
        """
        book.critical("besleme oldu", source="feed")
        book.acknowledge_all()
        book.critical("besleme oldu", source="feed")
        assert len(book.pending()) == 1
        assert book.pending()[0].count == 1

    def test_old_repeat_is_separate_entry(self, book):
        book.critical("besleme oldu", source="feed")
        alerts = book._read_all()
        alerts[0].ts = now_utc() - DEDUPE_WINDOW - timedelta(minutes=1)
        book._write_all(alerts)
        book.critical("besleme oldu", source="feed")
        assert len(book._read_all()) == 2


class TestRendering:
    def test_exclamation_only_on_pending_critical(self, book):
        """"!" isareti YALNIZCA ilgi bekleyen kritiklerde.

        Her satira koymak isareti anlamsizlastirir; goz onu
        filtrelemeyi ogrenir ve gercek alarm gorunmez olur.
        """
        book.critical("kritik")
        book.warning("uyari")
        book.send("bilgi")
        rendered = [a.render() for a in book.recent()]
        assert sum(1 for line in rendered if line.strip().startswith("!")) == 1

    def test_summary_counts_pending(self, book):
        book.critical("a")
        book.warning("b")
        summary = book.summary()
        assert summary["total"] == 2
        assert summary["pending_critical"] == 1


class TestIsolation:
    def test_env_override_respected(self, tmp_path, monkeypatch):
        """`RUKI_ALERT_LOG` yolu degistirebilmeli.

        Testlerin gercek deftere yazmasini engelleyen mekanizma bu.
        Yasandi: izolasyon yokken test kosusu uretim defterine uc
        sahte kritik alarm yazdi.
        """
        from src.monitoring.alerts import default_path

        target = tmp_path / "ozel.jsonl"
        monkeypatch.setenv("RUKI_ALERT_LOG", str(target))
        assert default_path() == target
        AlertLog(echo=False).critical("test")
        assert target.exists()

    def test_conftest_isolates_by_default(self):
        """Bu test paketinde defter HER ZAMAN izole olmali."""
        import os

        assert "RUKI_ALERT_LOG" in os.environ, (
            "conftest'teki autouse izolasyon fixture'i calismiyor; "
            "testler uretim alarm defterine yazabilir."
        )
