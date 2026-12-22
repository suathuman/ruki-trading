# 03 — API ve veri kaynakları haritası (broker + piyasa/alternatif veri)

Tarih: 2026-12-22. Hazırlayan: araştırma ajanı. Kod değişikliği yok, commit yok.

## Okuma kuralları

- **[D]** = birincil kaynakta (resmî doküman, fiyat sayfası veya şartlar) bu oturumda açılıp okundu. URL yanında verildi.
- **[D-canlı]** = anahtarsız, herkese açık uç nokta bu oturumda gerçekten çağrıldı ve cevabı görüldü (2026-12-22).
- **[A]** = yalnızca arama özetinden geliyor. Birincil sayfa açılamadı (403/500/zaman aşımı). **Doğrulanmamış** sayılmalı.
- **[?]** = doğrulanamadı. Karar vermeden önce sağlayıcıya sorulmalı.
- Hiçbir hizmete kayıt olunmadı, hiçbir anahtar kullanılmadı.
- Fiyatlar ve limitler değişir. Bir karar bunlara dayanacaksa tarih düşülüp yeniden kontrol edilmeli.

---

## 0. Bu araştırmada kodumuzda bulunan somut sorunlar (önce bunları okuyun)

Bunlar doküman ile kodumuzun karşılaştırılmasından çıktı. İlk ikisi canlı işlem yolunu ilgilendiriyor.

