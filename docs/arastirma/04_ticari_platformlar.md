# 04 — Ticari ve yarı-ticari otomatik trading / sinyal platformları: ne işe yaradı, ne çöktü, biz ne alırız

Erişim tarihi: **2026-12-22**. Bütün fiyatlar ve promosyonlar bu tarihte görüldüğü haliyledir ve değişebilir.

## Okuma kuralları

- Her olgusal iddianın yanında **açıp okuduğum** kaynağın URL'si var. WebFetch çıktıları özet olduğu için tırnak içindeki ifadeler yalnız kısa ve aracın tırnakla döndürdüğü metinlerdir; geri kalanı **parafrazdır**.
- **[A]** = doğrulanmadı. Sayfa açılamadı (timeout, 403, 429) ya da iddia yalnız bir arama özetinde geçti.
- **[İkincil]** = basın veya rakip firma yazısı, birincil kaynak değil.
- **"Ders"** satırları **benim çıkarımımdır**, kaynakta yazmaz.
- Kayıt (sign-up) yapılmadı. Ödeme duvarının arkasındaki bilgiler "sayfada görülemedi" diye işaretlendi.

---

## 1. Özet tablo

| Platform | Tür | Fiyat (görülen) | Broker / veri entegrasyonu | Öne çıkan | Sorun / şikâyet |
|---|---|---|---|---|---|
| QuantConnect | Bulut backtest + canlı | Kademe adları görüldü, $ tutarı **sayfada görülemedi** | IBKR, tastytrade, Schwab, TradeStation, Alpaca, Tradier, Zerodha, Binance, Kraken… | Bildirim kanalları, otomatik restart, Liquidate/Stop | Restart sırasında durum kaybolur; bildirimlerde saatlik kota |
| Composer | No-code strateji + kendi broker-dealer'ı | $0 / $10 / $32 ay / Business $2.000 yıl | Alpaca Securities (hesap), Apex Clearing | Sabit işlem penceresi, Skip Trading / Go to Cash | İşlem yalnız gün sonu penceresinde |
| Trade Ideas | Tarayıcı + AI sinyal + auto-trade | $127 / $254 ay | IBKR, E*TRADE, TradeStation, Alpaca | Holly: giriş ve stop seviyeli sinyal, gece backtest, simülatör | — (birincil şikâyet kaynağı bulunmadı) |
| TrendSpider | Grafik, alarm, bot | $43–66 ay (ilk 12 ay kampanyası) | SignalStack üzerinden 30+ broker | Çok faktörlü alarm, forward test | Webhook ile emir için ayrı ürün (SignalStack) gerekiyor |
| Tickeron | "AI robot" sinyalleri | **Sayfada görülemedi** | Broker adı yok | Güven seviyesi gösterimi | Erişim tarihinde ana sayfada hipotetik performans uyarısı görülmedi (sayfa otomatik istemciye 403 verebilir) |
| Collective2 | Sinyal pazaryeri + AutoTrade | Detay **sayfada görülemedi** (pricing 404) | Broker adı ana sayfada yok | Gerçek fill'leri broker onayından ölçmesi | Tüm sonuçlar "hypothetical" |
| 3Commas | Kripto bot (API anahtarı ile) | — | Binance, KuCoin, Coinbase… | — | 2022 API anahtarı sızıntısı, ~$27M kayıp (HAPI Labs / ForkLog'a göre, ikincil kaynak) |
| Quantopian | Topluluk + crowdsourced fon | Ücretsizdi | — | Zipline / topluluk | Canlı 2017'de, paper 2019'da, topluluk 2020'de kapandı |
| Alpaca | API-first broker | Veri: Basic $0 / Algo Trader Plus $99 ay | Kendi broker'ı; IEX / SIP / OPRA | Paper ayrı anahtar, ayrıntılı status sayfası | Paper; slippage, temettü, ücret simüle etmiyor |
| TradingView | Grafik + alarm → webhook | — | Webhook ile herhangi bir sunucuya | Alarm kaydında "Webhook status" | 3 sn timeout, retry belgelenmemiş |
| Unusual Whales | Opsiyon akışı, kongre ve insider verisi | $50–120 ay retail, API $99–375 ay | Kendi verisi; dosyalara kaynak linki | SQL-benzeri alarm dili | Ücretsiz katmanda alarmlar 30 dk gecikmeli |
| Quiver Quantitative | Alternatif veri (kongre, lobi…) | Fiyat **sayfada görülemedi** | Quiver API | 15 veri seti, backtester | Güncelleme sıklığı belirtilmemiş |
| Capitol Trades | Kongre işlemleri | — | — | — | **Sayfa açılamadı (429)**, değerlendirme yok |
| OpenInsider | Form 4 tarayıcı | Ücretsiz | SEC Form 4 | Filing Delay filtresi, cluster buys, işlem kodu filtresi | — |
| Insider Monkey | Insider ve 13D/G haber/bülten | Premium (fiyat net değil) | SEC Form 4/5, 13D/G | $1M+ alım listesi, cluster buys | Pazarlama iddiası ("+7 puan/yıl") kaynaksız |
| Numerai | Veri bilimi turnuvası + hedge fon | Katılım ücretsiz; NMR stake opsiyonel | Kendi verisi; Signals'te kullanıcı verisi | Stake'siz canlı gözlem önerisi, nötralizasyon | — |
| Streak (Zerodha) | No-code strateji + bildirim | **Sayfada görülemedi** (2018 yazısında ücretsiz dönem) | Zerodha | Tek tıkla onaylanan emir formu | Otomatik emir yok (regülasyon gereği) |
| Kavout | AI hisse sıralaması ve ajanlar | **Sayfada görülemedi** | — | Kararla birlikte "the reasons why" | Skor metodolojisi açıklanmamış |

---

## 2. Platform bazında inceleme

### 2.1 QuantConnect (bulut + canlı)

**Ne sunuyor, fiyat.** Fiyat sayfasında Free, Researcher, Team, Trading Firm ve Institution kademeleri var. Canlı node limitleri Free 0, Researcher 2, Team 10. Dolar tutarları sayfa içeriğinden çıkmadı. — https://www.quantconnect.com/pricing/

**Entegrasyonlar.** Interactive Brokers, tastytrade, Charles Schwab, TradeStation, Alpaca, Tradier, Zerodha, Samco, Binance, Bybit, Kraken, Coinbase ve FIX brokerleri. Üst kademelerde Bloomberg EMSX ve Trading Technologies. — https://www.quantconnect.com/pricing/

**Öne çıkan özellikler.**
- **Bildirim:** Order event ve insight bildirimleri e-posta, SMS, webhook ve Telegram ile gönderiliyor. Webhook gövdesi proje adı, son insight'lar, order event'leri ve **mevcut portföy pozisyonlarını** taşıyor. Kod içinden `NotificationManager` ile özel bildirim atılabiliyor. — https://www.quantconnect.com/docs/v2/cloud-platform/live-trading/notifications
- **Kota:** E-posta, Telegram ve webhook için saatlik limit var (Researcher 20/saat, Team 60/saat). Aşımda her mesaj ücretli. — aynı sayfa
- **SMS:** Dokümanın ifadesiyle "SMS notifications are the only type of notification that you don't need an internet connection to receive". — aynı sayfa
- **Otomatik restart:** Runtime error ya da API kopmasında 5 deneme yapılıyor. Yalnız en az 5 dakika çalışmış algoritmalar yeniden başlatılıyor; amaç kod hatasından doğan restart döngüsünü önlemek. — https://www.quantconnect.com/docs/v2/cloud-platform/live-trading/deployment
- **Durum ve mutabakat:** "Restarts don't save the state of your algorithm". Çoğu broker deploy anında nakit, pozisyon ve açık emirleri otomatik yüklüyor. Geçmişten yeniden kurulamayan durum (örneğin giriş fiyatı) Object Store'a yazılmalı. — deployment sayfası
- **Kontrol:** **Liquidate** pozisyonları kapatıp algoritmayı durduruyor; açık piyasada market emri, kapalı piyasada market-on-open kullanıyor. **Stop** ise pozisyonlara dokunmadan durduruyor. Canlıda kod veya parametre değiştirilemiyor; önce durdurup yeniden deploy etmek gerekiyor. — https://www.quantconnect.com/docs/v2/cloud-platform/live-trading/algorithm-control
- **Risk dokümanı:** "Error risk" için öneriler arıza alarmları için e-postayı açık tutmak ve otomatik restart'ı etkinleştirmek. — https://www.quantconnect.com/docs/v2/cloud-platform/live-trading/risks

**Zayıf noktalar.**
- Restart sonrası durum kaybı açıkça belgelenmiş; sorumluluk kullanıcıda.
- Bildirim kotası aşılınca bildirim maliyeti artıyor. Alarm fırtınası (alert storm) burada doğrudan para demek.

**Ders.**
- **Kill switch iki ayrı fiil olmalı:** "dur, pozisyonu koru" ve "kapat ve dur". Restart limitli olmalı ve kısa ömürlü süreç yeniden başlatılmamalı.
- **Restart sonrası pozisyon, broker'dan yeniden okunarak kurulmalı.** Yerel durum tek başına doğruluk kaynağı sayılmamalı.

### 2.2 Composer

**Fiyat.** Starter $0 (1 strateji otomasyonu). Advanced $10/ay. Pro $32/ay; API, Skip Trading / Go to Cash override'ları ve "priority automated trade timing closer to market close" içeriyor. Business $2.000/yıl. — https://www.composer.trade/pricing

**Broker / takas.** Composer Securities LLC broker-dealer. Hesaplar Alpaca Securities LLC'de, execution ve takas Apex Clearing'de. — aynı sayfa

**İşlem penceresi.**
- Normal günlerde 15:45–16:00 ET, erken kapanışta 12:45–13:00 ET.
- "No new orders can be placed during the trading period itself."
- Pro'nun öncelikli zamanlaması 15:55 ET'de başlıyor ve destek üzerinden açılıyor.

Kaynak: https://help.composer.trade/article/63-trading-period

**Öne çıkan.**
- Tüm stratejilerin emirleri tek bir zaman penceresinde toplanıp birlikte yürütülüyor.
- Kullanıcıya manuel override veriliyor: Skip Trading ve Go to Cash.

**Zayıf nokta.**
- Gün içi olay tepkisi yok. Bu tasarım gün sonu rebalans içindir, olay-güdümlü işlem için değil.
- Pricing sayfasında bildirim veya alarm özelliği anlatılmıyor.

**Ders.**
- "Bugün işlem yapma" (skip) ve "nakde geç" komutları bir trader için en sık kullanılan iki acil durum düğmesidir. Ikisini kill switch'ten ayrı, hafif komutlar olarak sunmak mantıklı.
- Pencere içinde yeni emir kabul etmemek, yarış koşullarını (race condition) azaltan basit bir kural.

### 2.3 Trade Ideas

**Fiyat.** Standard $127/ay ($1.068/yıl). Premium $254/ay ($2.136/yıl); Holly AI, OddsMaker backtest, otomatik trading ve Smart Risk Levels içeriyor. — https://www.trade-ideas.com/pricing/

**Broker.** "Brokerage Plus" üzerinden Interactive Brokers, E*TRADE, TradeStation ve Alpaca. — aynı sayfa

**Öne çıkan.**
- Holly her sinyali **giriş noktası ve stop** ile veriyor.
- Stratejilerini her gece backtest edip ertesi gün yalnız en güçlüleri tutuyor (sayfanın anlatımı).
- Gerçek zamanlı simülatörde birden fazla sim hesap var. "Money Machine Simulator" otomatik kuralları canlı emir göndermeden çalıştırıyor.
- Sayfa ayrıca "Trading contains substantial risk and is not for every investor" uyarısını taşıyor.

Kaynak: https://www.trade-ideas.com/pricing/

**Ders.**
- Sinyal bir **giriş + stop + gerekçe paketi** olarak gelmeli; yalnız "AL" demek yetmez.
- Gece yeniden değerlendirme fikri bizim walk-forward'a benziyor. Riski şu: her gece "en iyileri seçmek" seçim yanlılığı (selection bias) üretir. Bu yüzden seçim kuralı sabit ve kayıtlı olmalı (çıkarım).

### 2.4 TrendSpider

**Fiyat (kampanya, ilk 12 ay).** Standard $43,20, Premium $45,50, Enhanced $54,90, Advanced $66,34 aylık.

**Limitler ve araçlar.**
- Alarm sayısı ve saklama süresi kademeye göre değişiyor: 10 alarm/30 gün ile 400 alarm/365 gün arası.
- Bot limiti 5 ile 100 arasında.
- Backtest tarafında variance testing, slippage/maliyet ayarı ve "Forward Testing" var.
- Broker bağlantısı için ücretsiz bir **SignalStack** hesabı gerekiyor. Plan başına ayda 5 ücretsiz otomatik işlem veriliyor.

Kaynak: https://trendspider.com/pricing/

**SignalStack.**
- Webhook alarmını broker emrine çeviriyor ve 33+ broker/borsayı destekliyor.
- "less than .45 seconds" gecikme iddiası var.
- Log/izleme özelliği sayfada yalnız kısaca anlatılıyor.

Kaynak: https://www.signalstack.com/

**Ders.**
- Alarm saklama süresi (retention) bir ürün özelliği olarak sunuluyor. Bizde JSONL alarm logunun rotasyon ve saklama politikası açıkça yazılmalı (çıkarım).
- Sinyal ile emir arasına ayrı bir "köprü" ürünü koymak ek bir arıza noktası ekliyor. Bizde bu köprü order manager'ın içinde ve bu bir avantaj.

### 2.5 Tickeron

**Ne sunuyor.**
- 298 robot arasından seçilmiş 30 "AI trading robot".
- Günlük al/sat alarmları ve güven seviyeli örüntü/trend araçları.

**Eksikler.**
- Ana sayfada fiyat yok, broker adı yok.
- Ana sayfada **hipotetik/backtest performans uyarısı görülmedi**.
- Güven seviyesinin nasıl hesaplandığı açıklanmıyor.

Kaynak: https://tickeron.com/

**Regülasyon bağlamı (Tickeron'a özgü değil).** Tickeron hakkında bir SEC kararı **bulamadım**. Aşağıdaki SEC kararları sektördeki genel riski gösteriyor:
- **Delphia ve Global Predictions ("AI washing", 2024):**
  - Yapay zekâ kabiliyeti hakkında yanlış beyan nedeniyle toplam $400.000 ceza verildi (Delphia $225.000, Global Predictions $175.000).
  - Gensler: "Such AI washing hurts investors."
  - Kaynak: https://www.sec.gov/newsroom/press-releases/2024-36
- **Titan (2023):**
  - Websitesinde %2.700'e varan "annualized" getiri gösterildi. Bu rakam, stratejinin ilk 3 haftasının bir yıl süreceği varsayımına dayanıyordu.
  - Sonuç: yaklaşık $1,04M toplam ödeme, $850.000'ı ceza.
  - Kaynak: https://www.sec.gov/news/press-release/2023-153

**Ders.** Kendi raporlarımızda backtest ve shadow sonuçları **canlıdan ayrı etiketlenmeli**. Kısa dönem getiriler yıllıklandırılmamalı. Bu bir pazarlama değil, iç disiplin kuralı: insan kendine de yalan söyler (çıkarım).

### 2.6 Collective2

**Ne sunuyor.**
- Strateji pazaryeri ve AutoTrade.
- Ayarlar: ölçekleme, emir büyüklüğü, take profit ve stop-loss.
- "Your money stays in your brokerage account at all times."
- Asgari yatırım genelde $20K–$100K.
- "All results shown are hypothetical…"

Kaynak: https://trade.collective2.eu/ (collective2.com, .eu alan adına yönlendiriyor). `collective2.com/pricing` 404 döndü.

**Öne çıkan: fill ölçümü.**
- Abonesiz stratejilerde fill, sinyal anındaki ASK/BID'e göre tahmin ediliyor: "we assume the trade will be executed at the ASK visible at the moment the signal is received".
- AutoTrade aboneleri olan stratejilerde ise brokerlardan gelen onaylarla **gerçek fill'lerin hacim ağırlıklı ortalaması** raporlanıyor.

Kaynak: https://collective2.eu/hypo_technical

**Sorun.**
- CBOT disiplin cezası iddiası birincil kaynakla (CME bildirimi) doğrulanamadı; yayından çıkarıldı.
- $49/ay AutoTrade ücreti de yalnız arama özetinde geçti **[A]**.

**Ders.**
- **Sinyal fiyatı ile gerçek fill farkı ölçülmeli.** Shadow trading'de sinyal anındaki bid/ask'ı kaydedip canlı fill ile karşılaştırmak, paper/live paritesinin temeli.
- Çok sayıda hesabın aynı anda aynı emri göndermesi piyasa etkisi yaratabilir. Bizim tek hesapta bunun karşılığı, aynı sembolde art arda gelen sinyallerin birleştirilmesi (debounce).

### 2.7 3Commas: 2022 API anahtarı sızıntısı

**Olay zinciri.**
- **Ekim 2022:** FTX API anahtarlarıyla yetkisiz DMG işlemleri yapıldı. 3Commas bunu firma dışı phishing/hack ile açıkladı.
  - Kaynak [İkincil]: https://www.theblock.co/news/ecosystems/2022-12-28-binance-warns-about-3commas-api-leak-says-users-should-disable-keys-198295
- **28 Aralık 2022, Binance tarafı:** Binance CEO'su "If you have ever put an API key in 3Commas (from any exchange), please disable it immediately" dedi.
- **28 Aralık 2022, 3Commas tarafı:**
  - Bir sözcü verinin gerçek olduğunu doğruladı ve borsalardan bağlı anahtarları iptal etmelerini istedi.
  - "Inside job" kanıtı bulunmadığını söyledi.
  - Altyapı erişimi olan teknik çalışanların erişiminin 16 Kasım'dan itibaren kaldırıldığını belirtti.
  - Kaynak [İkincil]: The Block, aynı URL
- **HAPI Labs analizi (ForkLog üzerinden) [İkincil]:** https://forklog.com/en/news/api-key-leaks-and-exchange-inaction-a-hapi-analysis-of-the-3commas-incident
  - Doğrulanmış kayıp $27.285.845. Kayıpların ~$23,5M'ı Binance hesaplarında.
  - ~100.000 anahtar alındı, 10.000'i ifşa edildi.
  - Saldırganlar likit olmayan varlıkları dış hesaplardan şişirilmiş fiyatla satıp, kurban hesaplarından API ile alım yaptırdı. API erişimi 2FA'yı devre dışı bıraktı.
  - HAPI/ForkLog'a göre firma başta sızıntıyı reddedip kullanıcı ihmaline işaret etti.
- **Birincil kaynak durumu:** 3Commas'ın kendi blogu (https://3commas.io/blog/) erişim tarihinde quantpilot.com'a yönlendiriyor (302) ve oradan 403 dönüyor. Bu yüzden firmanın kendi açıklamasını birincil kaynaktan okuyamadım.

**Ders.**
- **Asıl risk, bot platformuna verilen broker anahtarı.** Bizde anahtar yerel Mac'te duruyor. Anahtarın kapsamı en dar olmalı (işlem evet, para çekme hayır) ve IP kısıtı varsa kullanılmalı. Bu ilkeler yukarıdaki kaynaklarda **yazmıyor**, olaydan çıkarımdır.
- **Erken şikâyetleri "kötü niyetli söylenti" diye reddetmek güveni yok etti.** Kendi sistemimizde açıklanamayan her emir, otomatik olarak "inceleme gerekiyor" alarmı üretmeli; reconciler'ın "bilinmeyen emir/pozisyon" sınıfı (çıkarım).
- **Anahtar rotasyonu planlı olmalı.** HAPI notu: çoğu borsa trading anahtarlarını varsayılan olarak 3–6 ayda devre dışı bırakıyor.

### 2.8 Quantopian: neden kapandı

**Zaman çizelgesi** (QuantRocket blogu, rakip firma yazısı [İkincil]: https://www.quantrocket.com/blog/quantopian-shutting-down/):
- 2017: canlı trading bitti.
- 2019: paper trading kapandı.
- 2020 başı: crowdsourced strateji düşük performans gösterdi, yatırımcı parası iade edildi.
- Mayıs 2020: günlük yarışmalar sona erdi.
- Ardından topluluk platformu kapandı.

**Yazarın tespitleri.**
- Quantopian'ın kendi araştırmacıları backtest metriklerinin örnek-dışı performansı tahmin etmede "little value" taşıdığını bulmuş.
- Yazarın dersi: "Without the idea, you're just data mining."
- İş modeli hakkında: "if you aren't paying for the product, you are the product."

**Göç.** QuantConnect, Zipline kodunu içe aktaran bir uploader duyurdu, ancak kodu otomatik dönüştürmüyordu. Vendor lock-in'e karşı LEAN'i kendi sunucunda çalıştırma rehberi verdi. — https://www.quantconnect.com/forum/discussion/9585/quantopian-shutdown-migration-2020/p1 [İkincil, rakip]

**[A] Doğrulanamayanlar.** Kesin kapanış tarihi (14 Kasım 2020) ve "iki hafta önceden bildirim" yalnız arama özetlerinde geçti, birincil kaynak açılamadı.

**Ders.**
- **Fikir yoksa backtest değersiz.** Her stratejinin bir "neden çalışır" hipotezi yazılı olmalı. Insider alımı ve PEAD gibi literatür dayanaklı sinyallerimiz bu açıdan doğru yerde.
- **Üçüncü taraf platforma bağımlılık kapanma riski taşır.** Kendi barındırdığımız, açık formatlı (JSONL) sistem bu riski ortadan kaldırıyor; dışa aktarım zaten doğal.

### 2.9 Alpaca: ürün kararları

**Paper trading** (https://docs.alpaca.markets/docs/paper-trading):
- Emirler NBBO'ya göre eşleşiyor. "Your order quantity is not checked against the NBBO quantities."
- Uygun emirlerin %10'unda rastgele kısmi fill simüle ediliyor.
- **Simüle edilmeyenler:** gecikme kaynaklı slippage, piyasa etkisi, regülasyon ücretleri, temettüler ("Paper trading account does NOT simulate dividends"), borç ücretleri, kuyruk pozisyonu, fiyat iyileştirmesi.
- Paper hesabın **ayrı API anahtarı** var. Reset kaldırıldı; artık hesap silinip yeni açılıyor.

**Veri planları** (https://docs.alpaca.markets/docs/about-market-data-api):
- Basic ücretsiz: yalnız IEX, 30 sembol websocket, 200 çağrı/dk.
- Algo Trader Plus $99/ay: tüm borsalar (SIP), OPRA, 10.000 çağrı/dk.

**Status sayfası** (https://status.alpaca.markets/):
- Yaklaşık 60 bileşen ayrı ayrı izleniyor: Live ve Paper Trading API, trade update streaming, SIP/IEX/OPRA stream'leri vb.
- Örnek olay: 14 Aralık 2026'da OPRA verisi yaklaşık 18 dk gecikti/eksik kaldı ve backfill yapıldı.

**Ders.**
- **Paper ile live sonuçları farklıdır; fark hesaplanmalı.** CFD tarafında overnight finansman, spread ve CHF/USD kuru da paper'da yok sayılırsa shadow sonuçlar iyimser çıkar (çıkarım).
- **Bileşen bazında durum görünürlüğü:** veri akışı, emir akışı ve broker API ayrı ayrı "yeşil/sarı/kırmızı" olmalı.

### 2.10 TradingView alarm → webhook otomasyonu

**Webhook kuralları** (https://www.tradingview.com/support/solutions/43000529348-about-webhooks/):
- Webhook için 2FA zorunlu.
- Yalnız 80 ve 443 portları kabul ediliyor.
- Uzak sunucu **3 saniyeden** uzun sürerse istek iptal ediliyor.
- Gövde geçerli JSON ise `application/json` gönderiliyor.
- Gövdeye kimlik bilgisi konmamalı.
- Gönderimin başarılı olup olmadığı alarm kaydındaki **"Webhook status"** sütununda görülüyor. Retry davranışı belgelenmemiş; "webhooks may occasionally fail to reach the specified URL".

**Alarm ayarları** (https://www.tradingview.com/support/solutions/43000595315-how-to-create-an-alert/):
- Alarmın bir son kullanma süresi (timer) var.
- Gösterge parametresi değiştirilirse alarm **eski ayarlarla** çalışmaya devam ediyor.

**Ders.**
- **Webhook alıcısı hemen 200 dönmeli, işi kuyruğa atmalı.** "At-most-once" teslimat varsayılmalı.
- **Alarmın hangi strateji sürümüyle üretildiği** alarm kaydında taşınmalı. Parametre değişip alarmın eski haliyle çalışması tam olarak bu sorunu gösteriyor.

### 2.11 İnsider / kongre veri ürünleri

**Unusual Whales** (https://unusualwhales.com/pricing):
- Retail $50/$75/$120 ay. API $99 (25.000 istek/ay), $150 ve $375 ay.
- Form 4, 13F ve 8-K gibi dosyalar "each linked to the source".
- API kullanıcıları SQL-benzeri bir dille alarm yazabiliyor.
- Ücretsiz katmanda akış 2 işlem günü, alarmlar 30 dk gecikmeli.

**Quiver Quantitative** (https://www.quiverquant.com/pricing/, https://www.quiverquant.com/api/):
- Kongre işlemleri, insider, lobicilik, devlet kontratları, WARN bildirimleri gibi 15 veri seti ve backtester var.
- "within moments of being filed" iddiası var, ama API güncelleme sıklığı ve fiyat sayfada görülmedi.

**OpenInsider** (http://openinsider.com/, curl ile okundu):
- Ücretsiz Form 4 tarayıcı.
- Filtreler: "Filing Delay", işlem kodu (P - Purchase, S - Sale, A - Grant, F - Tax, M - Option Ex…), unvan (CEO/CFO/Director/10%own), "Own Chg %".
- Hazır listeler: "Latest Cluster Buys", "Officer Purchases $25k+".

**Insider Monkey** (https://www.insidermonkey.com/insider-trading/):
- Form 4/5 ve 13D/13G listeleri, $1M+ alımlar, cluster buys.
- Bazı tutarlar için "Not a verified U.S. dollar amount" dipnotu var.
- "beat the market by an average of 7 percentage points annually" iddiası sayfada belirli bir çalışmaya bağlanmamış.

**Capitol Trades:** iki denemede 429 döndü, **değerlendirilmedi**.

**[A] Form 4 süresi.** Form 4'ün işlemden sonra 2 iş günü içinde verilmesi gerektiği bilgisi birincil kaynaktan doğrulanamadı (SEC PDF'i okunamadı, investor.gov 403, eCFR engelli).

**Ders.**
- **Sinyal kalitesinin ana değişkenleri işlem kodu, unvan, sahiplik değişim yüzdesi, cluster ve filing gecikmesidir.** OpenInsider bunları birinci sınıf filtre yapmış. Bizim insider stratejisinde de bunlar açık parametre olmalı ve açıklama kartında görünmeli.
- **Her sinyal kaynak dosyaya link vermeli** (Unusual Whales modeli). Bu denetim izi (audit trail) için en ucuz kazanım.

### 2.12 Numerai

**Tournament** (https://docs.numer.ai/):
- Stake opsiyonel. Pozitif skor NMR kazandırıyor, negatif skor stake'in bir kısmını yakıyor (burn).
- Doküman: "Generally, you should start the tournaments without staking."
- Skorlama CORR ve MMC ile yapılıyor. 20 günlük rauntlar 4 haftada, 60 günlük rauntlar 12 haftada sonuçlanıyor.

**Signals** (https://docs.numer.ai/numerai-signals/signals-overview):
- Her sinyal Numerai'nin mevcut sinyallerine karşı nötralize ediliyor, yani yalnız benzersiz bileşen ödüllendiriliyor.
- Diagnostics'in sinyalin iyi olup olmadığını güvenilir biçimde gösteremeyeceği yazıyor; öneri, stake'siz gönderip canlı örnek-dışı performansı izlemek.

**Ders.**
- **Yeni strateji önce sıfır riskle (shadow) canlı veride çalışmalı.** Terfi kuralı önceden yazılmalı; bizdeki shadow trading tam bu.
- **Yeni sinyalin, mevcut sinyallerle (momentum, PEAD) korelasyonu ölçülmeli.** Bir strateji eklemek, aynı riski iki kez almak olmamalı.

### 2.13 Streak (Zerodha)

Kaynak: https://zerodha.com/z-connect/zerodha/announcements/introducing-streak-algo-trade-without-coding (Ocak 2018)
- Kod yazmadan strateji kuruluyor, backtest ediliyor ve deploy ediliyor.
- Deploy edilen algoritmaları "Streak bots" izliyor ve "one click actionable alerts" gönderiyor.
- Alarm, kullanıcının onaylaması gereken bir al/sat emir formu olarak geliyor. Yorumdaki ifade: "As per regulation, Streak does not provide automated order placement."
- Güncel fiyatlar sayfada yok.
- SEBI'nin 2025 retail algo çerçevesi ve Algo-ID gibi detaylar yalnız arama özetlerinde geçti **[A]**.

**Ders.** **"Yarı otomatik mod"** değerli bir ara aşama: yeni bir strateji canlıya ilk geçtiğinde emir, operatörün tek tıklamasıyla onaylanabilir. Böylece shadow ile tam otomatik arasında bir basamak oluşur.

### 2.14 Kavout

Kaynak: https://www.kavout.com/
- Günlük 0–100 "AI Stock Rank" ve "K Score".
- InvestGPT ajanları kararla birlikte "the reasons why" ve giriş/stop/hedef veriyor.
- Whale Watch insider, kongre ve 13F verisini kapsıyor.
- Skor metodolojisi açıklanmamış. Fiyat sayfada yok.
- Not: sayfada "Kai Score" ifadesi geçmiyor.

**Ders.** **Gerekçesiz skor güven üretmez.** Skorun bileşenleri (hangi faktör kaç puan) kartta gösterilmeli.

### 2.15 Diğer kapanışlar

Bir algoritmik trading platformunun 2024–2025'te kapandığına dair birincil kaynak bulamadım. BitMEX'in 2026'da kapanacağı ve RialtoTrade'in hizmeti durdurduğu bilgileri yalnız arama özetinde görüldü; Medium sayfası 403 döndü **[A]**. Bu nedenle değerlendirmeye alınmadı.

---

## 3. Çapraz gözlemler: ne çalıştı, ne çalışmadı

**Çalışanlar:**
- **Paranın kullanıcının kendi broker hesabında kalması.** Collective2 ve Composer modeli, bizdeki yapı da böyle.
- **Bileşen bazında status ve olay geçmişi** (Alpaca).
- **Gerçek fill ile tahmini fill'in ayrı raporlanması** (Collective2).
- **Restart'ın limitli ve koşullu olması** (QuantConnect: 5 deneme, en az 5 dk çalışma şartı).
- **Sinyalin giriş, stop ve gerekçe ile paketlenmesi** (Trade Ideas, Kavout).
- **Yeni sinyalin önce risksiz canlı gözlemden geçmesi** (Numerai).

**Çalışmayanlar / riskler:**
- **Üçüncü tarafta saklanan geniş yetkili API anahtarları** (3Commas).
- **Şikâyetlerin aylarca reddedilmesi** (3Commas).
- **Backtest metriklerine aşırı güven ve fikirsiz veri madenciliği** (Quantopian).
- **Kullanıcısı müşteri olmayan ücretsiz platformun aniden kapanması** (Quantopian).
- **Kısa dönem getirilerin yıllıklandırılması, kanıtsız "AI" iddiaları** (SEC: Titan, Delphia).
- **Teslim garantisi olmayan webhook zinciri** (TradingView: 3 sn timeout, retry belgesi yok).

---

## 4. Bizim sisteme uyarlanabilecek özellikler (ilk 10)

Sıralama tek operatörlü, gözetimsiz çalışan bir sistem için **değer/efor** oranına göre yapıldı.

- **Efor:** S = ½–1 gün, M = 2–4 gün, L = 1+ hafta.
- **Bileşenler:** order manager, reconciler, kill switch, alerts, reporting/dashboard, strategies, backtest.

| # | Özellik | Kaynaktaki karşılığı | Bizdeki bileşen | Efor |
|---|---|---|---|---|
| 1 | **Günlük sağlık özeti** (bileşen bazında yeşil/sarı/kırmızı + olay listesi) | Alpaca status: ~60 bileşen ayrı izleniyor, olay geçmişi tutuluyor — https://status.alpaca.markets/ | reporting/dashboard, alerts | S–M |
| 2 | **İki kademeli kill switch + hafif override'lar:** `stop` (pozisyon korunur), `liquidate` (kapat ve dur), ayrıca strateji bazında `skip-today` ve `go-to-cash` | QuantConnect Liquidate/Stop — https://www.quantconnect.com/docs/v2/cloud-platform/live-trading/algorithm-control ; Composer Skip Trading / Go to Cash — https://www.composer.trade/pricing | kill switch, order manager, strategies | M |
| 3 | **Restart sonrası broker'dan yeniden kurulum + restart limiti** (N deneme; kısa ömürlü süreç yeniden başlatılmaz, alarm verilir) | "Restarts don't save the state", 5 deneme / 5 dk kuralı — https://www.quantconnect.com/docs/v2/cloud-platform/live-trading/deployment | reconciler, launchd yapılandırması, alerts | M |
| 4 | **Sinyal açıklama kartı:** kaynak dosya linki (Form 4 / 8-K / 13D), işlem kodu, unvan, Own Chg %, cluster, filing gecikmesi, skor bileşenleri, giriş/stop | Unusual Whales "linked to the source" — https://unusualwhales.com/pricing ; OpenInsider filtreleri — http://openinsider.com/ ; Trade Ideas giriş+stop — https://www.trade-ideas.com/pricing/ ; Kavout "reasons why" — https://www.kavout.com/ | strategies, alerts, reporting | M |
| 5 | **Paper/shadow ile live arasında parite panosu:** sinyal anındaki bid/ask, shadow fill, gerçek fill, slippage (bp), CFD finansmanı ve FX; strateji bazında kümülatif fark | Collective2 tahmini vs onaylı fill — https://collective2.eu/hypo_technical ; Alpaca paper'da simüle edilmeyenler — https://docs.alpaca.markets/docs/paper-trading | reporting/dashboard, order manager, backtest | M–L |
| 6 | **Çok kanallı bildirim + kota/dedup:** kritik olay (kill switch, reconcile farkı) internet gerektirmeyen bir kanaldan da gitmeli; tekrarlar birleştirilmeli, saatlik üst sınır olmalı | QuantConnect kanalları, saatlik kota, SMS notu — https://www.quantconnect.com/docs/v2/cloud-platform/live-trading/notifications | alerts | S–M |
| 7 | **Webhook alarm çıkışı + teslim durumu:** JSONL'e yazılan her alarm için "delivered/failed" alanı; alıcı tarafı hızlı ACK + kuyruk; gövdede sır bulunmaz | TradingView "Webhook status", 3 sn timeout, sır uyarısı — https://www.tradingview.com/support/solutions/43000529348-about-webhooks/ | alerts | S |
| 8 | **Strateji terfi merdiveni:** shadow → yarı otomatik (tek tık onay) → tam otomatik; terfi kriterleri önceden yazılı (min. süre, min. işlem, slippage eşiği) | Numerai "start … without staking" — https://docs.numer.ai/ ; Streak tek tık onay — https://zerodha.com/z-connect/zerodha/announcements/introducing-streak-algo-trade-without-coding | strategies, order manager, reporting | M |
| 9 | **API anahtarı hijyeni ve "bilinmeyen emir" alarmı:** anahtar kapsamı/rotasyon tarihi raporda; reconciler bizim üretmediğimiz bir emir/pozisyon görürse anında kritik alarm + otomatik `stop` | 3Commas olayı — https://www.theblock.co/news/ecosystems/2022-12-28-binance-warns-about-3commas-api-leak-says-users-should-disable-keys-198295 ; HAPI analizi — https://forklog.com/en/news/api-key-leaks-and-exchange-inaction-a-hapi-analysis-of-the-3commas-incident (kontroller çıkarımdır) | reconciler, kill switch, alerts | S–M |
| 10 | **Dürüst performans etiketi ve sinyal ortogonalliği:** raporlarda backtest / shadow / live ayrı; kısa dönem yıllıklandırılmaz; yeni stratejinin mevcutlarla korelasyonu raporlanır | SEC Titan — https://www.sec.gov/news/press-release/2023-153 ; Numerai Signals nötralizasyonu — https://docs.numer.ai/numerai-signals/signals-overview ; Quantopian dersi — https://www.quantrocket.com/blog/quantopian-shutting-down/ | reporting, backtest | S |

### Uygulama notları (çıkarım)

1. **Sağlık özeti.** Mevcut günlük raporun başına tek bir blok eklenir:
   - launchd işleri: son çalışma zamanı ve exit kodu.
   - Her veri kaynağının son başarılı çekimi (SEC, earnings, news).
   - Broker API gecikmesi ve hata sayısı.
   - Reconcile farkı.
   - Kill switch durumu.
   - Son 24 saatteki alarm sayısı (kritik/uyarı).

   Her satırın eşiği yazılı olmalı. "Sessizlik" de bir hata sinyalidir: rapor gelmezse ikinci bir kanaldan "rapor gelmedi" uyarısı gitmeli (dead-man switch).
2. **Kill switch.** `stop` ve `liquidate` tek bir kontrol dosyasında iki ayrı durum olmalı. `skip-today` gün sonunda otomatik sona ermeli. Her geçiş JSONL denetim izine yazılmalı (kim, ne zaman, neden).
3. **Restart.** Süreç açılışta önce broker pozisyonlarını, açık emirleri ve nakdi okumalı, yerel durumla karşılaştırmalı. Fark varsa **işlem açmadan** alarm vermeli. Kısa sürede art arda çökme olursa launchd döngüsü durdurulmalı ve operatöre bildirilmeli.
4. **Açıklama kartı.** Aynı veri hem bildirime (kısa hali) hem günlük rapora (uzun hali) girer. Shadow/live karşılaştırmasında kart kimliği (signal_id) birleştirme anahtarı olur.
5. **Parite panosu.** CFD'ye özgü maliyetler (overnight finansman, spread, CHF↔USD kur farkı) ayrı sütunlar olmalı. Alpaca dokümanı, paper'ın bu tür maliyetleri atladığını açıkça gösteriyor.
6. **Bildirim.** Aynı anahtarlı (strateji + sembol + tür) alarmlar belirli bir pencere içinde birleştirilmeli. Kritik sınıf, kota dışı tutulmalı.
7. **Webhook.** Gönderim 3–5 sn timeout ile yapılmalı. Başarısız gönderimler JSONL'de işaretlenip sonraki çalışmada tekrar denenmeli. Alarm gövdesine strateji sürümü/parametre hash'i eklenmeli; bu, TradingView'daki "eski ayarlarla çalışan alarm" sorununun karşılığı.
8. **Terfi merdiveni.** Strateji bazında bir `mode: shadow | confirm | live` alanı. `confirm` modunda emir taslağı bildirime gider ve onaylanmadıysa belirli sürede iptal edilir. Gözetimsiz çalışma için bu modun süresi kısa tutulmalı.
9. **Anahtar hijyeni.** Raporda yalnız "anahtar yaşı N gün" ve "kapsam" gösterilir; anahtarın kendisi asla. Reconciler'da "unknown_order" sınıfı kritik kabul edilir.
10. **Dürüst etiket.** Rapor şablonunda performans tablosunun her satırı `source: backtest | shadow | live` taşır. Örnek sayısı küçükse (örneğin 20 işlemden az) yıllıklandırma yapılmaz.

---

## 5. Kaynak notları

- **Açılamayanlar (iddialar [A] işaretli):** cmegroup.com (timeout ×3), collective2.com/pricing (404), 3commas.io/blog (quantpilot.com'a 302, ardından 403), capitoltrades.com (429 ×2), medium.com (403), sec.gov forms PDF (okunamadı), investor.gov (403), ecfr.gov (engel).
- **İkincil kaynaklar:** The Block ve ForkLog/HAPI (3Commas); QuantRocket ve QuantConnect forum (Quantopian). İkisi de Quantopian'ın rakibi.
- **OpenInsider:** yalnız HTTP sunduğu için WebFetch ile değil, `curl` ile okundu.
