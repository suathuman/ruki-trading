"""ORTAM KAPISI TESTLERI (Bolum 20.2, Bolum 24 kabul kriteri).

  "ENVIRONMENT kontrolu test edildi: demo config'le canli hosta emir
   gitmiyor."

Capital.com'da demo ve canli AYNI API anahtariyla calisir; hangi HOSTA
kimlik dogruladigin hangi hesabi gordugunu belirler. Tek bir yanlis
string = GERCEK PARAYLA TEST. Bu dosya o tek stringin uc bagimsiz
kaynaktan dogrulandigini ispatlar.
"""

from __future__ import annotations

import pytest

from src.config.loader import (
    CAPITAL_HOSTS,
    EnvironmentMismatchError,
    capital_host,
    enforce_environment_gate,
    load_config,
)
from src.config.schema import BrokerName, Environment


# ---------------------------------------------------------------------------
# Ucluu kapi
# ---------------------------------------------------------------------------


def test_uc_kaynak_ayniysa_gecer():
    env = enforce_environment_gate("paper", "paper", "paper", None)
    assert env is Environment.PAPER


@pytest.mark.parametrize(
    "cli,file_env,env_var",
    [
        ("demo", "demo", "live"),    # env var ayrisiyor
        ("live", "demo", "demo"),    # CLI ayrisiyor
        ("demo", "live", "demo"),    # config dosyasi ayrisiyor
        ("paper", "demo", "live"),   # ucu de farkli
    ],
)
def test_uyusmazlik_baslatmayi_engeller(cli, file_env, env_var):
    """Kaynaklardan BIRI bile ayrisirsa uygulama BASLAMAZ."""
    with pytest.raises(EnvironmentMismatchError, match="uyusmazl"):
        enforce_environment_gate(cli, file_env, env_var, None)


def test_env_var_yoksa_baslatmaz():
    """RUKI_ENV tanimsizsa ortam iki kaynaktan dogrulanamaz."""
    with pytest.raises(EnvironmentMismatchError, match="RUKI_ENV"):
        enforce_environment_gate("paper", "paper", None, None)


def test_gecersiz_ortam_adi_reddedilir():
    with pytest.raises(EnvironmentMismatchError, match="gecersiz ortam"):
        enforce_environment_gate("production", "production", "production", None)


# ---------------------------------------------------------------------------
# Canli para: ucuncu bariyer
# ---------------------------------------------------------------------------


def test_live_onay_tokeni_olmadan_baslamaz():
    """Bolum 20.2: canli moda gecis ACIK bir onay adimi gerektirir."""
    with pytest.raises(EnvironmentMismatchError, match="RUKI_CONFIRM_LIVE"):
        enforce_environment_gate("live", "live", "live", None)


def test_live_yanlis_token_ile_baslamaz():
    with pytest.raises(EnvironmentMismatchError, match="RUKI_CONFIRM_LIVE"):
        enforce_environment_gate("live", "live", "live", "evet")


def test_live_dogru_token_ile_gecer():
    env = enforce_environment_gate("live", "live", "live", "yes-i-understand")
    assert env is Environment.LIVE
    assert env.is_real_money


# ---------------------------------------------------------------------------
# Host turetme: demo config'le canli hosta emir GITMEZ
# ---------------------------------------------------------------------------


def test_demo_ve_live_hostlari_farkli():
    assert CAPITAL_HOSTS[Environment.DEMO] != CAPITAL_HOSTS[Environment.LIVE]
    assert "demo-api-capital" in CAPITAL_HOSTS[Environment.DEMO]
    assert "demo" not in CAPITAL_HOSTS[Environment.LIVE]


def test_paper_ortaminda_capital_host_yok():
    """Paper ortami hicbir brokera baglanmaz — host istemek HATADIR."""
    with pytest.raises(ValueError, match="paper broker kullanmaz"):
        capital_host(Environment.PAPER)


