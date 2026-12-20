"""Capital.com oturum ve hiz siniri testleri (Bolum 14.1, Bolum 24).

  "Capital.com session/ping/rate-limit yonetimi 24 saat kesintisiz test
   edildi."

Gercek 24 saatlik test anahtar geldiginde kosulur; bu dosya MANTIGI
dogrular: oturum yenileme esikleri, rate limiter araliklari, WS
abonelik limiti ve ping kadansi.
"""

from __future__ import annotations

import time
from datetime import timedelta

import pytest

from src.config.schema import Environment
from src.execution.capital_com import (
    SESSION_TTL,
    CapitalSession,
    SubscriptionManager,
    WebSocketKeepAlive,
)
from src.execution.rate_limit import CapitalRateLimits, SlidingWindowLimiter, TokenBucket
from tests.conftest import MID_SESSION


# --- Oturum yasam dongusu -------------------------------------------------


def _session() -> CapitalSession:
    return CapitalSession("CST", "TOKEN", MID_SESSION, MID_SESSION)


def test_oturum_proaktif_yenilenir():
    """10 dk hareketsizlik limiti; 2 dk once yenilenir (reaktif DEGIL).

    Oturumun dustugunu emir gonderirken ogrenmek, emri kaybetmektir.
    """
    s = _session()
    assert not s.needs_refresh(MID_SESSION + timedelta(minutes=7))
    assert s.needs_refresh(MID_SESSION + timedelta(minutes=8, seconds=1))
    assert not s.is_expired(MID_SESSION + timedelta(minutes=9))
    assert s.is_expired(MID_SESSION + timedelta(minutes=11))


def test_yenileme_esigi_ttl_den_once():
    """Yenileme esigi HER ZAMAN suresi dolmadan once gelmeli."""
    s = _session()
    refresh_at = None
    for minutes in range(1, 15):
        ts = MID_SESSION + timedelta(minutes=minutes)
        if s.needs_refresh(ts):
            refresh_at = minutes
            break
    assert refresh_at is not None
    assert refresh_at < SESSION_TTL.total_seconds() / 60


def test_touch_oturum_omrunu_uzatir():
    s = _session()
    s.last_used_at = MID_SESSION + timedelta(minutes=9)
    assert not s.needs_refresh(MID_SESSION + timedelta(minutes=10))


def test_oturum_basliklari():
    headers = _session().headers()
    assert headers["CST"] == "CST"
    assert headers["X-SECURITY-TOKEN"] == "TOKEN"


# --- Hiz sinirlari (Bolum 14.1 tablosu) ----------------------------------


def test_token_bucket_arayi_korur():
    """10 istek/saniye = istekler arasi >= 0.1 sn."""
    bucket = TokenBucket(10.0)
    slept: list[float] = []
    clock = {"t": 0.0}

    def fake_sleep(seconds: float) -> None:
        slept.append(seconds)
        clock["t"] += seconds

    def fake_clock() -> float:
        return clock["t"]

    for _ in range(5):
        bucket.acquire(sleeper=fake_sleep, clock=fake_clock)
    assert all(s == pytest.approx(0.1, abs=1e-9) for s in slept)
    assert len(slept) == 4  # ilki beklemez


def test_session_gate_saniyede_bir():
    """POST /session 1/saniye — paylasimli bootstrap kapisi."""
    limits = CapitalRateLimits.default(is_demo=True)
    slept: list[float] = []
    clock = {"t": 0.0}
    limits.session_gate.acquire(sleeper=lambda s: (slept.append(s), clock.__setitem__("t", clock["t"] + s)), clock=lambda: clock["t"])
    limits.session_gate.acquire(sleeper=lambda s: (slept.append(s), clock.__setitem__("t", clock["t"] + s)), clock=lambda: clock["t"])
    assert slept and slept[-1] == pytest.approx(1.0)


def test_demo_saatlik_pozisyon_limiti():
    """Demo'da saatte 1000 pozisyon POST (Bolum 14.1)."""
    limiter = SlidingWindowLimiter(max_events=3, window_seconds=3600)
    assert all(limiter.try_acquire() for _ in range(3))
    assert not limiter.try_acquire(), "limit asildiginda True donuyor"
    assert limiter.remaining() == 0


def test_saatlik_limit_pencere_kayinca_serbest():
    limiter = SlidingWindowLimiter(max_events=2, window_seconds=10)
    t = {"v": 0.0}
    clock = lambda: t["v"]  # noqa: E731
    assert limiter.try_acquire(clock)
    assert limiter.try_acquire(clock)
    assert not limiter.try_acquire(clock)
    t["v"] = 11.0
    assert limiter.try_acquire(clock), "pencere kaydi ama limit acilmadi"


