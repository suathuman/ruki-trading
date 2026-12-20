"""Pozisyon deal id'si — mutabakatin DOGRU kimligi karsilastirmasi.

YAKALANAN GERCEK HATA (2026-09-09 19:12, canli demo):
  Capital.com onay yanitinda IKI ayri kimlik var:

      confirm["dealId"]           -> EMRIN kimligi
      confirm["affectedDeals"][i] -> POZISYONUN kimligi

  `GET /positions` ikincisini bildirir; biz birincisini kaydediyorduk:

      yerel  : 00000000-61b1-2160-0490-edf2000c819e
      broker : 00000000-61b1-2163-0490-edf2000c819e

  Sonuc: mutabakat AYNI pozisyonu her turda hem "ghost_position" hem
  "missing_position" olarak raporladi. Sistem saglikliyken surekli
  kritik alarm uretmek, mutabakatin en kotu bozulma bicimidir —
  operator gercek uyusmazligi ayirt edemez hale gelir ve alarmlar
  kisa surede gormezden gelinen bir gurultuye doner.
"""

from __future__ import annotations

from src.execution.capital_com import _position_deal_id


def test_prefers_the_opened_affected_deal():
    """POZISYONUN kimligi secilmeli, emrin degil."""
    confirm = {
        "dealId": "ORDER-2160",
        "affectedDeals": [{"dealId": "POSITION-2163", "status": "OPENED"}],
    }
    assert _position_deal_id(confirm) == "POSITION-2163"


def test_opened_wins_over_other_statuses():
    """Birden fazla etkilenen islem varsa ACILAN secilir."""
    confirm = {
        "dealId": "ORDER-1",
        "affectedDeals": [
            {"dealId": "CLOSED-1", "status": "FULLY_CLOSED"},
            {"dealId": "OPENED-1", "status": "OPENED"},
        ],
    }
    assert _position_deal_id(confirm) == "OPENED-1"


def test_falls_back_to_order_deal_id_when_no_affected_deals():
    """Alan yoksa eski davranis surer — geriye donuk uyumlu."""
    assert _position_deal_id({"dealId": "ORDER-9"}) == "ORDER-9"


def test_falls_back_when_affected_deals_is_empty_or_malformed():
    assert _position_deal_id({"dealId": "ORDER-9", "affectedDeals": []}) == "ORDER-9"
    assert _position_deal_id({"dealId": "ORDER-9", "affectedDeals": ["bozuk"]}) == "ORDER-9"


def test_returns_none_when_nothing_is_known():
    """Kimlik yoksa UYDURULMAZ — cagiran dealReference'a duser."""
    assert _position_deal_id({}) is None
