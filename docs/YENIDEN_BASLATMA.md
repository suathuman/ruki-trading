# Başında Durulan Yeniden Başlatma — Runbook

> **DURUM DEĞİŞTİ (2026-12-23): bot plansız olarak yeni kodla açıldı.**
> Bilgisayar 22→23 Aralık gecesi zorla kapandı (yeniden açılış 00:17). launchd botu
> **2026-12-23 08:44:31**'de kendiliğinden başlattı (PID 3684) ve o an `main` ne ise onu
> yükledi: `a98a259`. Yani aşağıda "bir sonraki yeniden başlatmada yüklenecek" denen
> ~20 canlı yol değişikliği (`8c33f6e..a98a259`, `src/` altında 51 dosya) **şu an çalışıyor**.
> Başında durulmadı; 1. adımdaki duraklatma **yapılmadı**.
>
> Açılışta görülenler (yalnız okundu, hiçbir şeye dokunulmadı):
> - `Ruki basladi — ortam demo, broker capital_com, ozkaynak 2000.00` ve kaldıraç merdiveni
>   uyarısı geldi; `Yeniden baslatma: N pozisyon sahiplenildi` satırı **yok** (brokerda açık
>   pozisyon görülmedi). Hata izi (traceback) yok, süreç tek ve ayakta.
> - `data/risk_state.json` bu açılışta **config değerlerinden** oluştu (özkaynak 2000, tüm
>   sayaçlar 0). Postgres kapalı olduğu için işlem geçmişiyle karşılaştırılamadı.
>   Sonucu: bekleyen `fix/startup-fail-closed` dalındaki "dosya yok ama geçmişte işlem var"
>   (L031) kontrolü artık **tetiklenmez**, çünkü dosya var.
> - `data/control_state.json` yok. Bu normal: dosya yalnız duraklatma/kill olayında yazılır;
>   yokluğu "duraklatılmamış, kill switch kapalı" demektir. (5. adımdaki "ikisi de oluşmuş
>   olmalı" cümlesi bu dosya için yanlış.)
> - Taramalar hâlâ `740 sembol -> 0 aday` (Postgres kapalı), yani bot işlem açamıyor.
> - İlk 12 dakikada ağ sorunluydu (DNS/zaman aşımı, WS 17 kez koptu); 08:57'de oturum
>   yeniden açıldı. Sonrası bilinen ~60 sn'lik WS kopması.
>
> **Şimdi dikkat edilecek tek şey:** bot duraklatılmış DEĞİL. Docker/Postgres'i açmadan
> **önce** mutlaka `.venv/bin/python scripts/control.py --pause` çalıştır (`docker-compose.yml`'de
> `restart: unless-stopped` var: Docker Desktop'ı başka bir iş için açmak bile `ruki-postgres`'i
> kendiliğinden başlatabilir); yoksa bot Ekim'de
> kalmış mumlarla hemen sinyal üretebilir (aşağıdaki "Bayat veri koruması yok" notu).
> Sonra 3. adımdan devam et (1. ve 2. adım artık geçersiz; 2. adım fiilen oldu).
> Eski koda dönmek istersen "Geri dönüş" bölümü aynen geçerli.

Önceki durum (tarihçe): bot (launchd `com.ruki.trader`) **2026-12-19 15:11**'de `8c33f6e`
koduyla başlamıştı. O tarihten sonra `main`'e giren yaklaşık 20 canlı yol değişikliği
bir sonraki yeniden başlatmada hep birlikte yüklenecekti; bu belge o yeniden başlatmayı
güvenle yapmak için yazıldı. Yukarıdaki nota göre bu geçiş 23.12'de plansız gerçekleşti.

**Ne zaman:** Piyasa kapalıyken; en iyisi Cumartesi. Hafta içi ABD seansı dışında
da olur, ama açık pozisyonu olan bir sembolün seansı açıkken yapma.

> **ÖNEMLİ (2026-12-21'de bulundu): Postgres yaklaşık 2026-10-20'den beri KAPALI.**
> Docker çalışmıyor, `ruki-postgres` konteyneri ayakta değil. Bot günlük mumları
> veritabanından okuyor; okuyamayınca her sembolü **sessizce** atlıyor (yalnız
> debug log). Sonuç: 22 Ekim'den beri her tarama `740 sembol -> 0 aday`. Bot iki
> aydır hiçbir şey görmüyor ve işlem yapmıyor. Gece bakımı da yeni veri
> yazamıyor ("Günlük bakımda 4 adım düştü"). 19 Kasım'daki ESTC kapanışı işlem
> defterine yazılamadı. O tarihten beri `reflect`, kalibrasyon ve vergi raporunda
> boşluk var.
>
> **Bayat veri koruması yok:** Veritabanı açılırsa bot Ekim'de kalan mumlarla
> hemen sinyal üretebilir. Bu yüzden aşağıdaki **sıra zorunludur**: önce duraklat,
> sonra yeni koda geç, sonra veritabanını aç ve doldur, en son devam ettir.

> **ÖNEMLİ (2026-12-22'de bulundu): tek bir geçici 5xx kill switch'i tetikliyor.**
> Mutabakat `GET /positions`'tan 500/504 alınca hiç beklemeden kill switch devreye
> giriyor ve temizlik **tüm pozisyonları piyasa fiyatından kapatmaya** çalışıyor.
> Loglarda gerçek olay var: 2026-09-09 10:01 ve 2026-11-04 22:20'de ilk tetikleme
> tek bir 504'ten. 09-21, 10-08 ve 11-28'de yine 504/500 var ama kill switch zaten
> devredeydi. İki tetiklemede de temizlik sunucuya ulaşamadığı için başarısız oldu,
> yani logda gerçek bir tasfiye görünmüyor. Açık pozisyon varken bu risk sürüyor.
> Düzeltme ayrı ve isteğe bağlı bir dalda (aşağıdaki tabloda `fix/reconcile-tolerance`),
> çünkü bir güvenlik tetiğini gevşetiyor; karar senin.

---

## 0. Öncesi (5 dk)

```bash
cd ~/Ruki
git status --short src/ config/        # boş olmalı: canlı kodda commit'lenmemiş değişiklik yok
.venv/bin/python -m pytest -m "not network" -q   # hepsi geçmeli
.venv/bin/python scripts/status.py      # açık pozisyonları ve stoplarını not al
ls data/control_state.json data/risk_state.json   # ikisi de henüz YOK (beklenen)
```

Açık pozisyon varsa Capital.com platformunda **stopların brokerda durduğunu**
gözle doğrula. Yeniden başlatma süresince pozisyonları broker stopları korur.
(2026-12-19 açılışında bot brokerde açık pozisyon görmedi.)

## Tam paket denemesi v3: `deneme-yb-tum-v3` (22.12, senin kararın)

`deneme-yb-tum-v2` + bu oturumda Loki'den MERGE alan 4 düzeltme: `fix/killstate-write-loud` (L029),
`fix/stream-unknown-msg` (L046 WS), `fix/equity-drift-alarm` (L034, yalnız gözlem),
`fix/inflight-lost-confirm` (L004). 3891 test geçti, 0 hata; ruff ve mypy temiz. Birleşik dal
Loki'ye göre "paket hazır" (güvenlik engeli yok, açılışta alarm zinciri yok).
v2'ye göre ilk açılışta ek olarak beklenenler:
- Kritik `Ozkaynak kaymasi`: ilk temiz mutabakattan sonraki tick'te, demo bakiyesi yerel
  özkaynaktan %2'den fazla farklıysa (büyük olasılıkla — bkz. `fix/equity-drift-alarm` satırı).
  Bilinen config/broker farkıdır; hiçbir şeyi değiştirmez.
- Bilgi/uyarı: "WS yeni bilinmeyen mesaj turu …" (ilk kez görülen her mesaj tipi için bir kez,
  gizli anahtarlar maskeli), dakikada >5 ise 10 dk'da bir uyarı. Kritik değil.
- `KILL DISKE YAZILMADI`, `dogrulanamayan dolum adayi`, `olasi kayip emir` yalnız gerçek disk
  hatasında / uçuşta emir varken çıkar; normal açılışta çıkmaz.
- Doğrulanmış kimlikle sahiplenilen geç dolum, mutabakatın hayalet duraklatmasını kendiliğinden
  kaldırmaz: `--resume` gerekir.

## Tam paket denemesi: `deneme-yb-tum-v2` (22.12, senin kararın)

`yb-duzeltmeler` + bugün incelenen 9 bekleyen düzeltmenin hepsi tek dalda:
`fix/killswitch-undecodable`, `fix/fx-sources`, `fix/single-instance-lock`,
`fix/persist-failure-blocks`, `fix/earnings-calendar-failclosed`, `fix/stream-quote-staleness`,
`fix/quote-future-ts`, `fix/fx-unknown-not-one`, `fix/trailing-stop-verify`.
3821 test geçti, 0 hata; ruff ve mypy temiz. Her dal ayrı ayrı Loki'den MERGE aldı; birleşik dal
da etkileşim açısından incelendi ("paket hazır", güvenlik engeli yok). Birleşimde eklenen tek
kod: hesap para birimi öğrenilince `_last_fx_rate` önbelleği temizlenir (yer tutucu 1.0 kur
"son bilinen kur" olarak kalmasın).

- `fix/trailing-stop-verify` canlıya geçmeden önce demo hesabında ölçüm ister (tablodaki satır).
  Ölçüm yapılmadan da güvenlidir (bot stopu asla gevşetmez), ama ilk takip güncellemelerinde
  "takip stopu gonderildi ama dogrulanamadi" uyarıları beklenir.
- Postgres kapalıyken yüklenirse: açılışta "KALICILIK HATASI" kritik alarmı ve **yeni giriş yok**;
  adım 3'te DB yazılabilir olunca ~60 sn içinde kendiliğinden kalkar ("depo blogu kalkti").
- Açılışta beklenen sıra: kilit alınır → kazanç takvimi yüklendi (ya da "takvim bilinmiyor"
  kritik) → hesap para birimi CHF → "DB okunamadi — N pozisyon sahiplenildi, kayit durumu
  bilinmiyor" → "Ruki basladi" → ilk tick: KALICILIK HATASI kritik, veri koruması kritik. Bunlar
  `--resume` gerektirmez; koşul düzelince kendiliğinden kalkar. `scripts/status.py` depo blokunu
  göstermez: girişlerin neden reddedildiğini `logs/ruki.log`'da red sebebinden oku.

## Tam paket denemesi v6: `deneme-yb-tum-v6` (23.12, senin kararın) — güncel paket

Dal ucu `76ee9f3`. İçerik: `deneme-yb-tum-v5` + `fix/order-cache-phantom` (`45ce6c2`, L098 hayalet giriş /
çift zarar kaydı) + `fix/ledger-truth` (`9fb5989`, doğru işlem defteri) + `fix/reentry-cooldown`
(`334acec`, L099 kapanış sonrası bekleme süresi) + birleştirme düzeltmesi (işlem kaydı hata verse de
bekleme süresi başlar). 4173 test geçti (gerçek veritabanından yalıtılmış), ruff ve mypy temiz.
Loki: birleştirmelerde kaybolan ya da geri gelen kod yok → **paket hazır, bir koşulla**: yüklemeden
önce aşağıdaki elle adımlar. `deneme-yb-tum-v5` artık geçersiz (bu üç dalı içermiyor).

**Yükleme sırası (bu makinenin 23.12 durumu için).** Durum: Postgres açık ve mumlar güncel, bot
duraklatılmış, `positions` tablosunda iki bayat açık satır (CASY, ESTC), `data/risk_state.json`
config'ten işaretsiz (özkaynak 2000), broker hesabı boş.

1. `launchctl unload ~/Library/LaunchAgents/com.ruki.trader.plist`
2. Kopyala (silme yok): `data/risk_state.json`; `positions` ve `trades` tablolarının `pg_dump` yedeği.
3. Capital.com'da hesabın boş olduğunu doğrula; bakiyeyi not et.
4. İki satırı kapat, silme: `UPDATE positions SET is_open=false WHERE is_open AND ticker IN ('CASY','ESTC');`
5. `data/risk_state.json`: `equity` ve `peak_equity`'yi gerçek değerlere getir ve `"requires_resume": true`
   ekle. **Tepe ≥ özkaynak olmalı** (yoksa dosya bozuk sayılır, config'teki 2000 kullanılır). Özkaynak
   tepenin %30 ya da daha fazla altındaysa kill switch ilk tick'te tetiklenir; tepeyi düşürmek geçmiş
   düşüşü unutturur, karar senin.
6. Paket kodunu çalışma kopyasına al (`git switch deneme-yb-tum-v6` ya da main'e birleştir), sonra
   `launchctl load ~/Library/LaunchAgents/com.ruki.trader.plist`.
7. Beklenen alarmlar: tek kritik `risk_state` ("onceki calismada BLOKLUYDU"), "Ruki basladi" bilgisi.
   `stored_vs_empty_broker` alarmı **olmamalı**. Koşullu: özkaynak sapması (broker bakiyesi dosyadakinden
   %2'den fazla farklıysa), bayat veri, kazanç takvimi.
8. `--resume`'u bot **açıldıktan sonra** ver (önceden verilen bloğu kaldırmaz). Girişler, botun devam
   isteğini okuduğu tick'te açılabilir; `risk_state.json` işaretsiz yeniden yazılır.

Hiçbir şey yapmadan yüklersen: `stored_vs_empty_broker` bloğu + kritik (CASY, ESTC) gelir; `--resume`
sonrası iki boş broker okuması ve temiz hesap kanıtıyla `data/startup_ack.json` yazılıp giriş açılır,
ama iki satır açık kalır (o hisselerde yeni pozisyon 14.09 açılış tarihini devralır) ve özkaynak 2000
kabul edilir.

Bilinen açıklar (paketi engellemez; hepsi ayrı iş):
- **L001 hâlâ açık:** broker bir kez "200 + boş pozisyon listesi" dönerse bot pozisyonları tahmini
  fiyatla kapanmış sayar; gerçek pozisyon "hayalet" olur (duraklatma + kritik, yalnız broker stopu korur),
  yeniden başlatmada sahiplenilip kapanınca özkaynağa ikinci kez yazılır. Eksik-okuma ertelemesi hiçbir
  pakette yok.
- Bekleme süresi hisse adına bağlı, araç koduna değil: tireli adlar (`ALB-PA` → `ALB`, `BF-B`, `BRK-B`)
  aynı aracı paylaşıp beklemeyi paylaşmaz; yanlış-araç eşlemesinin kendisi de ayrı bir hata.
- Emir dolmadan yeniden başlatılırsa geç dolum deftere beklenen değer 0 / skor = güven olarak yazılır.
- Veritabanı kapalıyken kapanan işlemin analizi kalıcı olarak kaybolur (satır sonradan aktarılır).
- "Vanished" yoluyla çözülen kapanış özgün gerekçesini korur (ör. kârlı takip stopu TIME görünür, 60 dk bekler).
- İşlem kaydı beklenmedik bir hata fırlatırsa pozisyon iki kez işlenebilir (gerçekçi tetikleyici bulunmadı).
- v5 bölümündeki bilinen açıklar aynen geçerli.

## Tam paket denemesi v5: `deneme-yb-tum-v5` (23.12; yerini v6 aldı)

Dal ucu `6306663`. İçerik: `deneme-yb-tum-v4` + `fix/vanished-no-guess` (`0c6c907`, L013) +
`fix/startup-fail-closed` (`79a2d8e`, L006/L031) + `fix/inflight-persist` (`06bd5e9`, L003) + iki
birleştirme düzeltmesi. 4052 test geçti (gerçek veritabanından yalıtılmış koşu), ruff ve mypy temiz.
Loki 2 tur: birleştirmelerde kaybolan kod yok → **paket hazır, bir koşulla** (aşağıdaki elle adımlar).
`deneme-yb-tum-v4` artık geçersiz: bu üç dalın son hallerini içermiyor.

Birleştirmede eklenen iki düzeltme (yalnız bu dalda): (1) açılışta hem broker hem veritabanı
okunamazsa, veritabanı düzelince giriş bloğu artık L006/L031 kontrolü bitmeden kalkmaz; red metni
`ACILIS KONTROLU BEKLIYOR`, 10 dakikada çözülmezse tek kritik. (2) Veritabanı iyileşince açık
pozisyonlar bilinen araç koduyla (`pos.epic`) yeniden kaydedilir.

**Bu makinede yüklemeden önce yapılacaklar (koşul).** 23.12 itibarıyla durum: Postgres açık, bot
duraklatılmış, `positions` tablosunda iki bayat `is_open=true` satırı var (CASY ve ESTC, ikisi de
2026-09-14 açılışlı; brokerda yoklar), `data/risk_state.json` config'ten işaretsiz (özkaynak 2000).
Hiçbir şey yapmadan yükleyip `--resume` verirsen: iki satır açık kalır, özkaynak 2000 kabul edilir ve
aynı hissede açılan yeni pozisyon eski satırı devralıp **2026-09-14 açılış tarihini** alır; sonraki
yeniden başlatmada süre çıkışı onu hemen kapatır. Doğru sıra:

1. `launchctl unload ~/Library/LaunchAgents/com.ruki.trader.plist`
2. Kopyala (silme yok): `data/risk_state.json` ve `positions` + `trades` tablolarının `pg_dump` yedeği.
3. Capital.com'da hesabın boş olduğunu doğrula; CASY ve ESTC'nin nasıl kapandığına ve bakiyeye bak.
4. İki satırı **kapat, silme**: `UPDATE positions SET is_open=false WHERE is_open AND ticker IN ('CASY','ESTC');`
5. `risk_state.json`'da `equity` ve `peak_equity`'yi gerçek değerlere getir (tepe ≥ özkaynak). Tepeyi
   düşürmek geçmiş düşüşü unutturur; karar senin. İstersen `"requires_resume": true` de ekle: açılışta
   blok koyar, ama doğru özkaynağı o hesaplamaz, yalnız bu elle düzeltme hesaplar.
6. Paket kodunu çalışma kopyasına al, `launchctl load ...`. Beklenen: duraklatma sürer,
   `stored_vs_empty_broker` alarmı **yok**, işareti eklediysen tek `risk_state` kritik alarmı.
7. Mum tazeliğini kontrol et (3. adım), sonra `--resume`.

Bilinen açıklar (paketi engellemez): bayat açık satırın yeni pozisyonca devralınması `main`'de de var
(`position_store` için ayrı düzeltme dalı gerekir; satırlar kapatılırsa tetiklenmez); yalnız işlem
sayımı okunamazken (yazma çalışıyor) L031 kontrolü bekler ama giriş açıktır; blok tutulurken yeni bir
veritabanı kesintisi ikinci bir alarm üretmez; beklemedeki ("vanished") pozisyon girişleri
`/pause` gerekçesiyle durdurur. Açılış sınaması yeniden başlatmada `positions` tablosuna
`__RUKI_PROBE__` adlı kapalı bir satır yazar (normal).

## Hazır bekleyen dallar (incelendi, main'e alınmadı)

| Dal | Ne yapar | Ne zaman |
|---|---|---|
| `fix/live-data-guards` | Veritabanı okunamazsa veya mumlar 3 seanstan eskiyse **tek kritik alarm** ve yeni giriş yok; açık pozisyonların stop yönetimi sürer. Bozuk (NaN/negatif) canlı fiyatta kapanışa düşer. | Bu yeniden başlatmadan **önce** almanı öneririm: 3. adımda bayat veriye karşı ikinci bir emniyet olur. |
| `fix/news-beta` | Haber puanlayıcı: "going concern" uyarısının **kaldırılması** artık iflas haberi sayılmıyor (önce -0.95 puan alıyordu). `rolling_beta` düzeltmesi (canlıda kullanılmıyor). | Bu yeniden başlatmayla birlikte alınabilir. |
| `fix/realized-cost-persist` | Gerçekleşen kayma/maliyet kayıtları hiç yazılmıyordu (`costs.trade_id` boş olamıyordu, hata yutuluyordu). Yeni veritabanı geçişi `b7d3e5a91c42` ile alan boş olabilir. Ayrıca: insider stratejisi gelecek tarihli dosyalamayı reddeder. | Postgres açıldıktan sonra, botu yeniden başlatmadan önce: `.venv/bin/alembic upgrade head`. Geçiş yapılmazsa hiçbir şey bozulmaz, sadece kayıt yine yazılmaz. |
| `fix/alpaca-update-stop` | Alpaca'da takip stopu güncellemesi hiç çalışmıyordu (yanlış parametre). Capital.com'u etkilemez. | İsteğe bağlı. |
| `fix/strategy-guards` | Strateji giriş korumaları: NaN haber skoru veya sırası sinyal üretmez; ATR çok büyükken stop/hedef ≤ 0 olacaksa strateji hata atmak yerine çekimser kalır; insider_cluster KRİZ'de sinyal üretmez (toplayıcı zaten sıfırlıyordu, canlı sonuç değişmez); NaN/sonsuz döviz kuru reddedilir; bozuk zaman damgası WS oturumunu düşürmez. Loki: MERGE. | Normal girdilerde davranış aynı. İsteğe bağlı ama önerilir. |
| `fix/pandas-pct-change` | pandas'ın kaldırılacak örtük `fill_method='pad'` varsayılanı, aynı sonucu veren açık yazımla değiştirildi (eşdeğerlik testle sabitlendi). pandas 3'e geçişte getiri hesaplarının sessizce değişmesini önler. Loki: MERGE. | Davranış aynı. Tek başına alınırsa `fix/live-data-guards` ile `quality.py`'de çakışır; paket dallarında çözüldü. |
| `fix/alerts-nan-guards` | Alarm defterinde tek bir bozuk (nesne olmayan) satır sonraki tüm alarmları, kill switch kritikleri dahil, kırabiliyordu; artık atlanıyor ve defter yeniden yazılırken okunamayan satırlar **silinmiyor**. Risk motoru sonlu olmayan (NaN/sonsuz) giriş fiyatı, kur, marj oranı veya özkaynakla asla ONAY vermez, operatöre uyarı gider. Kaydı kaybolmuş SHORT pozisyon ya da kâra taşınmış takip stoplu pozisyon artık açılışı çökertmez. Loki: MERGE (istenen düzeltmeler yapıldı). | Önerilir; yalnızca işlemi azaltabilir. |
| `fix/correlation-gate` | Korelasyon kapısını canlıya bağlar (yukarıdaki "Karar bekleyen" bölümü). Loki: MERGE. | **Senin kararın.** Yalnızca işlemi azaltır. |
| `fix/halt-spread-gates` | Risk motorunun iki ölü kapısını bağlar: aracı sembolü SUSPENDED/DELISTED/OFFLINE işaretlediyse giriş yok; canlı spread (ask−bid)/mid **%0.6'yı** (maliyet modelindeki tipik %0.2'nin 3 katı) aşarsa giriş yok. Bilinmeyen durumda kapı atlanır. Loki: MERGE. | **Senin kararın.** Normal spreadi %0.6'nın üstünde olan ince semboller her zaman veto edilir; önce `data/spreads.jsonl`'e bak. |
| `fix/closed-trade-lookback` | Kapanmış işlemin gerçek kâr/zararı artık son 7 günden aranıyor (önce yalnız son 10 dakika: kesinti/yeniden başlatma sonrası kapanışlar canlı fiyattan tahminle yazılıyordu). 429/5xx'te hemen tekrar denemez. Loki: MERGE (iki tur). | İki pakette de var. |
| `fix/fx-last-known` | Kur alınamazsa kâr/zarar artık sessizce 1.0 (USD=CHF) ile yazılmıyor: son bilinen kur kullanılıyor; hiç yoksa sayaç + tek kritik uyarı. Loki: MERGE. | İki pakette de var. |
| `fix/alerts-atomic` | Alarm defteri (`alerts.jsonl`) artık atomik yazılıyor: geçici dosya + fsync + `os.replace`; yazma yarıda kalırsa (ör. disk dolu) eski defter bayt bayt korunur, yazılamayan dosyanın izni korunur. Loki: MERGE. | İki pakette de var (22.12 sabah, disk boşaldıktan sonra doğrulandı). |
| `fix/killswitch-undecodable` | Kontrol dosyasında ikili çöp (geçersiz UTF-8) ya da aşırı derin JSON artık botu açılışta/her tick'te istisnayla düşürmüyor; diğer bozuk dosyalar gibi giriş bloğu (fail-safe). Loki: MERGE. | Paketlerde **yok** (22.12'de hazırlandı). Eklemek için: `git merge --no-ff fix/killswitch-undecodable`. |
| `fix/fx-sources` | Kur yedeği ölüydü (exchangerate.host artık anahtar istiyor, 401). Yerine ECB Data API (anahtarsız, resmi referans kuru, çapraz kur); birincil Frankfurter yeni alan adında. Kesintide aynı kur 5 dk yeniden sorulmaz (her aday ~50 sn beklemesin); bağlantı/okuma zaman aşımları ayrı. Loki: MERGE (iki tur). | Paketlerde **yok**. |
| `fix/single-instance-lock` | Aynı hesapla iki orkestratör (launchd + elle başlatılan) artık çalışamaz: açılışta `data/ruki.lock` üzerinde `flock`; tutuluyorsa kritik alarm, 5 dk bekleme (launchd yeniden başlatma fırtınası olmasın), çıkış `3`; kilit kullanılamazsa çıkış `4`. Kilit çökmede kernel tarafından bırakılır. Loki: koşullu onay, koşullar karşılandı. | Paketlerde **yok**. İlk geçişte eski süreç kilit almaz (adım 2). |
| `fix/stream-quote-staleness` | Ping/pong yanıtı artık fiyat akışını "canlı" göstermez (L096): akış sessizliği yalnız gerçek fiyatlarla ölçülür, bağlantı canlılığı ayrı tutulur; gelecek tarihli fiyat zaman damgası sessizliği sıfırlamaz. `fix/ws-keepalive` ile çakışmasız birleşir. Loki: MERGE ×2. | Paketlerde **yok**. Hafta sonu sonrası ilk canlı fiyata kadar giriş yok (STALE_DATA); bu beklenen davranış. |
| `fix/persist-failure-blocks` | Veritabanına yazılamazsa (pozisyon ya da işlem kaydı) artık **yeni girişler durur** (L057; önce yalnız uyarı loglanıyordu): kesinti başına tek kritik alarm, red mesajında sebep. Çıkış/stop etkilenmez, kill tetiklenmez. Yazılamayan işlem kayıtları `data/trade_spool.jsonl`'a yazılır ve DB dönünce tekrar oynatılır; DB 60 sn'de bir gerçek yazmayla denenir (bağlantı zaman aşımı 2 sn). DB kapalıyken açılışta pozisyonlar brokerdan sahiplenilir, DB okunabilince gerekçeleriyle yükseltilir. Loki: 4 tur, MERGE. | Paketlerde **yok**. **Postgres kapalıyken bu dal yüklenirse hiç yeni giriş açılmaz** (adım 3'te DB açılınca kendiliğinden kalkar). |
| `fix/earnings-calendar-failclosed` | Kazanç takvimi yüklenemez, yok, 60 saatten eski ya da 50 girdiden azsa **tüm yeni girişler** "takvim bilinmiyor" ile reddedilir ve tek kritik alarm gider (önce yalnız `log.warning`, karartma sessizce kapanıyordu). Çıkış/stop etkilenmez. `scripts/fetch_earnings_calendar.py` artık atomik yazar ve boş/çok küçük sonuçla var olan takvimin üstüne yazmaz (çıkış 1). Tek resmi olmayan kaynak (yfinance) sorunu sürer. | İlk geçişten **önce** `ls -l data/earnings_calendar.json`: dosya var ve 60 saatten yeni olmalı; yoksa bot hiç giriş açmaz. **"takvim bilinmiyor" alarmında:** `.venv/bin/python scripts/fetch_earnings_calendar.py` elle çalıştır (çıkış 0 olmalı), sonra `ls -l` ile tazeliği ve alarmın kalktığını (girişlerin açıldığını) kontrol et. |
| `fix/quote-future-ts` | Gelecek tarihli fiyat (zaman damgası şimdiden 5 sn'den ileri) artık "taze" sayılmaz (L097): giriş kapısı onu kullanılamaz görür; 10 dk'da bir "Mac saatini kontrol et" uyarısı loglanır. Çıkışlar etkilenmez. `fix/stream-quote-staleness` ile **birlikte** alınmalı (birbirini tamamlar; yalnız docs/test birleştirme çakışması var). Loki: MERGE ×2. | Paketlerde **yok**. Mac saati brokerdan 5 sn'den fazla geride kalırsa tüm girişler durur; logda o uyarıyı ara. |
| `fix/fx-unknown-not-one` | Hesap para birimi (CHF) brokerdan öğrenilene kadar canlı brokerda **yeni giriş yok** (L063): önce `get_account` hatası DEBUG'da yutuluyor ve USD enstrümanlar 1.0 kurla boyutlanabiliyordu. Hata artık uyarı (60 sn'de bir) ve 3 denemede ya da 5 dk'da tek kritik alarm. Çıkışlar etkilenmez. Açılıştan sonra ilk mutabakatta (≈ ilk tick) öğrenilir. Loki: MERGE. | Paketlerde **yok**. Kalan: açılış ile ilk mutabakat arasında kapanan kurtarılmış pozisyonun PnL'i 1.0 kurla yazılabilir; bu L064'ün (`fix/fx-last-known`) konusu, iki dal birlikte alınmalı. Birleştirme notu: `fix/fx-last-known` ile birlikte alınırsa `_refresh_account_currency` içinde `self.fx` yeniden kurulurken `_last_fx_rate` önbelleği temizlenmeli (aksi halde yer tutucu 1.0 "son bilinen kur" olarak kalabilir). |
| `fix/trailing-stop-verify` | Takip stopu PUT'u artık bilinen hedefi (`profitLevel`) taşır; PUT sonrası `GET /positions/{dealId}` ile stop/hedef doğrulanır (L049). Üç durum: onaylı / doğrulanamadı (yerel stop yalnız sıkılaşır, asla gevşemez) / reddedildi ya da brokerda farklı (yerel stop brokerla eşitlenir). Pozisyon başına bastırılmış kritik alarm (ilk olay, sonra 6 saatte bir). Pozisyon kapatılmaz, sıkı yeniden deneme yok. Loki: ilk sürüm MERGE DEĞİL, düzeltildi, yeniden inceleme bekliyor. | **Canlıya almadan önce SEN demo hesapta ölç (API şekli ölçülmedi):** (1) `GET /positions/{dealId}` ham yanıt şeklini kaydet (`{position:{...}}` mi, çıplak mı; `stopLevel`/`profitLevel` adları); (2) yalnız `stopLevel` içeren PUT hedefi (`profitLevel`) korur mu; PUT yanıtındaki `dealReference` ve `/confirms/{ref}` durumu; (3) yazma-sonrası-okuma gecikmesi (PUT hemen sonrası GET eski stopu gösteriyor mu, kaç sn); (4) hedefi elle değiştirince/kaldırınca davranış; (5) stop yuvarlaması: hisse, 5 $ altı hisse, endeks (kaç ondalık); (6) PUT'ta geçersiz `profitLevel` gönderilince yanıt kodu; (7) 5 açık pozisyonla istek hızı, 429 yok mu; **(Loki ek):** (8) ağ arızası sırasında PUT gönder, sonra gerçek stopu oku (uygulandı mı?); (9) yazma-sonrası-okuma gecikmesini 0,2 / 1 / 3 sn'de 20'şer kez ölç (1 sn'lik yeniden okuma yeterli mi); (10) Capital arayüzünde stopu elle sıkılaştır, sonra bir bot döngüsü bekle (bot gevşetmemeli, yerel stop brokerla eşitlenmeli); (11) 10 $ altı hissede stop hassasiyeti (kaç ondalık, tolerans 0,005 yeterli mi); **(Loki tur 4):** (12) brokerın uygulamadığı bir PUT oluştur; logda stop tabanı ile broker stopunu izle, trailing'in devam ettiğini doğrula ve ne kadar sürdüğünü not et; (13) PUT'tan görünür stopa kadar gecikmeyi GET ile 0,2 / 1 / 5 / 30 / 90 sn'de 20'şer tekrar ölç (hepsi < 5 sn ise geç uygulanma durumu kuramsaldır); (14) 5 pozisyonla 1 saat boyunca "aday stop tabaninin gerisinde" debug satırlarını PUT sayısıyla karşılaştır; not: `execution.reconcile_interval_seconds` gönderim tabanının sona erme süresini etkiler (iki ardışık gevşek gözlem gerekir). |
| `fix/killstate-write-loud` | L029: kill durumu diske yazılamazsa artık sessiz değil: kesinti başına bir kritik alarm ("KILL DISKE YAZILMADI"), `/status`'ta uyarı satırı, bot her tick yeniden yazmayı dener. Bot dosyayı önce okur; senin `control.py` ile yazdığın kill/reset hiçbir zaman eski bellek durumuyla ezilmez, "kapalı" asla "devrede" dosyanın üstüne yazılmaz. Bozuk dosya yedeklenemiyorsa üzerine yazılmaz (giriş engeli sürer). Loki 3 tur → MERGE. | Paketle birlikte alınabilir; `fix/killswitch-undecodable` ile çakışmasız birleşir. Not: başarısız bir reset yazımından sonra dosya hâlâ "devrede" diyorsa bot kill'i yeniden kurar (emir iptali/kapama tekrarlanır) — `--reset`'i yeniden çalıştır. |
| `fix/stream-unknown-msg` | L046 (WS kısmı): tanınmayan/çözülemeyen WebSocket mesajları artık sessizce yutulmuyor: sayaç `ws_unknown_messages`, hedef başına ilk örnek (gizli anahtarlar maskelenmiş, 200 karakter), dakikada >5 ise en fazla 10 dk'da bir uyarı; abonelik onayında ERROR durumu hemen uyarılır. Bozuk/derin iç içe mesaj artık bağlantıyı düşürmez. Alım-satım kararı değişmez. Loki 3 tur → MERGE. | Paketle birlikte alınabilir. `fix/quote-future-ts` ile yalnız kontrol listesi belgesinde elle çözülecek çakışma var. REST `positions` şeması (L001) açık. |
| `fix/equity-drift-alarm` | L034 (yalnız gözlem): açılıştan sonraki ilk tick ve sonra saatte bir, botun gerçekleşmiş özkaynağı ile Capital.com hesabının `balance` değeri (açık pozisyon kâr/zararı hariç) karşılaştırılır; fark %2'yi aşarsa bir kritik alarm (`equity_drift`), sonra 24 saatte bir veya fark 2 puan daha büyürse tekrar. **Hiçbir şeyi düzeltmez**, boyut/risk değişmez. Yalnız Capital.com (Alpaca `balance`=nakit olduğu için kapalı). Son mutabakat temiz ve ≤90 sn değilse ya da son 20 sn'de dolum olduysa atlanır (atlamalar yalnız debug log — sessiz log "fark yok" demek değildir). Loki 2 tur → MERGE. | Paketle alınabilir. **İlk açılışta büyük olasılıkla alarm verir:** başlangıç özkaynağı config'teki `initial_equity_usd` (2000) — gerçek demo bakiyesi ~2000 CHF değilse fark gerçektir; ya kabul et ya da (senin kararın) config'i gerçek bakiyeye çek. Swap/komisyon yerelde yok, fark zamanla büyür ve alarm 24 saatte bir tekrarlar. Demo'da bir kez doğrula: açık pozisyonla `balance` gerçekten kâr/zararı içermiyor mu. `fix/fx-unknown-not-one`'dan sonra birleştir (reconciliation.py yan yana çakışma). |
| `fix/inflight-lost-confirm` | L004: uçuştaki emrin kilidi artık tek bir "broker'da hiçbir şey yok" okumasıyla kalkmaz; ≥60 sn arayla 3 ardışık boş okuma gerekir (~3 dk; okuma hatası sayılmaz). Kalkan emir "kayıp" listesine girer (bellekte, 24 sa). Sonradan beliren hayalet pozisyon **yalnız broker'ın onayladığı gerçek dealId eşleşirse** sahiplenilir; boyutla asla. Doğrulanamayan aday için kritik ipucu: "olasi kayip emir … dogrulanamadi, elle kontrol et". Kilit sırasında dolum: kimlik biliniyorsa yalnız o deal; bilinmiyorsa yalnız tek ve aynı yönlü pozisyon, birden fazlaysa kilit tutulur + kritik "dogrulanamayan dolum adayi". Loki 3 tur → MERGE. | Paketle alınabilir. "dogrulanamayan dolum adayi" alarmında kilit kendiliğinden kalkmaz: broker'daki pozisyonları elle kontrol et. Hesap aynı yöndeki emri mevcut pozisyonla birleştiriyorsa (hedging kapalı) elle açtığın pozisyon da bot'un pozisyonuyla birlikte sahiplenilebilir — hesap ayarını kontrol et. `fix/trailing-stop-verify` ve `yb-duzeltmeler` ile `src/orchestrator.py`'de yan yana çakışma (ikisini de koru). |
| `fix/startup-fail-closed` | L006 + L031: açılışta yeni girişi kapatan üç blok (kill/kapama yok, çıkışlar ve stoplar sürer): (1) veritabanında açık kayıt var ama broker listesi boş → kritik, tickerlar listelenir; (2) açılışta broker okunamadı → kritik, ilk başarılı okumada (pozisyonlar sahiplenildikten sonra) kendiliğinden kalkar; (3) `data/risk_state.json` yok/bozuk ama defterde işlem var → kritik; özkaynak/tepe config'ten gelir. Red sebebi "ACILIS FAIL-CLOSED …" olarak görünür. **23.12 eki (dal ucu `79a2d8e`, 3553 passed):** veritabanı okunamazken (1) ve (3) ertelenir, 60 sn'de bir yeniden denenir; bu sürede risk dosyası atlanmaz, `"provisional": true` işaretiyle yazılır (sayaçlar yeniden başlatmada korunur, kontrol yine çalışır; işlem sayısı 0 çıkınca ya da `--resume` ile işaret kalkar). (3) bloğu artık dosyaya `"requires_resume": true` olarak yazılır ve yeniden başlatmada da sürer; **yalnız `--resume` kaldırır**. Okunamayan (izin/disk hatası) dosyanın üzerine hiç yazılmaz; bozuk dosya önce bayt bayt doğrulanan bir kopyaya alınır. Mock çalıştırma işareti kaldırmaz. Loki 7 tur → MERGE. | **`--resume` anlamı değişir:** (3) için `--resume` mevcut (config tabanlı) özkaynak/tepeyi kalıcı durum olarak yazar — yalnız config özkaynağı doğruysa çalıştır. (1) için `--resume` bloğu hemen kaldırmaz: bot ~15 sn içinde iki boş broker okuması + hesap kontrolü yapar (açık emir yok, bakiye/özkaynak >0 ve eşit, kullanılan marj ~0); temizse kayıt setini `data/startup_ack.json`'a yazar (kritik bildirim, 30 gün geçerli) ve girişi açar; sonraki açılışlarda aynı set bloklamaz. Reddedilirse sebep red metninde ("onay reddedildi: … — yeni --resume gerekir"). Kayıtlar asla kapatılmaz. **Demo'da bir kez doğrula:** pozisyonsuz hesapta Capital `deposit` (kullanılan marj) 0 mı — değilse onay her seferinde reddedilir. Veritabanı okunamazken (1) çalışmaz; o kısım `fix/persist-failure-blocks` ile birlikte anlam kazanır (önce o birleştirilmeli). `fix/persist-failure-blocks` ve `deneme-yb-tum-v3` ile `src/orchestrator.py` (1) ve `src/risk/killswitch.py` (3) yan yana çakışma: ikisini de koru, `is_paused`'ta terimleri OR'la. **Bu makinede yüklemeden önce (23.12):** `data/risk_state.json` 23.12 08:44'te config'ten, işaretsiz oluştu; bu dal onu gerçek geçmiş sayar ve (3) kontrolü hiç çalışmaz. Kontrolün çalışmasını istiyorsan sıra şu: `launchctl unload ~/Library/LaunchAgents/com.ruki.trader.plist` (yalnız süreci öldürmek yetmez: launchd 30 sn içinde yeniden başlatır ve `main`'deki kod işareti tanımadığı için ilk yazışta siler) → dosyayı kopyala (silme/taşıma yok) → içine `"requires_resume": true` ekle → bu dalı içeren kodu çalışma kopyasına al → `launchctl load ~/Library/LaunchAgents/com.ruki.trader.plist` → özkaynak/tepeyi broker ile karşılaştır, gerekiyorsa bot yine `unload` edilmişken düzelt → `--resume`. Eski kod işareti ilk yazışta siler; eski koda dönüş bloğu da kaldırır. Bilinen açıklar: dosya okunamazken gerçekleşen K/Z kaydedilmez (yeniden başlatmadan önce broker özkaynağına bak); bot çalışırken dosyayı elle düzeltme, üzerine yazılır (önce durdur); mock çalıştırmalar aynı dosya yolunu kullanır. |
| `fix/vanished-no-guess` | L013: kapatma brokerdan 404 ("zaten yok") alırsa bot artık **tahmini fiyatla kapanış yazmaz**. Pozisyon "beklemede" tutulur (defter/özkaynak değişmez, süre çıkışı/takip stopu atlar, aynı tickera yeni giriş kapalı); her 30 sn brokere sorulur: listede yeniden varsa kapatma ~15 dk sonra tekrar denenir; yoksa broker geçmişindeki **gerçek** kapanış fiyatıyla yazılır (7 günlük pencere; `fix/closed-trade-lookback` bu dala birleştirildi). 30 dk içinde fiyat gelmezse tek kritik; liste açık deyip kapatma 3 kez 404 alırsa tek kritik "elle kontrol". Loki 2 tur → MERGE. | Paketle alınabilir; `fix/closed-trade-lookback` ayrıca alınmasına gerek yok (içinde). Bilinen açıklar: mutabakatın MISSING yolu (beklemede olmayan pozisyon) hâlâ tahminle kapatır; beklemedeki pozisyonu bırakmak için komut yok; yeniden başlatma beklemeyi unutur (eski DB satırını `fix/startup-fail-closed` L006 kontrolü yakalar). Bekleme sürerken mutabakat her dakika uyumsuzluk bildirir ve girişler duraklatılır. Logda "TRADE satiri var" uyarısı görürsen o kapanışın fiyatını elle kontrol et. `fix/trailing-stop-verify` ile `constants.py`, paketle `orchestrator.py` yan yana çakışma (ikisini de koru). |
| `fix/inflight-persist` | L003: emir brokere **gönderilmeden önce** kaydı `data/inflight.json`'a yazılır; yazılamazsa emir gönderilmez (kritik). Yeniden başlatmada kayıtlar yaşına bakılmadan kilit olarak geri gelir ve aynı giriş ikinci kez gönderilmez; kilidi yalnız broker okumaları çözer. Dosya bozuksa kopyalanır (silinmez), tüm yeni girişler ilk sağlam broker okumasına kadar kapalı kalır; açılırken brokerdeki her bekleyen emir için kilit kurulur (long/short doğru yer tutucu; kurulamazsa da kilit kalır, döngü çökmez). Yer tutucu kilitten gelen dolum, brokerda stop/hedef yoksa **sahiplenilmez**: tek kritik "stopsuz gec dolum, elle kontrol" + duraklatma. Aynı hissede ikinci dolum ya da aynı araca farklı adla giriş (ör. `ALB` / `ALB-PA`) engellenir. Dal ucu `06bd5e9`, 3547 passed. Loki 4 tur → MERGE. | `fix/inflight-lost-confirm` (L004) bu dalın içinde; ayrıca alınmasına gerek yok. L003 "kısmen" kalır: Capital.com'un kendi çift-emir koruması (emir referansı) hâlâ kullanılmıyor, önce demoda denenmeli. Yalnız sahte broker ile doğrulandı. Bilinen küçük açıklar (hepsi aynı ön ekli iki araç, ör. `ABC.US` / `ABC.L`, gerektirir): böyle tutulan pozisyonun fiyat akışı yanlış araca bağlanabilir; yeniden başlatmada ikisinden biri atlanıp "hayalet" olur ve bot duraklar; kodsuz bekleyen emir alarmı, alarm dosyası okunamıyorsa gönderilemez. Botun kendi emirleri `/workingorders`'ta görünmez; bozuk dosya sonrası kilitler yalnız elle girilmiş bekleyen emirleri kapsar. `deneme-yb-tum-v4` bu dalı **içermiyor**. |
| `fix/ledger-truth` | İşlem defteri doğru yazılır (botun kendi işlemlerinden öğrenmesinin ön koşulu): (1) kapanış analizi artık **kendi satırına** yazılır — önce kayıt, sonra tam o satır; "aynı hissenin son işlemi" yedeği kaldırıldı, var olan analizin üzerine yazılmaz (canlı veride ESTC ve BURL'de analiz bir önceki işleme damgalanmıştı); (2) broker stop/hedef dolumları **gerçek** kapanış fiyatıyla STOP / TARGET olarak ayrılır, tahmini fiyatta RECONCILE kalır; (3) beklenen değer (dolan miktara ölçekli) ve birleşme skoru gerçek değerleriyle kaydedilir; bozuk sayı (NaN/None) işlem satırını kaybettirmez. Dal ucu `9fb5989`, 3524 passed. Loki 2 tur → MERGE. | Eski 7 satır düzeltilmedi (eski kapanışlar RECONCILE kalır; öğrenme karışık veri görür). `deneme-yb-tum-v5` ile `trade_store.py` ve `reconciliation.py` çakışır: v5'in `cols` sözlüğüne bu dalın alanları elle taşınmalı (`placeholder_adopted` de korunmalı), sonra testler yeniden koşulmalı. Bilinen açıklar: stop/hedef toleransı gerçek dolumlarla ayarlanmadı; tahmini maliyet dolan miktara ölçeklenmiyor; karar anındaki 65 özelliğin tamamı hâlâ saklanmıyor; pozisyon kaydındaki NaN Postgres'te satırı kaybettirebilir (ayrı dal gerekir). Hayalet yeniden girişi bu dal düzeltmez (`fix/order-cache-phantom`). |
| `fix/order-cache-phantom` | L098: "hayalet" yeniden giriş. Bir pozisyon açılıp aynı tarama penceresinde (5 dk'ya kadar) kapanınca, bot aynı adayı yeniden değerlendirirken emir göndermeden eski emrin dolmuş sonucunu "yeni dolum" sayıyordu: brokerda olmayan pozisyon açılmış görünüyor, GIRIS bildirimi gidiyor, mutabakat onu yeniden kapatıp **aynı zararı özkaynaktan ikinci kez düşüyordu** (`main`'de yeniden üretildi). Artık dolmuş bir emrin önbellek sonucu geri dönmez: emir yok, pozisyon yok, bildirim/sayaç yok. Ayrıca dolumdan sonraki koruma doğrulaması ağ hatası verse de dolan emir kaybolmaz. Dal ucu `45ce6c2`, 3476 passed. Loki 2 tur → MERGE. | `fix/inflight-persist` ve `deneme-yb-tum-v5` ile `order_manager.py` (iki `__init__` satırını da koru) ve `docs/dersler.yaml` (iki kaydı da koru) çakışır; `fix/quote-future-ts` ile birleşince kontrol listesi başlığı 98 olmalı. `deneme-yb-tum-v5` bu dalı **içermiyor**. Bilinen açıklar (ayrı dallar): aynı pencerede aynı hisseye yeniden giriş artık reddedilir, ama boyut lot yuvarlamasıyla değişirse gerçek yeni emir gider — stop sonrası bekleme süresini `fix/reentry-cooldown` getirir; broker bir kez "200 + boş liste" dönerse yanlış kapanış yazılır ve bu dal `main`'in kazara toparlamasını kaldırır (çaresi eksik-okuma erteleme; **hiçbir pakette yok**: `fix/missing-debounce` DO NOT MERGE aldı, tasarım `docs/TASARIM_EKSIK_POZISYON.md`); aynı işlem özkaynağa iki kez yazılabilir; koruma doğrulanamadığında yalnız log yazılır, alarm yok (gerçekten eksik stopu sonraki mutabakat ~60 sn içinde yakalayıp kapatır). |
| `fix/reentry-cooldown` | L099: kapanıştan sonra **bekleme süresi**. Bir hissede pozisyon kapanınca o hisseye yeni giriş engellenir (yön ve strateji fark etmez): zararlı / sıfır / bilinmeyen sonuçlu ya da stop kapanışta 24 saat, diğer kapanışlarda 60 dakika. Red gerekçesi: `<hisse> icin bekleme suresi: stop sonrasi, N dk kaldi`. Durum `data/cooldowns.json`'da tutulur, yeniden başlatmada korunur. Yalnız yeni girişi kısıtlar; çıkışlara, stop yönetimine ve gerçek broker pozisyonunun sahiplenilmesine dokunmaz. Kanıt: 14.09'da ESTC'ye ve BURL'e aynı gün ikişer kez girilmiş. Dal ucu `334acec`, 3512 passed. Loki 2 tur → MERGE. | **`fix/order-cache-phantom` ile birlikte yükle** (onsuz bekleme süresi önbellekteki dolumun yeniden oynatılmasını yalnız geciktirir). Süreler şemada varsayılan: `risk.cooldown_after_loss_minutes` 1440, `risk.cooldown_after_exit_minutes` 60; 0 yalnız YENİ beklemeleri kapatır, var olanları silmez. Bir beklemeyi elle kaldırmak: botu `launchctl unload` ile durdur → `data/cooldowns.json`'u kopyala → ilgili kaydı çıkar → `launchctl load`. `--resume` beklemeleri silmez. Bilinen açıklar: bot kapalıyken stop olan pozisyon bekleme almaz; 60 sn'lik uçuş penceresinde dolup stop olan emir bekleme almaz; backtest beklemeyi uygulamaz (canlı ≠ backtest); bekleyen hisse için sinyal sürdükçe her tick bir INFO red satırı yazılır. v5/v6 ile `engine.py`, `orchestrator.py`, `dersler.yaml` çakışır: bekleme kapısı KILLSWITCH, açılış blokları, PAUSED ve INVALID_INPUT'tan sonra durmalı. |
| `fix/reconcile-tolerance` | Mutabakat okuma hatası (5xx/zaman aşımı): 1. ve 2. ardışık hatada yalnızca yeni girişler durur ve tek uyarı gider; 3. ardışık hatada (60 sn aralıkla yaklaşık 2 dk) kill switch eskisi gibi devreye girer. Kill temizliği artık bir kapatma hata verince diğerlerini atlamıyor. Operatör duraklatması ve kill asla otomatik kalkmaz. Zaman aşımı ve bağlantı hataları da aynı yoldan geçer; operatörün `--resume`'u okuma hatası sürerken girişleri açmaz. Loki: MERGE (iki tur). | **Senin kararın** (güvenlik tetiğini gevşetir). Paketin üstüne ayrıca: `git merge --no-ff fix/reconcile-tolerance`. Güncel paketlerle çakışmasız; testler 3410 / 3435 geçti (22.12, ws-keepalive eklenmiş güncel paketlerle). |
| `fix/ws-keepalive` | WebSocket'e 25 sn'de bir ping: boş bağlantının 60 sn'de kopmasını önler. **22.12 düzeltmesi:** dal adı yanlışlıkla bir doküman commit'ini gösteriyordu; asıl düzeltme (`d35019f`, `248f87f`) paketlerde **yoktu**. Dal ileri alındı (fast-forward, hiçbir şey silinmedi) ve iki pakete birleştirildi. Loki: MERGE. | İki pakette de var. Başarı ölçütü: boşta `WS koptu` satırları kesilmeli. |

Bekleyen dallar `main` üzerine iki hazır pakette birleştirildi. İkisi de ayrı ayrı doğrulandı
(ruff ve mypy temiz, `python -m src.orchestrator --help` çalışıyor):

| Paket dalı | İçerik | Test |
|---|---|---|
| `yb-duzeltmeler` | Yalnızca düzeltmeler: live-data-guards, news-beta, realized-cost-persist, ws-keepalive, alpaca-update-stop, strategy-guards, pandas-pct-change, alerts-nan-guards, alerts-atomic. **Önerilen.** | 3400 geçti, 2 bilinçli açık beklenen hata (korelasyon, takvim saat dilimi) |
| `yb-kapilar` | `yb-duzeltmeler` + `fix/correlation-gate` + `fix/halt-spread-gates` (kapılar istenirse) | 3425 geçti, 1 bilinçli açık beklenen hata |

Birleştirme **çakışmasız değildi**: `src/data/quality.py` (live-data-guards ↔ pandas-pct-change),
`src/orchestrator.py` ve `tests/test_orchestrator_characterization.py` (correlation ↔ halt-spread)
elle çözüldü; bu çözümler ve inceleme sonrası yapılan ek değişiklikler ayrıca Loki'ye incelettirildi. Bulunan iki sorun (alarm defterinde eşzamanlı okuyucu, uyarı tekrarı) düzeltildi ve paketlere girdi. Dalları tek tek
almak bu çakışmalara yeniden girer; paket dalını kullan. Eski `restart-batch` dalı silinmedi, kodu
`yb-kapilar` ile aynıdır.

Almak için (bot `--pause` ile duraklatıldıktan sonra, yeniden başlatmadan hemen önce):

```bash
git status                       # çalışma ağacı temiz olmalı (data/ dışında)
git merge --no-ff yb-duzeltmeler # ya da kapılar isteniyorsa: yb-kapilar
.venv/bin/python -m pytest -m "not network" -q
```

## Karar bekleyen: korelasyon kapısı canlıda hiç çalışmıyor

`config/demo.yaml`'da `max_correlation_for_new` bilinçli olarak 0.95'ten 0.70'e
indirildi ("krizde korelasyon 1'e gider"). Ama orkestratör `risk.evaluate()`'e
korelasyon verisini hiç geçmiyor (`src/orchestrator.py` ~1069), risk motoru da
veri yoksa kapıyı sessizce atlıyor (`src/risk/engine.py` ~313). Sonuç: hem
korelasyon kapısı hem korelasyon cezalı efektif kaldıraç tavanı bugüne kadar
**hiç uygulanmadı**. Backtest'te de aynı durum var (`src/backtest/engine.py` ~344),
yani geçmiş backtest sonuçları da bu kapı olmadan üretildi.

Bağlamak yalnızca işlem sayısını **azaltabilir** (daha fazla veto), riski artırmaz.
Ama canlı davranışı değiştirir: 0.70 eşiğiyle aynı sektörden ikinci bir pozisyon
sıkça engellenebilir. Bunun için `fix/correlation-gate` dalı hazır (Loki iki tur inceledi, ikincisinde MERGE).
Alıp almamak senin kararın; almazsan bugünkü davranış sürer. Dalın yaptıkları:

- Açık pozisyon varken her aday için son 60 günlük getiri korelasyonu hesaplanır
  (tick başına tek sorgu, 120 günle sınırlı). Bugünün yarım çubuğu kullanılmaz.
- **Yön dikkate alınır:** LONG pozisyona yüksek korelasyonlu SHORT aday bir hedge'dir
  ve veto edilmez. Aynı yönde 0.70 üstü veto edilir (`CORRELATION`).
- Korelasyon hiç hesaplanamazsa (ör. Postgres kapalı) aday reddedilir; kod ayrı:
  `CORRELATION_UNAVAILABLE`. Tick başına tek uyarı yazılır, alarm yağmuru olmaz.
- Yüklenemeyen tek bir pozisyon tüm işlemleri kilitlemez: hesaplanabilen çiftler
  kontrol edilir, eksikler uyarı olarak loglanır.
- Korelasyon cezalı efektif kaldıraç tavanı da devreye girer.
- Backtest varsayılanı değişmez (`BacktestConfig.require_correlations=False`), yani
  eski backtest sonuçları karşılaştırılabilir kalır.

## 1. Önce duraklat (eski kod bunu okumaz; yeni kod ilk tick'ten itibaren uyar)

```bash
.venv/bin/python scripts/control.py --pause
.venv/bin/python -m json.tool data/control_state.json   # operator_paused: true
```

## 2. Yeniden başlat (yeni koda geçiş)

```bash
launchctl kickstart -k gui/$(id -u)/com.ruki.trader
pgrep -fl "src.orchestrator"   # TEK satır görmelisin
tail -f logs/ruki.log
```

`fix/single-instance-lock` pakete eklendiyse bile **ilk geçişte** ona güvenme: çalışan
eski kod (`8c33f6e`) kilit almaz, yeni süreç kilidi alır ve ikisi birden işlem yapabilir.
`kickstart -k` eskisini öldürür; `pgrep` ile tek süreç kaldığını doğrula.
Yeniden başlatma sırasında elle mock/deneme çalıştırma yapma: kilit dosyası ortaktır;
o an kilidi tutan deneme süreci canlı botun açılmasını engeller (kritik alarm + 5 dk bekleme).

Açılışta şunları görmelisin:

- `Ruki basladi — ortam demo, broker capital_com, ozkaynak ...`.
  İlk açılışta değer 2000.00 CHF'tir: defter hâlâ config'ten başlar, broker
  bakiyesinden değil. Bu bilinen ve açık bir konudur.
- `kaldirac merdiveninin ... basamaklari ulasilamaz` uyarısı (0.45 ve 0.60
  basamakları). Bilgi amaçlıdır; davranış değişmez.
- Açık pozisyon varsa `Yeniden baslatma: N pozisyon sahiplenildi`.
- Duraklatma geçerli: yeni giriş yok.

## 3. Veritabanını aç ve doldur (bot duraklatılmışken)

```bash
open -a Docker                      # Docker Desktop açılana kadar bekle
docker compose up -d postgres       # repo kökünde
docker ps --format '{{.Names}} {{.Status}}'   # ruki-postgres ... (healthy)
.venv/bin/python scripts/daily_maintenance.py # eksik mumları doldurur; saatler sürebilir
```

Mum tazeliğini kontrol et. Son günlük mum, son işlem gününe ait olmalı:

```bash
docker exec ruki-postgres psql -U ruki -d ruki -c \
  "select max(ts) from candles where timeframe='1d';"
```

`logs/ruki.log`'da taramalar artık `-> 0 aday` yerine sıfırdan büyük aday
göstermeli. Göstermiyorsa **devam ettirme**.

## 4. Devam ettir

```bash
.venv/bin/python scripts/control.py --resume
```

## 5. İlk tick'ten sonra (1–2 dk)

```bash
ls -la data/control_state.json data/risk_state.json   # risk_state.json oluşmuş olmalı; control_state.json yalnız duraklatma/kill olayında yazılır
.venv/bin/python -m json.tool data/control_state.json  # engaged: false beklenir
.venv/bin/python -m json.tool data/risk_state.json     # equity/peak makul olmalı
.venv/bin/python scripts/status.py --alerts
.venv/bin/python scripts/status.py   # "KONTROL VE RISK DURUMU" bölümü: kill switch, duraklatma, özkaynak/tepe
```

Bir dosya oluşmadıysa ya da okunamıyorsa bot yeni girişleri engeller ve bir
kritik alarm yazar. Pozisyonları **kapatmaz**. Durumu `status.py --alerts` gösterir.

## 6. İlk mutabakat: `upl` para birimi (açık pozisyon varsa)

Capital.com dokümanları pozisyondaki `upl` alanının hangi para biriminde
olduğunu **belirtmiyor** (2026-12-21'de kontrol edildi). Kod bunun hesap para
birimi (CHF) olduğunu varsayar. Bir USD pozisyonu için kontrol et:

```
beklenen_USD = (güncel_fiyat − giriş) × adet × yön
beklenen_CHF = beklenen_USD × USDCHF
```

Platformdaki "K/Z" değeri hangisine eşitse `upl` odur. **USD çıkarsa** risk
kapıları açık zararı yaklaşık %15 büyük görür. Bu güvenli yönde bir hatadır,
yine de bana bildir.

## 7. İlk gerçek kapanış

Kod, kapanış onayını yalnızca `dealStatus` değeri `ACCEPTED` veya `DELETED`
ise `FILLED` sayar. Capital.com dokümanları bu değerleri listelemiyor. Başka
bir yanıtta (boş, durumsuz, tanınmayan) sonuç `PENDING` olur ve pozisyon
`get_positions` ile doğrulanır. Yani bilinmeyen yanıt güvenli tarafa düşer.
Kontrol: ilk kapanışta `ruki.log`'da çift kayıt ya da "hayalet kapanış" yok.

## 8. Kullanım değişiklikleri (yeniden başlatmadan sonra geçerli)

| Komut | Etki |
|---|---|
| `scripts/control.py --killswitch` | Bir tick içinde her şeyi kapatır; kalıcıdır, çökmede silinmez |
| `scripts/control.py --pause` / `--resume` | Yeni girişleri durdurur / açar |
| `scripts/control.py --reset "not"` | Kill switch'i kaldırır (not zorunlu) |
| `scripts/control.py --reset "not" --rebase-peak` | Drawdown kill'inden çıkış: tepe = mevcut özkaynak, tek seferlik |
| `scripts/control.py --flatten` | Değişmedi; doğrudan brokerda kapatır |

Bu dosyayı okuduğun an bot hâlâ eski koddaysa `--killswitch` **hiçbir şey
yapmaz**; acil durumda `--flatten` kullan.

---

## İzleyici (watchdog) — isteğe bağlı, senin kararın

`scripts/watchdog_check.py` (`main`'de, 22.12) bottan **bağımsız** çalışır: kalp atışı
5 dk'dan eskiyse (ya da dosya yoksa) kritik "NABIZ YOK" alarmı ve macOS bildirimi; 30 dk'dan
eski onaysız kritik alarm varsa yeniden bildirim. Brokera ve bota dokunmaz. Mac uykudan
uyanınca ilk turda alarm vermez; eski görünen kalp atışına alarmdan önce 30 sn sonra bir
kez daha bakar. Kurulmadı. Kurmak için LaunchAgent (LaunchDaemon değil: bildirim GUI ister),
`StartInterval` 300, `WorkingDirectory` = ana `Ruki` klasörü (çalışma kopyası değil):

```bash
.venv/bin/python scripts/watchdog_check.py   # elle bir kez dene: "saglikli ..." görmelisin
```

Bilinen sınırlar: alarm bot ile aynı `alerts.jsonl`'a yazılır (bağımsız kanal değil, L062
kısmen); bildirim yalnız bu Mac'te. Elle 15 dk'dan seyrek çalıştırma: uyanma sanılır.

Disk: proje ve veri diskinde 5 GB'tan az boş yer → bildirim; 2 GB'tan az → kritik
"DISK DOLUYOR" + bildirim; veri klasörü yoksa (SSD takılı değil) ya da disk okunamazsa →
"DISK OKUNAMADI". Çıkış kodu `3` (kalp atışı `1` ve onaysız kritik `2` önce gelir).
Disk tamamen doluysa izleyicinin kendi durum dosyası da yazılamaz: bildirim 30 dk yerine
her turda (5 dk) gelir ve alarm satırı da yazılamayabilir; asıl kanal macOS bildirimidir.
Kritik disk alarmı panoda `scripts/alerts.py --ack` ile onaylanana kadar görünür; işlem
yapmayı engellemez. Bu yalnız izleyici tarafıdır: botun kendisinde disk eşiği kapısı
(L056) hâlâ yok.

## Geri dönüş (bir şey ters giderse)

```bash
launchctl unload ~/Library/LaunchAgents/com.ruki.trader.plist
git switch -c geri-donus-8c33f6e 8c33f6e   # main silinmez; yalnız çalışma kopyası eski koda döner
launchctl load ~/Library/LaunchAgents/com.ruki.trader.plist
```

Bilmen gerekenler:

- Eski kod `data/control_state.json` ve `data/risk_state.json` dosyalarını
  **okumaz**. Dosyalar diskte kalır, zarar vermez.
- **Kill switch tetikliyken geri dönersen, eski kod onu görmez ve işlem yapar.**
  Önce pozisyonları `--flatten` ile kapat ya da botu kapalı tut.
- Tekrar `main`'e geçtiğinde (`git switch main`) yeni kod bu dosyaları yeniden
  okur: eski tepe değeri ve kill durumu geri gelir. Temiz başlamak istersen
  dosyaları silme, yeniden adlandır (`mv data/risk_state.json data/risk_state.json.eski`).

---

## Bilinen ve henüz çözülmemiş

- **WebSocket akışı her ~90 saniyede kopuyor** (Eylül'den beri, günde ~950
  kopma, `logs/ruki.log`'da `WS koptu: ... no close frame`). Bağlantı 0–1
  abonelikle açıkken sunucu ~60 sn sonra düşürüyor; 40 abonelikte (sürekli veri
  akarken) bağlantı saatlerce dayanıyor. Kod uygulama seviyesinde 5 dakikada
  bir ping atıyor; sunucu buna ulaşmadan kesiyor. Açık pozisyonun fiyat akışı
  her döngüde ~30 sn boşta kalıyor. Önerilen düzeltme (ping'i ~30 sn'ye
  indirmek) canlı yol değişikliğidir; `fix/ws-keepalive` dalında hazır ve incelendi,
  bu yeniden başlatma doğrulandıktan **sonra** ayrı bir yeniden başlatmayla
  yüklenecek. Başarı ölçütü: 0–1 abonelikli boş bir dönemde (ör. hafta sonu)
  `WS koptu` satırları 90 sn'de bir gelmemeli. Veritabanı açılınca abonelik
  sayısı artacağından toplam sayıdaki düşüş tek başına kanıt değildir.
- `logs/ruki.log` döndürülmüyor (~100 MB ve büyüyor).
- **Pozisyon yaşam döngüsü (Loki hata avı, 2026-12-22), henüz düzeltilmedi:**
  - Aracı 200 ile boş/eksik pozisyon listesi dönerse tüm yerel pozisyonlar "kapandı"
    sayılır ve tahmini fiyatla (ara fiyat ya da giriş) deftere yazılır; pozisyonlar
    aracıda açık kalır. Deneme dalı `fix/missing-debounce` Loki'den **DO NOT MERGE** aldı
    (çok pozisyonda çıkışsız kilitlenme, zaman çıkışı korumayı atlıyor). Tasarım kararı
    gerekiyor; alınmayacak. Yeni tasarım önerisi: `docs/TASARIM_EKSIK_POZISYON.md`.
    **Dikkat:** aracı boş liste dönerken `--flatten` hiçbir şey kapatamaz. `main`'de (22.12)
    artık bu "yapıldı" diye loglanmıyor: liste bir kez daha okunur, yine boşsa çıkış `3` ve
    "pozisyon görünmedi" uyarısı. Böyle bir durumda Capital arayüzünden elle kontrol et.
  - Bot kapalıyken aracıda kapanan pozisyonlar yeniden başlatmada deftere yazılmıyor;
    yerel özkaynak aracı bakiyesiyle hiç eşitlenmiyor.
  - Hayalet pozisyon (geç dolan emir, tarama listesinden çıkmış sembol) otomatik
    sahiplenilmiyor; mutabakat her dakika duraklatır, pozisyon yönetilmez.
  - `/flatten` gerçek dolum fiyatını atıp tahmini fiyat yazıyor; aracıda kapanan
    pozisyonda çıkış sebebi "time" olarak yanlış etiketlenebiliyor; köprü (bracket)
    çıkışlarında finansman maliyeti iki kez düşülüyor olabilir (aşağıya bkz.).
  - Köprü çıkışlarında finansman iki kez düşülüyor olabilir. Düzeltme (`fix/ledger-fx-financing`
    B kısmı) Loki'den **DO NOT MERGE** aldı: Capital'in gecelik swap'ı TRADE tutarına mı katıyor,
    ayrı SWAP satırı mı yazıyor, ölçülmedi. Önce en az 2 gece tutulmuş bir pozisyonun
    `/history/transactions` kayıtlarına bakılmalı.
  - Takip stopu güncellemesi aracıda doğrulanmıyor (PUT gövdesinde `profitLevel` yok;
    Capital dokümanı eksik alanın korunup korunmadığını söylemiyor).
- Fiyatı çözülemeyen dolumda işlem kaydı kaymayı 0 gösterir.
- **Disk dolması denetimi (Loki, 2026-12-22; Mac diski o gece 237 MB'a düştü):**
  - Çalışan `8c33f6e` kill/duraklatma durumunu hiç dosyaya yazmıyor. `control.py --pause` /
    `--killswitch` çalışan bota ulaşmaz; yeniden başlatma kill'i sıfırlar. Yeni kodda bu
    çözüldü (`854804d` ve sonrası); bu, yeniden başlatmanın bir gerekçesi daha.
  - Yeni kodda kontrol dosyası atomik yazılıyor. Ama yazma hatası yalnız loglanır: kill bellekte
    kalır, diskte kaybolabilir. Dosya hiç yoksa "temiz" sayılır.
  - ~~`control.py` geçici bir okuma hatasını bozuk dosya sayıp yedeksiz üzerine yazar~~
    **`main`'de düzeltildi (22.12, Loki MERGE ×2):** okunamayan dosyada yalnız `--killswitch`
    çalışır; bozuk dosyada `--pause`/`--resume` reddedilir (çıkış `4`), `--killswitch`/`--reset`
    önce birebir yedek alır. Bu yalnız operatör aracını etkiler, çalışan botu değil.
  - `risk_state.json` yoksa özkaynak, tepe ve zarar sayaçları config'ten başlar ve uyarı gitmez
    (bozuksa kritik uyarı gider).
  - `alerts.jsonl` her tekrar eden uyarıda yerinde kesilip yeniden yazılıyor. Disk dolarsa
    onaylanmamış kritik uyarılar kaybolabilir. `fix/alerts-atomic` bu yüzden bekliyordu; disk
    nedeniyle o gece yapılamadı.
  - Kazanç takvimi okunamazsa kazanç öncesi koruma o gün sessizce kapanır (yazıcısı atomik değil).
  - Postgres'te `load_open` hatada `{}` döner; açılışta "kayıt yok" ile "veritabanı yok" ayrılamaz.
