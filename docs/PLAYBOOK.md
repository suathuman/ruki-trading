# Felaket Senaryosu Playbook'u (Bölüm 20.5)

> "Yazılı ve test edilmiş olmalı."

Her senaryo için: sistem ne yapar, **sen** ne yaparsın.

---

## 1. Flash crash

**Sistem:** Kriz rejimi tespit eder (VIX > 30 veya SPX günlük −%3) → yeni pozisyon
yok (`size_multiplier = 0`). Mevcut pozisyonların stopları **broker tarafındadır**,
internet kesilse bile çalışır.

**Sen:** Telegram alarmını bekle. Müdahale etme — kriz rejiminde sistem zaten
pozisyon açmıyor.

**Doğrula:** `/status` → rejim, `/positions` → stoplar duruyor mu.

---

## 2. Broker API kesintisi

**Sistem:** Mutabakat broker'ı okuyamaz → kill switch tetiklenir → Telegram kritik
alarm.

**Sen:**
1. Capital.com platformunu **manuel** aç, pozisyonları gör.
2. Stopların yerinde olduğunu doğrula.
3. API geri geldiğinde: `/status` → mutabakat temiz mi.
4. Kill switch'i **elle** sıfırla (operatör notu zorunlu).

---

## 3. VPS çökmesi

**Sistem:** systemd yeniden başlatır (`Restart=always`). Healthcheck 3 ardışık
başarısızlıkta konteyneri yeniden kurar.

**Sen:** 5 dakikada geri gelmezse:
```bash
python scripts/emergency_flatten.py --env live --dry-run
python scripts/emergency_flatten.py --env live --confirm
```
Bu betik orkestratörden **bağımsız** çalışır ve yerel duruma güvenmez.
Çıkış `3` = brokerde hiç pozisyon görünmedi: hesap gerçekten düz **ya da** API boş liste
döndürüyor. Her iki durumda da brokerin web arayüzünden elle doğrula.

---

## 4. Çift emir

**Sistem:** `dealReference` idempotency engeller (aynı sinyal + aynı boyut = aynı
referans). Geçerse 60 saniyelik mutabakat yakalar.

**Sen:** Broker'dan manuel doğrula. İki pozisyon varsa birini kapat, sonra
`/pause` ile sistemi durdur ve sebebini araştır.

---

## 5. Hayalet pozisyon (brokerda var, yerelde yok)

**Sistem:** Mutabakat alarmı → yeni işlem durur → **brokerın hali doğru kabul
edilir** → yerel durum düzeltilir. Düzeltilemezse kill switch.

**Sen:** Manuel eşitleme. `Reconciler.clear_halt("<ne düzeltildi>")` — operatör
notu zorunlu.

**Neden broker doğru kabul edilir:** Para orada. Yerel kayıt bir görüştür,
brokerın kaydı gerçekliktir.

---

## 6. Yön uyuşmazlığı (yerelde long, brokerda short)

**Sistem:** **Otomatik düzeltilmez.** Kill switch tetiklenir.

**Sen:** Bu, sistemin kendi durumu hakkında temelden yanıldığı anlamına gelir.
Pozisyonu manuel kapat, işlem defterini incele, sebebi bulmadan sistemi açma.

---

## 7. Stopsuz pozisyon

**Sistem:** Mutabakat yakalar → kill switch.

**Sen:** Broker'da **derhal** stop koy. Sonra `order_manager` loglarına bak:
bracket emri neden reddedildi?

---

## 8. İnternet kesintisi

**Sistem:** Broker tarafındaki stoplar korur. Lokal stop **kullanılmaz** — bu
senaryo tam olarak bu yüzden.

**Sen:** —

---

## 9. Feed kopması

**Sistem:** `FeedHeartbeat` sessizliği ölçer → bayat veri (>5 sn) risk motorunda
karartma → yeni pozisyon yok. Uzun sessizlik → kill switch.

**Sen:** Veri sağlayıcı durumunu kontrol et. İki kaynak çelişiyorsa (Bölüm 20.4)
işlem durur — bu doğru davranış.

---

## 10. Drawdown limiti (%10)

**Sistem:** TAM DURUŞ. Kill switch otomatik tetiklenir.

**Sen:** **Manuel yeniden başlatma gerekir.** Önce Reflect raporunu koş:
```bash
python scripts/run_reflect.py --monthly
```
Hata dağılımına bak. Hepsi E kategorisiyse (doğru karar, kötü sonuç) hiçbir
parametre değiştirme — Bölüm 17.3.

---

## Kill switch sonrası yeniden başlatma

Kill switch **kendiliğinden geri dönmez.** Sıra:

1. Neyin tetiklediğini anla (`/status`, `system_events` tablosu).
2. Kök sebebi düzelt.
3. Mutabakatın temiz olduğunu doğrula.
4. Operatör notuyla sıfırla — not boşsa reset reddedilir.

```python
kill.reset("feed bağlantısı düzeltildi, mutabakat temiz, 3 kez doğrulandı")
```