1. **`CapitalComBroker.get_closed_trade` büyük olasılıkla yalnızca son 10 dakikayı görüyor.**
   - `src/execution/capital_com.py` (yaklaşık satır 576), `GET /api/v1/history/transactions` çağrısını **hiç parametre vermeden** yapıyor.
   - Capital.com dokümanına göre bu uç noktada `lastPeriod` varsayılan olarak **600 saniye**, yani "son 10 dakika". [D] https://open-api.capital.com/
   - Çıkarım (demo'da doğrulanmadı): mutabakat, brokerda 10 dakikadan daha önce kapanmış bir işlemi ararsa kaydı bulamaz ve `None` döner.
   - `src/orchestration/reconciliation.py` (yaklaşık satır 242–269) `None` gelince şu sırayla devam eder:
     - Önce canlı kotasyon ortası kullanılır ("canli kotasyon (tahmin)").
     - O da yoksa giriş fiyatı yazılır ("bilinmiyor (PnL sifir yazildi)").
   - Yani gerçekleşen PnL kaybolmuyor ama **tahminle değişiyor**, ve kaynak etiketi bunu gösteriyor.
   - Kod yorumundaki DELL vakası metodun neden var olduğunu (stop fiyatından tahmin) anlatıyor; 10 dakikalık pencere kaçırmasını göstermiyor.
   - Doğrulama: işlem defterinde "canli kotasyon (tahmin)" veya "bilinmiyor" etiketli kapanışların sayısına bakılabilir.
   - Öneri: `from`/`to` (veya `lastPeriod`) açıkça verilsin. Gün gün pencereyle geriye taransın. Bkz. §3, öneri 1.
   - `/history/activity` için doküman aralığı açıkça **1 gün** ile sınırlıyor (`lastPeriod` en fazla 86400). `/history/transactions` için bir üst sınır yazılmamış. [D]
2. **Finansman/swap hiç okunmuyor.**
   - `src` ve `scripts` içinde `SWAP` işlem tipini okuyan kod yok (`grep -rniE "swap|overnight|financing"`, kısaltılmadan).
   - Finansman yalnızca **modelleniyor**: `src/cost/model.py:financing_cost` fonksiyonu `overnight_financing_annual` üzerinden hesaplıyor; `src/cost/venues.py` Capital.com için `financing_annual=0.075` **varsayıyor**.
   - `src/execution/trade_store.py:150` `financing_cost_usd` alanını "toplam maliyet − spread" diye türetiyor. Bu da bir ölçüm değil.
   - Capital.com'un kendi fiyat örneği ise USD hisse CFD'si için günlük ücreti %0.01111 veriyor. Bu ≈ %4/yıl (360 gün) eder ve üstüne SOFR eklenir. [D] https://capital.com/en-int/ways-to-trade/pricing
   - Dolayısıyla varsayım gerçeğe yakın olabilir, ama ölçülmüyor.
   - `/history/transactions` içinde `SWAP` tipi var. [D] https://open-api.capital.com/ Gerçek değer buradan ölçülebilir.
3. **FX yedek kaynağı fiilen ölü.**
   - `src/data/fx.py` yedek olarak `https://api.exchangerate.host/{tarih}` adresini çağırıyor. Bu çağrı bugün **HTTP 401** döndü. [D-canlı]
   - `/latest` yolu ise APILayer doküman sayfasına 301 ile yönleniyor. [D-canlı]
   - Servis artık `access_key` istiyor. [D] https://docs.apilayer.com/exchangerate/docs/api-documentation.md
   - Kod hatayı yakalayıp `None` döndüğü için sessizce **tek kaynaklı** çalışıyoruz.
4. **Birincil FX adresi kullanımdan kaldırılmış bir sürüme yönleniyor.**
   - `https://api.frankfurter.app/...` → 301 → `https://api.frankfurter.dev/v1/...` [D-canlı]
   - Frankfurter v1'i "deprecated but still available" olarak işaretliyor. Güncel sürüm `/v2`. [D] https://frankfurter.dev/
   - Şu an çalışıyor (USD/CHF 0.86501, 2026-12-22). Ama bir yönlendirmeye ve kullanımdan kalkmış bir sürüme bağımlıyız.
5. **Earnings takvimi resmî olmayan tek bir kaynağa bağlı.**
   - `scripts/fetch_earnings_calendar.py`, yfinance `Ticker.calendar` kullanıyor (dosyadaki docstring'den).
   - yfinance resmî bir API değil. Bilinen boşlukların olası kaynağı burası.
   - `earnings_surprises.json` başka yerden geliyor: `scripts/download_fundamentals.py` → `SecFundamentals` / `compute_surprises`, yani SEC XBRL'den **sonradan** hesaplanıyor.
   - İleriye dönük **tarih** için ikinci bir kaynak bulunamadı. Bakılan dosyalar: `fetch_earnings_calendar.py`, `download_fundamentals.py`, `fundamentals.py`. Bu dosyalar dışında tam tarama yapılmadı.
6. **Risk motorunda bir halt kapısı var ama hiç beslenmiyor.**
   - `src/risk/blackout.py` bir `symbol_halted` karartma sebebi tanımlıyor; `src/risk/engine.py` bir `is_halted` parametresi alıyor ("KAPI 2").
   - Ama `src/orchestrator.py` içindeki `self.risk.evaluate(...)` çağrısı (yaklaşık satır 1069) `is_halted` vermiyor. Varsayılan `False`, yani **kapı her zaman açık**.
   - `src` içinde `is_halted=` değerini gerçek bir kaynaktan dolduran başka bir çağrı yok (grep ile bakıldı; mock broker hariç).
   - `src/data/news/scorer.py:81` haber metninde "trading halt" anahtar kelimesini puanlıyor. Bu yapılandırılmış bir halt verisi değil.
   - `reconciler.trading_halted` ise iç kill-switch; borsa durdurmasıyla ilgisi yok.

---

## 1. Brokerlar (İsviçre'de yerleşik bir hesap için)

### 1.1 Capital.com (mevcut broker)

| Konu | Bulgu | Kaynak |
|---|---|---|
| Kimlik doğrulama | `X-CAP-API-KEY` başlığı + `POST /session` (identifier + API key şifresi). `CST` ve `X-SECURITY-TOKEN` başlıkları **son kullanımdan sonra 10 dk** geçerli. Süresi dolan oturum `401 error.invalid.session.token` döner, yeniden `POST /session` gerekir. Geçersiz anahtar 1 dk boyunca yeniden denetlenmez. | [D] https://open-api.capital.com/ |
| Genel oran limiti | Kullanıcı başına, uç nokta başına **10 istek/sn**. Aşılırsa `429 error.too-many.requests`. | [D] aynı |
| Oturum oluşturma | `POST /session`: **1/sn** (changelog 5 Eki 2023), IP başına 500 / 5 dk. (API anahtarı başına 1/sn ve **20 / 5 dk** limiti `GET /session/encryptionKey` içindir.) Sık yeniden giriş yapan bir yeniden deneme döngüsü bu limite çarpar. | [D] aynı |
| Emir limiti | `POST /positions` ve `POST /workingorders` için ayrı ayrı **1000 / saat**. Demo ve canlı ayrı sayılır. | [D] aynı |
| Toplu sorgu | `epics` en fazla 50 (`error.too-many.epics`). | [D] aynı |
| Demo | `https://demo-api-capital.backend-capital.com/`. Demo bakiyesi en fazla 100 000. | [D] aynı |
| WebSocket | `wss://api-streaming-capital.backend-capital.com/connect`. Bağlantı başına 40 enstrüman. 5 dk sessizlikte kapanır. Oturumu yalnızca `ping` uzatır. Kapanış kodları: `1008` (oturum iptal), `4500` (1024'ten fazla kuyruk mesajı veya 2 MB'den büyük kuyruk), `1006`. | [D] aynı |
| Pozisyon / onay | `POST /positions` yalnızca `dealReference` döndürür. **Başarı, pozisyonun açıldığını garanti etmez.** Doğrulama `GET /confirms/{dealReference}` → `affectedDeals` ile yapılır. `GET /positions` hepsini, `GET /positions/{dealId}` tek pozisyonu verir. | [D] aynı |
| Geçmiş | `GET /history/activity`: en fazla 1 gün aralık. Tipler: `POSITION`, `WORKING_ORDER`, `EDIT_STOP_AND_LIMIT`, `SWAP`, `SYSTEM`. `GET /history/transactions`: varsayılan son 600 sn. Tipler: `TRADE`, `SWAP`, `TRADE_COMMISSION`, `DEPOSIT`, `WITHDRAWAL`, `ADJUSTMENT`, `CONVERSION`, `REBATE`… | [D] aynı |
| Finansman yöntemi | Long için ücret + benchmark (USD'de SOFR) ödenir. Short için ücret − benchmark alınır. **Tam nominal** üzerinden hesaplanır. Örnek (Tesla): günlük ücret %0.01111, SOFR %0.01393 (örnek değer). | [D] https://capital.com/en-int/ways-to-trade/pricing |
| | 1:1 kaldıraçlı CFD'ler (listelenen istisnalar dışında) finansmana tabi değil. Hesaplanan ücret "Reports" bölümünde görünür. Kesim **saati** yazılmamış. | [D] https://help.capital.com/hc/en-us/articles/360016641939-What-is-the-overnight-funding-fee |
| 5xx davranışı | Okunan bölümlerde 5xx için bir sözleşme yok (yalnızca 200/400/401/404/429 örnekleri var). Bizdeki "geçici 5xx" belirtisinin resmî bir açıklaması bulunamadı. Sayfanın ikinci yarısı da kısmen okundu. [?] | [D, kısmi] aynı |
| Boş pozisyon listesi | Dokümanda boş veya kararsız liste için bir uyarı yok. Bu bizim gözlemimiz. Belgelenmemiş. [?] | — |
| İsviçre uygunluğu | Kullanıcı zaten müşteri. Hangi tüzel kişiliğin hizmet verdiği birincil kaynakta doğrulanamadı. Arama yalnızca CySEC lisanslı Capital Com SV Investments Ltd'yi gösterdi. [A] | — |
| Maliyet | Fiyat sayfası API için bir ücretten **söz etmiyor**. Ücretsiz olduğu çıkarım. [?] İşlem maliyeti spread + gecelik finansman. | pricing sayfası |

### 1.2 Interactive Brokers (Web API / Client Portal Gateway; TWS API)

| Konu | Bulgu | Kaynak |
|---|---|---|
| İsviçre uygunluğu | "Clients residing in Switzerland open their accounts with Interactive Brokers (U.K.) Limited." İsviçre'de IB'nin bir tüzel kişiliği yok. | [D] https://www.interactivebrokers.com/support/faq/content/transfer-account-ib-switzerland-61914746 (curl ile açıldı) |
| CFD (İsviçre için) | IBUK üzerinden CFD izni istenebileceği arama özetinde geçiyor. İsviçre yerleşikleri için açık bir doğrulama bulunamadı. [A]/[?] | — |
| Kimlik doğrulama | Bireysel hesap için tek yol **Client Portal Gateway**: SSO'yu ters-proxy'leyen bir Java istemcisi. OAuth 1.0a/2.0 yalnızca advisor, broker, kurumsal ve üçüncü taraf hesaplar için. | [D] https://interactivebrokers.com/docs/web-api/authentication/introduction.md |
| Gateway kısıtları | Giriş, gateway ile **aynı makinedeki tarayıcıdan** yapılmalı. Tüm çağrılar aynı makineden gelmeli. Uzak masaüstü desteklenmiyor. Pratikte tam başsız (headless) çalıştırmak zor. | [D] https://interactivebrokers.com/docs/web-api/authentication/cpgw/limitations-of-the-client-portal-gateway.md |
| Oturum | Bir kullanıcı adı aynı anda **tek** brokerage oturumu açabilir. Oturum en fazla 24 saat sürer; gece yarısı sıfırlanır (NY, Zug veya HK saati). Yaklaşık 6 dk isteksiz kalırsa zaman aşımına uğrar. `/tickle` yaklaşık dakikada bir çağrılmalı. | [D] https://interactivebrokers.com/docs/web-api/authentication/sessions.md , https://interactivebrokers.com/docs/web-api/authentication/faq.md |
| Oran limiti | Oturum başına global **10 istek/sn**. Aşılırsa 429, ihlal eden IP 10 dk "penalty box"a alınır, tekrar edenler kalıcı engellenebilir. `/portfolio/accounts` 1 istek/5 sn. `/iserver/trades` 1/5 sn. `/pa/transactions` **1 / 15 dk**. | [D] https://www.interactivebrokers.com/docs/web-api/trading/usage-and-availability/pacing-limitations.md |
| Pozisyonlar | Önce `/portfolio/accounts` çağrılmalı. Sonra `/portfolio2/{accountId}/positions` (önbelleksiz, "near-real time"). Eski `/portfolio/{id}/positions/{page}` önbellekli. İstek 10 sn'yi aşarsa **503** döner. Bizim "boş/kararsız liste" sorunumuzun IB'deki karşılığı belgelenmiş bir önbellek davranışı. | [D] https://interactivebrokers.com/docs/web-api/quick-start/requesting-positions.md , https://interactivebrokers.com/docs/web-api/api-reference/trading/trading-portfolio/get-uncached-positions.md |
| İşlem / finansman geçmişi | **Flex Web Service**: iki adımlı akış (rapor üret → referans koduyla al). SendRequest 1/sn ve en fazla 10/dk. User-Agent zorunlu. Tarih aralığı verilebilir (`fd`/`td`). Alma adımının sayfası açılmadı. Finansman ve faiz kalemlerinin Flex'te olduğu **doğrulanmadı** [?]. | [D] https://interactivebrokers.com/docs/web-api/flex-web-service/using-flex-web-service/generate-the-report.md |
| Paper | Ayrı bir paper kullanıcı adıyla gateway'e giriş yapılır. | [D] https://interactivebrokers.com/docs/web-api/authentication/paper.md |
| Ön koşul | Açılmış, **fonlanmış IBKR PRO** hesabı. Demo hesap veri aboneliği alamaz. | [D] https://interactivebrokers.com/docs/web-api/v1/requirements-limitations/introduction.md |
| WebSocket | Var (Websocket Reference bölümü, 19 sayfa). Ayrıntısı okunmadı. | [D] dizin: https://interactivebrokers.com/docs/web-api/llms.txt |
| Maliyet | Komisyon ve veri aboneliği ücretleri bu oturumda açılmadı. [?] |  |
| TWS API (soket) | Ayrı bir ürün (TWS veya IB Gateway üzerinden). Pacing sayfası var (`/docs/tws-api/doc/pacing-limitations`), ama bu oturumda **açılmadı**. [?] | dizin: https://interactivebrokers.com/docs/llms.txt |

### 1.3 Saxo OpenAPI

| Konu | Bulgu | Kaynak |
|---|---|---|
| Ortamlar | SIM'de simüle 100 000 hesap vardır. Raporlama ve piyasa verisi **yok**. Canlı: `gateway.saxobank.com/openapi`. Streaming WS için SIM ve canlıda ayrı uç noktalar var. | [D] https://www.developer.saxo/openapi/learn/environments |
| Kimlik doğrulama | OAuth (Authorization Code). Portaldan alınan 24 saatlik token **yalnızca SIM** için geçerli. Canlıda tam güvenlik akışı ile izin ve test süreci gerekir. | [D] aynı |
| Oran limitleri | Uygulama başına 10 M istek/gün. Oturum ve servis grubu başına **120 istek/dk**. Oturum başına **1 emir/sn**. 429 döner. `X-RateLimit-*` başlıkları gelir. Aynı emir 15 sn içinde tekrarlanırsa **409**; tekrar için `x-request-id` kullanılmalı (idempotency için yararlı bir örnek). | [D] https://www.developer.saxo/openapi/learn/rate-limiting |
| Maliyet / veri | API ücreti yazılmamış. BATS US verisi ayrı lisans ve veri ücreti istiyor. | [D] https://www.home.saxo/platforms/api |
| İsviçre uygunluğu | FINMA denetimli bir Saxo İsviçre birimi olduğu arama özetinde geçiyor. `home.saxo/en-ch` 500 döndü. **Doğrulanmadı.** [A] |  |
| Bireysel müşteri API erişimi | Sayfa bu konuda bir şey söylemiyor. [?] |  |

### 1.4 Swissquote

| Konu | Bulgu | Kaynak |
|---|---|---|
| FX/CFD FIX API (bireysel) | FIX 4.4. Tek şart **en az 50 000 $** mevduat. Listelenen enstrümanlar FX, emtia, endeks ve tahvil. **Hisse yok.** | [D] https://www.swissquote.com/en-ch/private/trade/platforms/forex-cfds/fix-api |
| Menkul kıymet REST/FIX | "For professional users only." Emir, işlem geçmişi (OW Custody API) sunar. Ek ücret yok. | [D] https://swissquote.com/en/institutional/solutions/technology/apis/securities-cryptos |
| Sonuç | ABD hisse CFD'si için bireysel bir API yolu görünmüyor. |  |

### 1.5 Alpaca (mevcut adaptör)

| Konu | Bulgu | Kaynak |
|---|---|---|
| İsviçre uygunluğu | Ülke sayfası bir liste vermiyor ve "contact support" diyor. **Doğrulanamadı.** [?] | [D] https://alpaca.markets/support/countries-alpaca-is-available |
| Uluslararası fonlama | Yalnızca USD yatırılabilir (Rapyd veya USD havale). | [D] https://alpaca.markets/support/international-use-fund-account |
| Paper | "Anyone globally can create an Alpaca Paper Only Account". Yalnızca IEX verisi. Temettü ve kayma simülasyonu yok. | [D] https://docs.alpaca.markets/docs/paper-trading |
| Piyasa verisi | Basic (ücretsiz): 200 istek/dk, yalnızca IEX, WS'de 30 sembol, geçmişte son 15 dk kısıtı. Algo Trader Plus: **99 $/ay**, 10 000/dk, tam SIP. | [D] https://docs.alpaca.markets/docs/about-market-data-api |
| İşlem geçmişi | Account Activities: `FILL` ve işlem dışı faaliyetler (ör. `DIV`), sayfalı. | [D] https://docs.alpaca.markets/docs/account-activities |
| Trading API oran limiti | Bu oturumda doğrulanmadı. [?] |  |

### 1.6 Tradier

| Konu | Bulgu | Kaynak |
|---|---|---|
| Oran limiti | Token başına dakikada: standard 120 (sandbox 60), market data 120 (60), trading 60. Aşım **429 değil, HTTP 400** ve "Quota Violation" döner. `X-Ratelimit-*` başlıkları gelir. (Bizim notumuz: entegre edilirse bu 400, kalıcı red ile karıştırılmamalı.) | [D] https://docs.tradier.com/docs/rate-limiting |
| İsviçre uygunluğu | Destek sayfası açıldı ama şart metni gelmedi. 2021 tarihli bir basın bülteni 75 ülkeden bahsediyor (açılmadı). **Doğrulanmadı.** [?] | https://support.tradier.com/are-there-any-requirements-to-open-an-account-at-tradier-brokerage |

### 1.7 OANDA (v20)

| Konu | Bulgu | Kaynak |
|---|---|---|
| Oran önerisi | Yeni bağlantı ≤ 2/sn, açık bağlantıda ≤ 100 istek/sn. Durum, "son TransactionID'den beri" sorgusuyla izlenir (iyi bir mutabakat deseni). | [D] https://developer.oanda.com/rest-live-v20/best-practices/ |
| İşlem geçmişi | `/transactions`, `/idrange`, `/sinceid`, `/stream` (5 sn heartbeat). `pageSize` en fazla 1000. | [D] https://developer.oanda.com/rest-live-v20/transaction-ep/ |
| Finansman tipi | `DAILY_FINANCING` bu sayfada belgelenmemiş. [?] |  |
| İsviçre uygunluğu / ABD hisse CFD'si | Doğrulanmadı. [A]/[?] OANDA öncelikle bir FX brokeri; hisse CFD kapsamı açılmadı. |  |

### 1.8 IG

| Konu | Bulgu | Kaynak |
|---|---|---|
| REST limitleri | Uygulama başına işlem dışı 60/dk. Hesap başına işlem 100/dk. Hesap başına işlem dışı 30/dk. Fiyat geçmişi haftada 10 000 veri noktası. Streaming'de 40 eşzamanlı abonelik. Limit artırılamıyor. | [D] https://labs.ig.com/faq.html (curl ile) |
| İsviçre uygunluğu | Arama sonuçlarında `ig.com/en-ch` var. Açılmadı. [A] |  |

**Broker özeti:** İsviçre yerleşiği için belgeyle doğrulanan tek alternatif yol IBKR (IBUK). Ancak bireysel hesapta gateway'in aynı makinede tarayıcıdan oturum açma şartı otomasyonu zorlaştırıyor. Saxo teknik olarak en temiz API (idempotency ve rate başlıkları), ama İsviçre/bireysel erişim doğrulanmadı. **Kısa vadede broker değiştirmek yerine Capital.com entegrasyonunu doğru kullanmak (§0) daha yüksek getirili.**

---

## 2. Piyasa ve alternatif veri

| Kaynak | Ne verir | Ücretsiz katman / limit | Fiyat | Lisans | Notlar | Kaynak |
|---|---|---|---|---|---|---|
| **SEC EDGAR / data.sec.gov** | Submissions (filing geçmişi), CompanyFacts, CompanyConcept, Frames (XBRL), gecelik toplu ZIP (~03:00 ET) | Anahtar yok. **En fazla 10 istek/sn.** User-Agent'ta şirket adı + e-posta zorunlu. CORS yok. | Ücretsiz | Kamu verisi | Gecikme: submissions < 1 sn, XBRL < 1 dk (yoğunlukta artar). Toplu iş için ZIP önerilir. | [D] https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data , https://www.sec.gov/search-filings/edgar-application-programming-interfaces |
| **Massive (eski Polygon.io)** | Hisse, opsiyon, finansallar | Sayfada görünmedi | Stocks Advanced **199 $/ay** (gerçek zamanlı, 20+ yıl). Financials & Ratios 29 $/ay. Opsiyon fiyatı görünmedi. | "Individual use only" | `polygon.io/pricing` 301 ile `massive.com/pricing` adresine yönleniyor. Yeniden markalaşma olduğu **çıkarım**; sayfa Polygon adını hiç anmıyor. | [D] https://massive.com/pricing |
| **Tiingo** | EOD, IEX intraday, temel veriler, haber | Starter: 50/saat, 1000/gün, ayda 500 sembol | Power 30 $/ay. İş amaçlı iç kullanım 50 $/ay. | "Internal Use Only" | Haber API'sinde 3 ay geçmiş | [D] https://www.tiingo.com/about/pricing |
| **Financial Modeling Prep** | Fiyat, temel veri, kurumsal takvimler, insider, 13F | Basic: 250/gün, kısıtlı semboller | Starter 29 $ (300/dk). **Premium 69 $** (750/dk, "Corporate Calendars"). Ultimate 139 $ (3000/dk, 13F). | Gösterim veya yeniden dağıtım ayrı lisans ister | Earnings Report Basic'te en fazla 5 cevap ve kısıtlı sembol | [D] https://site.financialmodelingprep.com/pricing-plans |
| **EODHD** | EOD, intraday, temel veri, earnings takvimi, haber | Sandbox: 20/gün | Equity analyst 59.99 $ (takvim dahil). All-in-one 99.99 $. Günde 100k, dakikada 1000 istek. | Kişisel ve ticari ayrı | — | [D] https://eodhd.com/pricing |
| **Finnhub** | Fiyat, temel veri, tahminler, alternatif veri | Ücretsiz dakika limiti **doğrulanmadı** [?] | Fiyatlar okunamadı [?] | [?] | Tüm planlarda 30 çağrı/sn tavanı, aşımda 429 | [D] https://finnhub.io/docs/api/rate-limit |
| **Alpha Vantage** | Fiyat, temel veri | **25 istek/gün** | 49.99 $ (75/dk) ile 249.99 $ (1200/dk) arası | Gerçek zamanlı veya gecikmeli ABD verisi ayrıca "data entitlement" süreci ister | — | [D] https://www.alphavantage.co/premium/ |
| **Nasdaq Data Link** | Çeşitli veri setleri | Kimlikli kullanıcı: 300/10 sn, 2000/10 dk, 50 000/gün. Anonim: 20/10 dk, 50/gün. | Veri setine göre | Veri setine göre | Sayfa açılamadı, değerler arama özetinden. **Doğrulanmadı.** | [A] https://docs.data.nasdaq.com/docs/rate-limits |
| **Massive (Polygon) opsiyon** | Tüm ABD opsiyon trade ve quote verisi (sayfada başlık olarak) | — | Fiyat sayfada görünmedi [?] | — | — | [D] https://massive.com/pricing |
| **IEX ardılları** | IEX Cloud'un yerine geçen kaynaklar: arama sonuçlarında Intrinio, Databento, Alpha Vantage ve FMP göç rehberleri çıktı; hiçbiri birincil kaynakta değerlendirilmedi [A]. IEX **borsasının** kendi verisi Alpaca Basic'te "IEX feed" olarak var. | — | — | — | — | [D] https://docs.alpaca.markets/docs/about-market-data-api |
| **IEX Cloud** | — | — | — | — | 31 May 2024'te duyuruldu, 31 Ağustos 2024'te kapandı (rakip bir sitenin ikincil kaynağı). `iexcloud.io` bugün bağlantı vermedi. | [D-ikincil] https://www.alphavantage.co/iexcloud_shutdown_analysis_and_migration/ |
| **OpenFIGI** | Ticker → FIGI eşleme | Anahtarsız 25 istek/dk, 10 iş/istek. Ücretsiz anahtarla 250/dk, 100 iş/istek. | Ücretsiz | ToS okunmadı [?] | Sembol değişimi ve delist için kimlik çıpası | [D] https://www.openfigi.com/api/documentation |
| **Earnings: FMP** | Yukarıda | — | Premium 69 $ | — | — | [D] |
| **Earnings: EODHD** | Yukarıda | — | 59.99 $ | — | — | [D] |
| **Earnings: Benzinga Calendar API** | Calendar, Signals, News. `token` query parametresi. `parameters[updated]` ile delta çekme. Python istemcisi var. | Deneme ve fiyat yazılmamış [?] | [?] | Lisans sayfası üzerinden | — | [D] https://docs.benzinga.com/introduction |
| **Earnings: Nasdaq.com takvimi / Zacks** | — | — | — | — | Nasdaq sayfası zaman aşımına uğradı, Zacks açılmadı. Resmî bir API olduğu **doğrulanmadı**. [?] | — |
| **NewsAPI** | Genel haber | Developer: 100/gün, **24 saat gecikme**, üretimde kullanım yasak | Business 449 $/ay | — | Bizim kullanımımıza uygun değil | [D] https://newsapi.org/pricing |
| **Marketaux** | Finans haberleri, varlık etiketleme | 25/gün, istek başına 3 makale | 29 ile 199 $/ay | Şartlar okunmadı [?] | Sayfada aylık ve yıllık fiyatlar tutarsız | [D] https://www.marketaux.com/pricing |
| **Opsiyon: Cboe DataShop** | EOD özet (15:45 snapshot dahil), 1 dk veya n dk NBBO aralıkları, **Open-Close Volume** (müşteri/firma/MM ayrımı) | — | Sayfada fiyat yok | Cboe veri politikaları | Akış verimizi doğrulamak için birincil kaynak | [D] https://datashop.cboe.com/ |
| **Opsiyon: ORATS** | 2007'den bu yana EOD, 500+ gösterge | Deneme yok | Delayed 199 $ (20k istek), Live 299 $, Intraday 599 $ | Canlı veri sözleşmesi gerekir | — | [D] https://orats.com/data-api |
| **Short volume: FINRA Reg SHO** | Günlük short volume dosyaları (CNMS + TRF/ADF/ORF) | Ücretsiz. `cdn.finra.org/equity/regsho/daily/CNMSshvol{YYYYMMDD}.txt` | — | — | **En geç 18:00 ET**, aynı gün. Bazen sonradan "Updated" dosyası çıkar. Yalnızca TRF'ye raporlanan işlemler; borsa verisiyle konsolide değil. | [D] https://www.finra.org/finra-data/browse-catalog/short-sale-volume-data/daily-short-sale-volume-files |
| **Short interest: FINRA** | Yarım ayda bir yayınlanan short interest (short volume'dan farklı) | Bu oturumda açılmadı [?] | — | — | Yayın takvimi doğrulanmadı | — |
| **Halt: Nasdaq Trader RSS** | Tüm ABD borsalarının durdurmaları | Ücretsiz. **Dakikada en fazla 1 sorgu.** | — | Şartlar PDF'i okunmadı [?] | Bugünkü canlı cevapta 66 kayıt vardı: NASDAQ 56, NYSE 6, NYSE Arca 2, AMEX 1, Non-NASDAQ 1. Alanlar: HaltDate/Time, ReasonCode (bugün görülenler: LUDP, T12, T2, T3, M, M1, H10, H11), ResumptionQuote/TradeTime. | [D] https://www.nasdaqtrader.com/Trader.aspx?id=TradeHaltRSS ; [D-canlı] http://www.nasdaqtrader.com/rss.aspx?feed=tradehalts |
| **Halt: NYSE** | Güncel durdurmalar sayfası + CSV indirme (`/api/trade-halts/current/download`) | — | — | ICE kullanım şartları | Belgelenmiş bir API değil | [D] https://www.nyse.com/trade-halt-current |
| **FX: ECB Data API** | Günlük referans kurları (~16:00 CET'te yayınlanır; danışma ~14:10 CET) | Anahtar yok | Ücretsiz | — | Bugün `EXR/D.CHF.EUR.SP00.A` → 0.9247 (2026-12-22) | [D-canlı] https://data-api.ecb.europa.eu/service/data/EXR/D.CHF.EUR.SP00.A?lastNObservations=2&format=csvdata (doküman sayfası 503 verdi) |
| **FX: Frankfurter** | 133 kaynaktan kurlar, v2 | Anahtar yok, kota yok, SLA yok, kendi sunucumuzda barındırılabilir (Docker) | Ücretsiz, ticari kullanım serbest | Sağlayıcı şartlarına tabi | v1 kullanımdan kalkmış | [D] https://frankfurter.dev/ |
| **FX: exchangerate.host** | — | Artık `access_key` istiyor | APILayer | — | Bizim yedeğimiz 401 dönüyor (§0.3) | [D] + [D-canlı] |
| **FX: OANDA Exchange Rates** | — | — | — | — | Açılmadı [?] | — |


### 2.1 Python istemcisi

| Kaynak | Durum |
|---|---|
| Benzinga | Resmî `benzinga-python-client` (GitHub) [D] https://docs.benzinga.com/introduction |
| SEC EDGAR | Resmî bir istemci yok. Düz HTTP + JSON. Mevcut kodumuz `requests` kullanıyor. [D] (EDGAR API sayfası anahtar ve istemci gerektirmiyor) |
| Capital.com, IBKR Web API, Saxo, Tradier, OANDA, IG | Düz REST/JSON. Resmî Python SDK'ları bu oturumda **doğrulanmadı** [?]. IBKR dokümanında Python `requests` örnekleri var [D]. |
| Alpaca | Doküman Python örnekleri içeriyor. Resmî SDK sürümü açılmadı [?]. Kodumuzda zaten bir adaptör var. |
| Massive, Tiingo, FMP, EODHD, Finnhub, Alpha Vantage, Nasdaq Data Link, OpenFIGI, Marketaux, NewsAPI, ORATS, Cboe | **Doğrulanmadı** [?]. Hepsi düz HTTP/JSON (veya CSV), bu yüzden istemci gerekmiyor. |
| FINRA, Nasdaq halt RSS, ECB, Frankfurter | İstemci gerekmiyor: düz TXT/XML/CSV/JSON [D-canlı] |

---

## 3. Entegrasyon önerileri (ilk 8, önem sırasıyla)

Ölçüt: canlı para riskini düşürmesi × kanıt kalitesi ÷ maliyet ve iş yükü.

| # | Öneri | Bağlandığı modül | Anahtar / maliyet | Canlı yola dokunur mu? | İş yükü | Risk |
|---|---|---|---|---|---|---|
| 1 | **`get_closed_trade` için zaman penceresi.** `/history/transactions` çağrısına `from`/`to` (veya `lastPeriod`) verilsin. Bulunamazsa gün gün geriye taransın (ör. ≤ 7 gün, oran limitine uygun). Pencere ve sonuç loglansın. **Önce demo'da** `lastPeriod` üst sınırı ve `from`/`to` biçimi ampirik olarak ölçülmeli (doküman transactions için üst sınır vermiyor). | `src/execution/capital_com.py`, `src/execution/reconciler.py`, `src/orchestration/reconciliation.py` | Mevcut anahtar, 0 $ | **Evet** (mutabakat yazımı) | 0.5–1 gün + test | Düşük. Oran limiti 10/sn; geriye tarama sınırlanmalı. |
| 2 | **SWAP/finansman ölçümü.** `/history/transactions?type=SWAP` (ve `/history/activity` içindeki `SWAP`) günlük çekilsin, dealId/epic ile eşlensin, CHF'ye çevrilip deftere yazılsın. `venues.py` içindeki `financing_annual=0.075` varsayımı gerçek ölçümle karşılaştırılsın. Long için ücret + SOFR, tam nominal üzerinden [D]. | Yeni `scripts/collect_financing.py` + `src/cost/venues.py` kalibrasyonu | 0 $ | Hayır (salt okuma, yalnızca rapor) | 1 gün | Düşük. Alan anlamları (`size` = PnL tuzağı gibi) demo kaydıyla doğrulanmalı. |
| 3 | **FX yedeğini onarmak.** Ölü exchangerate.host yerine **ECB Data API** doğrudan kullanılsın (CHF/EUR ve USD/EUR'dan çapraz kur). Birincil kaynak `api.frankfurter.dev/v2`'ye taşınsın. İki kaynak 50 bp'den fazla ayrışırsa uyarı. | `src/data/fx.py`, `src/execution/fx_bridge.py` | 0 $, anahtarsız | Dolaylı (CHF boyutlandırma ve raporlama) | 0.5 gün | Çok düşük. ECB yalnızca iş günü yayınlar; en yakın önceki gün mantığı korunmalı. |
| 4 | **Halt beslemesi.** Nasdaq Trader RSS dakikada en fazla bir kez çekilsin. Açık pozisyon veya giriş adayı halt listesindeyse emir yolu bekletilsin ya da işaretlensin. Halt ve resume geçmişi spread toplayıcısıyla birleştirilsin. | Yeni `src/data/halts.py` → **mevcut ama boş** `is_halted` kapısı (`orchestrator.py` → `risk.evaluate(is_halted=...)` → `blackout.py` `symbol_halted`) | 0 $. Şartlar PDF'i okunmalı. | **Evet** (giriş filtresi). Önce yalnızca gözlem modu. | 1–1.5 gün | Orta. RSS bir kez daha tek nokta arıza; NYSE CSV ikinci kaynak olabilir. CFD fiyatının halt sırasında nasıl davrandığı belgelenmemiş. [?] |
| 5 | **İkinci earnings kaynağı.** yfinance'e ek olarak FMP Premium (69 $/ay) veya EODHD Equity analyst (59.99 $/ay). Benzinga fiyatı bilinmiyor. İki kaynağın tarihleri ayrışırsa olay "belirsiz" sayılsın ve blackout genişletilsin. Ücretsiz bir ara çözüm: SEC 8-K Item 2.02 akışı (sonuç **sonradan** doğrulanır). | `scripts/fetch_earnings_calendar.py`, `src/risk/blackout.py`, `src/strategies/earnings_*` | 60–70 $/ay + API anahtarı (kullanıcı onayı gerekir) | Dolaylı (blackout) | 1 gün | Düşük. Lisans "personal/internal" sınırına uyulmalı. |
| 6 | **Capital.com oturum ve 5xx sertleştirmesi.** `POST /session` limiti (1/sn; IP başına 500/5 dk; `encryptionKey` için 1/sn ve 20/5 dk) yeniden deneme döngüsünde hesaba katılsın. Oturum 10 dk etkinlikte kalır; WS `ping`. `POST /positions` sonrası **mutlaka** `/confirms`. Boş `GET /positions` cevabı tek başına "pozisyon yok" sayılmasın: `/history/activity` ile çapraz kontrol (IB'nin "uncached vs cached" ayrımından ders). | `src/execution/capital_com.py`, `reconciler.py` | 0 $ | **Evet** | 1 gün | Orta. Yanlış sertleştirme sahte "halted" durumu üretebilir; Loki incelemesi şart. |
| 7 | **FINRA short volume sağlamlaştırma.** "Updated" dosya ve yayın saati (≤ 18:00 ET) kuralları uygulansın. Ertesi gün dosya yeniden çekilip farklar loglansın. Yalnızca TRF verisi olduğu metadata'ya yazılsın. | `src/data/short_volume.py`, `scripts/download_short_volume.py` | 0 $ | Hayır | 0.5 gün | Çok düşük |
| 8 | **OpenFIGI + SEC submissions ile kimlik çıpası.** Ticker değişimi veya delist durumunda insider/8-K sinyalinin yanlış sembole bağlanmasını önlemek için CIK ↔ FIGI ↔ Capital.com epic eşlemesi. SEC'te User-Agent kuralına ve 10/sn limitine uyulduğu bir testle sabitlensin. | `src/data/insider.py`, `src/data/news/edgar*.py`, `src/execution/instrument_map.py` + `CapitalComBroker.find_instrument` | 0 $ (OpenFIGI'nin ücretsiz anahtarı isteğe bağlı) | Dolaylı | 1 gün | Düşük |

**Bilerek önerilmeyenler:**
- **Broker değişikliği (IBKR/Saxo):** İsviçre ve bireysel erişim tam doğrulanmadı. IBKR gateway'i başsız çalışmaya uygun değil.
- **NewsAPI:** 24 saat gecikme var ve ücretsiz planda üretimde kullanım yasak.
- **Ücretli opsiyon verisi (ORATS/Cboe):** Mevcut opsiyon akışı sinyalinin edge'i kanıtlanmadan maliyet açılmamalı.

**Kullanıcı onayı gereken adımlar:** #5 (ücretli abonelik + anahtar). #1, #4 ve #6 canlı yola dokunuyor; demo ve gözlem modu ile Loki incelemesinden sonra açılmalı.

## Açık sorular (sağlayıcıya sorulmalı)

1. Capital.com: `/history/transactions` için azami `lastPeriod` ve tarih aralığı nedir? SWAP kesim saati ne? 5xx için bir SLA var mı? Hesabımız hangi tüzel kişiliğe bağlı?
2. Alpaca, Tradier, Saxo, OANDA ve IG: İsviçre yerleşiği bireysel API hesabı açılabiliyor mu?
3. IBKR (IBUK): İsviçre yerleşiğine ABD hisse CFD izni veriliyor mu?
4. Nasdaq Trader RSS kullanım şartları otomatik ve ticari olmayan kullanıma izin veriyor mu?
