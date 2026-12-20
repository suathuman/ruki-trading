"""Muhasebe temelli anomaliler — BAGIMSIZ sinyal arayisi.

NEDEN BURADAYIZ:
  `target_seeker.render_signal_path()` hedefe giden tek gecerli yolun
  bagimsiz sinyal sayisi oldugunu gosterdi: aylik 10x icin rho=0'da 18
  sinyal, rho=0.10'da ULASILAMAZ. Yani mesele "daha cok gosterge"
  degil, FARKLI MEKANIZMADAN gelen sinyal.

  Elimizdeki tek gercek sinyal (earnings_drift) bir TEPKI anomalisi:
  piyasanin yeni bilgiye yavas tepki vermesinden dogar. Buradaki dort
  aday ise DEGERLEME anomalileri — tamamen farkli bir mekanizma ve
  farkli bir veri kaynagi (bilanco, fiyat degil).

DORT ADAY (hepsi hakemli literaturden, hepsi ucretsiz veriyle):

  1. TAHAKKUKLAR (Sloan 1996)
     accruals = (net kar - faaliyet nakit akisi) / ortalama varlik
     Karin nakde donusmeyen kismi. Yuksek tahakkuk, karin muhasebe
     tercihlerinden geldigini ve surdurulemez oldugunu gosterir.
     BEKLENTI: yuksek tahakkuk -> DUSUK getiri.

  2. VARLIK BUYUMESI (Cooper, Gulen, Schill 2008)
     asset_growth = (varlik_t - varlik_t-1) / varlik_t-1
     Hizli buyuyen sirketler asiri yatirim yapar ve sonrasinda
     dusuk getiri uretir.
     BEKLENTI: yuksek buyume -> DUSUK getiri.

  3. NET HISSE IHRACI (Pontiff & Woodgate 2008)
     issuance = (hisse_t - hisse_t-1) / hisse_t-1
     Yonetim hisseyi pahali gordugunde ihrac eder, ucuz gordugunde
     geri alir. Ihrac bir DEGERLEME SINYALIDIR.
     BEKLENTI: ihrac -> DUSUK getiri, geri alim -> YUKSEK getiri.

  4. BRUT KARLILIK (Novy-Marx 2013)
     gross_profitability = (gelir - satilan malin maliyeti) / varlik
     Defter degerine gore karlilik. Novy-Marx bunun defter/piyasa
     kadar guclu oldugunu ve onunla NEGATIF korele oldugunu gosterdi.
     BEKLENTI: yuksek karlilik -> YUKSEK getiri.

BU MODUL NE YAPMAZ:
  Hicbir sey ISPATLAMAZ. Yalnizca sinyali HESAPLAR. Sinyalin gercek
  olup olmadigina `edge_lab` + placebo karsilastirmasi karar verir;
  literaturde calismis olmasi bizim evrenimizde calisacagi anlamina
  GELMEZ (ve bu anomalilerin cogunun yayindan sonra zayifladigi
  belgelenmistir — McLean & Pontiff 2016).
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import date

from src.data.xbrl_facts import FactBook

log = logging.getLogger(__name__)

# Isaret sozlesmesi: +1 = yuksek deger YUKSEK getiri bekletir,
# -1 = yuksek deger DUSUK getiri bekletir (short tarafi).
ANOMALY_DIRECTION: dict[str, int] = {
    "accruals": -1,
    "asset_growth": -1,
    "net_issuance": -1,
    "gross_profitability": +1,
}

# Asiri degerleri kirpma siniri. Bilanco oranlari kucuk paydalarda
# patlar (varligi 1 M$ olan bir sirkette %500 buyume olagandir) ve
# kirpilmazsa tek bir sirket tum siralamayi belirler.
CLIP = 3.0
MIN_DENOMINATOR = 1e6  # 1 M$ altinda bilanco kalemi guvenilir degil


@dataclass(frozen=True)
class AnomalyValue:
    """Bir sirket-tarih icin hesaplanmis anomali degeri."""

    ticker: str
    name: str
    value: float
    as_of: date
    """Degerin ait oldugu mali donem sonu."""
    known_at: date
    """Bu degerin SEC'e sunuldugu tarih — bundan once bilinemez."""

    @property
    def expected_direction(self) -> int:
        return ANOMALY_DIRECTION.get(self.name, 0)

    @property
    def signed_value(self) -> float:
        """Yonu normalize edilmis deger: buyuk = iyi, her anomalide."""
        return self.value * self.expected_direction


def _clip(value: float) -> float:
    return max(-CLIP, min(CLIP, value))


