# RUKI — Otonom Hisse İşlem Sistemi
## Proje Spesifikasyonu

**Sürüm:** 0.2
**Tarih:** 2026-09-04
**Sahip:** Suat
**Geliştirme aracı:** Claude Code
**Hedef:** Python, Oracle Cloud Always Free üzerinde 7/24, sıfır sabit gider
**Broker:** Capital.com (demo → canlı), 2.000 USD başlangıç sermayesi

---

# İÇİNDEKİLER

1. Proje Özeti
2. Gerçekçi Çerçeve ve Anti-Hedefler
3. Sermaye ve Maliyet Gerçeği
4. Mimari Genel Bakış
5. Teknoloji Yığını (Sıfır Maliyet)
6. Repo Yapısı
7. Veri Katmanı ve Haber Hiyerarşisi
8. Özellik ve Rejim Katmanı
9. Strateji Katmanı
10. Sinyal Birleştirme
11. Risk Motoru
12. Dinamik Kaldıraç
13. Maliyet Motoru
14. Emir Yürütme (Capital.com)
15. Backtest ve Kendi Paper Motorumuz
16. RUKI LEARN — Hipotez Madenciliği
17. RUKI REFLECT — Kendi İşlemlerinden Öğrenme
18. LLM Katmanı (v2, opsiyonel)
19. İzleme ve Operasyon
20. Altyapı ve Güvenlik
21. Hukuki ve Vergisel Notlar
22. Fazlar ve Canlıya Çıkış Kapıları
23. Config
24. Kabul Kriterleri
25. İlk Sprint

---

# 1. Proje Özeti

Ruki, hisse senedi piyasalarında otonom çalışan bir işlem sistemidir. İki sermaye kovası yönetir:

- **Kova A — Portföy (kaldıraçsız):** Günler/haftalar ufkunda. Sermayenin çoğunluğu.
- **Kova B — Aktif (kaldıraçlı):** Saatler/günler ufkunda. Sınırlı sermaye, sıkı limitler.

Sistem piyasa kapalıyken de çalışır: veri toplar, haber tarar, backtest koşar, hipotez test eder, ertesi güne aday listesi çıkarır. İşlem yalnızca borsa açıkken yapılır.

**Nihai hedef:** Tam otomatik. Canlıya çıkış aşamalı ve kapılı (Bölüm 22).

**Ruki'yi sıradan bir bottan ayıran üç modül:**
- **Ruki Learn** — dışarıdaki fikirleri hipoteze çevirip istatistiksel olarak yargılar
- **Ruki Reflect** — kendi kâr ve zararlarının sebebini ayrıştırır, ama otomatik uygulamaz
- **Kalibre güven + dinamik kaldıraç** — güven ölçülür, ispatlanır, sonra kaldıraca bağlanır

---

# 2. Gerçekçi Çerçeve ve Anti-Hedefler

Bu bölüm mimarinin temelidir. Buradaki kabuller değişirse tüm tasarım değişir.

## 2.1 Hız yarışı kaybedilmiştir, bilerek kabul ediyoruz

LLM çağrısı 2-10 saniye sürer. Ko-lokasyondaki HFT firmaları mikrosaniyelerle çalışır. Profesyonel trader forumlarında bu soruyu soranlara verilen ortak cevap net: Benzinga Pro, Newsquawk, TradeTheNews, Briefing.com gibi servisler bile o bağlamda dakikalarla geriden gelir. Parasını ödesen bile ko-lokasyondaki oyuncular sen tepki veremeden emir defterini temizler.

**Bu yüzden Ruki hız yarışına girmez. Üç farklı alanda kazanır:**

| Alan | Ne demek |
|---|---|
| **İkinci dalga** | Haber şokundan sonraki 5-60 dakikalık sürüklenme. Akademik literatürde belgelenmiş (post-earnings announcement drift). Mikrosaniye gerektirmez. |
| **Genişlik** | 300-500 sembol, 6 veri katmanı, 8 strateji, aynı anda, hiç yorulmadan. HFT botu da insan ekibi de bunu yapmaz. |
| **Hazırlık** | Kazanç takvimi, FDA kararları, makro açıklamalar. Zamanı belli olayların hazırlığı hız değil, disiplin işidir. |

## 2.2 Zaman ufku

| Sinyal tipi | Karar süresi | Pozisyon süresi |
|---|---|---|
| Haber/olay tepkisi | 30-120 sn | saatler |
| Gün içi teknik | 5-15 dk | saatler |
| Swing | 15-60 dk | günler |
| Portföy rebalance | saatler | haftalar |

**2.000 dolar sermayede varsayılan ufuk swing'dir.** Sebebi Bölüm 3'te.

## 2.3 Anti-hedefler — koda ASLA girmeyecekler

- ❌ Mikrosaniye HFT / market making
- ❌ "Hiç yanılmayan" sinyal üretimi. Hedef pozitif beklenen değerdir, isabet oranı değil. İyi sistemler %45-58 isabetle çalışır.
- ❌ Saniyelik al-sat. Spread maliyeti bu frekansta edge'i her zaman yer (Bölüm 13).
- ❌ YouTube içeriğinden doğrudan strateji öğrenme. Sadece hipotez çıkarılır, hipotez test edilmeden asla uygulanmaz (Bölüm 16).
- ❌ Tek "her şeyi bilen AI". LLM sinyal üretmez, sinyali filtreler.
- ❌ Stop loss'suz pozisyon.
- ❌ Tek bir işlemin sonucuna göre parametre değişikliği.
- ❌ Capital.com demo PnL'ini başarı kanıtı sayma (Bölüm 15.3).

---

# 3. Sermaye ve Maliyet Gerçeği

## 3.1 Sabit gider: 0 $

Tüm yığın ücretsiz katmanlarla kurulur (Bölüm 5). Bu, projeyi küçük sermayeyle mümkün kılan tek şeydir. Sabit gideri 600 $/ay olan bir sistemin 2.000 dolarla çalışması matematiksel olarak imkânsızdır.

**Ücretli katmana geçiş kuralı:** Hiçbir ücretli servis, sistem 3 ay üst üste net kâr etmeden ve o kâr aylık 300 doları geçmeden açılmaz. Maliyeti sistem kendi kazancından öder, cepten değil.

## 3.2 2.000 dolarda risk matematiği

| Risk/işlem | Dolar | Karar |
|---|---|---|
| %0.5 | 10 $ | Pozisyon granülaritesi için çok küçük |
| **%1.0** | **20 $** | **Bu boyutta gerçekçi taban — SEÇİLDİ** |
| %2.0 | 40 $ | Çok agresif |

%1'e çıkıyoruz, karşılığında günlük/haftalık limitler sıkılıyor.

## 3.3 Spread — asıl düşman

```
500 $ nominal pozisyon, %0.2 gidiş-dönüş spread → ~1 $
20 $ riske karşı 1 $ = risk bütçesinin %5'i

Yılda 200 işlem × 1 $ = 200 $ = hesabın %10'u
```

**Sonuç:** Yılda 200 işlem yapan sistem, sadece başabaş kalmak için %10 kazanmak zorunda. Bu tek hesap işlem frekansını düşürmeyi zorunlu kılıyor.

**Kural: haftada maksimum 8 işlem.** Daha az işlem, daha büyük hedef, daha az spread kaybı.

## 3.4 Dürüst beklenti

2.000 dolarla çok iyi bir yıl (%30) = 600 dolar. **Faz 4'ün amacı para kazanmak değil, sistemi gerçek yürütmeyle doğrulamaktır.** Gerçek slipaj, gerçek dolum, gerçek bağlantı kopması, gerçek marj davranışı. Demo'nun öğretemeyeceği şeyler.

Bu 2.000 dolar sermaye değil, eğitim bütçesidir. Tamamı kaybedilirse hayat etkilenmemeli.

---

# 4. Mimari Genel Bakış

```
┌──────────────────────────────────────────────────────────────────┐
│                    ORCHESTRATOR / SCHEDULER                       │
└──┬───────────────────────────────────────────────────────────────┘
   │
   ├─► GENİŞ TARAMA (ücretsiz veri, 300-500 sembol, 5 dk'da bir)
   │        │
   │        ▼  en umut vaadeden 40 sembol
   ├─► DAR TAKİP (Capital.com WS, 40 enstrüman limiti, canlı)
   │        │
   │   ┌────▼─────┐   ┌───────────┐   ┌──────────┐   ┌──────────────┐
   │   │  ÖZELLİK │──►│  REJİM    │──►│ STRATEJİ │──►│   SİNYAL     │
   │   │ HESAPLAMA│   │ TESPİTİ   │   │ MOTORU   │   │ BİRLEŞTİRME  │
   │   └──────────┘   └───────────┘   └──────────┘   └──────┬───────┘
   │                                                        │
   ├─► HABER KATMANI (EDGAR, RSS, Alpaca News) ────────────►│
   │                                                        │
   │                                              ┌─────────▼────────┐
   │                                              │ MALİYET FİLTRESİ │
   │                                              │ edge ≥ 3× maliyet│
   │                                              └─────────┬────────┘
   │                                                        │
   │                                              ┌─────────▼────────┐
   │                                              │   RİSK MOTORU    │◄── KILL
   │                                              │ (MUTLAK VETO)    │    SWITCH
   │                                              └─────────┬────────┘
   │                                                        │
   │                                              ┌─────────▼────────┐
   │                                              │ EMİR YÜRÜTME     │
   │                                              │ + MUTABAKAT      │
   │                                              └─────────┬────────┘
   │                                                        │
   │              ┌─────────────────────┬───────────────────┼──────────┐
   │              ▼                     ▼                   ▼          ▼
   │        Capital.com          İŞLEM DEFTERİ         TELEGRAM   DASHBOARD
   │           API              (ex-ante gerekçe)
   │                                    │
   │                          ┌─────────▼──────────┐
   └──────────────────────────┤  RUKI REFLECT      │
                              │  (haftalık/aylık)  │
                              └─────────┬──────────┘
                                        │ hipotez
                              ┌─────────▼──────────┐
                              │  RUKI LEARN        │
                              │  (doğrulama hattı) │
                              └────────────────────┘
```

