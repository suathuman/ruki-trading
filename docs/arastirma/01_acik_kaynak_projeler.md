# 01 — Açık kaynak trading sistemleri: nasıl kurulmuşlar, bize ne öğretirler

Tarih: 2026-12-22. Yıldız, sürüm ve commit tarihleri bu tarihte GitHub REST API'den (`gh api repos/...`) okundu. Sayfalar WebFetch ile ya da GitHub'dan ham dosya olarak okundu. Kaynağı okunamayan iddialar **doğrulanamadı** diye işaretli. Kod kopyalanmadı, yalnızca fikirler anlatılıyor (lisanslar GPL/LGPL/AGPL/Commons Clause dahil farklı; bizim repo tüm hakları saklı).

Kısaltmalar: R = başlangıç/çalışma anı reconciliation, KS = kill switch / devre kesici, PIT = point-in-time.

---

## 1. Künye tablosu

| Proje | URL | Lisans | Dil/stack | Yıldız | Son sürüm / son commit | Odak |
|---|---|---|---|---|---|---|
| freqtrade | https://github.com/freqtrade/freqtrade | GPL-3.0 | Python, SQLAlchemy (varsayılan SQLite), CCXT | 58 203 | `2026.11` (2026-11-30); push 2026-12-22 | Kripto bot, canlı + backtest |
| NautilusTrader | https://github.com/nautechsystems/nautilus_trader | LGPL-3.0 | Rust çekirdek + Python API; Redis/PostgreSQL cache | 32 552 | kararlı `v1.231.0` (2026-08-02), `v2.0.0rc11` tag'i; commit 2026-12-22 | Çok varlıklı, olay güdümlü, üretim sınıfı |
| QuantConnect LEAN | https://github.com/QuantConnect/Lean | Apache-2.0 | C# (.NET), Python algoritma desteği | 23 132 | GitHub Releases kullanılmıyor (son tag 2017); commit 2026-12-22 | Hisse/opsiyon/vadeli; bulut + yerel |
| Hummingbot | https://github.com/hummingbot/hummingbot | Apache-2.0 | Python + Cython, SQLite | 21 845 | `v2.18.0` (2026-11-18) | Kripto market making |
| Jesse | https://github.com/jesse-ai/jesse | MIT (repo); canlı/paper eklentisi lisanslı | Python, Rust indikatörler | 8 934 | PyPI `3.7.7` (2026-12-18) | Kripto + Alpaca |
| vectorbt | https://github.com/polakowo/vectorbt | Apache 2.0 + Commons Clause | Python, NumPy/Numba | 10 261 | `v1.2.2` (2026-11-28) | Vektörel araştırma/backtest |
| backtrader | https://github.com/mementum/backtrader | GPL-3.0 | Python | 23 965 | son commit 2023-04-19 → **fiilen bakımsız** | Olay güdümlü backtest + IB |
| zipline-reloaded | https://github.com/stefan-jansen/zipline-reloaded | Apache-2.0 | Python, pandas, SQLAlchemy, exchange_calendars | 2 050 | `3.2.1` (2026-10-25) | Hisse backtest (Quantopian mirası) |
| OctoBot | https://github.com/Drakkar-Software/OctoBot | GPL-3.0 | Python 3.13, CCXT | 7 066 | `3.0.0` (2026-12-22, bugün) | Kripto Grid/DCA, UI odaklı |
| Lumibot | https://github.com/Lumiwealth/lumibot | GPL-3.0 | Python | 2 338 | `v4.6.139` (2026-12-22) | Hisse/opsiyon/vadeli, Alpaca/IBKR |
| edgartools | https://github.com/dgunning/edgartools | MIT | Python 3.11+ | 2 990 | `v6.7.0` (2026-12-17) | SEC EDGAR ayrıştırma (Form 4, 13F, 8-K, XBRL) |
| Qlib | https://github.com/microsoft/qlib | MIT | Python | 51 311 | `v0.9.8` (2026-10-08) | Kantitatif araştırma, PIT veri |
| ib_async | https://github.com/ib-api-reloaded/ib_async | BSD-2-Clause | Python asyncio | 1 841 | `v2.0.1` (2025-06-22); commit 2026-12-15 | IBKR TWS/Gateway istemcisi |

Not: vectorbt lisansı https://github.com/polakowo/vectorbt/blob/master/LICENSE.md adresinde "Apache 2.0 with Commons Clause"; Commons Clause, yazılımın işlevine dayanan ücretli bir hizmet sunmayı yasaklıyor. Jesse'nin canlı/paper modu "access is limited to those with an active license" (https://docs.jesse.trade/docs/livetrade.html).

---

## 2. Broker/borsa ve veri API'leri