def test_rate_limiter_thread_safe():
    """Tarayici ve emir yoneticisi ayni surecte paralel kosar."""
    import threading

    bucket = TokenBucket(1000.0)
    errors: list[Exception] = []

    def worker():
        try:
            for _ in range(20):
                bucket.acquire()
        except Exception as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    start = time.monotonic()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    # 80 istek / 1000 hz -> en az ~0.079 sn
    assert time.monotonic() - start >= 0.07


# --- WebSocket (Bolum 7.1, 14.1) -----------------------------------------


def test_ws_40_enstruman_sert_limiti():
    manager = SubscriptionManager()
    to_add, _ = manager.reconcile([f"EPIC{i}" for i in range(100)])
    assert len(manager.subscribed) == 40
    assert len(to_add) == 40


def test_ws_limit_asilamaz():
    with pytest.raises(ValueError, match="sert limiti"):
        SubscriptionManager(max_subscriptions=50)


def test_acik_pozisyon_listeden_dusmez():
    """Bolum 7.1: 'Acik pozisyonu olan semboller listeden ASLA dusmez.'"""
    manager = SubscriptionManager()
    manager.pin("AAPL")
    manager.reconcile([f"OTHER{i}" for i in range(100)])
    assert "AAPL" in manager.subscribed

    manager.unpin("AAPL")
    manager.reconcile([f"OTHER{i}" for i in range(100)])
    assert "AAPL" not in manager.subscribed


def test_abonelik_farki_dogru_hesaplanir():
    manager = SubscriptionManager(max_subscriptions=3)
    to_add, to_remove = manager.reconcile(["A", "B", "C"])
    assert set(to_add) == {"A", "B", "C"} and not to_remove

    to_add, to_remove = manager.reconcile(["B", "C", "D"])
    assert to_add == ["D"] and to_remove == ["A"]


def test_ping_kadansi_limitin_yarisi():
    """WS oturumu 10 dk; ping 5 dk'da bir (tek kacan ping dusurmemeli)."""
    keepalive = WebSocketKeepAlive()
    assert keepalive.due(MID_SESSION), "ilk ping hemen atilmali"
    keepalive.mark(MID_SESSION)
    assert not keepalive.due(MID_SESSION + timedelta(minutes=4))
    assert keepalive.due(MID_SESSION + timedelta(minutes=5, seconds=1))
    assert keepalive.interval.total_seconds() * 2 <= 600


# --- Host guvenligi ------------------------------------------------------


def test_epic_eslesmesi_muhafazakar():
    """Yanlis epic = yanlis enstrumanda pozisyon."""
    from src.execution.capital_com import CapitalComBroker

    broker = CapitalComBroker(Environment.DEMO, "k", "i", "p")
    markets = [
        {"epic": "AAPLUS", "instrumentType": "SHARES", "instrumentName": "Apple", "marketStatus": "TRADEABLE"},
        {"epic": "AAPL", "instrumentType": "SHARES", "instrumentName": "Apple Inc", "marketStatus": "TRADEABLE"},
    ]
    info = broker._match_market("AAPL", markets)
    assert info is not None and info.epic == "AAPL"

    # Hisse olmayan enstruman secilmez.
    assert broker._match_market("AAPL", [
        {"epic": "AAPL", "instrumentType": "OPT", "marketStatus": "TRADEABLE"}
    ]) is None

    # ASKIYA ALINMIS enstruman: eslesir ama islem gorebilir DEGIL.
    #
    # Onceden bu durumda None donuyordu; degistirildi cunku esleme ile
    # islem gorebilirlik AYRI sorulardir. Epic'i bilmek, o enstrumanla
    # islem yapabilmekten bagimsizdir (mutabakat, kapatma, raporlama
    # icin epic yine gerekir).
    suspended = broker._match_market("AAPL", [
        {"epic": "AAPL", "instrumentType": "SHARES", "marketStatus": "SUSPENDED"}
    ])
    assert suspended is not None
    assert suspended.is_tradable is False


def _broker():
    from src.execution.capital_com import CapitalComBroker

    return CapitalComBroker(Environment.DEMO, "k", "i", "p")


