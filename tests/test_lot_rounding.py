"""Lot yuvarlama: float artefakti ve eksik yuvarlama olmamali.

KUSUR: int(size/step)*step -> 0.7000000000000001 benzeri artefaktlar ve
int(0.3/0.1)=2 gibi bir adim eksik yuvarlama.
"""

from __future__ import annotations

from src.risk.sizing import calculate_size
from tests.conftest import make_signal


def test_lot_adimina_temiz_ve_eksiksiz_yuvarlanir(config):  # noqa: ANN001
    # entry 100, stop 99 -> mesafe 1; risk butcesi = equity*risk% ; boyutu tarayarak
    # her sonucun adimin TAM katı ve temiz ondalik olmasini dogrula.
    step = 0.1
    kotu = []
    for eq in range(1000, 60000, 137):
        s = make_signal(entry=100.0, stop=99.0, target=102.0)
        r = calculate_size(s, float(eq), config.risk, margin_rate=0.20,
                           min_deal_size=0.1, deal_size_step=step)
        if not r.is_viable:
            continue
        if r.size != round(r.size, 1):
            kotu.append((eq, r.size))
    assert not kotu, kotu[:5]


def test_epsilon_toleransi_ve_asagi_yuvarlama():
    from src.risk.sizing import _floor_to_step
    assert _floor_to_step(0.3, 0.1) == 0.3
    assert _floor_to_step(0.799, 0.1) == 0.7
    assert _floor_to_step(0.75, 0.1) == 0.7
    assert _floor_to_step(0.7000000000000001, 0.1) == 0.7
    assert _floor_to_step(1.2399, 0.01) == 1.23