| Proje | Broker/borsa | Veri | Kaynak |
|---|---|---|---|
| freqtrade | CCXT üzerinden; özel sınıflar: binance, bybit, okx, kraken, krakenfutures, kucoin, gate, htx, hyperliquid, bitget, bitvavo vb. | Borsa OHLCV | https://github.com/freqtrade/freqtrade/tree/develop/freqtrade/exchange |
| Nautilus | Rust adapter'ları: interactive_brokers, binance, bybit, okx, kraken, coinbase, deribit, dydx, hyperliquid, betfair, polymarket, kalshi, sandbox… | databento, tardis, coinapi | https://github.com/nautechsystems/nautilus_trader/tree/develop/crates/adapters |
| LEAN | `Lean.Brokerages.*` repo'ları: InteractiveBrokers, Alpaca, Tradier, TradeStation, OANDA, Tastytrade, Binance, Coinbase, Kraken… (repo var olması desteklendiği anlamına gelmez; FTX, TDAmeritrade gibi ölü kurumlar da listede) | QuantConnect veri kütüphanesi | https://github.com/QuantConnect?q=Lean.Brokerages |
| Hummingbot | CEX + DEX (Gateway) | Borsa akışları | README düzeyi, ayrıntı doğrulanamadı |
| Jesse | Kripto CEX/DEX + Alpaca | Borsa WS/REST | https://github.com/jesse-ai/docs/blob/master/docs/docs/live-configuration.md |
| Lumibot | Alpaca, Interactive Brokers (Client Portal REST ve legacy TWS), Charles Schwab, Tradier, Tradovate, Webull (geliştirmede), Kalshi, Polymarket ve 90'dan fazla CCXT borsası | Yahoo, Polygon/Massive, Databento, ThetaData, IBKR; "as-known" SEC temel verisi | https://lumibot.lumiwealth.com/brokers.all.html, https://github.com/Lumiwealth/lumibot |
| backtrader | Interactive Brokers (IbPy), Visual Chart, Oanda | CSV, pandas, Yahoo | https://github.com/mementum/backtrader |
| zipline-reloaded | Canlı broker yok | Veri "bundle"ları (NASDAQ Data Link) | https://github.com/stefan-jansen/zipline-reloaded |
| OctoBot | CCXT: Binance, Coinbase, Hyperliquid, Kraken, OKX… | Borsa | https://github.com/Drakkar-Software/OctoBot |
| edgartools | — | SEC EDGAR (data.sec.gov, tam metin arama, canlı filing akışı) | https://github.com/dgunning/edgartools |

**Bizim için:** Capital.com'u destekleyen bir proje bulamadık. Kullandığımız brokerlardan Alpaca; Lumibot, LEAN ve Jesse'de var. IBKR, eklenebilecek ikinci broker olarak her yerde mevcut: Nautilus, LEAN, Lumibot ve ib_async.

---

## 3. Dokuz boyutlu karşılaştırma matrisi

| Proje | Restart sonrası order R | KS / devre kesici | Risk limitleri | Kalıcılık | Backtest–canlı paritesi | Look-ahead / survivorship | Test/CI | İzleme/alarm | Dry-run/paper |
|---|---|---|---|---|---|---|---|---|---|
| Nautilus | Çok güçlü; çözülemeyen fark varsa başlatma bloklanır [N1–N3] | `TradingState` ACTIVE / REDUCING / HALTED [N4] | RiskEngine: notional, oran limiti, reduce-only [N4] | Redis/PostgreSQL cache, event store [N6] | "Identical strategy implementations" [N7] | Deterministik simülasyon; özel guard doğrulanamadı | test, nightly, performance, CodeQL, security-audit [N9] | Runner metrikleri [N8] | Sandbox adapter (ayrıntı doğrulanamadı) |
| freqtrade | DB'deki açık order'lar borsadan tek tek sorgulanır; bulunamayan ve 5 günden eski order iptal sayılır [F5] | Protections + `/stop`, `/stopentry`, `/pause` [F2][F6] | StoplossGuard, MaxDrawdown, LowProfitPairs, CooldownPeriod [F2] | SQLite/SQLAlchemy, dry ve live için ayrı DB [F1] | Aynı strateji sınıfı; `recursive-analysis` [F4] | `lookahead-analysis` [F3]; Age/Delist filtreleri [F2] | pytest `--random-order`, mypy, ruff, CI'da backtest+hyperopt smoke [F8] | Heartbeat logu, systemd `sd_notify` watchdog [F7] | `dry_run` varsayılan `true` [F1] |
| LEAN | Portföy broker holdingleri ve açık order'lardan yüklenir; otomatik durum yönetimi yok [L1] | Risk modeli pozisyonu sıfırlar (hedef=0) [L3] | RiskManagementModel zinciri [L3] | Object Store (kullanıcı kaydeder) [L1] | Canlının yanında OOS backtest; eğriler üst üste konur [L2] | Security Master (splits/delist) — yalnız arama sonucu, sayfa okunamadı [L6] | Beklenen istatistikli regression algoritmaları [L5] | Doğrulanamadı | Paper brokerage [L1] |
| Hummingbot | "Lost order" kavramı: N kez "bulunamadı" → lost listesine alınır ama fill'ler hâlâ eşlenir [H3] | `kill_switch_rate` (getiri %) → bot durur [H1][H2] | Doğrulanamadı | SQLite, `MarketsRecorder` market state [H4] | — | — | `workflow.yml` | Notify | `paper_trade_exchanges` [H5] |
| Jesse | "Persistency" açıksa borsadaki pozisyon/order yüklenir, kapalıysa hepsi kapatılır [J2] | Doğrulanamadı | "Risk helper"lar (README) | Doğrulanamadı | Aynı strateji; README'de "look-ahead bias yok" iddiası [J1] | Monte Carlo, kural anlamlılık testi [J1] | python-package, CodeQL | Telegram/Slack/Discord, olay seçimi [J2] | Paper oturumu her seferinde sıfırdan başlar [J2] |
| zipline | — | — | `set_max_order_size`, `set_max_position_size`, `set_max_order_count`, `set_long_only`, `set_do_not_order_list`, `set_max_leverage` [Z1] | Asset DB (SQLite) | — | Asset `end_date` + `auto_close_date` (varsayılan end+3 gün) [Z2]; trading calendar | quick + full CI | — | — |
| vectorbt | — | — | — | — | Yalnız araştırma | Walk-forward desteği (README) | tests.yml | Telegram bildirimi (README) | — |
| backtrader | — | — | — | — | `cheat_on_open` modu iyimser sonuç verebilir [B1] | — | Travis (eski) | — | Simüle broker |
| OctoBot | Doğrulanamadı | Doğrulanamadı | Doğrulanamadı | Doğrulanamadı | Paper + backtest | — | main.yml | UI/mobil | Demo modu [O1] |
| Lumibot | Doğrulanamadı | Doğrulanamadı | Doğrulanamadı | — | "Same strategy class", runner değişir [LB1] | SEC temel verisi "as known on each date" [LB1] | cicd, agent-evals | — | Alpaca paper [LB1] |

---

## 4. Derinlemesine: dört referans sistem

