"""Kaynak toplama (Bolum 16.2 adim 1) — HUKUKI SINIRLAR KODA GOMULU.

Bolum 16.1'in hukuki siniri:

  "YouTube kullanim sartlari OTOMATIK INDIRMEYI YASAKLIYOR. Ucretli
   kurslari indirip islemek TELIF IHLALI. Yalnizca su kaynaklar
   kullanilir: YouTube resmi API'sinin izin verdigi altyazilar, halka
   acik bloglar, satin alinmis kitaplar, akademik makaleler (SSRN,
   arXiv q-fin)."

Bu modul izin verilmeyen kaynagi REDDEDER — bir uyari yazip devam etmez.
Hukuki sinir, unutulabilecek bir yorum degil, calisma zamani kisitidir.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from pathlib import Path

from src.utils.timeutils import now_utc

log = logging.getLogger(__name__)


class SourceType(str, Enum):
    """Izin verilen kaynak turleri (Bolum 16.1)."""

    YOUTUBE_CAPTION_API = "youtube_caption_api"  # resmi API, izinli altyazi
    PUBLIC_BLOG = "public_blog"                  # halka acik blog
    OWNED_BOOK = "owned_book"                    # satin alinmis kitap
    ACADEMIC_PAPER = "academic_paper"            # SSRN, arXiv q-fin
    OWN_REFLECT = "own_reflect"                  # Ruki'nin kendi analizi


# Bolum 16.1'de acikca yasaklananlar.
FORBIDDEN_PATTERNS = {
    "youtube_scrape": "YouTube kullanim sartlari otomatik indirmeyi yasakliyor",
    "paid_course": "ucretli kurs iceriginin islenmesi telif ihlali",
    "pirated": "korsan icerik",
    "yt_dlp": "resmi API disi video/altyazi indirme",
    "youtube-dl": "resmi API disi video/altyazi indirme",
}


class ForbiddenSourceError(RuntimeError):
    """Hukuken kullanilamayacak kaynak. Uyari degil, engel."""


@dataclass
class SourceDocument:
    """Hipotez cikarimi icin ham kaynak."""

    source_id: str
    source_type: SourceType
    title: str
    content: str
    url: str | None = None
    author: str | None = None
    published_at: datetime | None = None
    ingested_at: datetime = field(default_factory=now_utc)
    metadata: dict = field(default_factory=dict)

    @property
    def word_count(self) -> int:
        return len(self.content.split())


def assert_source_allowed(source_type: str, url: str | None = None) -> SourceType:
    """Kaynagin hukuken kullanilabilir oldugunu dogrular.

    Raises:
        ForbiddenSourceError: kaynak turu izinli listede degilse veya
            URL yasakli bir kalip iceriyorsa.
    """
    haystack = f"{source_type} {url or ''}".lower()
    for pattern, reason in FORBIDDEN_PATTERNS.items():
        if pattern in haystack:
            raise ForbiddenSourceError(f"yasakli kaynak ({pattern}): {reason}")

    try:
        return SourceType(source_type)
    except ValueError as exc:
        raise ForbiddenSourceError(
            f"izin verilmeyen kaynak turu {source_type!r}. Izinliler: "
            f"{[s.value for s in SourceType]} (Bolum 16.1)"
        ) from exc


class SourceIngester:
    """Yasal kaynaklari toplar. Baska hicbir sey yapmaz."""

    def __init__(self) -> None:
        self._documents: list[SourceDocument] = []

    @property
    def documents(self) -> list[SourceDocument]:
        return list(self._documents)

    def add(
        self,
        source_id: str,
        source_type: str,
        title: str,
        content: str,
        url: str | None = None,
        **metadata,
    ) -> SourceDocument:
        """Bir kaynagi havuza ekler. Yasak kaynakta patlar."""
        allowed = assert_source_allowed(source_type, url)
        doc = SourceDocument(
            source_id=source_id,
            source_type=allowed,
            title=title,
            content=content,
            url=url,
            metadata=metadata,
        )
        self._documents.append(doc)
        return doc

    def add_local_file(self, path: Path, source_type: str, title: str | None = None) -> SourceDocument:
        """Yerel dosyadan kaynak ekler (sahip olunan kitap, indirilmis makale)."""
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"kaynak dosya yok: {p}")
        return self.add(
            source_id=f"file:{p.name}",
            source_type=source_type,
            title=title or p.stem,
            content=p.read_text(encoding="utf-8", errors="replace"),
            url=None,
        )

    def add_arxiv(self, arxiv_id: str, session=None) -> SourceDocument | None:  # noqa: ANN001
        """arXiv q-fin ozeti (acik erisim, izinli).

        Yalnizca ozet (abstract) alinir; tam metin indirme bu modulun
        kapsaminda degil.
        """
        import xml.etree.ElementTree as ET

        import requests

        http = session or requests.Session()
        try:
            resp = http.get(
                "http://export.arxiv.org/api/query",
                params={"id_list": arxiv_id, "max_results": 1},
                timeout=20,
            )
            if resp.status_code != 200:
                log.warning("arxiv %s alinamadi: HTTP %s", arxiv_id, resp.status_code)
                return None
            ns = {"a": "http://www.w3.org/2005/Atom"}
            root = ET.fromstring(resp.text)
            entry = root.find("a:entry", ns)
            if entry is None:
                return None
            return self.add(
                source_id=f"arxiv:{arxiv_id}",
                source_type=SourceType.ACADEMIC_PAPER.value,
                title=(entry.findtext("a:title", "", ns) or "").strip(),
                content=(entry.findtext("a:summary", "", ns) or "").strip(),
                url=f"https://arxiv.org/abs/{arxiv_id}",
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("arxiv %s cekilemedi: %s", arxiv_id, exc)
            return None

    def stats(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for doc in self._documents:
            out[doc.source_type.value] = out.get(doc.source_type.value, 0) + 1
        return out
