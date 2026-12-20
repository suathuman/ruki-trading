#!/bin/bash
# Ruki'yi macOS launchd servisi olarak kurar.
#
# NEDEN SERVIS:
#   Sistem otonom calisacak ve piyasa saatlerini KENDI biliyor
#   (borsa takvimi + mekan saatleri). Yani "borsa acilinca baslat"
#   diye bir zamanlayiciya gerek yok — surekli calisir, kapaliyken
#   bekler, acilinca islem yapar.
#
#   launchd'nin katkisi dayaniklilik: makine yeniden baslarsa
#   otomatik kalkar, surec cokerse yeniden baslatilir.
#
# KALDIRMAK ICIN:
#   launchctl unload ~/Library/LaunchAgents/com.ruki.trader.plist
#   rm ~/Library/LaunchAgents/com.ruki.trader.plist

set -e
cd "$(dirname "$0")/.."
PROJECT="$(pwd)"
PLIST="$HOME/Library/LaunchAgents/com.ruki.trader.plist"

if [ ! -f "$PROJECT/.env" ]; then
    echo "HATA: .env yok. Once: ruki setup_keys"
    exit 1
fi

ENV_VALUE=$(grep '^RUKI_ENV=' "$PROJECT/.env" | cut -d= -f2)
if [ "$ENV_VALUE" != "demo" ]; then
    echo "HATA: RUKI_ENV=$ENV_VALUE. Servis yalnizca demo icin kurulur."
    echo "Canli mod servise alinmaz — elle ve bilincli baslatilmalidir."
    exit 1
fi

mkdir -p "$PROJECT/logs"
mkdir -p "$HOME/Library/LaunchAgents"

cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.ruki.trader</string>

    <key>ProgramArguments</key>
    <array>
        <string>$PROJECT/.venv/bin/python</string>
        <string>-m</string>
        <string>src.orchestrator</string>
        <string>--env</string>
        <string>demo</string>
    </array>

    <key>WorkingDirectory</key>
    <string>$PROJECT</string>

    <key>EnvironmentVariables</key>
    <dict>
        <key>RUKI_ENV</key>
        <string>demo</string>
        <key>PYTHONUNBUFFERED</key>
        <string>1</string>
    </dict>

    <key>RunAtLoad</key>
    <true/>

    <!-- KOSULSUZ yeniden baslat.
         
         Onceden `SuccessfulExit: false` kullaniliyordu: "yalnizca
         BASARISIZ cikista yeniden baslat". Bu, gercek bir olayda
         sistemi bir gunlugune oldurdu:
         
           2026-09-06 22:59 — gecici ag hatasi kill switch'i
           tetikledi, surec DUZGUN kapandi (cikis kodu 0), launchd
           bunu "basarili cikis" sayip yeniden BASLATMADI. Sistem
           Salı gunu boyunca — ilk gercek islem gunu — olu kaldi.
         
         Otonom bir sistemde sessiz olum, yanlis islemden pahalidir:
         yanlis islem gorunur, olum gorunmez. -->
    <key>KeepAlive</key>
    <true/>

    <!-- Cok hizli yeniden baslatma dongusune girmesin. -->
    <key>ThrottleInterval</key>
    <integer>30</integer>

    <!-- Python'un logging modulu varsayilan olarak stderr'e yazar.
         Iki ayri dosya, tum loglarin "error.log"da toplanmasina ve
         "ruki.log neden bos" sorusuna yol aciyordu. Tek dosya. -->
    <key>StandardOutPath</key>
    <string>$PROJECT/logs/ruki.log</string>
    <key>StandardErrorPath</key>
    <string>$PROJECT/logs/ruki.log</string>
</dict>
</plist>
PLISTEOF

launchctl unload "$PLIST" 2>/dev/null || true
launchctl load "$PLIST"

# --- GUNLUK VERI BAKIMI -------------------------------------------------
#
# Orkestrator veriyi YENILEMEZ; DB'den okur. Bakim ayri bir surectir
# cunku indirme ana donguyu bloklarsa watchdog (60 sn) kill switch
# tetikler ve veri tazeleme arizasi islem sistemini durdurmamalidir.
#
# Saat 23:30 yerel: ABD seansi kapali (22:00 CET), Capital.com mekan
# seansi da bitmis. Veri tam gun olarak yerlesmis olur.
MAINT_PLIST="$HOME/Library/LaunchAgents/com.ruki.maintenance.plist"

cat > "$MAINT_PLIST" <<MAINTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN"
  "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key>
    <string>com.ruki.maintenance</string>

    <key>ProgramArguments</key>
    <array>
        <string>$PROJECT/.venv/bin/python</string>
        <string>$PROJECT/scripts/daily_maintenance.py</string>
    </array>

    <key>WorkingDirectory</key>
    <string>$PROJECT</string>

    <key>EnvironmentVariables</key>
    <dict>
        <key>RUKI_ENV</key>
        <string>demo</string>
        <key>PYTHONUNBUFFERED</key>
        <string>1</string>
    </dict>

    <key>StartCalendarInterval</key>
    <dict>
        <key>Hour</key>
        <integer>23</integer>
        <key>Minute</key>
        <integer>30</integer>
    </dict>

    <!-- Makine o saatte kapaliysa acilir acilmaz calissin: veri
         bosluguyla islem yapmaktansa gec tazelemek iyidir. -->
    <key>RunAtLoad</key>
    <false/>

    <key>StandardOutPath</key>
    <string>$PROJECT/logs/bakim.log</string>
    <key>StandardErrorPath</key>
    <string>$PROJECT/logs/bakim.log</string>
</dict>
</plist>
MAINTEOF

launchctl unload "$MAINT_PLIST" 2>/dev/null || true
launchctl load "$MAINT_PLIST"

echo "======================================================================"
echo "RUKI SERVIS OLARAK KURULDU"
echo "======================================================================"
echo
echo "  Servis: com.ruki.trader"
echo "  Plist : $PLIST"
echo "  Log   : $PROJECT/logs/ruki.log"
echo
echo "  Sistem SUREKLI calisir. Piyasa saatlerini kendi bilir:"
echo "    - borsa takvimi (ABD seansi)"
echo "    - mekan saatleri (Capital.com CFD takvimi)"
echo "  Ikisi de acik olmadan emir gondermez."
echo
echo "  KOMUTLAR:"
echo "    ruki status              durum ve alarmlar"
echo "    ruki control --killswitch    durdur"
echo "    tail -f logs/ruki.log    canli log"
echo "    launchctl list | grep ruki   servisler calisiyor mu"
echo "    ruki daily_maintenance   veriyi elle tazele"
echo
echo "  GUNLUK BAKIM: her aksam 23:30 (mumlar + surprizler + opsiyon)"
echo "    log: $PROJECT/logs/bakim.log"
echo
echo "  KALDIRMAK:"
echo "    launchctl unload $PLIST"
echo "    launchctl unload $MAINT_PLIST"
echo "======================================================================"