### 4.1 NautilusTrader: reconciliation'da altın standart

Kaynaklar:
- [N1] https://github.com/nautechsystems/nautilus_trader/blob/develop/docs/concepts/execution/reconciliation.md
- [N2] https://github.com/nautechsystems/nautilus_trader/blob/develop/docs/concepts/execution/reconciliation_runtime.md
- [N3] https://github.com/nautechsystems/nautilus_trader/blob/develop/docs/concepts/execution/reconciliation_startup.md
- [N4] https://nautilustrader.io/docs/latest/concepts/execution/
- [N5] https://github.com/nautechsystems/nautilus_trader/blob/develop/docs/concepts/architecture.md
- [N6] https://github.com/nautechsystems/nautilus_trader/blob/develop/docs/concepts/cache.md
- [N7] https://github.com/nautechsystems/nautilus_trader/blob/develop/docs/concepts/overview.md
- [N8] https://nautilustrader.io/docs/latest/concepts/live/
- [N9] https://github.com/nautechsystems/nautilus_trader/tree/develop/.github/workflows

**Mimari.** Strategy → (OrderEmulator / ExecAlgorithm) → RiskEngine → ExecutionEngine → ExecutionClient, hepsi message bus üzerinde. Tek iş parçacıklı, deterministik çekirdek [N4][N5]. OMS tipleri NETTING ve HEDGING. Strateji ile venue'nun OMS tipi farklıysa engine "sanal pozisyon" kurar [N4]. Bizim CFD hesap (netting) ve strateji bazlı pozisyon ayrımımızla birebir ilgili.

**Startup reconciliation [N1][N3]:**
- Cache'te durum varsa eksik event'ler venue raporundan üretilir. Cache boşsa tüm order ve pozisyonlar sıfırdan kurulur.
- **"Missing report ≠ flat":** yalnız açık (explicit) bir open ya da flat rapor otoriterdir. Eksik rapor, null quantity ya da pozisyon yayınlamayan bir venue "flat" kanıtı sayılmaz.
- Yerel pozisyon ile açık venue raporu tolerans dışında farklıysa **node başlatılmaz**; strateji `on_start` çalışmaz.
- `generate_missing_orders` (varsayılan açık), farkı kapatmak için `RECONCILIATION` etiketli sentetik MARKET order ve fill üretir. Sahibi, enstrümanı claim eden strateji olur; claim eden yoksa `EXTERNAL` olur. Sentetik ID'ler deterministik olduğundan aynı replay iki kez işlenmez.
- `reconciliation_lookback_mins` geçmiş penceresini belirler. Belge açıkça şunu öneriyor: "Persist all execution events to the cache database". Venue geçmişi kısaysa yerel event log'u gerekiyor.
- Aynı hesap ve enstrümanda NETTING sahipliği birden çok stratejiye bölünmüşse uyarı loglanır.

**Runtime reconciliation [N2]:**
- In-flight order izleme (`inflight_check_retries`), periyodik open-order kontrolü (`open_check_missing_retries`, `open_check_lookback_mins`, `open_check_threshold_ms`) ve pozisyon kontrolü (`position_check_threshold_ms`) yapılır.
- `open_check_threshold_ms` "recent order protection" sağlar: yeni gönderilmiş bir order'ın yanlışlıkla "kayıp" sayılmasını önler.
- `submission_recovery_policy` varsayılanı `RetainUnresolved`: **hiçbir order yalnızca timeout yüzünden kapatılmaz**; kesin sonucu venue'dan gelen kanıt verir. Alternatif `ResolveLocally` ayrıca seçilebilir.
- **Snapshot freshness [N1]:** geç gelen bir REST snapshot'ı, kendisinden sonra stream'den gelmiş bir fill'i geri almamalı. Yanıtın varış zamanı tazelik kanıtı değildir. Engine, mass-status toplamaya başlamadan önceki zaman damgasını sınır olarak alır. Bu sınırdan sonra yerel fill varsa ilgili order snapshot'ını atlar.

**Kill switch / risk [N4]:**
- Trading state'ler: `ACTIVE`; `REDUCING` (yalnız reduce-only gönderim, iptal ve sorgu); `HALTED` (yalnız iptal ve sorgu).
- RiskEngine kontrolleri: fiyat/miktar hassasiyeti, `max_notional_per_order`, nakit bakiyesine etkisi, submit/modify oran limitleri. Reddedilen gönderim `OrderDenied` olur.
- `bypass` ile devre dışı bırakılabiliyor. Bu bir risk; bizde böyle bir bayrak olmamalı.
- HALTED durumunun restart'tan sonra kalıcı olup olmadığı **doğrulanamadı**.

**Hata modeli [N5][N6]:**
- "Crash-only design": düzeltilemeyen hatada süreç abort eder, dış süpervizör yeniden başlatır, kurtarma normal startup yolundan geçer. Belgedeki ifade: "Venue commands are not generally safe to retry blindly."
- **Negatif ders:** cache persistence hataları `ERROR` olarak loglanır ama işlemi durdurmaz. Bellek ile DB ayrışabilir. Bizde trade store'a yazılamazsa yeni giriş engellenmeli (fail-closed).

**CI [N9]:** test, nightly-tests, performance, codeql-analysis, security-audit, openssf-scorecard.

### 4.2 freqtrade: olgun, ama tarih-tabanlı varsayımlara dikkat

Kaynaklar:
- [F1] https://www.freqtrade.io/en/stable/configuration/
- [F2] https://www.freqtrade.io/en/stable/plugins/
- [F3] https://www.freqtrade.io/en/stable/lookahead-analysis/
- [F4] https://www.freqtrade.io/en/stable/recursive-analysis/
- [F5] https://github.com/freqtrade/freqtrade/blob/develop/freqtrade/freqtradebot.py
- [F6] https://www.freqtrade.io/en/stable/rest-api/
- [F7] https://github.com/freqtrade/freqtrade/blob/develop/docs/advanced-setup.md ve https://github.com/freqtrade/freqtrade/blob/develop/docs/configuration.md
- [F8] https://github.com/freqtrade/freqtrade/blob/develop/.github/workflows/ci.yml

