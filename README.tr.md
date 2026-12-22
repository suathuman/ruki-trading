# RUKI — Otonom Hisse İşlem Sistemi

Spesifikasyon: [`ruki-proje-spesifikasyonu.md`](ruki-proje-spesifikasyonu.md) (v0.2)

> **Bu 2.000 dolar sermaye değil, eğitim bütçesidir.** Tamamı kaybedilirse hayat
> etkilenmemeli. Capital.com'un kendi açıklamasına göre perakende yatırımcı
> hesaplarının %82.67'si CFD işlemlerinde para kaybediyor.

---

## Sistemin üç altın kuralı

Bunlar koda gömülüdür ve testlerle zorlanır:

1. **Risk motoru zincirin sonundadır ve mutlak veto yetkisine sahiptir.**
   Hiçbir strateji, hiçbir Reflect hipotezi onu atlayamaz. Pozisyon açmanın tek
   yolu `RiskDecision.approved` — başka kod yolu yoktur.
2. **Learn ve Reflect'in ürettiği hiçbir şey doğrudan canlıya gitmez.**
   Hepsi backtest → istatistiksel eşik → shadow mode sırasını izler.
3. **Aynı `evaluate()` kodu backtest, paper ve canlıda çalışır.**
   Ayrı kod yazılırsa backtest yalan söyler.

---

## Hızlı başlangıç

```bash
# 1. Bağımlılıklar
python3.12 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt   # calisma + test araclari

# 2. Altyapı (Postgres + Redis)
cp .env.example .env
docker compose up -d postgres redis
.venv/bin/alembic upgrade head

# 3. Veri (anahtar GEREKMEZ — yfinance)
.venv/bin/python scripts/download_history.py --years 6

# 4. Backtest ve edge ölçümü
.venv/bin/python scripts/run_backtest.py --start 2021-01-01
.venv/bin/python scripts/measure_edge.py --detail          # ham edge + plasebo (asıl teşhis)
.venv/bin/python scripts/download_filings.py --years 6     # SEC EDGAR (anahtar gerekmez)
.venv/bin/python scripts/run_event_study.py                # "ikinci dalga" var mı?
.venv/bin/python scripts/run_gap_study.py                  # işlenebilir pencere
.venv/bin/python scripts/build_index_history.py            # survivorship'siz evren
.venv/bin/python scripts/measure_edge.py --survivorship-free
.venv/bin/python scripts/download_fundamentals.py           # SEC XBRL kazanç
.venv/bin/python scripts/run_pead_study.py                  # sürprize koşullu drift
.venv/bin/python scripts/run_shadow.py --report             # shadow mode durumu
.venv/bin/python scripts/run_intraday_gap.py                # gün içi boşluk şekli
.venv/bin/python scripts/check_health.py                   # veri tazeliği
.venv/bin/python scripts/tax_report.py --year 2026         # yıllık vergi raporu
.venv/bin/python scripts/run_backtest.py --env demo --profile demo_aggressive

# 5. Testler
RUKI_ENV=paper .venv/bin/python -m pytest tests/ -q

# 6. Sistem (mock broker, uçtan uca)
RUKI_ENV=paper .venv/bin/python -m src.orchestrator --env paper

# 7. Dashboard
.venv/bin/streamlit run src/monitoring/dashboard.py
```

---

## Demo hesaba bağlanma — adım adım

**Bugün yapılabilir.** Sistem hazır; eksik olan tek şey anahtarlar.

### 1. Capital.com hesabı (~20 dakika)

```
1. Capital.com'da hesap aç (demo otomatik gelir)
2. Ayarlar → Güvenlik → 2FA'yı AÇ          ← API anahtarı için ZORUNLU
3. Ayarlar → API → yeni anahtar üret
   (24 saatte en fazla 100 üretme denemesi hakkı var)
```

### 2. `.env` doldur

```bash
CAPITAL_API_KEY=...
CAPITAL_IDENTIFIER=eposta@adresin.com
CAPITAL_PASSWORD=...
RUKI_ENV=demo

# Önerilir (alarm için):
TELEGRAM_BOT_TOKEN=...      # BotFather'dan
TELEGRAM_CHAT_ID=...
```

### 3. Doğrula

```bash
RUKI_ENV=demo python scripts/verify_demo.py                # okuma testleri
RUKI_ENV=demo python scripts/verify_demo.py --with-order   # gerçek test emri
RUKI_ENV=demo python scripts/verify_demo.py --soak 30      # oturum dayanıklılığı
```

Sekiz kontrolü tek tek koşar: ortam kapısı, oturum, hesap, epic eşlemesi,
kotasyon, pozisyon/emir okuma, mutabakat, emir gönder-iptal.

### 4. Çalıştır

```bash
RUKI_ENV=demo python -m src.orchestrator --env demo
```

---

## Ama önemli bir ayrım var

Bunlar **iki farklı şey**:

| | Ne zaman | Ne verir |
|---|---|---|
| **Demo'ya bağlanmak** | **Bugün** | API entegrasyonu, bağlantı dayanıklılığı, mutabakat — Faz 3b'nin *tam olarak* amacı |
| **Kâr eden bir sistem** | ~8 ay sonra, ve **garanti değil** | Shadow mode'un taze örneklemi karar verecek |

Bölüm 22, Faz 3b'yi zaten böyle tanımlıyor:

> *"Sadece API entegrasyonu, bağlantı kopma, token yenileme, mutabakat
> testleri. **PnL'ine bakılmaz.**"*

Yani demo'ya bugün bağlanmak **doğru** ve **değerli** — ama "sistem demo'da para
kazanıyor" cümlesi Bölüm 15.3'e göre hiçbir şey ifade etmez: demo dolumları
deterministik, slipaj yok sayılıyor.

### Demo'da ne çalışacak, ne çalışmayacak

| Çalışır | Çalışmaz |
|---|---|
| Oturum/ping/rate-limit yönetimi | Kâr üreten strateji — **yok** (ölçüldü) |
| Epic eşlemesi, kotasyon | `earnings_drift` — shadow mode'da, `enabled: false` |
| Emir gönderme, bracket, iptal | Faz 1 kapısı geçilmedi (ham beklenti −0.21R) |
| Mutabakat, kill switch, watchdog | |
| Veri birikimi, sağlık izleme | |

Şu an config'te **açık iki strateji** (`trend_breakout`, `mean_reversion`)
ölçülen haliyle **rastgele girişten anlamlı derecede kötü** (t=−4.53, t=−3.12).
Demo'da bunları açık bırakmak API'yi test eder ama sonuçları anlamsızdır.