**Altın kural:** Risk motoru zincirin sonundadır ve mutlak veto yetkisine sahiptir. Hiçbir strateji, hiçbir LLM çıktısı, hiçbir Reflect hipotezi onu atlayamaz.

**İkinci altın kural:** Ruki Learn ve Ruki Reflect'in ürettiği hiçbir şey doğrudan canlıya gitmez. Hepsi backtest → istatistiksel eşik → shadow mode → canlı sırasını izler.

---

# 5. Teknoloji Yığını (Sıfır Maliyet)

| Katman | Çözüm | Aylık |
|---|---|---|
| **Broker + işlem** | Capital.com (demo + canlı, REST + WebSocket) | 0 $ |
| **Broker yedeği** | Alpaca (paper, komisyonsuz gerçek hisse) | 0 $ |
| **Geniş tarama verisi** | Alpaca Basic (canlı IEX WS + 15 dk gecikmeli SIP REST) | 0 $ |
| **Backtest geçmiş verisi** | Alpaca SIP historical (`end` ≥ 15 dk eski ise ücretsiz) + yfinance | 0 $ |
| **Dosyalamalar** | SEC EDGAR RSS + submissions API | 0 $ |
| **Basın bültenleri** | Business Wire / GlobeNewswire / PR Newswire halka açık RSS | 0 $ |
| **Haber akışı** | Alpaca News (Benzinga kaynaklı) + Finnhub ücretsiz katman | 0 $ |
| **Makro** | FRED API, BLS, BEA | 0 $ |
| **Kurumsal veri** | Quiver Quantitative (kongre/içeriden), FINRA ATS (2 hafta gecikmeli) | 0 $ |
| **Sunucu** | Oracle Cloud Always Free (Ampere A1) | 0 $ |
| **Veritabanı** | PostgreSQL + DuckDB, kendi sunucunda | 0 $ |
| **LLM** | v1'de yok; v2'de yerel model veya cüzi API | 0 $ |
| **TOPLAM** | | **0 $** |

## 5.1 Kütüphaneler

```
Python 3.11+
requests, websockets, aiohttp        # API
pandas, numpy, pandas-ta             # analiz
pandas_market_calendars              # seans/tatil takvimi
psycopg2 / SQLAlchemy, duckdb        # veri
apscheduler                          # zamanlama
redis                                # event bus
pydantic                             # config şema doğrulama
pytest, hypothesis                   # test (risk motoru için property-based ŞART)
python-telegram-bot                  # bildirim
streamlit                            # dashboard
feedparser                           # RSS
scipy, statsmodels                   # istatistiksel yargılama
```

## 5.2 Oracle Cloud uyarısı

Always Free Ampere A1 tahsisi 15 Haziran 2026'da duyurusuz olarak 4 OCPU / 24 GB'dan **2 OCPU / 12 GB**'a indirildi. AMD mikro örnekler ve 200 GB depolama değişmedi. 2 OCPU / 12 GB bu proje için yeterli.

**Bilinen sorun:** Yoğun bölgelerde "Out of capacity" hatası çok yaygın. Home region seçimi sonradan değiştirilemez, o yüzden çok Availability Domain'li büyük bir bölge seçilmeli.

---

# 6. Repo Yapısı

```
ruki/
├── config/
│   ├── base.yaml
│   ├── paper.yaml
│   ├── demo.yaml              # Capital.com demo
│   ├── live.yaml
│   └── universe.yaml
├── src/
│   ├── data/
│   │   ├── scanner.py         # geniş tarama (300-500 sembol, ücretsiz veri)
│   │   ├── stream.py          # dar takip (Capital.com WS, 40 enstrüman)
│   │   ├── historical.py      # Alpaca SIP + yfinance, boşluk doldurma
│   │   ├── news/
│   │   │   ├── edgar.py       # SEC EDGAR RSS + submissions
│   │   │   ├── wires.py       # BusinessWire/GlobeNewswire/PRNewswire RSS
│   │   │   ├── alpaca_news.py # Benzinga kaynaklı akış
│   │   │   └── scorer.py      # kural tabanlı skorlama (v1, LLM'siz)
│   │   ├── calendar.py        # kazanç, makro, seans saatleri
│   │   ├── institutional.py   # Quiver, FINRA ATS
│   │   └── quality.py         # bayat veri, eksik mum, aykırı fiyat
│   ├── features/
│   │   ├── indicators.py
│   │   ├── structure.py       # HH/HL, destek/direnç, gap sınıflandırma
│   │   ├── regime.py          # trend / yatay / yüksek-vol / kriz
│   │   └── relative.py        # sektör ve endekse göreli güç, korelasyon
│   ├── strategies/
│   │   ├── base.py
│   │   ├── trend_breakout.py
│   │   ├── mean_reversion.py
│   │   ├── momentum_rank.py
│   │   ├── news_reaction.py
│   │   └── core_portfolio.py
│   ├── signals/
│   │   ├── aggregator.py      # confluence skorlama
│   │   └── calibration.py     # Brier skoru, güvenilirlik diyagramı
│   ├── cost/
│   │   ├── model.py           # spread + slipaj + finansman + FX
│   │   ├── filter.py          # edge ≥ 3× maliyet kapısı
│   │   └── realized.py        # gerçekleşen slipaj ölçümü, geri besleme
│   ├── risk/
│   │   ├── engine.py          # ANA RİSK MOTORU
│   │   ├── sizing.py
│   │   ├── leverage.py        # dinamik kaldıraç
│   │   ├── margin_sim.py
│   │   ├── limits.py
│   │   ├── blackout.py        # kazanç/makro/seans karartmaları
│   │   └── killswitch.py
│   ├── execution/
│   │   ├── broker_base.py     # soyut arayüz
│   │   ├── capital_com.py     # session yönetimi, ping, rate limit
│   │   ├── alpaca_broker.py
│   │   ├── order_manager.py   # idempotency, retry, kuyruk
│   │   └── reconciler.py      # 60 sn'de bir mutabakat
│   ├── backtest/
│   │   ├── engine.py          # event-driven, canlıyla AYNI strateji kodu
│   │   ├── paper_engine.py    # KENDİ paper motorumuz, gerçekçi slipaj
│   │   ├── costs.py
│   │   └── walkforward.py
│   ├── learn/                 # RUKI LEARN
│   │   ├── ingest.py          # yasal kaynak toplama
│   │   ├── extract.py         # iddia → makine-test edilebilir spec
│   │   ├── dedupe.py          # kanonik hipotez kümeleme
│   │   ├── detector_gen.py    # hipotez → Python detektör
│   │   ├── validate.py        # kitlesel backtest
│   │   └── statistics.py      # Deflated Sharpe, çoklu test düzeltmesi
│   ├── reflect/               # RUKI REFLECT
│   │   ├── snapshot.py        # 60-80 özellik dondurma
│   │   ├── rationale.py       # ex-ante gerekçe kaydı
│   │   ├── taxonomy.py        # hata sınıflandırma (A-E)
│   │   ├── attribution.py     # beta / sektör / alfa ayrıştırma
│   │   ├── clustering.py      # kazanan-kaybeden örüntü çıkarma
│   │   ├── counterfactual.py  # "stop 0.5 ATR geniş olsaydı"
│   │   └── report.py
│   ├── monitoring/
│   │   ├── telegram_bot.py
│   │   ├── metrics.py
│   │   └── dashboard.py
│   └── orchestrator.py
├── tests/
│   ├── test_risk_engine.py    # EN KRİTİK
│   ├── test_leverage.py
│   ├── test_cost_model.py
│   ├── test_reconciler.py
│   ├── test_capital_session.py
│   └── test_strategies/
├── scripts/
│   ├── download_history.py
│   ├── run_backtest.py
│   ├── run_learn_pipeline.py
│   └── emergency_flatten.py
├── data/
│   ├── rejected_hypotheses.jsonl   # reddedilenler arşivi
│   └── trade_journal.db
├── docker-compose.yml
├── Dockerfile
└── README.md
```

---

# 7. Veri Katmanı ve Haber Hiyerarşisi

## 7.1 İki katmanlı tarama mimarisi

Capital.com WebSocket API'si **aynı anda maksimum 40 enstrümana** abonelik veriyor. Bu, "500 sembolü canlı izle" planını doğrudan iptal ediyor. Çözüm:

```
KATMAN 1 — GENİŞ TARAMA
  Kaynak: Alpaca ücretsiz (canlı IEX WS + REST) + yfinance
  Kapsam: 300-500 sembol
  Frekans: 5 dakikada bir REST taraması
  Çıktı: skor sıralı aday listesi
        │
        ▼ en iyi 40
KATMAN 2 — DAR TAKİP
  Kaynak: Capital.com WebSocket
  Kapsam: 40 enstrüman
  Frekans: canlı akış
  Çıktı: sinyal + emir
```

Aday listesi seans başında ve gün içinde saatte bir yenilenir. Açık pozisyonu olan semboller listeden asla düşmez.

## 7.2 Alpaca ücretsiz plan kısıtları

- Yalnızca **IEX** veri kaynağı, tek eşzamanlı bağlantı
- Trade/quote için aynı anda **30 kanal** sınırı
- **Dakikalık mumlarda kanal sınırı YOK** ← geniş tarama bunu kullanır
- Geçmiş sorgularda `end` parametresi ≥ 15 dk eski ise **SIP verisi ücretsiz** ← backtest bunu kullanır

## 7.3 IEX örnekleme hatası — bilerek kabul ediyoruz

Alpaca'nın kendi dokümanındaki örnek: bir AAPL gününde IEX'te 12.630 uygun işlem varken tüm borsalarda toplam 535.136'dan fazla işlem gerçekleşmiş. IEX bir **örneklem**.

**Üç tasarım kuralı:**

1. **Dar stop'lu gün içi scalping ücretsiz veriyle YAPILMAZ.** Minimum zaman dilimi 15 dakika, minimum stop 1.5×ATR.
2. **Hacim mutlak değil, göreli kullanılır.** "2 milyon lot" yanlış; "20 günlük ortalamanın 3 katı" doğru, çünkü örnekleme hatası oranda birbirini götürür.
3. **Emir anındaki fiyat brokerdan alınır.** Sinyal Alpaca/IEX ile üretilir, emir öncesi Capital.com'un anlık kotasyonu sorgulanır. Sinyal ve yürütme farklı kaynak kullanır.
4. **Backtest tam SIP, canlı IEX.** Sapma shadow mode'da ölçülür ve raporlanır.

## 7.4 Haber hiyerarşisi

Haberler tek yerden çıkmaz. Bir şirket duyurusu dört kanaldan yayılır: şirketin kendi haber odası, ücretli teller (PR Newswire, Business Wire, GlobeNewswire), SEC EDGAR ve sektöre özel kanallar. Şirket web sitesi çoğu zaman ilk yayın yeri, bazen tellerden saatler önce.

**Not:** Business Wire, Reg FD nedeniyle 2000 yılında finansal kuruluşlara 15 dakika önceden dağıtım uygulamasını bitirdi. "Gizli erken erişim" diye bir şey yok; fark tamamen altyapıda.

### Katman 0 — Kaynağın kendisi (ÜCRETSİZ, v1'de kullanılacak)

| Kaynak | İçerik | Erişim |
|---|---|---|
| **SEC EDGAR** | 8-K, 10-Q, 13D/G, Form 4 | RSS + submissions API, ücretsiz. User-Agent header zorunlu, ~10 req/s |
| **Business Wire RSS** | Basın bültenleri | Ücretsiz halka açık RSS |
| **GlobeNewswire RSS** | Orta ölçekli + uluslararası | Ücretsiz |
| **PR Newswire RSS** | Basın bültenleri | Ücretsiz |
| **FRED / BLS / BEA** | CPI, NFP, makro | Ücretsiz API |

### Katman 1 — Ücretsiz agregatörler (v1)
Alpaca News (Benzinga kaynaklı, WebSocket streaming), Finnhub ücretsiz katman (60 çağrı/dk).

