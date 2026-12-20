"""Kapanmis islemlerin KALICI defteri — ogrenmenin tek girdisi.

NEDEN VAR (yakalanan kusur, 2026-09-11):
  `PaperEngine.close_position` kapanan her islem icin eksiksiz bir
  `TradeRecord` uretiyor ve onu `state.closed` listesine ekliyordu.
  O liste SURECIN BELLEGINDE yasiyor. Hicbir yere yazilmiyordu.

  Sonucu: `trades` tablosu bombostu. Bugun DELL kapandi, kaydi uretildi
  ve ilk yeniden baslatmada yok oldu.

  Bunun bedeli PnL raporu degil, OGRENMEDIR. `src/reflect/` katmaninin
  tamami kapanmis islemleri okur:

      taksonomi (A-E)      — hangi hatayi yaptik
      alfa ayristirma      — kazancin ne kadari bizim
      oruntu kumeleme      — kayiplar nerede yogunlasiyor
      karsi-olgusal analiz — ne farkli olsaydi

  Dordu de sifir islemle calisamaz. Yani sistem "ogrenmiyor" degildi,
  OGRENECEK VERISI YOKTU — ve bu, kodun hicbir yerinde hata vermiyordu.

  Bolum 17.1'in "gerekce ONCE yazilir ki sonra denetlenebilsin" kurali
  da ancak kalici bir defterle anlam kazanir: bellekte duran bir
  gerekce, denetlenmeden once siliniyordu.

TASARIM:
  `PositionStore` ile ayni sozlesme — HATA YUTULUR ve loglanir.
  Defteri yazamamak, islemi geri almak icin sebep degildir: pozisyon
  brokerde zaten kapandi. Burada patlayip ana donguyu dusurmek, tek bir
  DB hiccup'ini islem sistemi arizasina cevirirdi.

  `deal_reference` UNIQUE'tir ve idempotency saglar: ayni islem iki kez
  yazilmaya calisilirsa ikincisi sessizce atlanir.
"""

from __future__ import annotations

import logging

from sqlalchemy import select

from src.core.types import Direction
from src.db.models import Direction as DBDirection
from src.db.models import ExitReason, Trade
from src.db.session import session_scope

log = logging.getLogger(__name__)


# TradeRecord.exit_reason serbest metin; DB enum'u sinirli. Esleme
# burada TEK YERDE yapilir ki iki taraf ayrisirsa fark gorunur olsun.
_EXIT_REASONS = {
    "stop": ExitReason.STOP,
    # Takip stopu DA bir stoptur; DB enum'unda ayri bir TRAIL yok ve
    # uydurmak yerine dogru ustkategoriye yaziliyor.
    "trail": ExitReason.STOP,
    "target": ExitReason.TARGET,
    "time": ExitReason.TIME,
    "manual": ExitReason.MANUAL,
    # Mutabakatin "brokerda yok, bracket dolmus" kapanisi TAM OLARAK
    # RECONCILE'dir.
    "broker": ExitReason.RECONCILE,
    "reconcile": ExitReason.RECONCILE,
    "kill": ExitReason.KILLSWITCH,
    "killswitch": ExitReason.KILLSWITCH,
}


def _exit_reason(raw: str):  # noqa: ANN202
    """Metni DB enum'una cevirir; bilinmeyen deger None kalir.

    None yazmak, YANLIS bir kategori yazmaktan iyidir: reflect cikis
    sebebine gore siniflandirma yapiyor ve uydurma bir sebep, uydurma
    bir ders uretir.
    """
    reason = _EXIT_REASONS.get((raw or "").lower())
    if reason is None:
        log.warning("bilinmeyen cikis sebebi %r — DB'ye None yazildi", raw)
    return reason