**Önerilen:** demo'ya bağlan, sistemi çalıştır, `verify_demo.py --soak` ile 24
saatlik dayanıklılığı doğrula. Strateji kararı shadow mode'dan gelene kadar
gerçek para yok.

---

## ENVIRONMENT kapısı

Capital.com'da demo ve canlı **aynı API anahtarıyla** çalışır; hangi hosta kimlik
doğruladığın hangi hesabı gördüğünü belirler. **Yanlış host = gerçek parayla test.**

Bu yüzden ortam **üç bağımsız kaynaktan** doğrulanır ve üçü aynı değilse uygulama
başlamaz:

```
config/<env>.yaml içindeki `environment`  +  RUKI_ENV  +  CLI --env
```

Canlı mod dördüncü bir bariyer ister:

```bash
export RUKI_ENV=live
export RUKI_CONFIRM_LIVE=yes-i-understand
python -m src.orchestrator --env live
```

Host, `Environment` değerinden **türetilir**; `CapitalComBroker` serbest URL
parametresi kabul etmez (testle zorlanır).

---

## Mimari

```
GENİŞ TARAMA (ücretsiz veri, 300-500 sembol, 5 dk)
      ↓ en iyi 40
DAR TAKİP (Capital.com WS — 40 enstrüman sert limiti)
      ↓
ÖZELLİK → REJİM → STRATEJİ → SİNYAL BİRLEŞTİRME
      ↓
MALİYET FİLTRESİ  (edge ≥ 3 × maliyet)
      ↓
RİSK MOTORU (MUTLAK VETO)  ←—— KILL SWITCH
      ↓
EMİR YÜRÜTME + MUTABAKAT (60 sn)
      ↓
İŞLEM DEFTERİ (ex-ante gerekçe) → REFLECT → LEARN
```

### Modüller

| Dizin | Sorumluluk | Spesifikasyon |
|---|---|---|
| `src/config/` | Pydantic şema + ENVIRONMENT kapısı | 23, 20.2 |
| `src/db/` | İşlem defteri, Reflect şeması | 19.3 |
| `src/data/` | Tarama, geçmiş veri, haber, takvim, kalite | 7 |
| `src/features/` | Göstergeler (look-ahead'siz), yapı, rejim, korelasyon | 8 |
| `src/strategies/` | 5 strateji, saf `evaluate()` | 9 |
| `src/signals/` | Confluence, abstention, kalibrasyon | 10, 12.3a |
| `src/cost/` | 7 kalem maliyet, altın kural, slipaj geri beslemesi | 13 |
| `src/risk/` | **Ana risk motoru**, kaldıraç, marj, karartma, kill switch | 11, 12 |
| `src/execution/` | Capital.com, epic eşlemesi, emir, mutabakat | 14 |
| `src/backtest/` | Event-driven motor, **kendi paper motorumuz**, walk-forward | 15 |
| `src/reflect/` | Ex-ante gerekçe, snapshot, A-E taksonomi, alfa, örüntü | 17 |
| `src/learn/` | Hipotez madenciliği, Deflated Sharpe | 16 |
| `src/monitoring/` | Telegram, metrikler, dashboard | 19 |

---

## Spesifikasyondan sapmalar

Kurulum sırasında dört açık nokta çıktı; hepsi bilinçli kararla kapatıldı.

### 1. Marj/kaldıraç çelişkisi (Bölüm 11.2 vs 11.5) — İKİ AYRI LİMİT

20 $ risk + 1.75×ATR stop ≈ 570 $ nominal; 3 pozisyon ≈ 1.700 $. Bu, `max_margin_used_pct: 0.40` (800 $) ile imkânsız görünüyordu. Çözüm: bunlar iki farklı ölçüdür ve ikisi de bağımsız veto uygular.

```
brüt kaldıraç  = Σ nominal / özkaynak              ≤ leverage.max_leverage
marj kullanımı = Σ (nominal × marj_oranı) / özkaynak ≤ risk.max_margin_used_pct
```

Capital.com hisse CFD'sinde marj oranı ~%20 olduğundan 1.700 $ nominalin gerçek marjı ~340 $ (%17) — ölçüldü ve doğrulandı.

### 2. Eksik modül: `execution/instrument_map.py` — EKLENDİ

Ticker ≠ epic ve her ABD hissesinin Capital.com'da CFD'si yok. Atlanırsa sistem sinyal üretip emir gönderemez ve bunu ancak canlıda öğrenir. Epic'i çözülemeyen sembol sinyal **üretemez**.

### 3. Kova A (Bölüm 11.6 vs 9.2) — FAZ 4'TE KAPALI

Bölüm 11.6 yalnızca CFD'yi şart koşuyor; ama CFD'de haftalarca pozisyon tutmak, kaldıraçsız bir portföy kovasında saf gecelik finansman maliyetidir. `sleeve_a_pct: 0.0`. Kod korunuyor (ileride Alpaca gerçek hisse ile açılabilir).

### 4. Zaman dilimi disiplini — SPESİFİKASYONDA YOKTU

Sunucu UTC, borsa ET, kullanıcı CH. **Kural: iş mantığındaki her zaman damgası tz-aware UTC.** Naive datetime DB katmanında reddedilir. Seans hesapları ET'de yapılıp UTC'ye çevrilir; yalnızca rapor katmanı CH gösterir.

### Kurulum sırasında bulunan kusurlar

- **Yapısal olarak sessiz strateji:** `mean_reversion` ağırlığı 0.8 × güven tavanı 0.80 = 0.64 < eşik 0.65. Bu strateji tek başına **matematiksel olarak** hiç sinyal üretemiyordu — yani hiç test edilmemişti. Ağırlık 1.0'a çekildi ve `SignalAggregator.assert_no_mute_strategies` bu durumu artık başlangıçta gürültülü şekilde bildiriyor.
- **Konfluens eşiği vs tek strateji ölçümü:** 0.65 eşiği Σ(ağırlık × güven) üzerinedir, yani tanımı gereği bir *konfluens* eşiğidir. Bölüm 9.1 ise her stratejinin bağımsız ölçülmesini şart koşar. `--solo` bayrağı bu ikisini ayırır.

---

## Mevcut durum: Faz 1 kapısı GEÇİLMEDİ

Altyapı çalışıyor; **stratejilerin edge'i yok.** 6 yıllık gerçek veri (197 sembol,
292k mum) üzerinde ham edge ölçümü (`scripts/measure_edge.py` — portföy
kısıtlarından bağımsız, sabit 1R risk):

| Strateji | Beklenti | PF | Kazanma | R | n |
|---|---|---|---|---|---|
| trend_breakout | **−0.205 R** | 0.61 | %30.7 | 1.37 | 1867 |
| mean_reversion | **−0.246 R** | 0.71 | %29.1 | 1.73 | 560 |