**Startup [F5].** `startup()` sırasıyla şunları yapar: migration, başlangıç mesajı, hassasiyet backfill'i, stoploss reinit, `startup_update_open_orders()`, likidasyon fiyatı ve funding fee güncellemesi.
- `startup_update_open_orders` yalnız live modda çalışır: DB'deki her açık order borsadan tek tek sorgulanır.
- Trade'e bağlı olmayan order "DB bozulması olabilir" uyarısıyla atlanır.
- Borsa `InvalidOrder` dönerse ve order 5 günden eskiyse **tamamen iptal edilmiş varsayılır**. Bu, kanıt yerine zamana dayanan bir varsayım; Nautilus'un `RetainUnresolved` yaklaşımının tersi.
- `handle_onexchange_order`: bakiye kaybolmuşsa trade açılışından itibaren borsa order geçmişi taranır. "Önceden bilinmeyen order" bulunursa, başka bir trade'e ait olup olmadığı kontrol edilerek eşlenir.

**Dry-run [F1].**
- `dry_run` varsayılan olarak `true`.
- Dry ve live için ayrı SQLite dosyaları kullanılır; canlıya geçerken temiz DB önerilir.
- Dry-run'da açık simüle order'lar restart boyunca kalıcı. Bot kapalıyken **dolmamış varsayılır**; bu, paper sonuçlarını iyimser ya da kötümser yapabilir.
- `initial_state` varsayılanı `stopped`: bot `/start` komutunu bekler.
- `force_entry_enable` varsayılan kapalı; açılırsa başlangıçta uyarı verir.

**Durdurma [F5][F6].**
- Komutlar: `/stop`, `/pause` (açık trade'ler kurallarına göre yönetilir, yeni giriş yok), `/stopentry`, `/forceexit all`.
- Bot açık trade varken durursa operatöre "N açık trade var, elle yönetin ya da `/stopentry` ile kapatın" bildirimi gider.
- `cancel_open_orders_on_exit`, çıkışta ya da çökmede dolmamış order'ları iptal eder; pozisyonlara dokunmaz.

**Protections [F2].**
- StoplossGuard: lookback içinde N stoploss olursa `stop_duration` boyunca durur; global ya da `only_per_pair`.
- MaxDrawdown: `calculation_mode` olarak `equity` öneriliyor.
- LowProfitPairs ve CooldownPeriod.
- Kilitlerin bitiş zamanı bir sonraki muma yuvarlanır.

**Bias araçları [F3][F4].**
- `lookahead-analysis`: tam backtest ile sinyal başına "dilimlenmiş" backtest'leri sütun sütun karşılaştırır.
- Sınırlar: tetiklenmeyen sinyaller kontrol edilmez (false negative). Çapraz-pair mantığı (örn. sıralama) false positive üretir. Bizim momentum-rank stratejimiz tam bu sınıfta.
- `recursive-analysis`: indikatörlerin farklı `startup_candle_count` değerleriyle farklı sonuç verip vermediğini ölçer. Canlıda kısa geçmiş, backtestte uzun geçmiş olmasından doğan paritesizliği yakalar.

**İzleme/CI [F7][F8].**
- `internals.heartbeat_interval` (varsayılan 60 s).
- `internals.sd_notify`: systemd watchdog'a keep-alive gönderir ve Running/Paused/Stopped durumunu bildirir.
- CI: 3.12–3.14 matrisi, `pytest --random-order`, mypy, ruff, örnek stratejilerle gerçek `backtesting` ve `hyperopt` komutları (smoke).

### 4.3 QuantConnect LEAN: canlı/OOS mutabakatı ve nakit senkronu

Kaynaklar:
- [L1] https://www.quantconnect.com/docs/v2/writing-algorithms/live-trading/key-concepts
- [L2] https://www.quantconnect.com/docs/v2/writing-algorithms/live-trading/reconciliation
- [L3] https://www.quantconnect.com/docs/v2/writing-algorithms/algorithm-framework/risk-management/key-concepts
- [L4] https://github.com/QuantConnect/Lean/blob/master/Brokerages/Brokerage.cs
- [L5] https://github.com/QuantConnect/Lean/blob/master/.github/workflows/regression-tests.yml ve https://github.com/QuantConnect/Lean/blob/master/Algorithm.CSharp/BasicTemplateAlgorithm.cs
- [L6] https://www.quantconnect.com/data/quantconnect-us-equity-security-master (yalnız arama özeti; sayfa okunmadı)

**Restart [L1].** "The live trading algorithm portfolio is loaded from the brokerage holdings, including open orders." Belgedeki ifadeyle "There is no automatic state management of live strategies". Durum WarmUp, History ve Object Store ile elle kurulur. Paper trading boş portföyle başlar ama önceki dağıtımdan holding kalmış olabilir.

**Nakit senkronu [L4].**
- `PerformCashSync` her gün New York saatiyle 07:45'ten sonra, bağlantı varsa bir kez çalışır.
- Broker bakiyesi her para birimi için cashbook'a yazılır; brokerda olmayan para birimi 0'a çekilir; beklenmeyen para birimi eklenir.
- Toplam portföyün %2'sini aşan farklar ayrıca loglanır.
- **Quiet-fill doğrulaması:** senkrondan 10 s sonra son 20 s içinde fill olduysa senkron "doğrulanmamış" sayılır ve tekrarlanır.
- Yeniden girişe karşı kilit (reentrance guard) var.
- Bizim CHF hesap / USD enstrüman yapımız için doğrudan model alınabilir.

**Canlı–backtest mutabakatı [L2].** Her canlı dağıtımın yanında bir OOS backtest çalışır ve iki equity eğrisi üst üste konur ("perfectly reconciled … exact overlap"). Ayrışma kaynakları listeleniyor:
- veri gecikmesi ya da düzeltmesi, özel veride look-ahead
- fee/slippage modeli hatası
- zamanlanmış olaylar (backtestte ana döngüde, canlıda gerçek saatte)
- indikatör warm-up
- mevcut holdingler (öneri: ayrı alt hesap)

**Risk [L3].** RiskManagementModel'ler zincirlenir; her biri bir öncekinin hedeflerini alır. Likidasyon "hedef=0" olarak ifade edilir ve insight iptal edilir, böylece yeniden giriş olmaz. Hazır modeller: TrailingStop, MaximumUnrealizedProfitPercentPerSecurity, MaximumDrawdownPercentPerSecurity, MaximumSectorExposure. MaximumDrawdownPercentPortfolio bu sayfada geçmiyor, **doğrulanamadı**.

**Test [L5].** Regression algoritmaları `IRegressionAlgorithmDefinition` uygular. `ExpectedStatistics` (örn. "Total Orders") ve `DataPoints` sabitlenir. CI her push'ta 4 shard halinde bu algoritmaları çalıştırır ve istatistik sapmasını hata sayar. Bu bir "golden backtest" yaklaşımı.

**Survivorship [L6].** Security Master'ın split, temettü, delisting, birleşme ve ticker değişikliklerini izlediği yalnızca arama sonucu özetinde görüldü. Corporate actions sayfası 404 döndü, **doğrulanamadı**.

### 4.4 Hummingbot: "lost order" ve fail-open kill switch

Kaynaklar:
- [H1] https://hummingbot.org/client/global-configs/kill-switch/
- [H2] https://github.com/hummingbot/hummingbot/blob/master/hummingbot/core/utils/kill_switch.py
- [H3] https://github.com/hummingbot/hummingbot/blob/master/hummingbot/connector/client_order_tracker.py
- [H4] https://github.com/hummingbot/hummingbot/blob/master/hummingbot/connector/markets_recorder.py
- [H5] https://hummingbot.org/client/global-configs/paper-trade/

- **Order takibi [H3].** `ClientOrderTracker` order'ları üç kovada tutar: active, cached ve lost.
  - "Order not found" yanıtı order başına sayılır; sınır aşılınca (`lost_order_count_limit`, varsayılan 3) order "lost" listesine alınır.
  - Lost order'lar hâlâ "fillable" ve "updatable" sayılır, yani sonradan gelen fill kaybolmaz.
  - Order sonradan kesin bir duruma ulaşırsa lost listesinden çıkar.
  - Restart'ta `restore_tracking_states` çalışır: "failed" işaretli ama hâlâ izlenen order lost sayılır.
- **Kalıcılık [H4].** `MarketsRecorder` her config dosyası ve market için SQLite'a `MarketState` (tracking state'ler), trade fill'leri, pozisyonlar ve executor'ları yazar; başlangıçta geri yükler.
- **Kill switch [H1][H2].**
  - `kill_switch_mode` ve `kill_switch_rate` ayarları var. Getiri yüzdesi 10 s'de bir hesaplanır.
  - Eşik negatifse stop-loss, pozitifse stop-gain gibi çalışır; tetiklenince bildirim gönderilir ve `shutdown` çağrılır.
  - **Negatif ders:** kârlılık hesabı exception verirse yalnızca loglanır ve döngü devam eder. Hesap kalıcı olarak bozulursa KS sessizce etkisiz kalır (fail-open).
  - Tetiklenince açık order'ların iptal edilip edilmediği belgede yazmıyor.
