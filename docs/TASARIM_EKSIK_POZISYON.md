# Tasarım önerisi: aracıda "kaybolan" pozisyonlar (karar bekliyor)

Durum: **öneri** (2026-12-22). Kod yazılmadı. İlk deneme (`fix/missing-debounce`, b14ef11)
Loki'den DO NOT MERGE aldı; bu belge o incelemedeki altı sorunu kapatmak için yazıldı.
Önce `fix/closed-trade-lookback` birleşmeli: aşağıdaki her kural 7 günlük geçmiş penceresine dayanır.

## Sorun

`get_positions` 200 yanıtı boş ya da `positions` anahtarı eksik gelirse `[]` döner
(`src/execution/capital_com.py` ~604). Mutabakat her yerel pozisyonu MISSING sayar ve yerelde,
tahmini fiyatla kapatır. Oysa pozisyonlar aracıda açık kalır. Ayrıca:

- Zaman çıkışı ve `_flatten` aracıdan 404 alınca pozisyonu yine tahmini fiyatla kapatır, korumayı
  atlar (`src/backtest/paper_engine.py` ~420-452).
- Takip stopu ölü işlemler için PUT göndermeye devam eder.
- Yeniden başlatmada liste boşsa açık kayıtlar sessizce kalır (`src/orchestrator.py` ~1229).
- **Operatör tuzağı:** liste boşken `control.py --flatten` "pozisyon yok" deyip çıkar, ama
  "flatten yapıldı" diye loglanır (`scripts/emergency_flatten.py` ~77-80, `scripts/control.py` ~239).

## Şüpheli tur

Bir tur şu iki durumdan biri varsa şüphelidir:

- (a) Aracı listesi boş ama yerelde en az bir pozisyon var.
- (b) Kendi kapanış kaydı olmayan iki ya da daha fazla işlem bu turda yok.

Kapanış kaydı olan işlemler (b)'de sayılmaz ve diğerlerinin kilidini açmaz.

(a) durumunda bir kez hesap bilgisi okunur:

- **LISTE_YALAN:** kullanılan marjin > 0. Liste yanlış, hiçbir şey deftere yazılmaz.
- **DUZ_TUTARLI:** marjin tam 0.
- Marjin okunamazsa LISTE_YALAN sayılır.

## İşlem başına durum makinesi

Yeni bir `src/execution/missing_tracker.py` dosyası. Orkestratör sahiplenir; saat dışarıdan verilir.

| Durum | Olay | Sonuç |
|---|---|---|
| AÇIK | listede yok / kapatma denemesi bulamadı | BEKLEMEDE (ilk görülme = şimdi, sakin = 0) |
| BEKLEMEDE | listede yeniden var | AÇIK |
| BEKLEMEDE | `get_closed_trade` kayıt döndü | aracının gerçekleşen fiyatıyla yaz, sebep `broker` |
| BEKLEMEDE | şüpheli olmayan tur, kayıt yok | sakin += 1; 15 dk **ve** ≥10 tur → ara/giriş fiyatıyla yaz, sebep `recon_est` |
| BEKLEMEDE | şüpheli tur | sakin = 0 |
| BEKLEMEDE | 60 dk **ve** ≥30 tur boyunca DUZ_TUTARLI | `recon_est` ile yaz, sonra kill |
| BEKLEMEDE | 60 dk LISTE_YALAN ya da bilinmiyor | YÜKSELTİLDİ: kill, deftere bir şey yazılmaz |
| YÜKSELTİLDİ | listede yeniden var / kayıt geldi | AÇIK / `broker` ile yaz |

- `recon_est` defterde ayrı bir çıkış sebebidir (yeni `ExitReason`). Kalibrasyona girmez.
- Her yol ya bir defter kaydıyla ya da operatörün elindeki kalıcı bir kill durumuyla biter.
  Çıkışsız kilitlenme olmaz.

## Çıkış, flatten ve takip stopu

`close_position`'a yalnız canlıda kullanılan bir `on_vanished` kancası eklenir. Pozisyon BEKLEMEDE
olur ve hiçbir şey yazılmaz. `_close_expired_positions`, `_maintain_trailing_stops` ve `_flatten`
BEKLEMEDE olan işlemleri atlar. Backtest davranışı değişmez.

## Uyarılar (yalnız durum değişince)

Mutabakat kritik uyarısı yalnız tutarsızlık kümesi değişince gider; bugünkü gibi dakikada bir değil.

- **A, şüpheli tur:** İşlem kimliklerini verir ve "deftere bir şey yazılmadı, girişler kapalı,
  `--flatten` çalıştırma (boş liste görür, bir şey yapmaz), Capital arayüzünde doğru hesapta kontrol et"
  der.
- **B, kaçış ya da yükseltme:** Ne yapıldığını ve kill'in devrede olduğunu söyler.
- **C, `recon_est` ile yazılmış bir işlem geri döndü:** "defter satırı yanlış, elle düzelt" der.

## Operatör adımları (yeni komut gerekmez)

1. `scripts/control.py --pause`
2. İşlemleri aracı arayüzünde kontrol et.
3. İşlemler aracıda açıksa liste yanlıştır: bir şey yapma. Liste düzelince BEKLEMEDE kendiliğinden
   kalkar. Sonra `--reset "liste düzeldi"` ve `--resume` çalıştır.
4. İşlemler aracıda kapalıysa kapanış kaydını ya da 60 dakikalık kaçışı bekle. `recon_est`
   satırlarını aracının kâr/zararıyla karşılaştır, sonra `--reset` ve `--resume` çalıştır.

## Yeniden başlatma

Erken dönüş kaldırılır. `load_open` yön, büyüklük, giriş ve stop alanlarını da döner. Aracı
listesinde olmayan açık kayıtlar BEKLEMEDE olarak geri yüklenir. Sayaçlar sıfırdan başlar; bu yalnız
yazmayı geciktirir.

## Testler

16 senaryo (Plan ajanının listesi):

- boş liste + 3 pozisyon
- kısmi kanıt
- tek pozisyon, marjin > 0 / = 0
- şüpheli turdan sonra sakin sayacı
- yeniden görünme
- zaman çıkışı 404
- takip stopu PUT'u yok
- `_flatten` mesajı
- tur başına tek geçmiş çağrısı
- yeniden başlatma
- `recon_est` sonrası hayalet
- enum eşlemesi
- gerçekleşmemiş kâr/zararın korunması
- backtest aynı

## Kalan riskler

- `used_margin` alanının anlamı ölçülmedi. Yanlış alt hesap marjini 0 gösterip ayırt ediciyi
  yanıltabilir.
- Kaçıştaki kill, liste tam o anda düzelirse tasfiye eder.
- Sürekli yeniden başlatma, kaçışı geciktirir.
- 15 dakikayı aşan geçmiş gecikmesi, şüpheli olmayan bir işlemi `recon_est` olarak yazar.
- Ayrıca `get_positions`'ı eksik anahtarda hata verecek şekilde sıkılaştırmak yalnız
  `fix/reconcile-tolerance` ile birlikte güvenlidir. Tek başına tek hata kill'i tetikler.

## Karar

Bu tasarım canlı yolun beş dosyasına dokunur ve kill davranışını değiştirir. Uygulanıp uygulanmayacağı
senin kararın. Uygulanırsa ayrı bir `fix/` dalında, test-önce yazılır ve Loki incelemesinden geçer.
