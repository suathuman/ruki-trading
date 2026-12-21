"""Docker healthcheck: cikis kodu 0 = saglikli, 1 = saglıksiz."""

from __future__ import annotations

import os
import time

from src.monitoring import healthcheck


def _beat(path, age: float):
    path.write_text("x")
    t = time.time() - age
    os.utime(path, (t, t))


def test_taze_kalp_atisi_0(tmp_path, capsys):
    hb = tmp_path / "heartbeat"
    _beat(hb, 5)
    assert healthcheck.main(hb) == 0
    assert "saglikli" in capsys.readouterr().out


def test_eski_kalp_atisi_1(tmp_path, capsys):
    hb = tmp_path / "heartbeat"
    _beat(hb, 500)
    assert healthcheck.main(hb) == 1
    captured = capsys.readouterr()
    assert "eski" in captured.err
    assert captured.out == ""


def test_dosya_yoksa_1(tmp_path, capsys):
    assert healthcheck.main(tmp_path / "yok") == 1
    assert "yok" in capsys.readouterr().err


def test_sinir_degeri(tmp_path):
    hb = tmp_path / "heartbeat"
    _beat(hb, 100)
    assert healthcheck.main(hb, max_age=120.0) == 0
    assert healthcheck.main(hb, max_age=50.0) == 1


def test_varsayilan_limit_120sn(tmp_path):
    assert healthcheck.MAX_AGE_SECONDS == 120.0
    hb = tmp_path / "heartbeat"
    _beat(hb, 119 - 60)
    assert healthcheck.main(hb) == 0
    _beat(hb, 121 + 5)
    assert healthcheck.main(hb) == 1


def test_gelecek_tarihli_dosya_saglikli_sayilir(tmp_path):
    """Saat kaymasi: mtime gelecekte -> yas negatif -> 0 doner (belgeleme)."""
    hb = tmp_path / "heartbeat"
    _beat(hb, -3600)
    assert healthcheck.main(hb) == 0


def test_dizin_kalp_atisi_olarak_verilirse_cokmez(tmp_path):
    """Dizin 'var' sayilir; mtime taze -> 0. Davranis sabitlenir."""
    assert healthcheck.main(tmp_path) == 0
