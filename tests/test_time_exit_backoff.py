"""Basarisiz sure cikisi: geri cekilme + ilk hatada tek alarm."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

from tests.test_orchestrator import orchestrator  # noqa: F401


def _kur(orch):  # noqa: ANN001
    now = datetime(2026, 12, 15, 15, 0, tzinfo=UTC)
    pos = SimpleNamespace(
        signal=SimpleNamespace(max_holding_days=1.0), entry_ts=now - timedelta(days=3),
    )
    orch.paper.state.positions = {"AAPL": pos}
    cagri, alarm = [], []

    def kapat(ticker, reason="manual", **kw):  # noqa: ANN001
        cagri.append(ticker)
        raise RuntimeError("kapatma dolmadi")

    orch.paper.close_position = kapat
    orch.notifier.critical = lambda text, source="": alarm.append(text)
    return now, cagri, alarm


def test_basarisiz_cikis_geri_cekilir_ve_tek_alarm(orchestrator):  # noqa: F811
    now, cagri, alarm = _kur(orchestrator)
    orchestrator._close_expired_positions(now)
    orchestrator._close_expired_positions(now + timedelta(minutes=1))
    orchestrator._close_expired_positions(now + timedelta(minutes=5))
    assert len(cagri) == 1 and len(alarm) == 1
    orchestrator._close_expired_positions(now + timedelta(minutes=20))
    assert len(cagri) == 2  # yeniden denendi
    assert len(alarm) == 1  # ama alarm tekrarlanmadi


def test_pozisyon_kaybolunca_alarm_durumu_temizlenir(orchestrator):  # noqa: F811
    now, cagri, alarm = _kur(orchestrator)
    orchestrator._close_expired_positions(now)
    saklanan = orchestrator.paper.state.positions
    orchestrator.paper.state.positions = {}
    orchestrator._close_expired_positions(now + timedelta(minutes=30))
    orchestrator.paper.state.positions = saklanan
    orchestrator._close_expired_positions(now + timedelta(minutes=60))
    assert len(alarm) == 2


def test_saat_geri_sicrarsa_cikis_bastirilmaz(orchestrator):  # noqa: F811
    """Kayitli deneme zamani 'gelecekte' kalirsa (saat geri adim attiysa)
    gerekli cikis saat yetisene kadar bastirilmamali."""
    now, cagri, alarm = _kur(orchestrator)
    orchestrator._close_expired_positions(now + timedelta(hours=5))  # bozuk ileri saat
    orchestrator._close_expired_positions(now)  # saat duzeldi
    assert len(cagri) == 2


def test_suren_hata_saatler_sonra_yeniden_alarm_verir(orchestrator):  # noqa: F811
    """Tek alarm sonsuza kadar sessiz kalmamali: hata surerse periyodik hatirlatma."""
    now, cagri, alarm = _kur(orchestrator)
    t = now
    for _ in range(30):  # ~7.5 saat, 15 dk arayla
        orchestrator._close_expired_positions(t)
        t += timedelta(minutes=15)
    assert len(alarm) == 2  # ilk hata + 6 saat sonra bir hatirlatma