def accruals(book: FactBook, before: date | None = None) -> AnomalyValue | None:
    """Sloan (1996) tahakkuk anomalisi.

    accruals = (net kar - faaliyet nakit akisi) / ortalama varlik

    Payda ORTALAMA varliktir (donem basi + donem sonu) / 2; donem sonu
    varlikla bolmek hizli buyuyen sirketlerde tahakkuku sistematik
    olarak kucultur ve anomaliyi varlik buyumesiyle karistirir.
    """
    ni = book.latest_annual("net_income", before)
    ocf = book.latest_annual("operating_cash_flow", before)
    if ni is None or ocf is None:
        return None
    # Ayni mali donemi karsilastirdigimizdan emin ol.
    if ni.period_end != ocf.period_end:
        return None

    assets_now = book.latest_instant("assets", before)
    if assets_now is None or abs(assets_now.value) < MIN_DENOMINATOR:
        return None

    # Onceki yilin varligi — ortalama icin.
    prior = [
        f for f in book.instants_sorted("assets")
        if f.as_of < assets_now.as_of and (before is None or f.filed <= before)
    ]
    average_assets = (
        (assets_now.value + prior[-1].value) / 2 if prior else assets_now.value
    )
    if abs(average_assets) < MIN_DENOMINATOR:
        return None

    value = (ni.value - ocf.value) / average_assets
    return AnomalyValue(
        ticker=book.ticker, name="accruals", value=_clip(value),
        as_of=ni.period_end, known_at=max(ni.filed, ocf.filed),
    )


def asset_growth(book: FactBook, before: date | None = None) -> AnomalyValue | None:
    """Cooper, Gulen & Schill (2008) varlik buyumesi anomalisi."""
    facts = [
        f for f in book.instants_sorted("assets")
        if before is None or f.filed <= before
    ]
    if len(facts) < 2:
        return None

    current = facts[-1]
    # Yaklasik bir yil oncesini bul (300-450 gun penceresi).
    candidates = [
        f for f in facts[:-1]
        if 300 <= (current.as_of - f.as_of).days <= 450
    ]
    if not candidates:
        return None
    prior = candidates[-1]
    if abs(prior.value) < MIN_DENOMINATOR:
        return None

    value = (current.value - prior.value) / prior.value
    return AnomalyValue(
        ticker=book.ticker, name="asset_growth", value=_clip(value),
        as_of=current.as_of, known_at=current.filed,
    )


def net_issuance(book: FactBook, before: date | None = None) -> AnomalyValue | None:
    """Pontiff & Woodgate (2008) net hisse ihraci anomalisi."""
    facts = [
        f for f in book.instants_sorted("shares_outstanding")
        if before is None or f.filed <= before
    ]
    if len(facts) < 2:
        return None

    current = facts[-1]
    candidates = [
        f for f in facts[:-1]
        if 300 <= (current.as_of - f.as_of).days <= 450
    ]
    if not candidates:
        return None
    prior = candidates[-1]
    if prior.value <= 0:
        return None

    value = (current.value - prior.value) / prior.value
    return AnomalyValue(
        ticker=book.ticker, name="net_issuance", value=_clip(value),
        as_of=current.as_of, known_at=current.filed,
    )


def gross_profitability(book: FactBook, before: date | None = None) -> AnomalyValue | None:
    """Novy-Marx (2013) brut karlilik anomalisi."""
    revenue = book.latest_annual("revenue", before)
    cogs = book.latest_annual("cogs", before)
    if revenue is None or cogs is None:
        return None
    if revenue.period_end != cogs.period_end:
        return None

    assets = book.latest_instant("assets", before)
    if assets is None or abs(assets.value) < MIN_DENOMINATOR:
        return None

    value = (revenue.value - cogs.value) / assets.value
    return AnomalyValue(
        ticker=book.ticker, name="gross_profitability", value=_clip(value),
        as_of=revenue.period_end, known_at=max(revenue.filed, cogs.filed),
    )


ANOMALY_FUNCTIONS = {
    "accruals": accruals,
    "asset_growth": asset_growth,
    "net_issuance": net_issuance,
    "gross_profitability": gross_profitability,
}


def compute_all(book: FactBook, before: date | None = None) -> dict[str, AnomalyValue]:
    """Bir sirket icin hesaplanabilen tum anomaliler."""
    result = {}
    for name, fn in ANOMALY_FUNCTIONS.items():
        try:
            value = fn(book, before)
        except (ZeroDivisionError, ValueError, TypeError) as exc:
            log.debug("%s/%s hesaplanamadi: %s", book.ticker, name, exc)
            continue
        if value is not None and math.isfinite(value.value):
            result[name] = value
    return result


def cross_sectional_ranks(
    values: list[AnomalyValue],
) -> dict[str, float]:
    """Bir anomali icin kesitsel yuzdelik siralama.

    Anomaliler MUTLAK degerle degil, KESITSEL siralamayla islenir:
    "tahakkuku %5 olan" degil, "tahakkuku en yuksek %10'da olan"
    onemlidir. Cunku tum sirketlerin tahakkuku ayni yonde kayabilir
    (muhasebe standardi degisimi, ekonomik dongu) ve mutlak esik o
    kaymayi sinyal sanar.

    Returns:
        ticker -> [0, 1] arasi yuzdelik. Yon normalize EDILMISTIR:
        1.0 her zaman "beklentiye gore en iyi" demektir.
    """
    if not values:
        return {}
    ordered = sorted(values, key=lambda v: v.signed_value)
    n = len(ordered)
    if n == 1:
        return {ordered[0].ticker: 0.5}
    return {v.ticker: i / (n - 1) for i, v in enumerate(ordered)}