**Beklenti negatifse hiçbir pozisyon boyutu, hiçbir kaldıraç bunu kâra çeviremez.**

### Ne denendi

| Değişiklik | Sonuç |
|---|---|
| Sabit hedef → **ATR takip stop** (Bölüm 9.2'nin aslında istediği) | PF 0.23 → 0.48. Gerçek iyileşme, yetmedi |
| Takip mesafesini genişletmek (2.5 → 6 ATR) | **Kötüleşti** (−0.12 → −0.38). Şişman kuyruk hipotezi tutmadı |
| Tutma süresini uzatmak (60 → 250 mum) | Etkisi ihmal edilebilir |
| `high_vol` rejimini çıkarmak | −0.205 → −0.119. Gerçek iyileşme (bu rejimde PF 0.50) |
| Giriş seçiciliği: ADX 25 → 35 → 45 | Monotonik iyileşme, ADX>45'te **+0.067R** |

### ADX>45 bulgusu neden reddedildi

In-sample +0.067R umut vericiydi. Üç kapıya sokuldu:

```
OOS doğrulama    : +0.0674R (IS)  →  −0.2177R (OOS)   ÇÖKTÜ
Çoklu test (DSR) : 18 kombinasyon denendi              REDDEDİLDİ
Minimum örnek    : n=79 < 200 (Bölüm 16.2)             YETERSİZ
```

Ders kitabı overfit. **Walk-forward protokolü tam bunu yakalamak için var ve
yakaladı** — sistemin kendi savunması çalıştı.

### Bulgu Bölüm 16.1'i doğruluyor

Learn hattı bağımsız olarak aynı sonuca vardı:

```
hareketli ortalama kesişimi   brüt PF 1.24 → net 0.90
kırılım                       brüt PF 1.23 → net 0.89
```

Spesifikasyonun kendi alıntıladığı akademik bulgu: formasyonlar *"marjinal ek
getiri"* sunar ve bu getiriler *"işlem maliyetlerinden sonra ayakta
kalmayabilir."* Ölçüm bunu birebir yeniden üretti.

---

## Agresif demo profili

`config/demo_aggressive.yaml` — her risk parametresi spesifikasyonun izin verdiği
tavanda:

| Parametre | Faz 4 | Agresif |
|---|---|---|
| Risk / işlem | %1 (20 $) | **%5 (100 $)** |
| Eşzamanlı pozisyon | 3 | **8** |
| İşlem / hafta | 8 | **40** |
| Kaldıraç | 1.0× | **3.0×** (Bölüm 12.5 mutlak tavanı) |
| Günlük zarar limiti | %2 | **%15** |
| Drawdown tam duruş | %10 | **%40** |
| Maliyet kapısı | 3.0× | **1.5×** |

**Demo'ya kilitli:** aynı dosya `environment: live` ile yüklenirse `ValidationError`.
Şema seviyesinde, config dosyasında değil — kopyala-yapıştır bir saniyede olur.

Beş şey agresiflikle **değişmez**: bracket zorunluluğu, kalibrasyon kilidi
(n<200), E kategorisi değişmezliği, demo PnL'ine güvenmeme, kaldıraç 3.0× tavanı.

### Agresif profil gerçek veride

```
2.000 $ → 1.180 $   (−%41)
Maksimum drawdown: %41  (tam duruş eşiğinde)
Profit factor: 0.43
```

Monte Carlo'nun (20.000 simülasyon, ölçülen gerçek performansla) öngördüğü aynen çıktı:

| Risk / işlem | 15x hedefine ulaşma | İflas | Medyan sonuç |
|---|---|---|---|
| %5 | **%0.00** | %0.1 | 856 $ |
| %10 | **%0.00** | %62.4 | 394 $ |
| %25 | **%0.00** | %99.6 | 345 $ |

---

## 15x/ay hedefinin aritmetiği

`scripts/` üzerinden `src.analysis.feasibility` ile ölçüldü:

```
2.000 $ → 30.000 $ = 21 işlem gününde günlük %13.76 bileşik
                   = işlem başına %8.29 (34 işlem)
```

Gereken edge:

| Risk | R=1.5 | R=2.0 | R=3.0 |
|---|---|---|---|
| %1 | **imkânsız** | **imkânsız** | **imkânsız** |
| %5 | **imkânsız** | kazanma %88.6 | kazanma %66.5 |
| %10 | kazanma %73.2 | kazanma %61.0 | kazanma %45.7 |
| %25 | kazanma %53.3 | kazanma %44.4 | kazanma %33.3 |

"İmkânsız" = her işlemi kazansanız bile yetmez (%1 risk × R=3 → işlem başına en
fazla %3, gereken %8.29).

Yani hedef, %10+ risk **ve** kalıcı olarak %45+ kazanma oranı ile R=3 gerektiriyor.
Sistemin ölçülen hâli: %24 kazanma, R=1.25, beklenti **−0.46R**.

---

## Haber katmanı: ölçüldü, olgu bulunamadı

Spesifikasyonun kendi tezi (Bölüm 2.1) teknik kırılımı değil **haber/olay
katmanını** işaret ediyor. O tez sınandı.

### Tarihsel veri kuruldu

`scripts/download_filings.py` — SEC EDGAR submissions API, **anahtar gerekmez**
(sadece User-Agent):

```
14.985 dosyalama · 190 sembol · 4.761 kazanç olayı · 6 yıl
```

8-K **item kodlarıyla** birlikte (2.02 = kazanç, 5.02 = yönetici ayrılışı,
4.02 = restatement…). Hepsini "8-K" diye tek kovaya koymak sinyali gürültüye
gömerdi.

### Olay çalışması

`scripts/run_event_study.py` — beta düzeltmeli anormal getiri, t−5…t+20 penceresi.

İlk bakışta **ikinci dalga var** görünüyordu:

```
TÜM 8-K       t+1..t+20:  +%0.234   t=+3.73
KAZANÇ (2.02) t+1..t+20:  +%0.439   t=+3.72
```

### Plasebo kontrolü bunu çürüttü

Evren **bugünün** büyük kapitalizasyonlu hisseleri; geçmişe bakıldığında yapısal
yukarı eğilim taşır (Bölüm 15.2 *survivorship* tuzağı). Olay **olmayan** rastgele
günlerde aynı ölçüm:

| Grup | Olay | Plasebo | Fark | Sonuç |
|---|---|---|---|---|
| Tüm 8-K | +%0.234 | +%0.173 | +%0.061, t=+0.54 | **anlamsız** |
| Kazanç (2.02) | +%0.439 | +%0.173 | +%0.266, t=+1.76 | **anlamsız** |
| Kazanç dışı | +%0.147 | +%0.173 | −%0.026, t=−0.22 | **anlamsız** |

Sürüklenme olaydan değil, evren seçiminden geliyordu.

### Adil test de geçmedi

`news_reaction`'ın **gerçek** giriş koşuluyla (hareket >%2 + hacim >2×), eşleşmiş
plaseboya karşı:

```
8-K yükseliş günü  t+1..t+5:  +%0.448  (n=566)
plasebo aynı koşul t+1..t+5:  +%0.310  (n=544)
FARK: +%0.138  t=+0.45  ->  anlamsız

Maliyet:  brüt +%0.448  vs  gidiş-dönüş %0.503  ->  NET NEGATİF
          edge/maliyet 0.89×  (gereken 3.0×)
```

Bölüm 16.1'in akademik bulgusu üçüncü kez doğrulandı: marjinal getiri,
maliyetlerden sonra buharlaşıyor.

### Yapısal keşif: haberlerin %89'u piyasa kapalıyken çıkıyor

Verinin kendisinden çıktı. 14.985 dosyalamanın zaman dağılımı:

| Pencere | Adet | Pay |
|---|---|---|
| Açılış öncesi (<13:30 UTC) | 4.642 | %31.0 |
| **Seans içi (13:30–20:00)** | **1.610** | **%10.7** |
| Kapanış sonrası (≥20:00) | 8.733 | %58.3 |

**Haberlerin %89.3'ü piyasa kapalıyken yayınlanıyor.**

Bu, Bölüm 2.1'in tezine temel bir düzeltme getiriyor. Spesifikasyon hız yarışının
**ko-lokasyon** yüzünden kaybedildiğini söylüyor. Ölçüm daha temel bir engel
gösteriyor: **takvim.** Olayların %89'unda 5-60 dakikalık sürüklenmeyi yakalamak
mikrosaniye meselesi değil — piyasa kapalı, kimse işlem yapamıyor.

```
dosyalama (T, kapanış sonrası)
  → boşluk (T+1 açılışı)     ← BURAYA GİRİLEMEZ
  → T+1 açılış..kapanış      ← İLK İŞLENEBİLİR PENCERE
```

### İşlenebilir pencere de boş çıktı

`scripts/run_gap_study.py` — 1.548 kapanış sonrası dosyalama, büyük plasebo:

| Senaryo | Olay | Plasebo | Fark | Sonuç |
|---|---|---|---|---|
| Yukarı boşluk >%2, T+1..T+5 | +%0.491 | +%0.818 | −%0.326, t=−1.53 | anlamsız |
| Aşağı boşluk >%2, T+1..T+5 | −%0.543 | −%0.913 | +%0.369, t=+1.59 | anlamsız |
| Boşluk >%2 + hacim, T+1 gün içi | +%0.143 | +%0.638 | −%0.496, t=−2.08 | **ters etki** |

Boşluk devamı **evrenin özelliği**, olayın değil. 8-K boşlukları rastgele
boşluklardan farksız — hatta biraz **daha az** devam ediyor. Piyasa 8-K haberini
açılış boşluğunda **tam fiyatlıyor**.

### İntraday veri birikimi başlatıldı

Seans içi %10.7'lik dilim test edilebilir, ama son 85 günde sadece **25 olay** var
— çok az. Üstelik ücretsiz intraday geçmiş **kayan pencere**: yfinance 15dk için
sadece son ~60 günü veriyor, **bugün indirilmeyen gün yarın alınamaz.**

Bu yüzden birikim şimdi başlatıldı:

```
15m: 209.320 mum, 197 sembol, 2026-07-10 → 2026-09-04
```

`scripts/accumulate_intraday.py` + `deploy/ruki-accumulate.cron` her işlem günü
21:30 UTC'de çalışır. Bir yıl sonra ~250 seans içi olay birikir ve Bölüm 2.1'in
asıl iddiası ilk kez düzgün test edilebilir.

---

## Survivorship bias ölçüldü: +0.0466 R / işlem

Bu, projedeki en önemli tek ölçüm. Önceki bütün sayılar bu kadar şişkindi.

`config/universe.yaml` **bugünün** büyük kapitalizasyonlu hisseleri. Geçmişe
bakıldığında kötü giden şirketler endeksten düşmüş ve listede yok. Bölüm 15.2 bu
tuzağı açıkça listeliyor: *"Delisted semboller veri setinde OLMALI."*

Wikipedia'nın geçmiş revizyonlarından point-in-time S&P 500 üyeliği kuruldu
(`scripts/build_index_history.py`, ücretsiz):

```
13 anlık görüntü, 2020-09 → 2026-08
bugünkü üye        : 503
hiç üye olmuş TÜM  : 626
DÜŞENLER           : 123   ← evrenin %19.6'sı bugünkü listede görünmüyor
```

Rastgele giriş + ATR takip stopu, evrene göre:

| Evren | Beklenti | PF |
|---|---|---|
| Hayatta kalanlar | **+0.0144 R** | 1.03 |
| Sadece düşenler | **−0.1406 R** | 0.73 |
| Genişletilmiş (temiz) | **−0.0322 R** | 0.93 |

**Bias = +0.0466 R / işlem.** Yani bias'lı evrende "hiçbir şey yapmayan" rastgele
bir giriş bile kârlı görünüyordu. Temiz evrende maliyetler yüzünden zarar ediyor —
olması gereken.

## Beş stratejinin tamamı ölçüldü (temiz evren)

`scripts/measure_edge.py --survivorship-free` — 256 sembol, düşenler dahil:

| Strateji | Beklenti | Plaseboya karşı | t | Sonuç |
|---|---|---|---|---|
| core_portfolio | +0.0068 R | +0.0401 R | +1.37 | edge yok |
| **rastgele giriş** | **−0.0333 R** | — | — | *(taban)* |
| momentum_rank | −0.0948 R | −0.0615 R | −0.93 | edge yok |
| trend_breakout | −0.1766 R | −0.1433 R | **−4.53** | **rastgeleden kötü** |
| mean_reversion | −0.2374 R | −0.2041 R | **−3.12** | **rastgeleden kötü** |

Sonuç survivorship düzeltmesine **dayanıklı**: düzeltme seviyeleri kaydırıyor ama
sıralamayı değiştirmiyor. Hiçbir strateji tabanı anlamlı şekilde geçmiyor; ikisi
aktif olarak değer yok ediyor.

`momentum_rank` daha önce hiç doğru ölçülmemişti — kesitsel sıralama eksikti, her
sembolü "1. sırada" sanıyordu (`build_cross_sectional_ranks` ile düzeltildi).

---

## PEAD testi: gerçek sinyal bulundu, maliyet kapısında kaldı

Önceki testler *"8-K var mı"* diye sordu. Ama PEAD literatürü sürüklenmenin
olayın **varlığına** değil **sürprizin büyüklüğüne** koşullu olduğunu söylüyor —
yani olgunun koşullandığı değişken hiç ölçülmemişti.

Bernard & Thomas'ın (1989) orijinal yöntemi analist tahmini **gerektirmiyor**;
mevsimsel rastgele yürüyüş kullanıyor ve o veri SEC XBRL'de ücretsiz:

```
SUE = (EPS(q) − EPS(q−4)) / std(geçmiş sürprizler)
19.241 sürpriz · 498 sembol · SEC XBRL companyconcept
```

### Sonuç

| Onluk | Ort. SUE | CAR5 | t |
|---|---|---|---|
| D1 (en kötü sürpriz) | −2.66 | **−%0.671** | −2.10 |
| D10 (en iyi sürpriz) | +3.26 | **+%0.575** | +2.31 |

```
LONG-SHORT (D10 − D1), 5 gün:  +%1.245   t=+3.08   n=743
```

**Bu, projede bulunan tek gerçek sinyal.** Kapılardan geçişi:

| Kapı | Sonuç |
|---|---|
| **Out-of-sample** | in-sample +%0.647 (t=1.69) → **OOS +%2.155 (t=2.27)** — güçlenerek geçti |
| **Maliyet (Bölüm 13.2)** | edge/maliyet **1.22×**, gereken 3.0× — **KALDI** |
| **Çoklu test (Bonferroni, 25 test)** | p=0.0021 → **0.0525** — kıl payı **KALDI** |
| **Monotonluk** | rho=+0.224, p=0.53 — ara onluklar gürültü |

### Maliyet duyarlılığı — belirleyici

| Spread (tek yön) | LS oranı | Long oranı |
|---|---|---|
| %0.100 (CFD varsayımı) | 1.22× | 1.14× |
| %0.010 | 1.89× | 1.78× |
| %0.005 | 1.95× | 1.84× |

**Sıfır spread'de bile 3.0× eşiğine ulaşmıyor** — kalan maliyet slipaj ve
finansman, onlar kaybolmuyor. Yani bulgu gerçek ama Bölüm 13.2'nin kapısından
hiçbir varsayımla geçemiyor.

### Bu turda yakalanan iki ciddi hata

**1. Sınırsız ileri bakış.** "Dosyalama günü işlem günü değilse sonraki seansı
kullan" geri dönüşümü, fiyat geçmişinden **önceki** tüm olayları serinin ilk
gününe eşliyordu. 2012-2020 arası binlerce dosyalama 2020 Eylül'ündeki birkaç
güne yığılmış ve **sahte bir +%2 sürüklenme** üretmişti. İmza belirgindi:
2012-2020 hep +%2.0, 2021 sonrası negatif — olgu değil, artefakt. Artık ileri
bakış 5 günle sınırlı ve testle kilitli.

**2. SUE patlaması.** Çok istikrarlı kazançlarda geçmiş sürprizlerin standart
sapması sıfıra yaklaşıyor ve SUE absürt büyüyordu (bir onluğun ortalama SUE'su
**315.863**). Sigma tabanı + kırpma eklendi.

---

## `earnings_drift`: 4 kapıdan 3'ünü geçen ilk strateji

PEAD bulgusu bir stratejiye dönüştürüldü (`src/strategies/earnings_drift.py`) ve
**projede ilk kez bir strateji rastgele giriş plasebosunu anlamlı şekilde geçti.**

| Ölçüm | Değer |
|---|---|
| Beklenti (maliyet düşülmüş) | **+0.0296 R** |
| Profit factor | 1.12 |
| Kazanma oranı | %52.6 |
| Rastgele giriş tabanı | −0.0530 R |
| **Fark** | **+0.0826 R, t=+2.13** |

Survivorship'siz evrende de tutuyor: +0.0932 R, t=+2.18.

### Kapılar

| Kapı | Sonuç |
|---|---|
| Plasebo (rastgele giriş) | **GEÇTİ** — t=+2.13 |
| Maliyet, **gerçek hisse** | **GEÇTİ** — 3.66× (gereken 3.0×) |
| Maliyet, CFD | KALDI — 1.75× |
| Out-of-sample | **GEÇTİ** — IS +%0.647 → OOS +%2.155 |
| **Çoklu test (Bonferroni)** | **KALDI** — p 0.033 → 0.82 |

Çoklu test düzeltmesi ağır kaldı ve bu **doğru**: bu oturumda 25+ hipotez denedim,
düzeltme aramayı cezalandırıyor. Bölüm 16.3 tam bunun için var.

### Yürütme mekanı maliyeti belirleyici

`src/cost/venues.py` — aynı sinyal, iki mekan:

| Mekan | Spread | Slipaj | Finansman | Toplam | Oran |
|---|---|---|---|---|---|
| Capital.com CFD | %0.200 | %0.200 | %0.100 | **%0.500** | 1.75× |
| Alpaca gerçek hisse | %0.040 | %0.200 | %0.000 | **%0.240** | **3.66×** |

Bölüm 11.6 `cfd_only` diyor, gerekçesi *"gerçek hisse modunda SL/TP konamıyor."*
Bu kısıt **stop'a dayalı** stratejiler için geçerli. `earnings_drift`'in çıkışı
**takvimle** belirleniyor (5 gün) — stop yalnızca felaket koruması. Alpaca zaten
Bölüm 5'te yedek broker olarak listeli ve gerçek hissede bracket destekliyor.

Yani kısıt mekana değil **strateji tipine** bağlı. Modül bunu kaldırmıyor, açık
hale getiriyor.

### Belirleyici bilinmeyen: slipaj

Kalan maliyetin %83'ü slipaj ve bu bir **ölçüm değil, varsayım** (ATR'nin %5'i).

| Slipaj (ATR oranı) | bps/yön | CFD | Gerçek hisse |
|---|---|---|---|
| %5.0 *(mevcut varsayım)* | 10.0 | 1.14× | 2.40× |
| %3.0 | 6.0 | 1.36× | **3.59×** |
| %2.0 | 4.0 | 1.50× | **4.79×** |

Bölüm 13.4 ne yapılacağını söylüyor: *"Maliyet sadece tahmin edilmez, ÖLÇÜLÜR."*

### Durum: SHADOW MODE

Strateji `enabled: false`, sürüm `0.1.0`. Canlıya gitmiyor. Çözüm yolu:

1. Paper motorunda koşup **gerçek slipajı ölçmek** (Bölüm 13.4)
2. Çoklu test sorununu **taze veriyle** çözmek — Bonferroni aramayı cezalandırır;
   aranmamış veride yapılan temiz test bunu giderir (Bölüm 16.2 adım 7)

Testler bu durumu kilitliyor: sürüm `0.x` olmak zorunda ve config'te kapalı
olmak zorunda.

---

## Shadow mode: çoklu test sorununun tek meşru çözümü

`earnings_drift` çoklu test düzeltmesinde kaldı. Bir Bonferroni cezası **daha
iyi istatistikle aşılamaz** — çünkü ceza istatistikten değil **aramadan**
kaynaklanır. Tek meşru çözüm **aranmamış veri**.

`src/shadow/` + `scripts/run_shadow.py` bunu üretir: her gün sinyaller
kaydedilir, 5 gün sonra sonuçları işlenir, karar **yalnızca** bu taze
örneklemle verilir. O örneklemde arama yapılmadığı için düzeltme gerekmez.

**İşlem yapmaz.** Emir göndermez, brokera dokunmaz (Bölüm 4, ikinci altın kural).

### Kritik ayrım: backfill ≠ taze örneklem

Boru hattını doğrulamak için 2026 backfill'i koştum — 85 sinyal, +0.0927R,
PF 1.446. Ama **bu veri PEAD aramasında kullanıldı**, yani sorunu çözmez.

Kayıtlar `is_backfill` ile işaretlenir ve değerlendirmeye **girmez**. İkisini
aynı kovaya koymak, çoklu test sorununu çözülmüş gibi gösterirdi. Test bunu
kilitliyor: 50 backfill kaydı örneklemi 0 olarak sayılıyor.

```
SHADOW MODE — earnings_drift v0.1.0
  [backfill        : 85 kayıt — DEĞERLENDİRMEYE DAHİL DEĞİL, aranmış dönemden]
  olgunlaşan sinyal: 0  (hedef 100)
  KAPI: BEKLİYOR
```

### Takvim

Sinyal frekansı **0.40/gün** → 100 taze sinyal için **~8.3 ay**. Karar o zaman
verilebilir. `deploy/ruki-accumulate.cron` her işlem günü 23:00'te çalışır.

Kapı üç şart arar: n ≥ 100, beklenti > 0, t ≥ 2.0. Ve shadow mode'un tek işi
**temiz kalmak** — burada parametre değiştirmek örneklemi kirletir ve tüm
değerini yok eder.

---

## Aynı hatayı üç kez yazdım — kalıcı olarak kapattım

Bu oturumda şu kalıbı **üç bağımsız yerde** yazdım (`pead.py`,
`event_study.py`, `intraday_gap.py`):

```python
idx = index.get(day)
if idx is None:
    idx = index[min(d for d in index if d > day)]   # ← HATA
```

Masum görünüyor ("işlem günü değilse sonrakini al") ama **veri
penceresinden önceki her olayı serinin ilk gününe eşliyor.** Ölçülen
sonuçlar:

| Nerede | Etkisi |
|---|---|
| PEAD | 2012-2020 dosyalamaları 2020 Eylül'üne yığıldı → **sahte +%2 sürüklenme** |
| İntraday | 210 olay yerine **8.654 olay** |

Üçüncü kez yazdıktan sonra doğru çözüm belli oldu: kalıbı tekrar yazmak
değil, `src/utils/session_lookup.py`'de **bir kez doğru yazıp** her yerden
çağırmak. Kural: ileri bakış **sınırlıdır** (5 gün); tarih pencerenin
dışındaysa olay **atlanır**, yaklaştırılmaz.

`test_session_lookup.py` bunu kilitliyor — ve modüllerin kaynak kodunu
tarayıp naif kalıbın geri gelmediğini de doğruluyor.

---

## İntraday: örneklem henüz yetersiz

209.320 adet 15dk mumu topladım ve boşluk sonrası **gün içi şekli** ölçtüm —
günlük mum "ne kadar" der, intraday "**nerede**" der ve strateji tasarımını
belirleyen budur.

```
TÜM 8-K kapanış-sonrası boşlukları (n=224)
  60 dk:  olay %+0.008  | plasebo %-0.065 | FARK %+0.073  t=+0.48  anlamsız
 390 dk:  olay %-0.061  | plasebo %-0.094 | FARK %+0.032  t=+0.17  anlamsız
```

Hiçbir kontrol noktasında anlamlı fark yok — **beklendiği gibi**. Ücretsiz
intraday geçmiş ~60 günlük kayan pencere; 224 olay bu soru için az. Birikim
sürdükçe (`accumulate_intraday.py`, günlük) örneklem büyüyor.

---

## Operasyonel dayanıklılık: 8 aylık birikimi korumak

Shadow mode ~8.3 ay veri toplayacak. Korunması gereken senaryo net:
**cron sessizce başarısız olur, üç ay sonra fark edilir.**

Günlük mumlarda bu telafi edilebilir (geçmiş kaybolmaz). Ama **intraday'de
kalıcı kayıptır** — ücretsiz kaynak sadece son ~60 günü verir; pencere
kaydığında geride bırakılan günler bir daha alınamaz. Yani sessiz bir
başarısızlık 8 aylık yatırımı yok edebilir.

`src/monitoring/data_health.py` her kaynağa bir **tazelik bütçesi** koyar:

| Kaynak | Uyarı | Kritik | Telafi edilebilir |
|---|---|---|---|
| Günlük mumlar | 4 gün | 10 gün | evet |
| **15dk mumlar** | **2 gün** | **5 gün** | **hayır** |
| SEC EDGAR | 10 gün | 30 gün | evet |
| Kazanç sürprizleri | 30 gün | 90 gün | evet |
| **Shadow kayıtları** | **5 gün** | **14 gün** | **hayır** |

İntraday ve shadow bütçelerinin sıkı olması kasıtlı: kayıp kalıcı.

### "Hiç başlamadı" ≠ "durdu"

İlk yazdığımda yeni kurulan sistemde **her kaynak kritik** görünüyordu — ki
bu gerçek acil durumu gürültüye gömerdi. Ayırdım:

- **hiç başlamadı** → kurulum eksik, kurtarılacak veri yok → *uyarı*
- **çalışıyordu, durdu** → her geçen gün kayıp → *kritik + "KALICI KAYIP RİSKİ"*

```bash
python scripts/check_health.py --alert   # 0=sağlıklı 1=uyarı 2=kritik
```

Cron'a eklendi (birikim işlerinden **sonra**), Telegram alarmına bağlı.
Dashboard'a "Veri & Sağlık" ve "Shadow Mode" sekmeleri eklendi.

---

## Bölüm 6 repo yapısı: tamamlandı

Spesifikasyonun modül listesi baştan sona karşılandı. Bu turda kapatılan
üç eksik:

### `execution/alpaca_broker.py` — gerçek hisse brokerı

En önemlisi, çünkü **maliyet analizi burada geçiyor**: `earnings_drift`
Capital.com CFD'sinde 1.75×, Alpaca gerçek hissede **3.66×**.

- Bracket emri (`order_class=bracket`) → stop ve hedef **broker tarafında**,
  Bölüm 11.6'nın stopsuz-pozisyon yasağı korunuyor
- `client_order_id` ile idempotency (Bölüm 14.2)
- **Kesirli hisse** desteği — 2.000 $ hesapta kritik: lot yuvarlaması yüzünden
  işlem kaçırmayı önlüyor
- Aynı ortam kapısı: host `Environment`ten türetiliyor, serbest URL yok

Bölüm 11.6'nın `cfd_only` gerekçesi *"Capital.com'da gerçek hissede SL/TP
konamıyor"* — bu bir **Capital.com kısıtı**, gerçek hisse kısıtı değil.

### `data/scanner.py` — geniş tarama

Mantık orkestratöre gömülüydü ve bağımsız test edilemiyordu. Tarama sistemin
**gördüğü her şeyi** belirler; oradaki bir hata "hiç görülmeyen fırsatlar" veya
"hep aynı sembollere takılma" olarak ortaya çıkar — ikisi de sessiz.

Bölüm 7.1'in sert kuralı artık testle kilitli: **açık pozisyonu olan sembol
listeden asla düşmez** — skoru sıfır olsa bile, broker filtresinden elense bile.

### `data/stream.py` — dar takip (WebSocket)

40 enstrüman limiti, 10 dk oturum + ping keepalive, bayat veri reddi. Bağlantı
yönetimi enjekte edilebilir olduğu için gerçek soket açmadan test ediliyor.

Kopma anında **abonelikler korunuyor** — yeniden bağlanınca sabitlenmiş
semboller kaybolmuyor.

### Kasıtlı sapma: `backtest/costs.py` yok

Maliyet mantığı `src/cost/` altında. Bölüm 6 onu `backtest/` içinde gösteriyor
ama maliyetler backtest, paper **ve canlı** tarafından paylaşılıyor —
`backtest/` altına koymak "backtest'e özel maliyet" anlamına gelirdi ve
Bölüm 9.3'ün *"aynı kod her yerde"* sözleşmesini bozardı.

---

## Vergi raporu (Bölüm 21.3) — eksikti, tamamlandı

Bölüm 21.3 raporda **para birimi ve CHF kuru** istiyor; şemada ikisi de yoktu
ve yıllık rapor üreticisi hiç yazılmamıştı.

### Kur işlem anında kaydedilir

Kuru sonradan hesaplamak yanlıştır: vergi açısından geçerli olan **işlem
anındaki** kurdur ve o an geçince tam olarak bilinemez (tarihsel kur verisi
günlük çözünürlüktedir). Bir denetimde *"sonradan tahmin ettim"* savunulabilir
değil.

`src/data/fx.py` — Frankfurter/ECB resmi referans kurları, **anahtar gerekmez**:

```
1 USD = 0.80924 CHF @ 2026-09-04
1 USD = 0.80924 CHF @ 2026-09-06 (en yakın: 2026-09-04)   ← hafta sonu işaretli
```

Kur alınamazsa **None** döner — uydurma kur yazılmaz, çünkü yanlış kur yanlış
beyandır. Rapor eksik kuru sayıp uyarır ve kısmi bir CHF toplamı **vermez**.

### Rapor yorum yapmaz

`scripts/tax_report.py --year 2026 --csv beyan.csv`

Bölüm 21.2'nin *"gewerbsmäßiger Wertschriftenhändler"* sınıflandırması bir
**hukuk sorusudur**; sistem karar veremez. Rapor sadece o değerlendirmeyi
yapacak kişinin ihtiyaç duyacağı sayıları sunar: işlem sayısı, ortalama tutma
süresi, kaldıraç kullanıldı mı.

`paper`/`demo` işlemleri rapora **girmez** — vergiye tabi değiller.

### Yan ürün: şema taşınabilirlik hatası

Testler SQLite'ta, prod Postgres'te koşuyor. SQLite `BigInteger` birincil
anahtarı **otomatik artırmıyor** — yani testler üretimden farklı bir şemada
koşuyordu. `BigInteger().with_variant(Integer, "sqlite")` ile düzeltildi:
prod'da BIGINT, testte INTEGER.

---

## Edge nereden gelebilir

Ölçüm dört kez aynı yeri gösterdi: **bu evren + günlük çözünürlük + bu strateji
seti = edge yok.** Denenebilecek yönler, ölçüm maliyeti sırasına göre:

| Yön | Neden | Engel |
|---|---|---|
| **İntraday veri** | Bölüm 2.1'in asıl iddiası 5-60 dk | **Birikim başladı** — ~1 yıl sonra test edilebilir |
| **Seans içi haber kaynağı** | SEC'in %89'u kapalıyken; teller seans içi daha sık yayınlar | Tellerin ücretsiz tarihsel arşivi yok |
| ~~**Kazanç sürprizi**~~ | ~~PEAD sürprize koşulludur~~ | **YAPILDI** — sinyal bulundu, maliyet kapısında kaldı |
| **Survivorship'siz evren** | ~~Ölçümler bu bias'ı taşıyor~~ | **YAPILDI** — bias +0.0466R ölçüldü, düzeltildi |
| **Küçük/orta kapitalizasyon** | Büyük kapitalizasyon en çok arbitraj edilen yer | Spread çok geniş — Bölüm 3.3'ü ihlal edebilir |

**Yapılmayacak olan:** teknik stratejileri parametre oynayarak kurtarmaya
çalışmak. ADX>45 denemesi tam bunun ne kadar kolay bir tuzak olduğunu gösterdi.

## Testler

```
377 test — hepsi geçiyor
```

Kritik olanlar:

| Dosya | Ne ispatlar |
|---|---|
| `test_risk_engine.py` | **Property-based:** hiçbir girdi kombinasyonunda limit aşılamaz (Faz 2 kapısı) |
| `test_no_lookahead.py` | Son mum manipüle edilince karar çerçevesi değişmez |
| `test_taxonomy_e_immutability.py` | 1000 tane E kategorisi kayıp bile parametre değiştiremez |
| `test_environment_guard.py` | Demo config'le canlı hosta emir gitmez |
| `test_leverage.py` | n<200 iken güven kaldıraca dokunmaz; çıkrık sadece aşağı çeker |
| `test_reconciler.py` | Hayalet pozisyon, yön uyuşmazlığı, stopsuz pozisyon → kill switch |
| `test_orchestrator.py` | Uçtan uca zincir; risk motoru atlanamaz |
| `test_feasibility.py` | %1 riskle 15x matematiksel olarak imkânsız; agresif config canlıda yüklenemez |
| `test_event_study.py` | Plasebo kontrolü gerçekten çalışıyor; yükselen evrende rastgele günler bile pozitif sürüklenme gösterir |
| `test_gap_study.py` | Kapanış sonrası / seans içi ayrımı; plasebodan **düşük** devam "işlenebilir bulgu" olarak raporlanmıyor |
| `test_index_history.py` | Point-in-time evren düşen sembolleri gerçekten içeriyor |
| `test_pead.py` | Sınırsız ileri bakış yapılmıyor; SUE patlamıyor |
| `test_earnings_drift.py` | SUE yoksa sinyal yok; süre bazlı çıkış stop'un yerine geçmiyor; shadow mode kilitli |
| `test_shadow.py` | Backfill taze örneklemi kirletmiyor; olgunlaşmış kayıt değiştirilemiyor |
| `test_session_lookup.py` | Pencere dışı tarih serinin başına eşlenmiyor; naif kalıp geri gelmiyor |
| `test_data_health.py` | "Hiç başlamadı" kritik sayılmıyor; durmuş telafi-edilemez kaynak kalıcı kayıp uyarısı alıyor |
| `test_alpaca_broker.py` | Bracket zorunlu; serbest URL yok; stopsuz pozisyon görünür oluyor |
| `test_scanner.py` | Açık pozisyonlu sembol skoru sıfır olsa bile listeden düşmüyor |
| `test_stream.py` | Bayat kotasyon döndürülmüyor; kopmada abonelikler korunuyor |
| `test_tax_report.py` | Eksik kurda CHF toplamı verilmiyor; paper işlemleri rapora girmiyor |

---

## Anahtar gerektiren adımlar

Kod hazır, anahtarlar `.env`'e konunca çalışır:

| Adım | Gereken |
|---|---|
| Capital.com demo'ya emir gönder/iptal | `CAPITAL_API_KEY` (önce hesapta **2FA**) |
| WebSocket 30 dk kesintisiz | aynı |
| Telegram `/status` | `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` |
| Alpaca SIP historical | `ALPACA_API_KEY`, `ALPACA_API_SECRET` |
| EDGAR haber toplama | `EDGAR_USER_AGENT` (gerçek e-posta, SEC zorunlu kılıyor) |

---

## Fazlar

| Faz | Durum |
|---|---|
| 0 — Altyapı | **Tamam** (anahtar gerektirenler hariç) |
| 1 — Backtest + 2 strateji | **Kapıda kaldı** — ham beklenti −0.21R / −0.25R |
| 2 — Risk motoru | **Tamam** — property-based testler geçiyor |
| 3a — Kendi paper motorumuz | Kod hazır, 2-3 aylık koşum bekliyor |
| 3b — Capital.com demo | Kod hazır, anahtar bekliyor |
| 4 — Canlı, 2.000 $, kaldıraç kapalı | Faz 1 ve 3 kapıları geçilmeden başlamaz |
| 5-8 | Sırada |

---

## Acil durum

```bash
python scripts/emergency_flatten.py --env demo --dry-run   # önce listele
python scripts/emergency_flatten.py --env demo --confirm   # sonra kapat
```

Çıkış kodları: `0` kapatıldı (ya da `--dry-run` liste gösterdi), `1` en az bir kapatma reddedildi,
`2` kapatma sonrası pozisyon hâlâ açık, `3` brokerde **hiç pozisyon görünmedi** (iki okumada da
boş liste). `3` hem gerçekten düz bir hesap hem de bir API kesintisi olabilir: brokeri elle kontrol et.

Çalışan bota komutlar `scripts/control.py` ile gider (durum `data/control_state.json`
dosyasında tutulur, bot her tick'te okur):

```bash
python scripts/control.py --pause                    # yeni pozisyon yok, mevcutlar devam
python scripts/control.py --resume                   # duraklatmayı kaldır
python scripts/control.py --killswitch               # yeni emir yok, emirler iptal, pozisyonlar kapanır
python scripts/control.py --reset "ne düzeltildi"    # kill switch'i kaldır (not zorunlu; tepe korunur)
python scripts/control.py --reset "ne düzeltildi" --rebase-peak   # drawdown kill'den çıkış: tepeyi mevcut öz kaynağa çeker (bir kez, kritik alarmla kayıtlı)
python scripts/control.py --flatten                  # tüm pozisyonları piyasa emriyle kapat
```

Kill switch **kendiliğinden geri dönmez**: çökme veya yeniden başlatmadan sonra da
devrede kalır; yalnızca operatör notlu `--reset` açar. Durum dosyası okunamazsa
(bozuk JSON, geçersiz alan, okuma hatası) kill switch **tetiklenmez ve pozisyonlar
tasfiye edilmez**: yalnızca yeni giriş bloklanır, bir kez kritik alarm verilir, dosyaya
dokunulmaz. Dosya yeniden okunabilir olunca blok kendiliğinden kalkar. Tasfiye yalnızca
dosyada açık ve geçerli `"engaged": true` varsa çalışır.

Öz kaynak, tepe ve günlük/haftalık zarar sayaçları `data/risk_state.json` dosyasında
kalıcıdır (yeniden başlatma drawdown/zarar limitlerini sıfırlamaz). Drawdown kill'den
sonra düz `--reset` tepeyi korur ve drawdown hâlâ limit üstündeyse bot yeniden tetikler;
çıkış için `--rebase-peak` gerekir. Rebase isteği işlenince (uygulanınca ya da bayat
olduğu için reddedilince) dosyadan silinir ve `rebase_last` olarak kaydedilir; son
devreye girişten eski istek asla uygulanmaz, düz `--reset` bekleyen isteği temizler.

---

## Hukuki

Bilgi amaçlıdır, yatırım veya vergi tavsiyesi değildir. İsviçre'de çok aktif,
kaldıraçlı, kısa vadeli işlem yapanlar "gewerbsmäßiger Wertschriftenhändler"
sayılabilir; CFD türev olduğu için bu risk doğrudan hisse alım satımından
yüksektir. Bir uzmana danışın.
