"""Islem evreni yonetimi.

Evren uc filtrenin KESISIMIDIR:
  1. config/universe.yaml aday havuzu
  2. fiyat + hacim filtreleri (Bolum 23 universe blogu)
  3. brokerda islem gorebilir enstruman (Capital.com epic'i)

Ucuncu filtre spesifikasyonda yoktu ve atlanmasi "sinyal uretip emir
gonderememe" olarak ortaya cikardi.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from src.config.schema import UniverseConfig

UNIVERSE_FILE = Path(__file__).resolve().parents[2] / "config" / "universe.yaml"


@dataclass(frozen=True)
class UniverseEntry:
    ticker: str
    sector: str


class Universe:
    def __init__(self, entries: list[UniverseEntry], benchmarks: list[str]) -> None:
        self._entries = entries
        self._benchmarks = benchmarks
        self._by_ticker = {e.ticker: e for e in entries}

    @classmethod
    def from_yaml(cls, path: Path | None = None) -> Universe:
        with (path or UNIVERSE_FILE).open("r", encoding="utf-8") as fh:
            raw = yaml.safe_load(fh) or {}
        entries = [
            UniverseEntry(ticker=t, sector=sector)
            for sector, tickers in (raw.get("sectors") or {}).items()
            for t in tickers
        ]
        return cls(entries, list(raw.get("benchmarks") or []))

    def __len__(self) -> int:
        return len(self._entries)

    @property
    def tickers(self) -> list[str]:
        return [e.ticker for e in self._entries]

    @property
    def benchmarks(self) -> list[str]:
        return list(self._benchmarks)

    def sector_of(self, ticker: str) -> str | None:
        entry = self._by_ticker.get(ticker)
        return entry.sector if entry else None

    def sectors(self) -> dict[str, list[str]]:
        out: dict[str, list[str]] = {}
        for e in self._entries:
            out.setdefault(e.sector, []).append(e.ticker)
        return out

    @classmethod
    def from_index_history(
        cls, path: Path | None = None, sectors_from_yaml: bool = True
    ) -> Universe:
        """POINT-IN-TIME evren — survivorship bias'siz (Bolum 15.2).

        `data/sp500_history.json` icindeki tarihsel endeks uyeliginden
        kurulur ve endekste BIR ARA bulunmus TUM sembolleri icerir —
        sonradan dusenler dahil.

        Neden onemli (olculdu):
          Yalnizca bugunku uyelere bakan bir evrende RASTGELE bir long
          giris +0.0144R uretiyor. Dusenler eklendiginde ayni rastgele
          giris -0.0322R'ye iniyor. Aradaki +0.0466R, tamamen evren
          seciminin eseridir ve duzeltilmezse her olcume eklenir.
        """
        target = path or (Path(__file__).resolve().parents[2] / "data" / "sp500_history.json")
        if not target.exists():
            raise FileNotFoundError(
                f"endeks gecmisi yok: {target}. Once "
                "`python scripts/build_index_history.py` calistirin."
            )
        import json

        payload = json.loads(target.read_text(encoding="utf-8"))
        all_tickers: set[str] = set()
        for snapshot in payload.get("snapshots", []):
            all_tickers.update(snapshot.get("tickers", []))

        sector_map: dict[str, str] = {}
        if sectors_from_yaml:
            try:
                sector_map = {
                    e.ticker: e.sector for e in cls.from_yaml()._entries
                }
            except FileNotFoundError:
                pass

        entries = [
            UniverseEntry(ticker=t, sector=sector_map.get(t, "unknown"))
            for t in sorted(all_tickers)
        ]
        benchmarks = cls.from_yaml().benchmarks if sectors_from_yaml else []
        return cls(entries, benchmarks)

    def filter_liquid(
        self,
        cfg: UniverseConfig,
        stats: dict[str, dict[str, float]],
        tradable: set[str] | None = None,
    ) -> list[str]:
        """Fiyat/hacim/epic filtrelerini uygular.

        Args:
            stats: ticker -> {"price": son kapanis, "dollar_volume": 20g
                ortalama dolar hacmi}. Istatistigi olmayan sembol ELENIR;
                "bilmiyorum" durumunda islem yapmamak varsayilandir.
            tradable: brokerda epic'i cozulmus semboller. `cfg.
                require_tradable_epic` True ve bu None ise hicbir sembol
                gecmez — sessizce tum evreni gecirmek yerine gurultulu
                bos sonuc dondururuz.
        """
        if cfg.require_tradable_epic and tradable is None:
            return []

        out: list[str] = []
        for e in self._entries:
            s = stats.get(e.ticker)
            if not s:
                continue
            price = s.get("price", 0.0)
            dv = s.get("dollar_volume", 0.0)
            if not (cfg.price_min_usd <= price <= cfg.price_max_usd):
                continue
            if dv < cfg.min_daily_volume_usd:
                continue
            if cfg.require_tradable_epic and e.ticker not in (tradable or set()):
                continue
            out.append(e.ticker)
        return out[: cfg.max_symbols_scanned]
