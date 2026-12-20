"""Config'te TANIMLI her ayar kodda OKUNUYOR olmali.

YAKALANAN ACIK (2026-09-14 denetimi): 83 config ayarinin 16'si kodda
HIC okunmuyordu. Config bir sey vaat ediyor, kod onu yapmiyordu.

En pahalilari:

  universe.price_min_usd / min_daily_volume_usd
      Evren 195'ten 740'a cikinca 272 sembol (%37) kendi
      esiklerimizi ihlal ediyordu — LESL 0.51 $, BARK gunluk
      384 bin $ (esigin 52 kat alti). Kurus hissesinde spread
      edge'i yer.

  cost.track_realized_slippage
      Maliyet kapisi 3.0'dan 0.5'e "gercek slipaj olculunce geri
      alinmak uzere" indirilmisti. Olcum hicbir yere yazilmiyordu,
      yani o sart ASLA olusamazdi — gecici bir gevsetme kalici
      hale geliyordu.

  data.max_price_deviation_pct
      Bozuk tick kapisi. Hatali bir kotasyon referans fiyata, oradan
      stop ve hedefe sizar.

  signals.max_signals_per_day
      "Her biri makul, toplami felaket" durumuna karsi devre kesici.

BU TEST O SINIFIN TAMAMINI KAPATIR: yeni bir ayar eklenip
baglanmazsa burada yakalanir.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# Bilerek okunmayanlar — her biri GEREKCELI.
BEKLENEN_KULLANILMAYAN = {
    # Faz 6'da acilacak ozellikler (learn bloku, LLV onayi, haber)
    "require_llm_approval",     # v1'de LLM yok
    "news_sources",             # news_reaction kapali
    # Raporlama zamanlamasi — launchd'de, kodda degil
    "daily_report_time",
    "weekly_report_day",
    # Kozmetik / gosterim
    "system_name",
    "timezone_display",
    # Bolum 15.3 dogrulama kapilari: paper -> live gecisinde ELLE
    # uygulanir, kod otomatik gecis yapmaz
    "own_paper_engine_required",
    "max_paper_live_divergence",
    "min_trades_to_kill_strategy",
    "min_trades_to_reweight",
    # Ilke: koda gomulu (taxonomy.py A kategorisini tek islemle
    # ATAMAZ), ayri bir okuma gerekmiyor
    "single_trade_influence",
    # Evren listesi build_universe.py ile uretiliyor; eleme orada
    "exclude",
    # cfd_only: broker secimiyle zaten sabit
    "cfd_only",
}


def _sema_alanlari() -> set[str]:
    sema = (ROOT / "src" / "config" / "schema.py").read_text()
    return set(re.findall(
        r"^\s{4}([a-z][a-z0-9_]*)\s*:\s*(?:float|int|bool|str|list|dict)", sema, re.M,
    ))


def _kodda_gecenler() -> set[str]:
    out = subprocess.run(
        ["grep", "-rho", "-E", r"\.[a-z_]+\b", "src/", "scripts/", "--include=*.py"],
        capture_output=True, text=True, cwd=ROOT,
    ).stdout
    return {x[1:] for x in out.split()}


def test_her_ayar_kodda_okunuyor():
    """Baglanmamis ayar = tutulmayan vaat."""
    alanlar = _sema_alanlari()
    kullanilan = _kodda_gecenler()
    baglanmamis = {a for a in alanlar if a not in kullanilan} - BEKLENEN_KULLANILMAYAN

    assert not baglanmamis, (
        f"Config'te tanimli ama kodda HIC okunmayan ayarlar: {sorted(baglanmamis)}. "
        "Ya baglanmali ya da BEKLENEN_KULLANILMAYAN'a GEREKCESIYLE eklenmeli. "
        "Baglanmamis bir ayar, config'in tutmadigi bir vaadidir."
    )


def test_muafiyet_listesi_GUNCEL():
    """Muafiyet listesi cop toplamasin.

    Bir ayar sonradan baglanirsa listeden CIKARILMALI; yoksa liste
    zamanla anlamini kaybeder ve testi susturmaya baslar.
    """
    alanlar = _sema_alanlari()
    kullanilan = _kodda_gecenler()
    gereksiz = {a for a in BEKLENEN_KULLANILMAYAN if a in kullanilan}

    assert not gereksiz, (
        f"Bu ayarlar artik kodda okunuyor, muafiyet listesinden "
        f"CIKARILMALI: {sorted(gereksiz)}"
    )


def test_muafiyetler_SEMADA_var():
    """Muafiyet listesi var olmayan alan tasimasin (yazim hatasi korumasi)."""
    alanlar = _sema_alanlari()
    hayalet = BEKLENEN_KULLANILMAYAN - alanlar
    assert not hayalet, f"muafiyet listesinde semada olmayan alan: {sorted(hayalet)}"