### Katman 2 — Ücretli, v2+ (kâr varsa)
Benzinga News API, Polygon.io (haberi esasen Benzinga akışı artı basın bültenleri), Alpha Vantage News & Sentiment (200.000+ sembol, 20+ borsa, 2026'da MCP desteği eklendi ama REST-polling temelli).

### Katman 3 — Sosyal (v3, dikkatli)
X/Twitter, StockTwits, Reddit. Planlanmamış olaylarda (kaza, yönetici açıklaması, jeopolitik) tellerden önde olabilir. Sinyal/gürültü oranı berbat, doğrulama katmanı şart.

### Katman 4 — Pozisyonlama verisi (haber değil, ama fiyattan önce hareket eder)

| Kaynak | Ücretsiz mi | Gecikme |
|---|---|---|
| Quiver Quantitative (kongre işlemleri, içeriden, lobi) | Evet | Değişken |
| FINRA ATS (resmi dark pool) | Evet | 2 hafta |
| Form 4 (içeriden alım, EDGAR) | Evet | ~2 gün |
| 13F | Evet | 45 gün — taktiksel değeri yok |
| Unusual Whales (opsiyon akışı, dark pool) | ~50 $/ay | Gerçek zamanlı; dark pool 15 dk |

**v1'de:** Quiver + FINRA ATS + Form 4 (hepsi ücretsiz). Unusual Whales Faz 5'te, kâr varsa.

### Katman 5 — Teyit amaçlı
Google News, Yahoo Finance, CNBC. **Sinyal kaynağı değil, bağlam kaynağı.** Bir haber Google News'e düştüğünde fiyat çoktan tepki vermiştir.

## 7.5 Takvim verisi
Kazanç açıklama tarihleri, FOMC/CPI/NFP/PPI, temettü ve split tarihleri (backtest fiyat düzeltmesi için şart).

## 7.6 Veri kalitesi kontrolleri

Her tick/mum için:
- Zaman damgası > 5 sn eski mi? → o sembolde işlem yok
- Fiyat önceki kapanıştan %30+ sapmış mı? → şüpheli, doğrula
- Mum boşluğu var mı? → gösterge hesaplaması geçersiz
- Feed heartbeat kesildi mi? → acil moda geç

---

# 8. Özellik ve Rejim Katmanı

## 8.1 Teknik göstergeler
EMA(9/21/50/200), RSI(14), ATR(14), VWAP, Bollinger(20,2), ADX(14), OBV, hacim profili.

## 8.2 Piyasa yapısı
- Swing point algoritmasıyla HH/HL tespiti
- Destek/direnç (fraktal + hacim yoğunluğu)
- Gap sınıflandırma: breakaway / runaway / exhaustion

## 8.3 Rejim tespiti — çoğu botun öldüğü yer

| Rejim | Tespit | Aktif stratejiler | Kaldıraç |
|---|---|---|---|
| Güçlü trend | ADX > 25, EMA sıralı | trend_breakout, momentum_rank | Normal |
| Yatay/sıkışık | ADX < 20, dar BB | mean_reversion | Normal |
| Yüksek volatilite | ATR yüzdelik > 80 | Pozisyon boyutu yarıya | 0.5× |
| Kriz | VIX > 30 veya SPX günlük -%3 | **Yeni pozisyon yok** | 0 |

## 8.4 Korelasyon takibi
5 farklı teknoloji hissesi almak tek bir işlemdir. Sistem gerçek zamanlı korelasyon matrisi tutar ve portföy seviyesinde efektif riski hesaplar (Bölüm 11.3).

---

# 9. Strateji Katmanı

## 9.1 İlke
Tek bir "sihirli" strateji yok. Her biri bağımsız, kendi backtest performansı ölçülen, açılıp kapatılabilen modül.

## 9.2 Strateji listesi

**Kova B (aktif):**
1. **trend_breakout** — Donchian kırılımı + ATR takip stop. Trend rejiminde.
2. **mean_reversion** — BB alt bandı + RSI<30 + yatay rejim. Sıkı stop.
3. **momentum_rank** — En güçlü N sembol, haftalık rebalance.
4. **news_reaction** — Haber skoru + hacim patlaması + fiyat teyidi. İkinci dalga stratejisi.

**Kova A (portföy, kaldıraçsız):**
5. **core_portfolio** — Fiyat > 200 EMA + kalite filtresi. Aylık rebalance. Kaldıraç yasak.

**Not:** 2.000 dolar sermayede Faz 4'te yalnızca en iyi 2 strateji açık olur. Üç eşzamanlı pozisyon limiti zaten fazlasını kaldırmaz.

## 9.3 Strateji arayüzü

```python
class Strategy(ABC):
    @abstractmethod
    def evaluate(self, ctx: MarketContext) -> Optional[Signal]:
        """Sinyal üret veya None. Saf fonksiyon, yan etkisi olmamalı."""

    @abstractmethod
    def active_regimes(self) -> set[Regime]:
        """Bu strateji hangi rejimlerde çalışır."""

    @abstractmethod
    def version(self) -> str:
        """Semantik sürüm. Her sinyal hangi sürümden geldi loglanır."""
```

**KRİTİK:** Aynı `evaluate()` kodu hem backtest, hem paper, hem canlıda çalışır. Ayrı kod yazılırsa backtest yalan söyler.

---

# 10. Sinyal Birleştirme

```
sinyal_skoru = Σ (strateji_ağırlığı × strateji_güveni)
             × rejim_uygunluk_çarpanı
             × likidite_çarpanı

Eşik: skor ≥ 0.65 → maliyet filtresine gider
```

Ağırlıklar backtest performansına göre belirlenir, elle değil.

## 10.1 Abstention — bilmediğini bilmek

Sistemin en değerli çıktısı çoğu zaman **"karar veremiyorum"** olmalıdır. Eşiğin altında işlem yok. Her sinyale cevap üretmeye zorlanan sistem, gürültüye işlem açar.

Hedef: taranan 300 sembolden günde 0-2 sinyal. Sıfır sinyal günü normal ve iyidir.

---

# 11. Risk Motoru

Projenin kalbi. En çok test edilecek, en son değiştirilecek, en muhafazakâr yazılacak modül.

## 11.1 Pozisyon büyüklüğü

```
risk_tutari    = özkaynak × risk_yüzdesi          # 2000 × 0.01 = 20 $
stop_mesafesi  = |giriş_fiyatı − stop_fiyatı|     # ATR bazlı, 1.5-2×ATR
adet           = risk_tutarı / stop_mesafesi
```

Sabit yüzde stop kullanılmaz; her hissenin volatilitesi farklıdır.

## 11.2 Sert limitler (2.000 $ için)

| Limit | Değer | Dolar | Aşılırsa |
|---|---|---|---|
| İşlem başına risk | %1.0 | 20 $ | Pozisyon reddedilir |
| Günlük maks zarar | %2 | 40 $ | Gün kapanır |
| Haftalık maks zarar | %4 | 80 $ | Hafta durur, manuel inceleme |
| Tepeden drawdown | %10 | 200 $ | **TAM DURUŞ**, manuel yeniden başlatma |
| Eşzamanlı pozisyon | 3 | — | Yeni sinyal kuyruğa |
| Kullanılan marj | %40 | 800 $ | Marj tamponu %60 |
| Haftalık işlem sayısı | 8 | — | Spread kanaması koruması |
| Toplam kaldıraç | Faza göre | — | Bölüm 12 |

## 11.3 Portföy seviyesi korelasyon kontrolü

3 pozisyonun her biri 2× kaldıraçlı ve korelasyonu 0.9 ise, portföy efektif kaldıracı 2× değil ~5×'tir. Risk motoru bunu hesaplar:

```python
effective_leverage = sum(notional) / equity × correlation_penalty
correlation_penalty = 1 + (avg_pairwise_corr × (n_positions - 1) × 0.5)
```

Aynı sektörde ikiden fazla pozisyon yasak.

## 11.4 Karartma (blackout) kuralları

Bu kurallar tek başına hesap kurtarır.

- Kazanç açıklamasından **2 gün önce – 1 gün sonra**: o sembolde yeni pozisyon yok
- FOMC/CPI/NFP'den **30 dk önce – 15 dk sonra**: hiçbir yeni pozisyon yok
- Seansın **ilk 5 dakikası** ve **son 10 dakikası**: yeni pozisyon yok
- Sembol halted → dokunma
- Spread > normalin 3 katı → işlem yok
- Veri bayat (> 5 sn) → işlem yok

## 11.5 Marj simülasyonu

FINRA Rule 4210 değişikliği 4 Haziran 2026'da yürürlüğe girdi; PDT etiketi ve 25.000 USD minimum sermaye şartı kaldırılıp gerçek zamanlı gün içi marj takibi geldi. Bu, gün içi işlem sayısı kısıtını kaldırdı ama **buying power artık gün içinde dinamik değişiyor.**

Capital.com CFD tarafında marj kuralları farklı işlese de ilke aynı:

```python
def can_open(self, new_position) -> RiskDecision:
    projected = self.simulate_margin(current + new_position)
    buffer = self.equity * 0.60          # %60 tampon
    if projected > (self.available_margin - buffer):
        return RiskDecision.REJECT("insufficient margin buffer")
```

**Marj tamponu asla %60'ın altına inmez.** Broker marj çağrısı yaparsa pozisyonları o kapatır ve en kötü fiyattan kapatır.

## 11.6 Zorunlu koruma

- Her giriş **bracket order** olarak gönderilir: stop loss + take profit, broker tarafında
- Lokal stop kullanılmaz; internet giderse işe yaramaz
- Bracket reddedilirse → pozisyon açılmaz
- **Capital.com notu:** Gerçek hisse işlemlerinde stop loss ve take profit ayarlanamıyor. Bu yüzden Ruki yalnızca CFD enstrümanlarında işlem yapar; gerçek hisse modu kullanılmaz.

## 11.7 Kill switch

**Üç tetikleyici:**
1. **Manuel:** Telegram `/killswitch`
2. **Otomatik:** drawdown limiti, feed kopması, mutabakat uyuşmazlığı, yakalanmamış exception
3. **Watchdog:** ana döngü 60 sn yanıtsız

**Tetiklenince:** yeni emir kabul edilmez → açık emirler iptal → kaldıraçlı pozisyonlar piyasa emriyle kapatılır → Telegram'a kritik alarm.

---

# 12. Dinamik Kaldıraç

## 12.1 Neden "eminim → kaldıracı artır" tek başına tehlikeli

Ruki en çok ne zaman "eminim" der? Piyasa temiz, trend net, volatilite düşük, göstergeler hizalı olduğunda. Ama piyasa tam da o anda **herkes için** temiz görünür. Rejim kırılmaları tam o anlarda gelir.

Maksimum güven = maksimum kaldıraç = korelasyonun 1'e fırladığı anda maksimum pozisyon. LTCM'den 2018 Şubat volatilite satıcılarına kadar aynı mekanizma.

## 12.2 Formül

```
kaldıraç = temel_kaldıraç
         × f(kalibre_güven)               # 0.7× – 1.4×, dar bant
         × (hedef_vol / gerçekleşen_vol)  # vol hedefleme
         × drawdown_çarpanı               # sadece aşağı çeker
         → faz_üst_limiti ile kırpılır
```

## 12.3 Üç bileşen

### a) Kalibre güven — ölçülmeden kullanılmaz

Ruki "%70 eminim" dediğinde gerçekten 100 kerenin 70'inde haklı olmalı. Ölçüm: **Brier skoru + güvenilirlik diyagramı.**

```python
brier = mean((tahmin_olasılığı - gerçekleşen)**2)
# 0.0 = mükemmel, 0.25 = rastgele tahmin
```

**KURAL: En az 200 kapanmış işlemde kalibrasyon ispatlanana kadar güven skoru kaldıraca HİÇ dokunmaz.** Kalibre olmayan güven, kaldıraca bağlanacak en tehlikeli değişkendir.

### b) Volatilite hedefleme
Gerçek fonların yaptığı. Sakin piyasada kaldıraç kendiliğinden artar, volatilite yükselince otomatik düşer. Piyasa "tehlike" derken manuel müdahale gerekmez.

### c) Drawdown çarpanı — cırcır mekanizması

| Tepeden düşüş | Çarpan |
|---|---|
| %0–2 | 1.00 |
| %2–4 | 0.75 |
| %4–6 | 0.50 |
| %6–8 | 0.25 |
| %8+ | 0.00 (yeni pozisyon yok) |

## 12.4 Asimetri kuralı

**Kaldıraç yavaş çıkar, anında iner.**
- Yukarı: ayda en fazla bir kademe, pozitif sonuç şartıyla, manuel onayla
- Aşağı: tek işlemde, otomatik

## 12.5 Faz bazlı üst limitler

| Faz | Maks kaldıraç |
|---|---|
| 3 (paper) | 1.0× |
| 4 (canlı, 2.000 $) | **1.0× — kapalı** |
| 5a | 1.5× |
| 5b | 2.0× |
| 5c+ | Capital.com/düzenleyici tavanı (tek hisse CFD'de tipik olarak 5:1), ama Ruki 3.0×'i aşmaz |

Kaldıraç Capital.com'da `PUT /accounts/preferences` ile programatik olarak değiştirilebilir.

---

# 13. Maliyet Motoru

## 13.1 Yedi kalem

```
gidiş_dönüş_maliyet =
    komisyon_giriş + komisyon_çıkış      # Capital.com'da 0, spread'e gömülü
  + spread (her yönde yarısı)             # ASIL MALİYET
  + slipaj (tahmini)
  + gecelik finansman                     # CFD'de pozisyon açık kaldıkça
  + ödünç ücreti (açığa satışta)
  + FX dönüşüm (CHF ↔ USD)
```

## 13.2 Altın kural

```python
if beklenen_deger < 3 * gidis_donus_maliyet:
    return None  # işlem yapma
```

Bu tek kural "saniyelik al-sat" fikrini kendiliğinden eler. Elemesi iyidir: yüksek frekansta maliyet edge'i her zaman yer.

## 13.3 FX yönetimi
Hesap CHF, işlem USD. Her dönüşüm para. **Bir kere dönüştür, USD bakiyesi tut**, her işlemde dönüştürme.

## 13.4 Gerçekleşen slipaj geri beslemesi

Maliyet sadece tahmin edilmez, **ölçülür.**

```
Her işlem sonrası:
  gerçek_slipaj = gerçekleşen_fiyat - beklenen_fiyat
  kaydet(strateji, sembol, saat, rejim, gerçek_slipaj)

Haftalık:
  Bir stratejinin gerçek slipajı modeli %50'den fazla aşıyorsa
  → o stratejinin ağırlığı otomatik düşer
  → 3 hafta üst üste aşıyorsa strateji durdurulur
```

Backtest'te harika görünüp canlıda ölen stratejilerin sebebi %90 budur.

---

# 14. Emir Yürütme (Capital.com)

## 14.1 API kısıtları ve kod gereksinimleri

| Kısıt | Değer | Kodda karşılığı |
|---|---|---|
| REST istek hızı | 10/saniye | Rate limiter |
| Pozisyon açma | 1 / 0.1 saniye | Emir kuyruğu, throttle |
| `POST /session` | 1/saniye | Bootstrap gate (paylaşımlı kilit) |
| WebSocket enstrüman | Maks 40 | Aday listesi yönetimi |
| WebSocket oturumu | 10 dk | Ping keepalive döngüsü |
| REST oturumu | 10 dk hareketsizlik | Proaktif token yenileme |
| Demo pozisyon POST | 1000/saat | Demo'da yeterli |
| API anahtarı | Önce 2FA | Kurulum adımı |

**Host'lar:**
```
Canlı:  https://api-capital.backend-capital.com/
Demo:   https://demo-api-capital.backend-capital.com/
WS:     wss://api-streaming-capital.backend-capital.com/connect
```

Aynı API anahtarı ikisinde de çalışır; hangi hosta kimlik doğrulaması yaptığın hangi hesabı gördüğünü belirler. **Bu yüzden `ENVIRONMENT` kontrolü kritik:** yanlış host = gerçek parayla test.

## 14.2 Emir yönetimi
- Her emre benzersiz `dealReference` (idempotency). Ağ hatası sonrası çift emir felakettir.
- Retry: exponential backoff, maks 3 deneme, sonra iptal (kuyruğa değil)
- Limit emir tercih edilir; agresif giriş gerekiyorsa marketable limit, piyasa emri değil
- Kısmi dolan pozisyona da stop konur

## 14.3 Mutabakat

**Her 60 saniyede:**
```
yerel_pozisyonlar == broker_pozisyonları ?
yerel_açık_emirler == broker_açık_emirler ?
```

Uyuşmazlıkta: Telegram kritik alarm → yeni işlem durur → broker'ın hali doğru kabul edilir → yerel durum düzeltilir → otomatik düzeltilemezse kill switch.

Bu modül olmadan sistem er ya da geç "hayalet pozisyon" ile çalışır.

---

# 15. Backtest ve Kendi Paper Motorumuz

## 15.1 Backtest motoru
- **Event-driven**, vektörel değil (vektörel look-ahead bias'a çok açık)
- Canlıyla **aynı** strateji ve risk kodu
- Tüm maliyetler dahil (Bölüm 13)
- Veri: Alpaca ücretsiz SIP historical (15 dk kuralı geçmiş veride sorun değil)

## 15.2 Bias tuzakları — kod incelemesinde özel kontrol

| Tuzak | Kontrol |
|---|---|
| **Look-ahead** | Her göstergede `shift(1)` disiplini. Mum kapanmadan kapanış kullanılmaz |
| **Survivorship** | Delisted semboller veri setinde olmalı |
| **Overfitting** | Parametre sayısı strateji başına ≤ 5 |
| **Rejim körlüğü** | Test dönemi **mutlaka** 2018 Q4, 2020 Mart ve 2022 ayı piyasasını kapsar |

## 15.3 Kendi paper motorumuz — ZORUNLU

**Capital.com demo hesabı gerçeği göstermez.** Demo tarafında dolumlar fiilen istenen fiyatta deterministik gerçekleşiyor; slipaj ve kısmi dolumlar simüle edilerek yok sayılıyor. Ayrıca demo'daki saatlik emir POST limiti canlıdan daha sıkı.

Yani Capital.com demo'da sistem harika görünecek, canlıda daha kötü çalışacak.

**İki katmanlı doğrulama zorunlu:**

| Katman | Amaç | Karar yetkisi |
|---|---|---|
| **Kendi paper motorumuz** | Gerçekçi slipaj + spread + kısmi dolum simülasyonu | **Asıl karar burada** |
| **Capital.com demo** | API entegrasyonu, emir akışı, bağlantı kopma senaryoları | PnL'ine bakılmaz |

Config'de bu kural açıkça yazılı: `trust_capital_demo_pnl: false`

## 15.4 Walk-forward protokolü

```
Optimize: 2018-2021  →  Test: 2022        (out-of-sample)
Optimize: 2019-2022  →  Test: 2023
Optimize: 2020-2023  →  Test: 2024
Optimize: 2021-2024  →  Test: 2025-2026
```

Out-of-sample sonuç in-sample'ın %50'sinden kötüyse strateji overfit'tir, çöpe gider.

## 15.5 Raporlanacak metrikler

Öncelik sırası: **maksimum drawdown → profit factor → getiri.**

Tam liste: toplam getiri, CAGR, maks DD, Sharpe, Sortino, profit factor, kazanma oranı, ortalama kazanç/kayıp oranı, en uzun kayıp serisi, işlem sayısı, strateji × rejim kırılımı, toplam ödenen spread.

---

# 16. RUKI LEARN — Hipotez Madenciliği

## 16.1 Neden "sadece izleyip öğrenmek" çalışmaz

**Seçilim yanlılığı:** Kimse "sistemim %60 kaybettirdi" videosu çekmiyor. İçerik havuzu hayatta kalanlardan oluşuyor. Eğitmenlerin çoğu kurstan kazanıyor, işlemden değil.

**Tekrar:** 5.000 video izlesen ~80 farklı fikir çıkar. Hepsi zaten Bulkowski, Murphy, Elder, Al Brooks kitaplarında yazılı.

**Sayılar uydurma — kanıt:** TradingView'da yaygın bir iddia, omuz-baş-omuz formasyonlarının fiyat hareketi formasyonları arasında istatistiksel olarak en isabetlisi olduğu ve hedefine %85 oranında ulaştığı yönünde. Akademik literatür ise şunu söylüyor:

- Lo, Mamaysky ve Wang'ın 1962-1996 ABD hisse verisi üzerindeki çekirdek regresyon tabanlı çalışması, incelenen formasyonların çoğunda potansiyel olarak faydalı bilgi bulunduğuna dair istatistiksel kanıt buldu.
- Ama aynı literatür, bu formasyonların yalnızca **marjinal ek getiri** sunduğunu ve bu getirilerin **işlem maliyetlerinden sonra ayakta kalmayabileceğini** vurguluyor.
- Cambridge'de 8 yıllık tick FX verisiyle yapılan çalışmada, omuz-baş-omuz için test edilen çok sayıda işlem kuralı slipaj öncesi ve sonrası **genel olarak kârsız** çıktı.
- Savin ve arkadaşları S&P 500 ve Russell 2000 üzerinde tek başına bir stratejinin kârlılığına **çok az destek** buldu, ama formasyonun aşırı getiri öngörme gücü olduğuna dair güçlü kanıt buldu; risk-ayarlı aşırı getiri yıllık %5-7.

**Yani %85 değil. Bazı formasyonlarda gerçek ama küçük bilgi var, maliyetlerden sonra çoğu buharlaşıyor.**

**Hukuki sınır:** YouTube kullanım şartları otomatik indirmeyi yasaklıyor. Ücretli kursları indirip işlemek telif ihlali. **Yalnızca şu kaynaklar kullanılır:** YouTube resmi API'sinin izin verdiği altyazılar, halka açık bloglar, satın alınmış kitaplar, akademik makaleler (SSRN, arXiv q-fin).

## 16.2 Doğru tasarım

Videodan öğrenmiyoruz; videodan **test edilecek hipotez çıkarıyoruz.** Değer izlemede değil, doğrulamada.

```
[1] TOPLAMA (ingest.py)
    Yasal kaynaklar: resmi API altyazıları, bloglar,
    sahip olunan kitaplar, akademik makaleler
              ↓
[2] HİPOTEZ ÇIKARIMI (extract.py)
    Her iddia → makine-test edilebilir spec:
    {
      "isim": "boğa bayrağı kırılımı",
      "giris": "20 mumda >%5 yükseliş sonrası azalan hacimle
                5-15 mum sıkışma, sıkışma tepesi hacim teyidiyle kırılır",
      "cikis": "2×ATR hedef VEYA sıkışma dibi stop",
      "zaman_dilimi": "15dk",
      "iddia_edilen_basari": 0.70,
      "kaynak": "...",
      "kaynak_turu": "youtube_caption | kitap | akademik"
    }
              ↓
[3] TEKİLLEŞTİRME (dedupe.py)
    5.000 video → ~80-150 kanonik hipotez
    (aynı fikrin 40 farklı adı tek kayda iner)
              ↓
[4] DETEKTÖR ÜRETİMİ (detector_gen.py)
    Her hipotez için otomatik Python detektör fonksiyonu
              ↓
[5] KİTLESEL BACKTEST (validate.py)
    20 yıl × 3.000 sembol × tüm rejimler
    Tam maliyet dahil
              ↓
[6] İSTATİSTİKSEL YARGILAMA (statistics.py)  ← EN KRİTİK
    - Örneklem ≥ 200 vaka?
    - Profit factor > 1.3?
    - ÇOKLU TEST DÜZELTMESİ: Deflated Sharpe Ratio
              ↓
[7] HAYATTA KALANLAR → aday strateji → walk-forward → shadow mode
[8] REDDEDİLENLER → rejected_hypotheses.jsonl (gerekçesiyle)
```

## 16.3 Adım 6 neden hayat memat meselesi

500 hipotez test edersen, p<0.05 eşiğinde **saf şansla ~25 tanesi "harika" görünür.** Düzeltme yapmazsan Ruki kendini 25 kere kandırır ve bunu ancak gerçek parayla öğrenirsin. Deflated Sharpe Ratio tam bu sorun için var.

## 16.4 Dürüst beklenti

**150 hipotezden 3-8 tanesi hayatta kalır. Bu doğru sonuçtur, başarısızlık değil.** 150'sini de geçiren bir sistem, kırık bir sistemdir.

## 16.5 Reddedilenler arşivi
Zamanla en değerli varlık. `rejected_hypotheses.jsonl` formatı:
```json
{"isim": "...", "test_tarihi": "2026-10-01", "ornek_sayisi": 340,
 "profit_factor": 0.94, "red_sebebi": "maliyetler edge'i yiyor",
 "tekrar_test_edilebilir_kosul": "spread < 0.05% olan enstrümanlarda"}
```

---

# 17. RUKI REFLECT — Kendi İşlemlerinden Öğrenme

En değerli ve en tehlikeli modül. Kendi küçük örnekleminden öğrenmek, aşırı uyumun en hızlı yoludur.

## 17.1 Ön koşul: ex-ante gerekçe

İşlem **açılmadan önce** Ruki iki alan yazar ve kaydeder:

```json
{
  "neden_calismali": "ADX 31, trend rejimi, 20 günlük tepe kırıldı,
                      hacim 20g ortalamasının 2.4 katı",
  "neden_yanilmis_olurum": "fiyat kırılım seviyesinin altına
                            geri kapanırsa tez geçersiz",
  "beklenen_deger_usd": 42,
  "tahmini_maliyet_usd": 1.1,
  "guven_skoru": 0.68
}
```

**Sonradan yazılan gerekçe her zaman uydurmadır.** Olayı bildikten sonra kusursuz açıklama üretilir. Gerekçe önce yazılmalı ki sonra denetlenebilsin.

## 17.2 Zengin anlık görüntü

Her işlem anında 60-80 özellik dondurulur: rejim, ATR yüzdeliği, spread, günün saati, sektör, endeks yönü, VIX, haber var mıydı, hangi stratejiler tetikledi, güven skoru, o anki drawdown, kullanılan kaldıraç, strateji sürümü.

Bu snapshot olmadan üç ay sonra "neden kaybettik" sorusunun cevabı yoktur.

## 17.3 Hata taksonomisi — modülün kalbi

Her kayıp beş kategoriden birine atanır:

| Kod | Anlamı | Aksiyon |
|---|---|---|
| **A** | Strateji mantığı yanlıştı | Strateji revizyon adayı |
| **B** | Strateji doğru, rejim yanlıştı | Rejim filtresi sıkılaştır |
| **C** | Yürütme kötüydü (slipaj, kısmi dolum) | Yürütme modülü düzeltmesi |
| **D** | Pozisyon boyutu yanlıştı | Risk motoru ayarı |
| **E** | **Doğru karar, kötü sonuç** | **HİÇBİR ŞEY YAPMA** |

### E kategorisi projenin en önemli kavramı

Pozitif beklenen değerli bir sistemde işlemlerin %40-55'i zarar eder ve bu tamamen normaldir. Bu ayrımı yapamayan sistem, her kayıptan sonra kendini "düzelterek" edge'ini yok eder. İnsanların hesap patlatma sebebi tam olarak budur.

**KURAL: Bir işlem E ise, sonuç ne olursa olsun hiçbir parametre değişmez.**

## 17.4 Kâr tarafı — daha da şüpheci

Kazançlarda soru "neden kazandık" değil, **"kazancın ne kadarı gerçekten bizim?"**

```
işlem_getirisi = piyasa_betası + sektör_hareketi + strateji_alfası + gürültü
```

Boğa piyasasında her strateji dahi görünür. Alfa ayrıştırılmazsa Ruki, piyasanın yükselmesini kendi zekâsı sanar ve düşüşte bunu acı şekilde öğrenir.

## 17.5 Örüntü çıkarma

Aylık olarak kazanan ve kaybeden işlemler özellik uzayında kümelenir. Çıktı hipotez formatında:

> "Kayıpların %68'i şu kesişimde: seans son saati + ADX<20 + hacim ortalamanın altında. Örneklem: 41 işlem."

## 17.6 KRİTİK: hipotez otomatik uygulanmaz

**Ruki'nin kendi işlemlerinden çıkardığı ders, YouTube'dan çıkardığı ders kadar şüpheyle karşılanır.** Aynı doğrulama hattına (Bölüm 16, adım 5-7) girer.

**Minimum örneklem kuralları:**

| Karar | Minimum |
|---|---|
| Herhangi bir parametre değişikliği | 30 benzer vaka |
| Bir stratejiyi kapatmak | 50 işlem + profit factor < 0.9 |
| Bir stratejinin ağırlığını değiştirmek | 40 işlem |
| Tek bir işlemin etkisi | **SIFIR** |

**Parametre değişiklik kadansı: en erken 4 haftada bir.** Son 10 işlemin sonucuna göre değişiklik yasak.

## 17.7 Karşı-olgusal analiz

Kapanmış tüm işlemler üzerinde toplu simülasyon — ek veri gerektirmez, en somut iyileştirmeler buradan gelir:

- Stop 0.5 ATR daha geniş olsaydı?
- Hedef 1 ATR daha uzak olsaydı?
- Pozisyon 2 saat daha tutulsaydı?
- Sadece trend rejiminde işlem yapılsaydı?
- Seansın ilk saatinde hiç işlem yapılmasaydı?

## 17.8 Rejim × strateji performans matrisi

Sistemin en değerli tek tablosu (profit factor):

| | Trend | Yatay | Yüksek vol | Kriz |
|---|---|---|---|---|
| trend_breakout | 1.6 | 0.7 | 1.1 | 0.4 |
| mean_reversion | 0.8 | 1.5 | 0.6 | 0.3 |
| momentum_rank | 1.4 | 0.9 | 0.8 | 0.2 |
| news_reaction | 1.2 | 1.1 | 1.3 | 0.5 |

Gerçek öğrenme buradan gelir: strateji "iyi" veya "kötü" değildir, **belirli bir rejimde** iyidir.

## 17.9 Haftalık rapor (Telegram + dashboard)

```
RUKI HAFTALIK RAPOR — 2026-10-12
────────────────────────────────
İşlem: 6 (4 kazanç, 2 kayıp)
Net PnL: +38.20 $ (%1.9)
Ödenen spread: 6.10 $  ← PnL'in %16'sı
Drawdown: %0 (tepede)

Hata dağılımı: A:0  B:1  C:0  D:0  E:1
→ B kategorisindeki kayıp: mean_reversion trend rejiminde
  tetiklendi. Rejim filtresi adayı (örneklem 12/30, henüz aksiyon yok)

Kalibrasyon: Brier 0.19 (n=47)  ← 200'e kadar kaldıraç kilitli
Alfa ayrıştırma: getirinin %60'ı piyasa betası, %40'ı strateji

Aktif hipotez adayları: 3 (hiçbiri eşiği geçmedi)
```

---

# 18. LLM Katmanı (v2, opsiyonel)

**v1'de LLM yok.** Haber sınıflandırması kural + anahtar kelime tabanlı yapılır. Sistem LLM olmadan çalışır, sadece daha muhafazakâr eşiklerle.

## 18.1 v2'de LLM ne YAPAR
- Haber metinlerini skorlar: yön (-1..+1), önem (0..1), gerekçe
- Aday sinyali **onaylar veya veto eder**
- Haftalık post-mortem raporu yazar

## 18.2 LLM ne YAPMAZ
- Kendi başına emir açmaz
- Fiyat tahmini yapmaz
- Pozisyon büyüklüğü belirlemez
- Risk limitlerini değiştiremez

## 18.3 Maliyet kontrolü
- LLM yalnızca teknik ön filtreyi geçen adaylar için (günde ~5-20 çağrı)
- Aylık bütçe limiti config'de; aşılırsa LLM devre dışı, sistem daha muhafazakâr eşikle devam eder
- Tüm çağrılar ve maliyetler loglanır

## 18.4 Çıktı formatı
Katı JSON, serbest metin kabul edilmez:
```json
{
  "decision": "approve" | "veto" | "reduce_size",
  "confidence": 0.0,
  "reasons": ["..."],
  "risk_flags": ["earnings_in_2_days", "macro_event_today"]
}
```
**Parse hatası = otomatik veto.** Belirsizlikte işlem yapmamak varsayılan davranıştır.

---

# 19. İzleme ve Operasyon

## 19.1 Telegram bot

**Bildirimler:** her sinyal (ex-ante gerekçesiyle), her giriş/çıkış, günlük özet, tüm hatalar, limit ihlalleri, haftalık Reflect raporu.

**Komutlar:**
```
/status      sistem sağlığı, feed gecikmesi, son hata
/positions   açık pozisyonlar + gerekçeleri
/pnl         günlük / haftalık / aylık
/costs       ödenen toplam spread ve slipaj
/calib       kalibrasyon durumu (Brier, n)
/pause       yeni pozisyon durdur (mevcutlar devam)
/resume
/killswitch  her şeyi kapat
/flatten     tüm pozisyonları piyasa emriyle kapat
```

## 19.2 Dashboard
Özkaynak eğrisi, açık pozisyonlar, drawdown grafiği, strateji × rejim matrisi, kalibrasyon diyagramı, kümülatif spread maliyeti, hata taksonomisi dağılımı, IEX/SIP sapma raporu, sistem sağlığı.

## 19.3 İşlem defteri şeması

```sql
CREATE TABLE trades (
    id, timestamp_open, timestamp_close,
    symbol, direction, entry_price, size, stop, target,
    -- ex-ante
    neden_calismali TEXT,
    neden_yanilmis_olurum TEXT,
    beklenen_deger_usd, tahmini_maliyet_usd, guven_skoru,
    -- tetikleyiciler
    triggering_strategies JSONB, strategy_versions JSONB,
    confluence_score, regime,
    -- snapshot
    feature_snapshot JSONB,        -- 60-80 özellik
    news_context JSONB,
    -- sonuç
    exit_price, exit_reason,       -- stop|target|time|manual|killswitch
    pnl_usd, pnl_pct, holding_period,
    realized_spread_usd, realized_slippage,
    -- reflect
    error_category CHAR(1),        -- A|B|C|D|E
    attribution JSONB,             -- beta/sektör/alfa
    -- bağlam
    equity_at_open, leverage_used, drawdown_at_open
);
```

---

# 20. Altyapı ve Güvenlik

## 20.1 Barındırma
- Oracle Cloud Always Free, Ampere A1 (2 OCPU / 12 GB), ARM
- Docker Compose: app, postgres, redis, dashboard
- ARM uyumlu imajlar seçilmeli
- systemd + healthcheck; 3 ardışık fail → yeniden başlat + alarm
- Watchdog: ana döngü 60 sn yanıtsız → kill switch
- `chrony`/NTP zorunlu. Sunucu saati 2 sn kaysa mum agregasyonu sessizce bozulur

## 20.2 API güvenliği
- Capital.com API anahtarı üretmek için önce 2FA açılmalı; 24 saatte maksimum 100 anahtar üretme denemesi hakkı var
- Anahtarlar env değişkeninde, repoda asla
- **`ENVIRONMENT` kontrolü:** demo ve canlı aynı anahtarla çalıştığı için, host seçimi kodda açık ve testli olmalı. Yanlış host = gerçek parayla test.
- Canlı moda geçiş açık bir onay adımı gerektirir (env var + config + CLI flag üçlüsü)

## 20.3 Yedekleme
Günlük PostgreSQL dump, işlem geçmişi ayrıca CSV (vergi ve analiz için).

## 20.4 Veri sağlayıcı yedekliliği
Birincil (Alpaca) + yedek (yfinance/Finnhub). İkisi çelişirse işlem durur. Tek kaynağa bağlı sistem, o kaynak saçmaladığında körü körüne işlem açar.

## 20.5 Felaket senaryosu playbook'u

Yazılı ve test edilmiş olmalı:

| Senaryo | Sistem ne yapar | Sen ne yaparsın |
|---|---|---|
| Flash crash | Kriz rejimi → yeni pozisyon yok, stoplar broker'da | Telegram alarmını bekle |
| Broker API kesintisi | Kill switch, alarm | Manuel platform kontrolü |
| VPS çökmesi | systemd restart; başarısızsa alarm | `emergency_flatten.py` |
| Çift emir | Idempotency engeller; geçerse mutabakat yakalar | Broker'dan manuel doğrula |
| Hayalet pozisyon | Mutabakat alarmı, işlem durur | Manuel eşitleme |
| İnternet kesintisi | Broker tarafındaki stoplar korur | — |

---

# 21. Hukuki ve Vergisel Notlar

**Bunlar bilgi amaçlıdır, hukuki veya vergi tavsiyesi değildir. Bir uzmana danışılmalıdır.**

## 21.1 CFD yapısı
Capital.com'da hisse alırken hisseyi almıyorsun, broker'la sözleşme yapıyorsun:
- Komisyon yok ama **spread var** — maliyet gizli
- **Gecelik finansman ücreti** nominal tutar üzerinden günlük
- **Karşı taraf riski:** fiyatı veren ve karşı tarafta duran aynı kurum
- Perakende müşteri için tek hisse CFD kaldıraç tavanı tipik olarak 5:1
- Capital.com'un kendi açıklamasına göre **perakende yatırımcı hesaplarının %82.67'si CFD işlemlerinde para kaybediyor**

## 21.2 İsviçre vergi durumu
- Kendi paranla işlem serbest, lisans gerekmez
- Başkasının parasını yönetmek FINMA düzenlemesine tabi
- İsviçre'de özel yatırımcının sermaye kazancı genelde vergiden muaftır. **Ancak** çok aktif, kaldıraçlı, kısa vadeli işlem yapanlar "gewerbsmäßiger Wertschriftenhändler" sayılabilir; o durumda kazanç gelir vergisine ve sosyal sigorta primlerine tabi olur
- **CFD türev enstrüman olduğu için bu sınıflandırmaya girme riski doğrudan hisse alım satımından daha yüksektir**
- Damga vergisi (Umsatzabgabe): yabancı aracılar tahsil etmiyor, ama kendi durumun için teyit ettir

## 21.3 Zorunluluk
Sistem tüm işlemleri vergi beyanına uygun formatta loglar (tarih, sembol, adet, fiyat, spread, para birimi, CHF kuru) ve yıllık rapor üretir.

## 21.4 Regülasyon izleme
Kurallar değişiyor ve sistemin varsayımlarını bozuyor (PDT kuralının Haziran 2026'da kalkması gibi). **Çeyreklik manuel gözden geçirme.**

---

# 22. Fazlar ve Canlıya Çıkış Kapıları

## Faz 0 — Altyapı (1-2 hafta) · 0 $
Repo iskeleti, config sistemi (pydantic), Oracle VPS + Docker, PostgreSQL şeması, Alpaca ücretsiz veri indirme, EDGAR + RSS toplayıcı, veri kalite modülü, Capital.com demo API entegrasyonu (session + ping + rate limit), Telegram bot iskeleti.

**Kapı:** `docker compose up` çalışıyor, 3 yıllık 500 sembol verisi DB'de, veri kalite testleri geçiyor, Capital.com demo'ya emir gönderilip iptal edilebiliyor, `/status` yanıt veriyor.

## Faz 1 — Backtest + 2 strateji (2-3 hafta) · 0 $
Event-driven motor, maliyet modeli, `trend_breakout` + `mean_reversion`, walk-forward.

**Kapı:** Her iki strateji de walk-forward'da profit factor > 1.2. Sağlanmazsa devam edilmez, strateji değiştirilir.

## Faz 2 — Risk motoru + Reflect altyapısı (2 hafta) · 0 $
Tüm limitler, marj simülasyonu, kill switch, kaldıraç motoru, **Reflect loglama şeması** (baştan doğru kurulmalı, sonradan eklenemez).

**Kapı:** `test_risk_engine.py` %100 kapsama. Property-based testlerle "risk motoru hiçbir girdi kombinasyonunda limitin üstünde pozisyon açtırmaz" ispatı.

## Faz 3a — Kendi paper motorumuz (2-3 ay) · 0 $
Gerçekçi slipajla canlı veri üzerinde sahte işlem. **Asıl karar mercii burasıdır.**

## Faz 3b — Capital.com demo (paralel) · 0 $
Sadece API entegrasyonu, bağlantı kopma, token yenileme, mutabakat testleri. **PnL'ine bakılmaz.**

**Faz 3 kapısı (hepsi sağlanmalı):**
- ≥ 100 kapanmış işlem (kendi paper motorumuzda)
- Profit factor > 1.3
- Maksimum drawdown < %8
- 0 yakalanmamış exception
- 0 mutabakat uyuşmazlığı
- Backtest ile paper sonuçları arasında sapma < %20
- IEX/SIP sapma raporu kabul edilebilir seviyede
- Reflect raporları üretiliyor ve hata taksonomisi doluyor

## Faz 4 — Canlı, 2.000 $, kaldıraç KAPALI (3-6 ay)
Capital.com canlı hesap. Kaldıraç 1.0×. Swing ufku. En iyi 2 strateji. Maksimum 3 eşzamanlı pozisyon, haftada maksimum 8 işlem.

**Faz 4 → 5 kapısı:**
- Canlı sonuçlar Faz 3a paper motorunun tahmininden **%25'ten fazla sapmıyor**
- Sapma büyükse sorun kodda değil maliyet/slipaj modelindedir; kaldıraç açılmadan önce o düzeltilir
- ≥ 60 canlı işlem
- Drawdown hiç %8'i aşmadı
- 0 operasyonel olay

## Faz 5 — Kademeli kaldıraç
1.5× → 2.0× → maks 3.0×. Her kademe arasında **en az 1 ay ve pozitif sonuç.** Kalibrasyon (Brier, n≥200) ispatlanmadan güven skoru kaldıraca bağlanmaz.

## Faz 6 — Ruki Learn hattı
Hipotez madenciliği devreye alınır. Ayrı bir alt proje, 3-4 hafta.

## Faz 7 — Ücretli katman
Sistem 3 ay üst üste net kâr ediyorsa ve aylık kâr > 300 $ ise: Alpaca Algo Trader Plus (99 $/ay, tam SIP), Benzinga News API, Unusual Whales. **Maliyeti sistem kendi kazancından öder.**

## Faz 8 — Sermaye ölçeklendirme
Yazılı kural: son 3 ayda profit factor > 1.3 **ve** maksimum drawdown < %8 ise sermaye %25 artırılır. Duyguyla para eklemek yok.

---

# 23. Config

```yaml
# config/base.yaml
environment: demo              # demo | paper | live
system_name: ruki

capital:
  initial_equity_usd: 2000
  broker: capital_com
  base_currency: CHF
  trading_currency: USD
  sleeve_a_pct: 0.60          # portföy, kaldıraçsız
  sleeve_b_pct: 0.40          # aktif

risk:
  risk_per_trade_pct: 0.01           # 20 $
  max_daily_loss_pct: 0.02           # 40 $
  max_weekly_loss_pct: 0.04          # 80 $
  max_drawdown_pct: 0.10             # 200 $ → tam duruş
  max_concurrent_positions: 3
  max_margin_used_pct: 0.40          # marj tamponu %60
  max_positions_per_sector: 2
  max_trades_per_week: 8
  atr_stop_multiple: 1.75

leverage:
  max_leverage: 1.0                  # Faz 5'e kadar kapalı
  confidence_band: [0.7, 1.4]
  vol_target_annual: 0.15
  calibration_min_trades: 200        # bu sayıya kadar güven kaldıraca dokunmaz
  drawdown_ladder:
    - {dd: 0.02, mult: 1.00}
    - {dd: 0.04, mult: 0.75}
    - {dd: 0.06, mult: 0.50}
    - {dd: 0.08, mult: 0.25}
    - {dd: 1.00, mult: 0.00}
  increase_cadence_days: 30
  decrease_immediate: true

blackouts:
  earnings_days_before: 2
  earnings_days_after: 1
  macro_minutes_before: 30
  macro_minutes_after: 15
  session_open_minutes: 5
  session_close_minutes: 10

universe:
  max_symbols_scanned: 300
  max_symbols_streamed: 40           # Capital.com WS limiti
  price_min_usd: 10
  price_max_usd: 300
  min_daily_volume_usd: 20000000
  exclude: [OTC, penny]

signals:
  confluence_threshold: 0.65
  require_llm_approval: false        # v1'de LLM yok

cost:
  min_edge_to_cost_ratio: 3.0
  slippage_model: atr_based
  track_realized_slippage: true
  strategy_penalty_threshold: 1.5    # model×1.5'i aşarsa ağırlık düşer

data:
  primary: alpaca_free
  backup: yfinance
  max_staleness_seconds: 5
  max_spread_multiple: 3.0
  news_sources: [edgar, businesswire, globenewswire, prnewswire,
                 alpaca_news, finnhub_free]

execution:
  preferred_horizon: swing
  order_type: marketable_limit
  bracket_required: true
  cfd_only: true                     # gerçek hisse modunda SL/TP konamıyor
  reconcile_interval_seconds: 60

validation:
  trust_capital_demo_pnl: false      # demo slipajı yok sayıyor
  own_paper_engine_required: true
  min_paper_trades: 100
  max_backtest_paper_divergence: 0.20
  max_paper_live_divergence: 0.25

reflect:
  min_cases_for_param_change: 30
  min_trades_to_kill_strategy: 50
  param_change_cadence_days: 28
  single_trade_influence: 0           # asla

learn:
  enabled: false                     # Faz 6
  min_sample_per_hypothesis: 200
  min_profit_factor: 1.3
  multiple_testing_correction: deflated_sharpe

strategies:
  trend_breakout:  { enabled: true,  weight: 1.0 }
  mean_reversion:  { enabled: true,  weight: 0.8 }
  momentum_rank:   { enabled: false, weight: 0.9 }
  news_reaction:   { enabled: false, weight: 0.7 }
  core_portfolio:  { enabled: false, weight: 1.0 }

monitoring:
  telegram_enabled: true
  daily_report_time: "23:00"
  weekly_report_day: "sunday"
```

---

# 24. Kabul Kriterleri

Sistem "tamam" sayılmaz, şunlar sağlanana kadar:

- [ ] Risk motoru property-based testleri geçiyor: hiçbir girdi kombinasyonunda limit aşımı üretilemiyor
- [ ] Backtest, paper ve canlı **aynı** strateji sınıflarını kullanıyor (kod tekrarı yok)
- [ ] Capital.com session/ping/rate-limit yönetimi 24 saat kesintisiz test edildi
- [ ] Broker bağlantısı koptuğunda sistem güvenli duruma geçiyor (test edildi)
- [ ] Mutabakat uyuşmazlığı simüle edildi, doğru davranış gösterildi
- [ ] Kill switch 3 tetikleyicide de çalışıyor (test edildi)
- [ ] Her pozisyonun broker tarafında stop'u var (rastgele denetim)
- [ ] `ENVIRONMENT` kontrolü test edildi: demo config'le canlı hosta emir gitmiyor
- [ ] Ex-ante gerekçe her işlemde dolu
- [ ] Hata taksonomisi (A-E) her kapanmış işlemde atanıyor
- [ ] E kategorisindeki işlemler hiçbir parametreyi değiştirmiyor (test edildi)
- [ ] Kalibrasyon ölçümü çalışıyor, n<200 iken kaldıraç kilitli
- [ ] Maliyet filtresi çalışıyor: edge < 3×maliyet olan sinyaller reddediliyor
- [ ] Gerçekleşen slipaj ölçülüyor ve strateji ağırlığına geri besleniyor
- [ ] Vergi raporu üretilebiliyor
- [ ] Faz 3 kapılarının tamamı geçildi

---

# 25. İlk Sprint (Claude Code'a verilecek görev)

```
FAZ 0 — ALTYAPI

1. Repo iskeletini Bölüm 6'daki yapıya göre oluştur.

2. Config sistemi: pydantic şema doğrulamalı YAML yükleyici.
   base.yaml + ortam override (demo/paper/live).
   ENVIRONMENT değeri config, env var ve CLI flag'de
   tutarlı değilse uygulama BAŞLAMASIN.

3. PostgreSQL şeması: candles, symbols, news, signals,
   trades (Bölüm 19.3'teki tam şema), positions, costs.
   Alembic migration.

4. Veri indirme (scripts/download_history.py):
   Alpaca ücretsiz SIP historical ile 500 sembol,
   3 yıl günlük + 1 yıl 5dk. end parametresi ≥15dk eski
   olmalı (ücretsiz SIP kuralı).

5. data/quality.py: bayat veri, eksik mum, aykırı fiyat
   tespiti + pytest testleri.

6. data/news/edgar.py + wires.py: SEC EDGAR RSS ve
   BusinessWire/GlobeNewswire/PRNewswire RSS toplayıcı.
   EDGAR için User-Agent header ve ~10 req/s rate limit.

7. execution/capital_com.py:
   - POST /session ile oturum (2FA'lı API key)
   - CST + X-SECURITY-TOKEN yönetimi, 10 dk öncesinde
     proaktif yenileme
   - POST /session için 1 req/sn bootstrap gate
   - WebSocket bağlantısı + 10 dk ping keepalive
   - Rate limiter: 10 req/sn genel, 1 req/0.1sn pozisyon açma
   - WS abonelik yöneticisi (maks 40 enstrüman)

8. monitoring/telegram_bot.py: /status komutu ve
   hata bildirimi.

9. Docker Compose (ARM uyumlu imajlar, Oracle Ampere A1 için).

KABUL:
- docker compose up ile sistem ayağa kalkıyor
- download_history.py çalışıyor, DB doluyor
- Veri kalite testleri geçiyor
- Capital.com DEMO hesabına test emri gönderilip
  iptal edilebiliyor
- WebSocket 30 dakika kesintisiz açık kalıyor (ping çalışıyor)
- Telegram /status yanıt veriyor
- Yanlış ENVIRONMENT kombinasyonunda uygulama başlamıyor
```

---

## Sürüm notları

**v0.2 (2026-09-04)** — Sıfır maliyetli yığına geçiş, Capital.com broker seçimi ve API kısıtları, 2.000 $ sermaye matematiği, Ruki Learn hipotez madenciliği, Ruki Reflect kendi işlemlerinden öğrenme, dinamik kaldıraç ve kalibrasyon, maliyet motoru, haber hiyerarşisi.

**v0.1 (2026-09-02)** — İlk taslak.