- **Paper [H5].** `paper_trade_exchanges` listesindeki borsalar `_paper_trade` sonekiyle ayrı connector olarak görünür; simüle bakiyeler yapılandırılabilir.

---

## 5. Kısa notlar: diğer projeler

**Jesse** ([J1] https://github.com/jesse-ai/jesse, [J2] https://github.com/jesse-ai/docs/blob/master/docs/docs/live-configuration.md)
- "Enable Persistency" kapalıysa oturum başlarken ve biterken rota sembollerindeki açık order ve pozisyonlar kapatılır. Açıksa borsadan yüklenip sürdürülür.
- Belge açıkça şunu söylüyor: stratejinin kendi değişkenleri restart'ta sıfırlanır; durumu `self.position` gibi broker kaynaklı verilerden türetin.
- Alpaca'da aynı anda yalnız bir exit borsada bekleyebiliyor; öteki Jesse tarafından tutuluyor ve restart'ta geri yükleniyor.
- "Order Check" (varsayılan 10 s): WebSocket'e ek olarak REST ile yedek kontrol yapılır, ayrıca her **reconnect sonrası** bir kez kontrol edilir.
- Warmup mumları en büyük timeframe'e göre ayarlanır.
- Bildirimlerde olay seçimi yapılabilir: hata, oturum başlangıç/bitiş, order, pozisyon.

**zipline-reloaded** ([Z1] https://zipline.ml4trading.io/api-reference.html, [Z2] https://github.com/stefan-jansen/zipline-reloaded/blob/main/src/zipline/assets/_assets.pyx)
- Bildirimsel trading controls: `set_max_order_size` ve `set_max_position_size` (adet ve/veya notional), `set_max_order_count` (günlük), `set_long_only`, `set_do_not_order_list`. İhlalde `TradingControlException` fırlatılır.
- Asset kaydında `end_date` ve `auto_close_date` tutulur: delist olan hissede pozisyon simülasyonda otomatik nakde çevrilir. Survivorship'e karşı yapısal bir guard.
- Slippage modelleri (`VolumeShareSlippage` hacim payı sınırı) ve `exchange_calendars` ile borsa takvimi.

**Qlib** ([Q1] https://qlib.readthedocs.io/en/latest/advanced/PIT.html)
- PIT veritabanında her revizyon (`date`=yayın tarihi, `period`, `value`) ayrı satır olarak saklanır.
- Geçmiş bir tarihte sorgu yapılınca o gün yayımlanmış sürüm döner. Amaç "online trading ve historical backtesting performansını aynı tutmak".
- Sınır: çeyreklik/yıllık faktörler için tasarlanmış.

**edgartools** ([E1] https://github.com/dgunning/edgartools, [E2] https://github.com/dgunning/edgartools/blob/main/.github/workflows/fidelity-sweep.yml, [E3] https://github.com/dgunning/edgartools/blob/main/.github/workflows/crash-sweep.yml)
- Form 4, 13F, 8-K item'ları ve XBRL tablolarını tipli nesnelere çevirir; rate limiting, cache ve offline depolama içerir.
- **Haftalık fidelity sweep:** son 7 günün filing'lerinden tohumlu (seeded) örnek alınır, ayrıştırılan değerler SEC'in kendi R*.htm render'ıyla karşılaştırılır.
- **Haftalık crash sweep:** son haftanın filing'lerinden tabakalı örnek alınır, her giriş noktası çalıştırılır. Her yeni hata imzası (exception tipi, aşama, en içteki frame) ayrı bir issue olur. Kapatılan imza bir daha açılmaz.

**SEC fair access** ([S1] https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data): üst sınır 10 istek/s; User-Agent'ta şirket adı ve iletişim e-postası bekleniyor.

**Alpaca** ([A1] https://docs.alpaca.markets/docs/orders-at-alpaca, [A2] https://docs.alpaca.markets/reference/postorder)
- `client_order_id` en fazla 128 karakter. Tekrarlanan ID'nin reddedilip reddedilmediği (idempotency) belgede **yazmıyor**.
- Durum yaşam döngüsü: `new`/`accepted`/`pending_new` → `partially_filled` → `filled`; ayrıca `pending_cancel`, `pending_replace` (bu durumda cancel reddedilir), `done_for_day`, `expired`, `replaced` vb.

**vectorbt** (https://github.com/polakowo/vectorbt): yalnız araştırma. Numba ile parametre taraması, walk-forward ve Telegram bildirimi var. Canlı execution yok; birçok özellik ücretli PRO sürümünde.

**backtrader** (https://github.com/mementum/backtrader, [B1] https://www.backtrader.com/docu/cerebro/cheat-on-open/cheat-on-open/): `cheat_on_open=True`, bar kapanışından sonra hesaplanan order'ı açılış fiyatından doldurur. Bu, canlıda bulunmayan bir avantaj; backtest için iyimser yanlılık kaynağı. 2023'ten beri commit yok.

**OctoBot** ([O1] https://github.com/Drakkar-Software/OctoBot): kripto Grid/DCA/sepet, Demo (paper) ve Live modları, CCXT. 3.0.0 bugün çıktı; README "yeni" arayüz ile "Manual OctoBot"u ayırıyor. Reconciliation, KS ve risk iç yapısı **doğrulanamadı**; bizim için düşük öncelikli.

**Lumibot** ([LB1] https://github.com/Lumiwealth/lumibot): aynı strateji sınıfı backtest'te ve canlıda çalışıyor, yalnız runner ve broker değişiyor. Temel verinin "o tarihte bilinen" sürümü kullanılıyor. Alpaca paper örneği README'de. Restart ve risk ayrıntıları **doğrulanamadı**.

**ib_async** (https://github.com/ib-api-reloaded/ib_async): IBKR TWS/Gateway için asyncio istemcisi. README, canlı sistemlerde PyPI paketi yerine yerel checkout'a bağımlı olmayı ve TWS API sürüm uyumunu izlemeyi öneriyor; bunun için `twsapi-watch.yml` workflow'u var.

---

## 6. Ne işe yaradı, ne yaramadı (gözlemler)

| İşe yarayan | Kaynak | Sorunlu / kaçınılacak | Kaynak |
|---|---|---|---|
| Startup'ta çözülemeyen pozisyon farkında başlatmayı bloklamak | N1 | Order'ı yaşına göre (5 gün) "iptal" saymak | F5 |
| Eksik raporu "flat" saymamak | N1 | Dry-run'da kapalıyken açık order'ları "dolmadı" varsaymak | F1 |
| Timeout'ta order'ı kapatmamak, kanıt beklemek | N2 | KS hesabı hata verince sessizce devam etmek (fail-open) | H2 |
| Sentetik düzeltme order'larını etiketleyip deterministik ID vermek | N3 | Persistence hatasını yalnız loglamak | N6 |
| Nakit senkronunu son fill'den sonra "sessiz pencere" ile doğrulamak | L4 | `bypass` ile risk kontrolünü kapatabilmek | N4 |
| Canlıyla paralel OOS backtest ve eğri karşılaştırması | L2 | Canlı durumu otomatik yönetmemek (kullanıcıya bırakmak) | L1 |
| Golden-statistics regression testleri | L5 | `lookahead-analysis`'in false negative/positive üretmesi | F3 |
| Kaynağa karşı veri doğruluk taramaları | E2, E3 | Cheat-on-open gibi iyimser simülasyon modları | B1 |
| Restart'ta strateji durumunu broker verisinden türetmek | J2 | Bakımsız çekirdeğe bağımlılık | backtrader commit tarihi |

---

## 7. Bizim için çıkarılacak dersler

Her madde: uygulama → birincil kaynak → bizim bileşen. Hepsi fikir düzeyinde; kod alınmayacak.

### 7.1 Reconciler / order_manager

| # | Uygulama | Kaynak | Bileşen |
|---|---|---|---|
| D1 | **Fail-closed startup.** Local (Postgres) pozisyon ile Capital.com/Alpaca pozisyonu tolerans dışında farklıysa stratejileri başlatma; yalnız reduce/close modunda aç ve alarm üret. | N1 | reconciler, launchd başlatma betiği |
| D2 | **"Eksik ≠ sıfır."** Broker yanıtında bir sembol yoksa, boş liste dönerse ya da API hata verirse bunu "pozisyon yok" diye yorumlama. Yalnız açık ve başarılı bir "flat" yanıtı kabul et. | N1 | reconciler |
| D3 | **Timeout ≠ iptal.** Yanıtsız kalan gönderimi `UNRESOLVED` durumunda tut; brokerdan kanıt (order/deal sorgusu) gelene kadar aynı sembolde yeni giriş yapma. freqtrade'in yaşa dayalı varsayımını kullanma. | N2, F5 | order_manager |
| D4 | **Snapshot tazelik sınırı.** Pozisyon/hesap snapshot'ı istenmeden önce yerel zaman damgasını kaydet. O andan sonra yerel fill olduysa snapshot ile düzeltme yapma, bir sonraki turu bekle. | N1 | reconciler |
| D5 | **Etiketli düzeltmeler.** Reconciler bir farkı kapatmak için trade store'a kayıt eklerse kaydı `source=RECONCILIATION` ile işaretle ve deterministik bir ID ver (broker deal id + tür); böylece tekrar çalıştırmak çift kayıt üretmez. | N3 | position/trade store |
| D6 | **"Lost" kovası.** Brokerda N kez bulunamayan order'ı silme; "lost" olarak işaretle, gelen fill'leri hâlâ eşle, alarm ver. | H3 | order_manager, alerts JSONL |
| D7 | **Reconnect sonrası zorunlu kontrol.** Her oturum yenilemesinden ya da WS/REST kopmasından sonra bir kez tam order/pozisyon kontrolü yap; normal zamanda periyodik yedek REST kontrolü. | J2, N2 | reconciler, Capital.com adapter |
| D8 | **Yeni order koruması.** Son X saniyede gönderilmiş order'ları "eksik" sınıflandırmasından muaf tut (broker gecikmesi). | N2 (`open_check_threshold_ms`) | reconciler |
| D9 | **Harici order sahipliği.** Brokerda bulunup bizim göndermediğimiz pozisyonları `EXTERNAL` olarak etiketle; stratejilere ait sayma ve KS hesaplarına ayrıca dahil et. | N3 | reconciler, risk limits |

### 7.2 Nakit / döviz (CHF hesap, USD enstrüman)

| # | Uygulama | Kaynak | Bileşen |
|---|---|---|---|
| D10 | Günlük bir **nakit senkronu**: broker bakiyesi her para biriminde otoriter kabul edilir. Fark, portföyün belli bir yüzdesini aşarsa alarm verilir. Son fill'den sonra sessiz pencere yoksa senkron "doğrulanmamış" sayılıp tekrarlanır. Yeniden girişe karşı kilit kullanılır. | L4 | reconciler, risk limits (CHF bazlı sınırlar) |

### 7.3 Kill switch / risk limitleri

| # | Uygulama | Kaynak | Bileşen |
|---|---|---|---|
| D11 | Üç kademeli durum: `ACTIVE` / `REDUCING` (yalnız azaltan order) / `HALTED` (yalnız iptal ve sorgu). Mevcut kalıcı control-state dosyamıza bu ara kademeyi ekle. | N4 | kill switch, control.py |
| D12 | **KS fail-closed olmalı.** P&L/drawdown hesabı hata verirse ya da veri bayatsa durumu otomatik `REDUCING`/`HALTED` yap; Hummingbot'taki gibi loglayıp devam etme. | H2 (negatif örnek) | kill switch |
| D13 | **Kalıcılık hatası = giriş yasağı.** Trade store'a yazılamıyorsa yeni giriş açma; bellekteki durumun DB'den ayrışmasına izin verme. | N6 (negatif örnek) | order_manager, Postgres store |
| D14 | Pre-trade kontroller tek noktada (RiskEngine benzeri): order başına max notional, oran limiti, günlük order sayısı, sembol başına max pozisyon, long-only/yasak liste. Reddedilen her order bir "denied" event'iyle alerts'e yazılır. `bypass` bayrağı olmamalı. | N4, Z1 | risk limits, order_manager |
| D15 | Strateji bazlı devre kesiciler: N stoploss/zaman penceresi sonrası strateji kilidi, equity tabanlı MaxDrawdown, çıkış sonrası cooldown (aynı sembole hemen yeniden giriş yok). Kilit bitişi bir sonraki bar/seans başına yuvarlanır. | F2 | risk limits (insider, earnings, momentum, mean-reversion…) |
| D16 | Operatör komutları ayrıştırılmalı: `pause` (yeni giriş yok, mevcutlar kurallarına göre), `stopentry`, `forceexit all`. Bot açık pozisyonla durursa operatöre "N açık pozisyon" bildirimi gönderilir. | F5, F6 | control.py, alerts |
| D17 | Risk modellerini zincir halinde uygula; likidasyonu "hedef=0" olarak ifade et ve sinyali iptal et ki strateji hemen yeniden girmesin. | L3 | core portfolio, risk limits |

### 7.4 Backtest–canlı paritesi ve bias

| # | Uygulama | Kaynak | Bileşen |
|---|---|---|---|
| D18 | **Gölge OOS karşılaştırması.** Shadow trading çıktısını aynı dönemin walk-forward backtest'iyle günlük karşılaştır (equity eğrisi + order eşleşmesi); fark eşiği aşılırsa alarm. Ayrışma nedenlerini kategori bazında logla: veri gecikmesi, fee/spread, zamanlama, warm-up. | L2 | shadow trading, walk-forward backtest |
| D19 | **Look-ahead testi (dilimleme).** Tam backtest sinyallerini, veri her sinyal anında kesilmiş olarak tekrar üretip karşılaştır. Momentum-rank gibi çapraz-kesit stratejilerde tüm evren kesilmeli (freqtrade'in tek-pair sınırlamasından ders). | F3 | backtest test suite |
| D20 | **Warm-up duyarlılığı.** İndikatörleri farklı geçmiş uzunluklarıyla hesaplayıp son değerin sabitlendiği minimum geçmişi belirle; canlıda en az bu kadar geçmiş yüklenmeden strateji sinyal üretmesin. | F4, J2 | strategies, data-health |
| D21 | **PIT veri.** XBRL/finansal veriyi (ve Form 4 düzeltmelerini, 4/A) yayın tarihiyle (EDGAR `acceptanceDateTime`) saklayıp sorguyu "o gün bilinen sürüm" olarak yap; revizyonları üzerine yazma. | Q1, LB1 | EDGAR ingest, earnings drift/miss |
| D22 | **Survivorship.** Evrene sembolün `end_date`/delist bilgisini ekle; backtestte delist olan sembolde pozisyonu kapat (son fiyat + kural), evren oluştururken delist olanları tarihsel olarak dahil et. | Z2, L6 (doğrulanmamış) | walk-forward backtest, universe |
| D23 | Simülasyonda "cheat" modlarını yasakla: kapanışta hesaplanan sinyal en erken bir sonraki açılışta ve spread/slippage ile dolsun; hacim payı sınırı (volume share) uygula. | B1, Z1 | backtest fill modeli |

### 7.5 Veri sağlığı ve EDGAR

| # | Uygulama | Kaynak | Bileşen |
|---|---|---|---|
| D24 | **Haftalık doğruluk taraması.** Son 7 günün Form 4 / 8-K / XBRL kayıtlarından tohumlu örnek al; ayrıştırılmış alanları SEC'in kendi render'ı (R*.htm, XML) ile karşılaştır, sapmaları skor tablosu olarak raporla. | E2 | data-health checks |
| D25 | **Crash taraması + hata imzası.** Ayrıştırıcıyı son haftanın filing'leri üzerinde çalıştır; her yeni (exception tipi, aşama, en içteki frame) imzası tek bir kayıt açsın, tekrar edenler gruplansın. | E3 | data-health, alerts JSONL |
| D26 | SEC'e saniyede 10'u aşmayan istek gönder (global token bucket); User-Agent'ta kurum adı + iletişim adresi kullan. Cache + offline depolama ile tekrar istekleri azalt. | S1, E1 | EDGAR ingest |

### 7.6 Süreç, test, izleme

| # | Uygulama | Kaynak | Bileşen |
|---|---|---|---|
| D27 | **Crash-only + süpervizör.** Tutarsız durumda süreci düşür, launchd `KeepAlive` yeniden başlatsın, kurtarma normal startup yolundan (reconciler → fail-closed kontrol) geçsin. Venue komutlarını körlemesine yeniden deneme. | N5 | launchd, order_manager |
| D28 | **Heartbeat/watchdog.** Ana döngü belirli aralıklarla heartbeat yazsın; harici bir kontrol, heartbeat bayatsa alarm versin (systemd `sd_notify` muadili olarak launchd + dosya zaman damgası). | F7 | data-health, alerts |
| D29 | **Golden backtest regresyonu.** Her strateji için sabit veri dilimi + beklenen istatistikler (order sayısı, toplam getiri, max DD) testte sabitlensin; değişiklik bilinçli güncelleme gerektirsin. | L5 | test suite, CI |
| D30 | Testleri rastgele sırada koştur (gizli durum bağımlılıklarını yakalar). CI'da gerçek CLI ile kısa bir backtest smoke'u. mypy + ruff. | F8 | CI / pre-commit |
| D31 | **Paper ayrı DB ve temiz başlangıç.** Shadow/paper için ayrı veritabanı şeması; paper oturumu açık order varsayımı yapmasın, broker paper hesabıyla mutabık olsun. | F1, J2 | shadow trading, Postgres |
| D32 | **Strateji durumu broker'dan türetilsin.** Restart'ta strateji içi değişkenler sıfırlanır varsayımıyla yaz; giriş bağlamı (insider cluster id, earnings tarihi) trade store'da pozisyona bağlı kalıcı tutulsun. | J2, L1 | strategies, position store |
| D33 | Bildirimlerde olay türü seçimi: hata, oturum başlangıç/bitiş, order, pozisyon, kapanan trade; kanal başına filtre. | J2 | alerts JSONL → bildirim kanalı |

### 7.7 Entegrasyon fırsatları (API/platform)

- **IBKR (ikinci broker):** ib_async (BSD-2) bağımlılık olarak eklenebilir; lisansı izin verici. Önerisi: yerel checkout'a sabitle ve TWS API sürümünü izle. Kaynak: README. Bileşen: yeni adapter (Alpaca adapter'ı ile aynı arayüz).
- **edgartools (MIT):** Form 4 / 8-K / XBRL ayrıştırmada referans ya da bağımlılık adayı. Mevcut ayrıştırıcımızla çapraz doğrulama (D24) için de kullanılabilir. Bileşen: EDGAR ingest.
- **Databento / ThetaData:** Nautilus ve Lumibot'ta veri kaynağı olarak geçiyor (opsiyon akışı/tarihsel veri). Fiyat ve lisans koşulları **doğrulanmadı**.
- **GPL/LGPL/AGPL projelerden** (freqtrade, Nautilus, Hummingbot, backtrader, OctoBot, Lumibot) kod alınmamalı. Yalnız davranış ve tasarım fikirleri alınabilir.

---

## 8. Doğrulanamayan / açık noktalar

- Nautilus `HALTED` trading state'inin restart'ta kalıcı olup olmadığı.
- Hummingbot KS tetiklendiğinde açık order'ların iptal edilip edilmediği.
- LEAN Security Master'ın survivorship ayrıntıları (sayfa 404; yalnız arama özeti) ve MaximumDrawdownPercentPortfolio.
- OctoBot ve Lumibot'un reconciliation, KS ve risk iç yapısı.
- Alpaca'nın yinelenen `client_order_id` davranışı (idempotency).
- Capital.com'u destekleyen açık kaynak bir framework bulunamadı.
