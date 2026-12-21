"""Shadow mode kalici depolama.

Ayri bir JSONL dosyasi kullanilir (`data/shadow_signals.jsonl`), islem
defteri tablosu degil. Gerekce:

  - Shadow sinyalleri ISLEM DEGILDIR; `trades` tablosuna karismalari
    PnL, kalibrasyon ve Reflect hesaplarini kirletirdi.
  - JSONL append-only: kayitlar sonradan toplu olarak yeniden
    yazilamaz. Ex-ante disiplini (Bolum 17.1) icin bu bir ozelliktir.
  - Dosya insan tarafindan okunabilir; shadow mode'un tum degeri
    denetlenebilir olmasindan gelir.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path

from src.shadow.recorder import ShadowEvaluation, ShadowSignal
from src.utils.timeutils import ensure_utc

log = logging.getLogger(__name__)

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "data" / "shadow_signals.jsonl"


class ShadowStore:
    """Append-only shadow sinyal deposu."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or DEFAULT_PATH
        self.path.parent.mkdir(parents=True, exist_ok=True)

    # ---- okuma ----

    def load(self) -> list[ShadowSignal]:
        if not self.path.exists():
            return []
        records: dict[str, ShadowSignal] = {}
        for line in self.path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                payload = json.loads(line)
            except json.JSONDecodeError:
                log.warning("bozuk shadow satiri atlandi")
                continue
            try:
                record = ShadowSignal.from_dict(payload)
            except (KeyError, TypeError, ValueError, AttributeError):
                log.warning("gecersiz sema shadow satiri atlandi")
                continue
            # Append-only: ayni kimlik icin SON kayit gecerlidir
            # (olgunlastirma bir guncelleme satiri yazar).
            records[record.signal_id] = record
        return list(records.values())

    def existing_ids(self) -> set[str]:
        return {s.signal_id for s in self.load()}

    # ---- yazma ----

    def append(self, record: ShadowSignal) -> bool:
        """Yeni sinyali ekler. Ayni kimlik zaten varsa YAZMAZ."""
        if record.signal_id in self.existing_ids():
            return False
        self._write(record)
        return True

    def append_many(self, records: list[ShadowSignal]) -> int:
        existing = self.existing_ids()
        written = 0
        for record in records:
            if record.signal_id in existing:
                continue
            self._write(record)
            existing.add(record.signal_id)
            written += 1
        return written

    def update(self, record: ShadowSignal) -> None:
        """Olgunlastirilmis kaydi ekler (append-only guncelleme)."""
        self._write(record)

    def _write(self, record: ShadowSignal) -> None:
        with self.path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record.as_dict(), ensure_ascii=False) + "\n")

    # ---- degerlendirme ----

    def pending(self, as_of: datetime | None = None) -> list[ShadowSignal]:
        """Olgunlasma zamani gelmis ama henuz islenmemis sinyaller."""
        reference = ensure_utc(as_of).date() if as_of else datetime.now().date()
        return [
            s for s in self.load()
            if not s.is_matured and s.matures_on <= reference
        ]

    def evaluate(
        self,
        strategy: str | None = None,
        required_sample: int = 100,
        include_backfill: bool = False,
    ) -> ShadowEvaluation:
        """Taze orneklemi degerlendirir.

        Args:
            include_backfill: VARSAYILAN FALSE ve oyle kalmali. Backfill
                kayitlari, stratejinin parametrelerinin secildigi
                donemden gelir; degerlendirmeye katilmalari coklu test
                sorununu cozmus gibi gosterir — oysa cozmez.
        """
        records = self.load()
        if strategy:
            records = [s for s in records if s.strategy == strategy]

        backfill_count = sum(1 for s in records if s.is_backfill)
        if not include_backfill:
            records = [s for s in records if not s.is_backfill]

        matured = [s for s in records if s.is_matured]
        pending = len(records) - len(matured)
        started = min((s.recorded_at for s in records), default=None)
        versions = {s.strategy_version for s in records}

        return ShadowEvaluation(
            strategy=strategy or "tum stratejiler",
            strategy_version=", ".join(sorted(versions)) if versions else "-",
            matured=matured,
            pending=pending,
            started_at=started,
            required_sample=required_sample,
            backfill_count=backfill_count,
        )

    def stats(self) -> dict:
        records = self.load()
        by_strategy: dict[str, int] = {}
        for record in records:
            by_strategy[record.strategy] = by_strategy.get(record.strategy, 0) + 1
        return {
            "toplam": len(records),
            "olgunlasan": sum(1 for s in records if s.is_matured),
            "bekleyen": sum(1 for s in records if not s.is_matured),
            "strateji_bazinda": by_strategy,
            "dosya": str(self.path),
        }
