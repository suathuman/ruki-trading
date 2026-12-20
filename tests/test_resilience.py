"""Dayaniklilik — gecici hata sistemi OLDURMEMELI.

GERCEK OLAY (2026-09-06 22:59):
  Capital.com oturumu yenilenirken `RemoteDisconnected` alindi —
  rutin bir ag hiccup'i. Sistem kill switch'e gitti, DUZGUN kapandi
  (cikis kodu 0) ve launchd "basarili cikis" sayip yeniden
  BASLATMADI.

  Sonuc: sistem Salı gunu boyunca — ilk gercek islem gunu — olu
  kaldi. Kimse fark etmedi; kullanici "bugun hic islem yapmamis"
  diye sordugunda ortaya cikti.

UC AYRI KUSUR VARDI:
  1. Tek bir tick hatasi tum dongu icin olumculdu
  2. Kill switch sureci kapatiyordu (olu surec hicbir sey raporlamaz)
  3. launchd yalnizca BASARISIZ cikista yeniden baslatiyordu
"""

from __future__ import annotations

import plistlib
from pathlib import Path

import pytest

from src.orchestrator import MAX_CONSECUTIVE_ERRORS, TRANSIENT_ERRORS

ROOT = Path(__file__).resolve().parents[1]


class TestTransientClassification:
    def test_requests_connection_error_is_transient(self):
        """Gerceklesen hata GECICI sayilmali.

        requests.exceptions.ConnectionError -> OSError alt sinifi.
        """
        import requests

        assert issubclass(requests.exceptions.ConnectionError, TRANSIENT_ERRORS)

    def test_timeout_is_transient(self):
        import requests

        assert issubclass(requests.exceptions.Timeout, TRANSIENT_ERRORS)

    def test_logic_errors_are_NOT_transient(self):
        """Mantik hatalari tekrar denemeyle duzelmez — olumcul."""
        for fatal in (ValueError, KeyError, AttributeError, TypeError, ZeroDivisionError):
            assert not issubclass(fatal, TRANSIENT_ERRORS), (
                f"{fatal.__name__} gecici sayiliyor; tekrar denemek "
                "ayni hatayi 12 kez uretir ve gercek sorunu gizler"
            )

    def test_threshold_is_reasonable(self):
        """Esik: kisa kesintiyi atlatacak kadar uzun, arizada gec
        kalmayacak kadar kisa."""
        assert 5 <= MAX_CONSECUTIVE_ERRORS <= 30


class TestTickResilience:
    """Tick hatasi donguyu KIRMAMALI."""

    def _orchestrator(self, config, calendar):
        from src.execution.mock_broker import MockBroker
        from src.orchestrator import Orchestrator

        broker = MockBroker(equity=config.capital.initial_equity_usd)
        return Orchestrator(config, broker=broker, calendar=calendar)

    def test_transient_error_does_not_engage_killswitch(self, config, calendar, monkeypatch):
        orch = self._orchestrator(config, calendar)

        def boom() -> None:
            raise ConnectionError("uzak uc baglantiyi kapatti")

        monkeypatch.setattr(orch, "_tick", boom)
        orch._run_one_tick()

        assert not orch.kill.is_engaged, (
            "tek bir ag hatasi kill switch'i tetikledi — sistem bir "
            "gunlugune olmustu, tam olarak bu yuzden"
        )
        assert orch._consecutive_errors == 1

    def test_persistent_errors_eventually_engage_killswitch(self, config, calendar, monkeypatch):
        """Surekli basarisizlik artik 'gecici' degildir."""
        orch = self._orchestrator(config, calendar)
        monkeypatch.setattr(
            orch, "_tick", lambda: (_ for _ in ()).throw(ConnectionError("kopuk"))
        )
        for _ in range(MAX_CONSECUTIVE_ERRORS):
            orch._run_one_tick()
        assert orch.kill.is_engaged

    def test_recovery_resets_counter(self, config, calendar, monkeypatch):
        """Basarili bir tick sayaci sifirlamali.

        Sifirlamamak, gun boyunca dagilmis bagimsiz hiccup'lari
        biriktirip sonunda kill switch tetiklerdi.
        """
        orch = self._orchestrator(config, calendar)
        monkeypatch.setattr(
            orch, "_tick", lambda: (_ for _ in ()).throw(ConnectionError("kopuk"))
        )
        for _ in range(3):
            orch._run_one_tick()
        assert orch._consecutive_errors == 3

        monkeypatch.setattr(orch, "_tick", lambda: None)
        orch._run_one_tick()
        assert orch._consecutive_errors == 0
        assert not orch.kill.is_engaged

    def test_fatal_error_engages_killswitch_immediately(self, config, calendar, monkeypatch):
        orch = self._orchestrator(config, calendar)
        monkeypatch.setattr(
            orch, "_tick", lambda: (_ for _ in ()).throw(ValueError("bozuk veri"))
        )
        orch._run_one_tick()
        assert orch.kill.is_engaged

    def test_killswitch_does_not_stop_the_process(self, config, calendar, monkeypatch):
        """Kill switch surece DOKUNMAZ.

        Olu bir surec hicbir sey raporlamaz; durdurulmus bir surec
        `ruki status` ile gorulebilir ve elle devam ettirilebilir.
        """
        orch = self._orchestrator(config, calendar)
        orch._running = True
        monkeypatch.setattr(
            orch, "_tick", lambda: (_ for _ in ()).throw(ValueError("olumcul"))
        )
        orch._run_one_tick()
        assert orch.kill.is_engaged
        assert orch._running, "kill switch surecin calismasini durdurdu"


class TestServiceRestartPolicy:
    """launchd HER cikista yeniden baslatmali."""

    PLIST = Path.home() / "Library" / "LaunchAgents" / "com.ruki.trader.plist"

    def test_installer_uses_unconditional_keepalive(self):
        """Kurulum betigi kosulsuz KeepAlive yazmali.

        `SuccessfulExit: false` yalnizca BASARISIZ cikista yeniden
        baslatir. Kill switch duzgun kapandigi icin cikis kodu 0'di ve
        launchd sistemi olu birakti.
        """
        source = (ROOT / "scripts" / "install_service.sh").read_text()
        assert "<key>SuccessfulExit</key>" not in source, (
            "SuccessfulExit kullanilirsa temiz cikislarda yeniden "
            "baslatma OLMAZ — sistem sessizce olu kalir"
        )
        assert "<key>KeepAlive</key>" in source

    @pytest.mark.skipif(not PLIST.exists(), reason="servis kurulu degil")
    def test_installed_plist_restarts_unconditionally(self):
        with self.PLIST.open("rb") as handle:
            plist = plistlib.load(handle)
        keep_alive = plist.get("KeepAlive")
        assert keep_alive is True, (
            f"KeepAlive={keep_alive!r}; kosulsuz True olmali ki temiz "
            "cikislarda da yeniden baslasin"
        )
