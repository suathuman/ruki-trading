#!/bin/bash
# Kabuk gecmisinden anahtar benzeri satirlari temizler.
#
# NEDEN: bir anahtar yanlislikla komut olarak yazildiginda
# ~/.zsh_history dosyasina duser ve orada kalir. Dosya duz metindir;
# yedeklere, ekran goruntulerine ve "gecmise bakma" aliskanligina
# acilir.
#
# Bu betik SILMEDEN ONCE yedek alir ve neyi sildigini gosterir.

set -e
HISTFILE="${HISTFILE:-$HOME/.zsh_history}"

if [ ! -f "$HISTFILE" ]; then
    echo "Gecmis dosyasi bulunamadi: $HISTFILE"
    exit 1
fi

BACKUP="${HISTFILE}.yedek-$(date +%Y%m%d%H%M%S)"
cp "$HISTFILE" "$BACKUP"
chmod 600 "$BACKUP"

# 12+ karakterli, bosluksuz, harf+rakam karisik satirlar: anahtar adayi.
PATTERN='[A-Za-z0-9]{12,}'

echo "Anahtar benzeri satirlar (komut olarak taninmayan):"
grep -nE "^:[^;]*;[A-Za-z0-9]{12,}$" "$HISTFILE" | sed 's/;.*/;<GIZLENDI>/' || true
echo

COUNT=$(grep -cE "^:[^;]*;[A-Za-z0-9]{12,}$" "$HISTFILE" || true)
if [ "$COUNT" = "0" ]; then
    echo "Temizlenecek satir yok."
    rm "$BACKUP"
    exit 0
fi

grep -vE "^:[^;]*;[A-Za-z0-9]{12,}$" "$HISTFILE" > "${HISTFILE}.tmp"
mv "${HISTFILE}.tmp" "$HISTFILE"
chmod 600 "$HISTFILE"

echo "$COUNT satir silindi."
echo "Yedek: $BACKUP"
echo
echo "Yedegi de silmek icin:  rm '$BACKUP'"
echo "Acik terminallerde gecmis bellekte kalir; yeni terminal acin."
