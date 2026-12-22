#!/usr/bin/env python
"""RUKI KONTROL — durdur, duraklat, pozisyonlari kapat.

Telegram komutlarinin yerine gecer. Aradaki fark kasitlidir:

  Telegram'da `/killswitch` yazmak bir mesaj gondermekti — yanlislikla,
  yanlis sohbete, ya da telefonun cebinde tetiklenebilirdi.

  Burada her yikici eylem ACIKCA onaylanir. Otonom bir sistemi
  durdurmak nadir ve ciddi bir karardir; bir tusa basmak kadar kolay
  OLMAMALIDIR.

KOMUTLAR:
    --status        durum ozeti (scripts/status.py'nin kisasi)
    --pause         yeni islem alma, aciklari TUT
    --resume        duraklatmayi kaldir
    --killswitch    kill switch: yeni emir yok + acik emirler iptal
    --reset "NOT"   kill switch'i ELLE kapat (not zorunlu: ne duzeltildi?)
    --reset "NOT" --rebase-peak
                    reset + tepe ozkaynagi MEVCUT ozkaynaga cek (denetli, tek sefer).
                    Yalniz --reset ile birlikte gecerli.
    --flatten       TUM POZISYONLARI KAPAT (piyasa emriyle)

PAUSE ile KILLSWITCH farki (Bolum 11.7):
    pause      : yeni islem alinmaz, acik pozisyonlar KENDI stop/hedefine
                 gore yonetilmeye devam eder. Geri alinabilir.
    killswitch : yeni emir yok, bekleyen emirler iptal, kaldiracli
                 pozisyonlar kapatilir. Elle acilmayi gerektirir.

DRAWDOWN KILL'DEN CIKIS: duz --reset tepeyi KORUR; drawdown hala limitin
ustundeyse bot bir sonraki tick'te yeniden tetikler. Cikis icin
`--reset "NOT" --rebase-peak` gerekir: bot tepeyi o anki DEFTER ozkaynagina
indirir, risk durumuna yazar ve kritik alarm uretir (eski/yeni tepe + not).
Istek en fazla BIR KEZ uygulanir (islenince dosyadan silinir); duz --reset
bekleyen istegi temizler.

ETKI YOLU: --killswitch / --pause / --resume / --reset, kontrol durum
dosyasina (data/control_state.json, RUKI_CONTROL_STATE ile degisir) yazar.
Calisan bot bunu HER TICK'te okur (KillSwitch.sync). Bot kapaliysa bir
sonraki acilista okunur: devrede kalir, kendiliginden acilmaz.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dotenv import load_dotenv  # noqa: E402

load_dotenv()


def _confirm(action: str, consequence: str) -> bool:
    """Yikici eylem icin acik onay.

    Yazilmasi gereken metin eylemin ADIDIR; "y" degil. Bir harfe
    basmak refleks, kelime yazmak karardir.
    """
    print()
    print("!" * 68)
    print(f"  {action}")
    print(f"  SONUC: {consequence}")
    print("!" * 68)
    print()
    try:
        answer = input(f'  Onaylamak icin "{action}" yazin: ').strip()
    except (EOFError, KeyboardInterrupt):
        print("\n  Iptal edildi.")
        return False
    if answer != action:
        print("  Eslesmedi — hicbir sey yapilmadi.")
        return False
    return True


def _state_path() -> Path:
    from src.risk.killswitch import default_state_path

    return default_state_path()


EXIT_REFUSED = 4  # durum dosyasi guvenle guncellenemedi; HICBIR SEY yazilmadi


class StateUnavailable(Exception):
    """Durum dosyasi bu komut icin guvenle guncellenemez; hicbir sey yazilmadi."""


def _read_state(path: Path) -> tuple[str, dict, bytes, Exception | None]:
    """Dosyayi TEK okumada siniflar: ("ok"|"missing"|"unreadable"|"corrupt", veri, ham, hata).

    Dogrulama `src.risk.killswitch.load_state` ile ayni kurallari izler
    (kok dict; `engaged`/`operator_paused` varsa bool). Iki ayri okuma
    yapilmaz: "ilk okuma hata, ikincisi basarili" araligi gecerli bir
    dosyanin bozuk sanilmasina yol aciyordu.
    """
    try:
        raw = Path(path).read_bytes()
    except FileNotFoundError:
        return "missing", {}, b"", None
    except OSError as exc:
        return "unreadable", {}, b"", exc
    try:
        data = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError) as exc:  # UnicodeDecodeError, JSONDecodeError, asiri derinlik
        return "corrupt", {}, raw, exc
    if not isinstance(data, dict):
        return "corrupt", {}, raw, ValueError("kok nesne dict degil")
    for key in ("engaged", "operator_paused"):
        if key in data and not isinstance(data[key], bool):
            return "corrupt", {}, raw, ValueError(f"'{key}' bool degil")
    return "ok", data, raw, None


def _load_for_update(path: Path, *, intent: str) -> dict:
    """Mevcut durumu okur; okunamazsa guvenligi GEVSETECEK bir yazimi reddeder.

    intent:
      "kill"    — --killswitch: acil durdurma; asla engellenmez.
      "tighten" — --pause.
      "loosen"  — --resume.
      "repair"  — --reset: bozuk dosyayi bilerek onarir.

    Onceden her hata `{}` donduruyordu. Gecici bir okuma hatasinda (disk
    dolu, USB/IO hatasi) `--pause` dosyayi `{"operator_paused": true}` ile
    yeniden yaziyor ve DEVREDEKI kill switch'i (`engaged: true`) siliyordu.

    Kurallar (reddedilen komut HICBIR SEY yazmaz, cikis EXIT_REFUSED):
      - OKUNAMIYOR (OSError): yalniz "kill" devam eder ve bos durumdan
        baslar (dosyadaki diger alanlar okunamadigi icin kaybolabilir; yuksek
        sesle uyarilir). Digerleri reddedilir.
      - BOZUK: bot bozuk dosyayi zaten giris blogu sayar (fail-safe).
        --pause/--resume dosyayi yeniden yazarsa bu blok kalkardi: reddedilir.
        "kill" ve "repair" once okunan baytlarin KOPYASINI yazar
        (`<ad>.corrupt-<ns>`), sonra bos durumdan baslar. Yedek yazilamazsa
        "repair" reddedilir; "kill" yine devam eder.
    """
    import time

    status, data, raw, err = _read_state(path)
    if status in ("ok", "missing"):
        return data
    if status == "unreadable":
        if intent == "kill":
            print(f"  UYARI: durum dosyasi okunamadi ({err}); kill switch bos durumdan yaziliyor,"
                  " dosyadaki diger alanlar (duraklatma, rebase istegi) kaybolabilir.",
                  file=sys.stderr)
            return {}
        raise StateUnavailable(
            f"durum dosyasi okunamadi ({err}). Tekrar deneyin; surerse diski kontrol edin, "
            'dosya okunur olunca gerekirse --reset "NOT". Acil durdurma icin --killswitch calisir.'
        )
    if intent not in ("kill", "repair"):
        raise StateUnavailable(
            f"durum dosyasi bozuk ({err}); bot bunu zaten giris blogu sayar. Bu komut onu "
            'yeniden yazip blogu kaldirirdi. Dosyayi inceleyin; onarmak icin --reset "NOT", '
            "acil durdurma icin --killswitch."
        )
    bak = Path(path).with_name(f"{Path(path).name}.corrupt-{time.time_ns()}")
    try:
        bak.write_bytes(raw)
    except OSError as cp_exc:
        if intent != "kill":
            raise StateUnavailable(
                f"bozuk durum dosyasinin yedegi alinamadi ({cp_exc}); hicbir sey yazilmadi"
            ) from cp_exc
        print(f"  UYARI: bozuk dosyanin yedegi alinamadi ({cp_exc}).", file=sys.stderr)
    else:
        print(f"  UYARI: bozuk durum dosyasi yedeklendi: {bak}")
    return {}


def _write_request(path: Path, *, intent: str, remove: tuple[str, ...] = (),
                   base: dict | None = None, **changes: object) -> None:
    from src.risk.killswitch import write_state

    data = dict(base) if base is not None else _load_for_update(path, intent=intent)
    for key in remove:
        data.pop(key, None)
    data.update(changes)
    write_state(path, data)


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except StateUnavailable as exc:
        print(f"  REDDEDILDI: {exc}", file=sys.stderr)
        return EXIT_REFUSED


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ruki kontrol")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--status", action="store_true")
    group.add_argument("--pause", action="store_true",
                       help="yeni islem alma, aciklari tut")
    group.add_argument("--resume", action="store_true")
    group.add_argument("--killswitch", action="store_true",
                       help="kill switch devreye al")
    group.add_argument("--reset", metavar="NOT",
                       help="kill switch'i elle kapat; NOT zorunlu (ne duzeltildi?)")
    group.add_argument("--flatten", action="store_true",
                       help="TUM pozisyonlari piyasa emriyle kapat")
    parser.add_argument("--rebase-peak", action="store_true",
                        help="--reset ile: tepe ozkaynagi mevcut ozkaynaga cek (drawdown kill'den cikis)")
    parser.add_argument("--yes", action="store_true",
                        help="onay sorma (otomasyon icin)")
    args = parser.parse_args(argv)

    if args.reset is not None and not args.reset.strip():
        parser.error("--reset icin bos olmayan bir not gerekli: ne duzeltildi?")

    if args.rebase_peak and args.reset is None:
        parser.error("--rebase-peak yalniz --reset \"NOT\" ile birlikte kullanilabilir")

    from src.utils.timeutils import now_utc

    path = _state_path()

    from src.monitoring.alerts import AlertLog

    alerts = AlertLog()

    if args.status:
        from subprocess import call

        return call([sys.executable, str(Path(__file__).parent / "status.py")])

    if args.pause:
        _write_request(path, intent="tighten", operator_paused=True,
                       operator_paused_at=now_utc().isoformat())
        alerts.warning("DURAKLATILDI (elle) — yeni islem alinmayacak",
                       source="control")
        print("  Duraklatma istegi durum dosyasina yazildi:")
        print(f"  {path}")
        print("  Calisan bot bir sonraki tick'te (birkac sn) uygular; kapaliysa")
        print("  acilista uygular. Acik pozisyonlar kendi stop/hedefine gore")
        print("  yonetilmeye devam eder. Kaldirmak icin: --resume")
        return 0

    if args.resume:
        _write_request(path, intent="loosen", operator_paused=False,
                       operator_paused_at=now_utc().isoformat())
        alerts.send("Duraklatma kaldirildi (elle)", source="control")
        print("  Devam istegi durum dosyasina yazildi; bot bir sonraki tick'te uygular.")
        print("  (Kill switch devredeyse bu komut onu ACMAZ; icin --reset kullanin.)")
        return 0

    if args.killswitch:
        if not args.yes and not _confirm(
            "KILLSWITCH",
            "Yeni emir alinmaz, bekleyen emirler iptal edilir, "
            "kaldiracli pozisyonlar kapatilir. Elle acilmasi gerekir.",
        ):
            return 1
        current = _load_for_update(path, intent="kill")
        if not current.get("engaged"):
            _write_request(path, intent="kill", base=current, engaged=True, reset=None, event={
                "source": "manual",
                "reason": "user_command",
                "message": "scripts/control.py --killswitch",
                "at": now_utc().isoformat(),
                "context": {},
            })
        alerts.critical("KILL SWITCH elle devreye alindi", source="control")
        print("  Kill switch istegi durum dosyasina yazildi:")
        print(f"  {path}")
        print("  Calisan bot bir sonraki tick'te (birkac sn) uygular: emirler iptal,")
        print("  pozisyonlar kapatilir. Bot kapaliysa acilista DEVREDE baslar.")
        print('  Yeniden acmak icin: python scripts/control.py --reset "ne duzeltildi"')
        return 0

    if args.reset is not None:
        stamp = now_utc().isoformat()
        changes: dict = {"engaged": False, "reset": {"note": args.reset.strip(), "at": stamp}}
        if args.rebase_peak:
            changes["rebase_request"] = {"note": args.reset.strip(), "at": stamp}
        # Duz --reset, bekleyen (bayat) bir rebase istegini TEMIZLER: aksi halde
        # eski bir --rebase-peak, sonraki bir kill'den sonra tepeyi ezerdi.
        _write_request(path, intent="repair", remove=() if args.rebase_peak else ("rebase_request",), **changes)
        alerts.warning(f"KILL SWITCH elle kapatildi: {args.reset.strip()}",
                       source="control")
        print("  Reset istegi durum dosyasina yazildi.")
        if args.rebase_peak:
            print("  TEPE REBASE istendi: bot tepeyi mevcut defter ozkaynagina ceker (bir kez).")
        else:
            print("  Tepe KORUNUR: drawdown hala limit ustundeyse bot yeniden tetikler;")
            print('  o durumda --reset "NOT" --rebase-peak kullanin.')
        print("  Calisan bot bir sonraki tick'te uygular; kapaliysa temiz acilir.")
        return 0

    if args.flatten:
        if not args.yes and not _confirm(
            "FLATTEN",
            "TUM acik pozisyonlar PIYASA EMRIYLE kapatilir. "
            "Bu geri alinamaz ve slipaj maliyeti dogurur.",
        ):
            return 1
        # ARGUMANLAR GECIRILIR.
        #
        # Onceden hicbiri gecirilmiyordu ve `emergency_flatten.py`
        # `--env`i ZORUNLU tutuyor: komut her seferinde argparse
        # hatasiyla oluyordu. Yani "TUM pozisyonlari kapat" dugmesi
        # HIC calismamisti — operatorun elindeki son care, tam
        # ihtiyac duyuldugu anda kirikti.
        #
        # --confirm burada verilir cunku onayi kullanicidan zaten
        # BU betik aldi (yukaridaki _confirm); alt betige tekrar
        # sordurmak, otomasyonda sonsuza kadar bekleyen bir komut olurdu.
        import os
        from subprocess import call

        env = os.environ.get("RUKI_ENV", "demo")
        print(f"  Pozisyon kapatma calistiriliyor ({env})...")
        code = call([
            sys.executable,
            str(Path(__file__).parent / "emergency_flatten.py"),
            "--env", env,
            "--confirm",
        ])

        # ALARM SONUCU BILEREK yazilir.
        #
        # Onceden cagrIdan ONCE yaziliyordu: komut argparse hatasiyla
        # olse bile alarm defterine "FLATTEN elle calistirildi" gecmis
        # oluyordu. Yapilmamis bir mudahaleyi yapilmis gibi kaydetmek,
        # hic kaydetmemekten kotudur — operator pozisyonlarin
        # kapatildigini sanir.
        if code == 0:
            alerts.critical("FLATTEN elle calistirildi", source="control")
        elif code == 3:  # emergency_flatten.EXIT_NOTHING_SEEN
            alerts.warning(
                "FLATTEN: brokerde acik pozisyon gorunmedi (bos liste) — hicbir sey "
                "kapatilmadi; brokerde ELLE dogrula",
                source="control",
            )
            print("  Brokerde pozisyon gorunmedi; hicbir sey kapatilmadi. ELLE kontrol et.")
        else:
            alerts.critical(
                f"FLATTEN BASARISIZ (cikis {code}) — POZISYONLAR ACIK OLABILIR",
                source="control",
            )
            print("  BASARISIZ. Pozisyonlari brokerde ELLE kontrol et.")
        return code

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
