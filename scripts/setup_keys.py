#!/usr/bin/env python
"""Anahtar girisi — degerler ekrana ve gecmise DUSMEDEN .env'e yazilir.

NEDEN BOYLE BIR BETIK:
  Anahtari elle .env'e yazmak calisir ama iki risk tasir:
    - metin editorunde acikken ekran goruntusu/paylasim
    - `export CAPITAL_API_KEY=...` gibi bir komut kabuk gecmisine yazilir

  Burada girdi `getpass` ile alinir: yazarken ekranda GORUNMEZ, kabuk
  gecmisine girmez, bu betigin ciktisinda da yer almaz.

  Mevcut .env korunur; yalnizca girilen alanlar guncellenir. Bos
  birakilan alan DEGISMEZ — yani tek bir anahtari degistirmek icin
  digerlerini yeniden yazmak gerekmez.

Kullanim:
    ruki setup_keys
    ruki setup_keys --only CAPITAL_API_KEY
"""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import sys
from getpass import getpass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = ROOT / ".env"
EXAMPLE_PATH = ROOT / ".env.example"

# (degisken, aciklama, gizli mi)
FIELDS = [
    ("CAPITAL_API_KEY", "Capital.com API anahtari", True),
    ("CAPITAL_IDENTIFIER", "Capital.com hesap e-postasi", False),
    ("CAPITAL_PASSWORD", "custom password (HESAP SIFRESI DEGIL)", True),
]


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        values[key.strip()] = value
    return values


def write_env(path: Path, updates: dict[str, str]) -> None:
    """Mevcut dosyanin duzenini KORUYARAK gunceller.

    Satirlari yeniden uretmek yerine yerinde degistirir; boylece
    yorumlar ve siralama kaybolmaz.
    """
    if not path.exists() and EXAMPLE_PATH.exists():
        shutil.copy(EXAMPLE_PATH, path)

    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    seen: set[str] = set()
    out: list[str] = []

    for line in lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.partition("=")[0].strip()
            if key in updates:
                out.append(f"{key}={updates[key]}")
                seen.add(key)
                continue
        out.append(line)

    for key, value in updates.items():
        if key not in seen:
            out.append(f"{key}={value}")

    path.write_text("\n".join(out) + "\n", encoding="utf-8")
    # Yalnizca sahibi okuyabilsin.
    path.chmod(stat.S_IRUSR | stat.S_IWUSR)


def main() -> int:
    parser = argparse.ArgumentParser(description="Anahtarlari .env'e yaz")
    parser.add_argument("--only", help="yalnizca bu degiskeni sor")
    args = parser.parse_args()

    fields = FIELDS
    if args.only:
        fields = [f for f in FIELDS if f[0] == args.only]
        if not fields:
            print(f"Bilinmeyen alan: {args.only}")
            print(f"Secenekler: {', '.join(f[0] for f in FIELDS)}")
            return 1

    existing = read_env(ENV_PATH)

    print("=" * 68)
    print("ANAHTAR GIRISI")
    print("=" * 68)
    print()
    print("  Girdiginiz degerler EKRANDA GORUNMEZ ve kabuk gecmisine")
    print("  yazilmaz. Dogrudan .env dosyasina gider.")
    print()
    print("  Bos birakip Enter'a basarsaniz o alan DEGISMEZ.")
    print()

    updates: dict[str, str] = {}
    for name, description, secret in fields:
        current = existing.get(name, "")
        state = f"(su an dolu, {len(current)} karakter)" if current else "(su an bos)"
        print(f"  {name}  {state}")
        print(f"    {description}")
        try:
            value = getpass("    > ") if secret else input("    > ")
        except (EOFError, KeyboardInterrupt):
            print("\n\n  Iptal edildi, hicbir sey yazilmadi.")
            return 1
        value = value.strip()
        if value:
            updates[name] = value
        print()

    if not updates:
        print("  Hicbir deger girilmedi, dosya degismedi.")
        return 0

    write_env(ENV_PATH, updates)

    print("-" * 68)
    print(f"  {len(updates)} alan yazildi: {', '.join(sorted(updates))}")
    print(f"  Dosya: {ENV_PATH}  (izin: yalnizca sahibi)")
    print()
    print("  Sirada:")
    print("      ruki check_env")
    print("      ruki verify_demo --with-order")
    print("=" * 68)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