class TradeStore:
    """`trades` tablosuna kapanmis islem yazar."""

    def __init__(self, environment: str = "demo") -> None:
        self.environment = environment

    def save(self, position, record, equity_at_open: float, leverage_used: float,
             drawdown_at_open: float = 0.0, chf_rate_close: float | None = None) -> bool:  # noqa: ANN001
        """Kapanmis islemi yazar. Basarisizlik YUTULUR, loglanir.

        Returns:
            Yazildi mi (idempotency nedeniyle atlandiysa False).
        """
        signal = position.signal
        ref = position.broker_deal_id or f"local-{signal.ticker}-{position.entry_ts.isoformat()}"

        try:
            with session_scope() as session:
                var = session.scalar(select(Trade).where(Trade.deal_reference == ref))
                if var is not None:
                    # IDEMPOTENCY: ayni islem iki kez yazilmaz. Mutabakat
                    # ve sure cikisi ayni pozisyonu yaris halinde
                    # kapatabilir; ikinci yazim sessizce atlanir.
                    log.debug("%s islemi zaten defterde (ref %s)", signal.ticker, ref)
                    return False

                decision = getattr(position, "risk_decision", None)
                size_info = getattr(decision, "size", None) if decision else None

                session.add(Trade(
                    deal_reference=ref,
                    broker_deal_id=position.broker_deal_id,
                    timestamp_open=position.entry_ts,
                    timestamp_close=record.closed_at,
                    ticker=signal.ticker,
                    sector=position.sector,
                    direction=DBDirection(signal.direction.value),
                    entry_price=position.entry_price,
                    size=position.size,
                    stop=position.stop,
                    target=position.target,

                    # --- EX-ANTE GEREKCE (Bolum 17.1) ---
                    # Bunlar NOT NULL'dur ve olmasi gereken budur:
                    # gerekcesiz bir islem denetlenemez, denetlenemeyen
                    # bir islemden ders cikmaz.
                    neden_calismali=signal.rationale.neden_calismali,
                    neden_yanilmis_olurum=signal.rationale.neden_yanilmis_olurum,
                    beklenen_deger_usd=float(getattr(decision, "expected_value_usd", 0.0) or 0.0),
                    tahmini_maliyet_usd=float(position.entry_cost or 0.0),
                    guven_skoru=float(signal.confidence),

                    triggering_strategies=[signal.strategy],
                    strategy_versions={signal.strategy: signal.strategy_version},
                    confluence_score=float(signal.confidence),
                    regime=signal.regime.value,
                    feature_snapshot=dict(signal.features or {}),

                    exit_price=record.exit_price,
                    exit_reason=_exit_reason(record.exit_reason),
                    pnl_usd=record.pnl_usd,
                    pnl_pct=(
                        record.pnl_usd / (position.entry_price * position.size)
                        if position.entry_price and position.size else None
                    ),
                    holding_period_seconds=int(max(0.0, record.holding_days) * 86400),
                    realized_spread_usd=record.spread_usd,
                    realized_slippage_usd=position.entry_slippage * position.size,
                    financing_cost_usd=max(0.0, record.cost_usd - (record.spread_usd or 0.0)),

                    currency=getattr(position, "currency", "USD"),
                    chf_rate_open=getattr(position, "chf_rate_open", None),
                    chf_rate_close=chf_rate_close,

                    equity_at_open=float(equity_at_open),
                    leverage_used=float(leverage_used),
                    drawdown_at_open=float(drawdown_at_open),
                    margin_used_usd=float(
                        getattr(size_info, "margin_required_usd", 0.0) or 0.0
                    ),
                    environment=self.environment,
                ))
            log.info(
                "islem defterine yazildi: %s %s PnL %+.2f (%s)",
                signal.ticker, signal.direction.value, record.pnl_usd, record.exit_reason,
            )
            return True
        except Exception as exc:  # noqa: BLE001 — defter yazamamak islemi geri almaz
            log.warning("%s islemi deftere yazilamadi: %s", signal.ticker, exc)
            return False

    def record_classification(self, broker_deal_id, ticker: str, siniflandirma) -> bool:  # noqa: ANN001
        """Islem analizini defterdeki KAYDA ekler.

        Ayri bir tablo degil ayni satir: "ne oldu" ile "neden oldu"
        birlikte durmali, yoksa reflect ikisini eslestirmek zorunda
        kalir ve esleme kaybolursa analiz sahipsiz kalir.
        """
        ref = broker_deal_id
        try:
            with session_scope() as session:
                row = None
                if ref:
                    row = session.scalar(select(Trade).where(Trade.deal_reference == ref))
                if row is None:
                    row = session.scalar(
                        select(Trade).where(Trade.ticker == ticker)
                        .order_by(Trade.id.desc())
                    )
                if row is None:
                    log.debug("%s icin defter kaydi bulunamadi", ticker)
                    return False
                row.error_category = siniflandirma.category
                row.error_rationale = siniflandirma.rationale
                row.attribution = dict(siniflandirma.evidence or {})
            return True
        except Exception as exc:  # noqa: BLE001 — analiz yazamamak islemi bozmaz
            log.warning("%s islem analizi kaydedilemedi: %s", ticker, exc)
            return False

    def count(self) -> int:
        """Defterdeki kapanmis islem sayisi — reflect kapilarinin girdisi."""
        from sqlalchemy import func

        try:
            with session_scope() as session:
                return int(session.scalar(select(func.count()).select_from(Trade)) or 0)
        except Exception as exc:  # noqa: BLE001
            log.warning("islem defteri sayilamadi: %s", exc)
            return 0
