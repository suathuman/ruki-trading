"""FINRA gunluk kisa satis hacmi — ucuncu bagimsiz veri kaynagi.

NEDEN BU KAYNAK:
  Elimizdeki sinyal adaylari iki kaynaktan geliyordu: fiyat serisi
  (earnings_drift) ve bilanco (muhasebe anomalileri). Ikisi de
  gecmisteki OLAYLARI olcer.

  Kisa satis hacmi farklidir: piyasadaki bilgili katilimcilarin SU AN
  ne yaptigini gosterir. Boehmer, Jones & Zhang (2008) kisa satici
  akisinin bilgilendirici oldugunu ve gelecek getirileri onceledigini
  belgeledi.

  Veri kaynagi bagimsizligi burada gercektir: FINRA'nin yayinladigi
  islem akisi, ne fiyattan ne bilancodan turetilebilir.

ONEMLI SINIR — BU KISA ILGI (short interest) DEGILDIR:
  Iki kavram siklikla karistirilir ve karistirmak yorumu bozar:

    kisa HACIM  : gun icinde acilan kisa pozisyonlarin hacmi (AKIS).
                  FINRA gunluk yayinlar. Bu modulun konusu.
    kisa ILGI   : o an acik duran toplam kisa pozisyon (STOK).
                  Ayda iki kez yayinlanir, ayri bir kaynaktir.

  Kisa hacmin buyuk kismi piyasa yapicilarin envanter yonetimidir ve
  YONLU BIR BAHIS DEGILDIR. Bu yuzden ham oran degil, sembolun KENDI
  gecmisine gore SAPMASI kullanilir (`z_score`): piyasa yapici akisi
  sembol icinde sabit kalir ve sapmada sadelesir.

BICIM (FINRA RegSHO gunluk dosyasi):
    Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market
    20250602|AA|1260393|100|3451219|B,Q,N
"""

from __future__ import annotations

import logging
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta

import numpy as np

log = logging.getLogger(__name__)

DAILY_URL = "https://cdn.finra.org/equity/regsho/daily/CNMSshvol{day}.txt"

# Bu esiklerin altinda oran guvenilir degil.
MIN_TOTAL_VOLUME = 10_000
MIN_HISTORY_DAYS = 40

MIN_MEANINGFUL_STD = 1e-6
"""Standart sapma bunun altindaysa sapma HESAPLANMAZ.

NEDEN SIFIR KONTROLU YETMEZ:
  Neredeyse sabit bir seride std kayan nokta gurultusu yuzunden
  sifir degil ~1e-16 cikar. `std > 0` kontrolu bunu gecirir ve kod
  gurultuye boler:

      sabit 0.70 serisi -> std = 3.4e-16 -> z = -0.99

  Yani hicbir bilgi tasimayan bir seri, guclu bir sinyal gibi
  gorunur. Gercek veride kisa hacim orani neredeyse sabit olan
  semboller (dusuk islem goren, kurumsal sahiplikli) tam olarak
  boyledir ve siralamayi uydurma degerlerle ele gecirirlerdi.
"""


@dataclass(frozen=True)
class ShortVolumeDay:
    """Bir sembolun bir gunluk kisa hacim kaydi."""

    ticker: str
    day: date
    short_volume: float
    total_volume: float

    @property
    def ratio(self) -> float:
        """Kisa hacmin toplam hacme orani."""
        if self.total_volume <= 0:
            return 0.0
        return self.short_volume / self.total_volume

    @property
    def is_usable(self) -> bool:
        return self.total_volume >= MIN_TOTAL_VOLUME


def parse_daily_file(text: str) -> list[ShortVolumeDay]:
    """FINRA gunluk dosyasini ayristirir.

    Bozuk satirlar atlanir; dosya sonundaki toplam satiri ("Total")
    veri degildir ve elenmelidir.
    """
    out: list[ShortVolumeDay] = []
    for line in text.splitlines():
        parts = line.strip().split("|")
        if len(parts) < 5 or parts[0] in ("Date", ""):
            continue
        try:
            day = date(int(parts[0][:4]), int(parts[0][4:6]), int(parts[0][6:8]))
            ticker = parts[1].strip().upper()
            short_volume = float(parts[2])
            total_volume = float(parts[4])
        except (ValueError, IndexError):
            continue
        if not ticker or total_volume <= 0:
            continue
        out.append(ShortVolumeDay(ticker, day, short_volume, total_volume))
    return out


@dataclass
class ShortVolumeBook:
    """Sembol basina kisa hacim gecmisi ve sapma hesabi."""

    series: dict[str, list[ShortVolumeDay]] = field(default_factory=lambda: defaultdict(list))

    def add_many(self, days: list[ShortVolumeDay]) -> None:
        for record in days:
            if record.is_usable:
                self.series[record.ticker].append(record)

    def sort(self) -> None:
        for records in self.series.values():
            records.sort(key=lambda r: r.day)

    def z_score(
        self, ticker: str, when: date, lookback_days: int = 60,
        recent_days: int = 5,
    ) -> float | None:
        """Kisa hacim oraninin, sembolun KENDI gecmisine gore sapmasi.

        Ham orani kullanmak yaniltir: bazi sembollerde kisa hacim
        yapisal olarak yuksektir (ETF arbitraji, donusturulebilir
        tahvil hedge'i, piyasa yapici envanteri). O sembolleri "kotu"
        saymak sinyal degil, sembol secimi olur.

        Sapma bunu cozer: her sembol kendi normaliyle karsilastirilir.

        LOOK-AHEAD: yalnizca `when` tarihine kadarki veriler kullanilir.
        """
        records = self.series.get(ticker)
        if not records:
            return None

        history = [r for r in records if r.day <= when]
        if len(history) < MIN_HISTORY_DAYS:
            return None

        window = history[-lookback_days:]
        recent = history[-recent_days:]
        if len(window) < MIN_HISTORY_DAYS or not recent:
            return None

        ratios = np.array([r.ratio for r in window])
        baseline_mean = float(ratios.mean())
        baseline_std = float(ratios.std(ddof=1))
        # Mutlak VE goreli esik: oran [0,1] araliginda oldugu icin
        # mutlak esik yeterlidir, goreli olan cok kucuk ortalamalarda
        # ek koruma saglar.
        if baseline_std < max(MIN_MEANINGFUL_STD, abs(baseline_mean) * 1e-6):
            return None

        recent_mean = float(np.mean([r.ratio for r in recent]))
        return (recent_mean - baseline_mean) / baseline_std

    def coverage(self) -> dict:
        total = sum(len(v) for v in self.series.values())
        return {
            "tickers": len(self.series),
            "observations": total,
            "mean_days_per_ticker": total / len(self.series) if self.series else 0,
        }


def trading_days(start: date, end: date) -> list[date]:
    """Hafta ici gunler. FINRA tatillerde dosya yayinlamaz; eksik
    dosyalar cagiran tarafta atlanir."""
    days, current = [], start
    while current <= end:
        if current.weekday() < 5:
            days.append(current)
        current += timedelta(days=1)
    return days