def test_kapali_piyasa_enstrumani_DISKALIFIYE_ETMEZ():
    """CLOSED durumu kalici islem gorebilirligi etkilemez.

    GERCEK HATA: ilk surumde kapali piyasa eslemeyi reddediyordu ve
    sistem hafta sonu hicbir sembolu cozemiyordu ("AAPL icin CFD
    bulunamadi" — oysa AAPL oradaydi).

    Daha sinsi ikinci sonuc: `is_tradable` ONBELLEKLENIYOR. Hafta sonu
    kurulan bir harita tum sembolleri "islem goremez" kaydeder,
    pazartesi onbellekten okunur ve sistem hicbir emir vermez. Kimse
    de "neden islem yok" sorusunun cevabini burada aramaz.
    """
    info = _broker()._match_market("AAPL", [
        {"epic": "AAPL", "instrumentType": "SHARES", "marketStatus": "CLOSED"}
    ])
    assert info is not None
    assert info.is_tradable is True, "kapali piyasa enstrumani diskalifiye etmemeli"
    assert info.is_open_now is False, "ama su an acik da degil"


def test_esleme_ile_anlik_durum_ayri_alanlarda():
    broker = _broker()
    """Kalici ozellik ile anlik durum karistirilmamali."""
    trading = broker._match_market("AAPL", [
        {"epic": "AAPL", "instrumentType": "SHARES", "marketStatus": "TRADEABLE"}
    ])
    assert trading.is_tradable is True and trading.is_open_now is True

    closed = broker._match_market("AAPL", [
        {"epic": "AAPL", "instrumentType": "SHARES", "marketStatus": "CLOSED"}
    ])
    assert closed.is_tradable is True and closed.is_open_now is False

    suspended = broker._match_market("AAPL", [
        {"epic": "AAPL", "instrumentType": "SHARES", "marketStatus": "SUSPENDED"}
    ])
    assert suspended.is_tradable is False and suspended.is_open_now is False


class TestSessionErrorDiagnostics:
    """Oturum hatalari TANI EDILEBILIR olmali.

    Ham hata kodu ne yapilacagini soylemez ve en sik iki sebep
    birbirine hic benzemez. Yanlis tesise bakmak saatler kaybettirir.
    """

    def _response(self, status: int, body: str):
        class Resp:
            status_code = status
            text = body

        return Resp()

    def test_invalid_api_key_explains_demo_live_split(self):
        """invalid.api.key -> demo/canli ayrimini anlatmali.

        Capital.com'da demo ve canli AYRI sunucular; canli baglaminda
        uretilen anahtar demo'da gecersizdir. Kullanici bunu bilmeden
        anahtari tekrar tekrar uretir ve hep ayni hatayi alir.
        """
        from src.execution.capital_com import _session_error

        text = _session_error(
            self._response(401, '{"errorCode":"error.invalid.api.key"}'),
            "https://demo-api-capital.backend-capital.com",
        )
        assert "DEMO" in text
        assert "DEMO hesabina gectikten SONRA" in text
        assert "setup_keys" in text

    def test_invalid_details_points_at_custom_password(self):
        """invalid.details -> custom password karisikligini isaret etmeli."""
        from src.execution.capital_com import _session_error

        text = _session_error(
            self._response(401, '{"errorCode":"error.invalid.details"}'),
            "https://demo-api-capital.backend-capital.com",
        )
        assert "CUSTOM PASSWORD" in text
        assert "hesap sifresi" in text

    def test_two_causes_give_different_guidance(self):
        """Iki hata AYNI metni vermemeli.

        Ayni oneriyi vermek, tani yapmamakla ayni sey.
        """
        from src.execution.capital_com import _session_error

        key_error = _session_error(
            self._response(401, '{"errorCode":"error.invalid.api.key"}'),
            "https://demo-api-capital.backend-capital.com",
        )
        detail_error = _session_error(
            self._response(401, '{"errorCode":"error.invalid.details"}'),
            "https://demo-api-capital.backend-capital.com",
        )
        assert key_error != detail_error

    def test_environment_named_from_host(self):
        """Hangi sunucuya gidildigi mesajda YAZMALI."""
        from src.execution.capital_com import _session_error

        live = _session_error(
            self._response(401, "{}"), "https://api-capital.backend-capital.com"
        )
        demo = _session_error(
            self._response(401, "{}"), "https://demo-api-capital.backend-capital.com"
        )
        assert "(CANLI)" in live
        assert "(DEMO)" in demo

    def test_rate_limit_mentions_session_gate(self):
        from src.execution.capital_com import _session_error

        text = _session_error(self._response(429, "too many"), "https://demo-api-capital.backend-capital.com")
        assert "Hiz limiti" in text