def test_broker_hostu_ortamdan_TURETIR_serbest_url_kabul_etmez():
    """KRITIK: istemci disaridan URL almaz.

    Alsaydi, bir config hatasi veya kopyala-yapistir demo ortaminda canli
    hosta emir gonderebilirdi. Host, `Environment`ten turetilir ve baska
    yolu yoktur.
    """
    import inspect

    from src.execution.capital_com import CapitalComBroker

    params = inspect.signature(CapitalComBroker.__init__).parameters
    assert "environment" in params
    for forbidden in ("base_url", "host", "url", "endpoint"):
        assert forbidden not in params, (
            f"CapitalComBroker serbest {forbidden} parametresi kabul ediyor — "
            "yanlis host = gercek parayla test"
        )


def test_demo_broker_demo_hostuna_baglanir():
    from src.execution.capital_com import CapitalComBroker

    broker = CapitalComBroker(Environment.DEMO, "key", "id", "pw")
    assert broker.base_url == CAPITAL_HOSTS[Environment.DEMO]
    assert "demo" in broker.base_url


def test_paper_ortaminda_capital_broker_kurulamaz():
    from src.execution.capital_com import CapitalComBroker

    with pytest.raises(ValueError, match="paper ortami"):
        CapitalComBroker(Environment.PAPER, "key", "id", "pw")


def test_kimlik_bilgisi_eksikse_broker_kurulmaz():
    """2FA ile uretilmis anahtar sart (Bolum 20.2)."""
    from src.execution.broker_base import BrokerError
    from src.execution.capital_com import CapitalComBroker

    with pytest.raises(BrokerError, match="2FA"):
        CapitalComBroker(Environment.DEMO, "", "", "")


# ---------------------------------------------------------------------------
# Config seviyesinde capraz kisitlar
# ---------------------------------------------------------------------------


def test_paper_config_mock_broker_zorunlu_kilar():
    cfg = load_config(cli_env="paper", env={"RUKI_ENV": "paper"})
    assert cfg.capital.broker is BrokerName.MOCK


def test_live_config_kaldiraci_kapali_tutar():
    """Bolum 12.5: Faz 4 canliya kaldirac KAPALI cikilir."""
    cfg = load_config(
        cli_env="live",
        env={"RUKI_ENV": "live", "RUKI_CONFIRM_LIVE": "yes-i-understand"},
    )
    assert cfg.environment is Environment.LIVE
    assert cfg.leverage.max_leverage == 1.0


def test_demo_pnl_asla_guvenilmez():
    """Bolum 15.3: config'de yazili kural, sema seviyesinde zorlanir."""
    from pydantic import ValidationError

    from src.config.schema import ValidationConfig

    with pytest.raises(ValidationError, match="trust_capital_demo_pnl"):
        ValidationConfig(
            trust_capital_demo_pnl=True,
            own_paper_engine_required=True,
            min_paper_trades=100,
            max_backtest_paper_divergence=0.2,
            max_paper_live_divergence=0.25,
        )


def test_stopsuz_pozisyon_config_ile_bile_acilamaz():
    """Bolum 2.3 anti-hedef: 'Stop loss'suz pozisyon' koda ASLA girmez."""
    from pydantic import ValidationError

    from src.config.schema import ExecutionConfig

    with pytest.raises(ValidationError, match="bracket_required"):
        ExecutionConfig(
            preferred_horizon="swing",
            order_type="marketable_limit",
            bracket_required=False,
            cfd_only=True,
            reconcile_interval_seconds=60,
            max_order_retries=3,
            marketable_limit_offset_pct=0.001,
        )


def test_emir_stop_olmadan_olusturulamaz():
    """Bracket zorunlulugu tip duzeyinde: OrderRequest stopsuz kurulamaz."""
    from src.core.types import Direction
    from src.execution.broker_base import OrderRequest, OrderType

    with pytest.raises(ValueError, match="stop ve take profit zorunlu"):
        OrderRequest(
            deal_reference="X", epic="AAPL", ticker="AAPL",
            direction=Direction.LONG, size=1.0, order_type=OrderType.MARKET,
            stop_price=0.0, take_profit=107.0,
        )
