"""Config yukleyici ve ENVIRONMENT ucluu kapisi (Bolum 20.2, 25/2).

Capital.com'da demo ve canli AYNI API anahtariyla calisir; hangi hosta
kimlik dogruladigin hangi hesabi gordugunu belirler. Yani tek bir yanlis
string gercek parayla test etmek demektir. Bu yuzden ortam uc bagimsiz
yerden okunur ve UCU BIRDEN ayni degilse uygulama baslamaz.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml

from src.config.schema import Environment, RukiConfig

CONFIG_DIR = Path(__file__).resolve().parents[2] / "config"

# Bolum 14.1 host'lari. Yanlis host = gercek parayla test.
CAPITAL_HOSTS: dict[Environment, str] = {
    Environment.DEMO: "https://demo-api-capital.backend-capital.com",
    Environment.LIVE: "https://api-capital.backend-capital.com",
}
CAPITAL_WS_URL = "wss://api-streaming-capital.backend-capital.com/connect"

LIVE_CONFIRMATION_TOKEN = "yes-i-understand"


class EnvironmentMismatchError(SystemExit):
    """Uygulamayi BASLATMADAN oldurur. Yakalanmasi amaclanmaz."""


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    """Ic ice sozlukleri birlestirir; override kazanir."""
    out = dict(base)
    for key, value in override.items():
        if key in out and isinstance(out[key], dict) and isinstance(value, dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = value
    return out


def _read_yaml(path: Path) -> dict[str, Any]:
    if not path.exists():
        raise FileNotFoundError(f"config dosyasi yok: {path}")
    with path.open("r", encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ValueError(f"{path} kok seviyede sozluk olmali")
    return data


def enforce_environment_gate(
    cli_env: str | None,
    file_env: str,
    env_var: str | None,
    confirm_live: str | None,
) -> Environment:
    """Ortam icin uc bagimsiz kaynagin mutabakati.

    Args:
        cli_env: `--env` bayragi (None = verilmedi).
        file_env: yuklenen YAML'in `environment` alani.
        env_var: `RUKI_ENV` ortam degiskeni.
        confirm_live: `RUKI_CONFIRM_LIVE` ortam degiskeni.

    Returns:
        Uzerinde mutabakat saglanan ortam.

    Raises:
        EnvironmentMismatchError: kaynaklardan biri bile ayrisirsa.
    """
    sources: dict[str, str] = {"config_file": file_env}
    if env_var is not None:
        sources["RUKI_ENV"] = env_var
    if cli_env is not None:
        sources["--env"] = cli_env

    if env_var is None:
        raise EnvironmentMismatchError(
            "RUKI_ENV ortam degiskeni tanimli degil. Ortam uc bagimsiz kaynaktan "
            "dogrulanir (config dosyasi + RUKI_ENV + --env). Baslatilmadi."
        )

    distinct = set(sources.values())
    if len(distinct) != 1:
        detail = ", ".join(f"{k}={v!r}" for k, v in sources.items())
        raise EnvironmentMismatchError(
            f"ENVIRONMENT uyusmazligi: {detail}. Yanlis host gercek parayla test demektir. "
            "Baslatilmadi."
        )

    raw = distinct.pop()
    try:
        env = Environment(raw)
    except ValueError as exc:
        raise EnvironmentMismatchError(
            f"gecersiz ortam {raw!r}; izin verilenler: {[e.value for e in Environment]}"
        ) from exc

    # Ucuncu bariyer: canli para icin ayri, elle yazilmis bir onay.
    if env.is_real_money and confirm_live != LIVE_CONFIRMATION_TOKEN:
        raise EnvironmentMismatchError(
            "live ortam icin RUKI_CONFIRM_LIVE='yes-i-understand' gerekli. "
            "Gercek para riske atiliyor. Baslatilmadi."
        )

    return env


def load_config(
    cli_env: str | None = None,
    config_dir: Path | None = None,
    env: dict[str, str] | None = None,
) -> RukiConfig:
    """base.yaml + ortam override'ini yukler, ortam kapisini uygular, dogrular.

    Args:
        cli_env: `--env` bayragindan gelen ortam adi.
        config_dir: config klasoru (test icin gecersiz kilinabilir).
        env: ortam degiskeni sozlugu (varsayilan `os.environ`).
    """
    env_map = os.environ if env is None else env
    cfg_dir = config_dir or CONFIG_DIR

    base = _read_yaml(cfg_dir / "base.yaml")

    # Hangi ortam dosyasinin okunacagini once CLI, sonra env var, sonra base belirler.
    # Kapi zaten ucunun ayni olmasini sart kostugu icin bu sira sonucu degistirmez,
    # sadece hangi dosyanin okunacagini secer.
    candidate = cli_env or env_map.get("RUKI_ENV") or base.get("environment")
    overlay_path = cfg_dir / f"{candidate}.yaml"
    merged = _deep_merge(base, _read_yaml(overlay_path)) if overlay_path.exists() else base

    resolved = enforce_environment_gate(
        cli_env=cli_env,
        file_env=str(merged.get("environment", "")),
        env_var=env_map.get("RUKI_ENV"),
        confirm_live=env_map.get("RUKI_CONFIRM_LIVE"),
    )

    merged["environment"] = resolved.value
    return RukiConfig.model_validate(merged)


def capital_host(env: Environment) -> str:
    """Ortama karsilik gelen Capital.com REST host'u.

    paper ortaminda cagrilmasi hatadir: paper hicbir brokera baglanmaz.
    """
    if env not in CAPITAL_HOSTS:
        raise ValueError(f"{env.value} ortami icin Capital.com host'u yok (paper broker kullanmaz)")
    return CAPITAL_HOSTS[env]
