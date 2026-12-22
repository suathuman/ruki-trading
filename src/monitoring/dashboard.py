"""Streamlit dashboard (Bolum 19.2).

Gosterilenler:
  ozkaynak egrisi, acik pozisyonlar, drawdown grafigi, strateji x rejim
  matrisi, kalibrasyon diyagrami, kumulatif spread maliyeti, hata
  taksonomisi dagilimi, IEX/SIP sapma raporu, sistem sagligi.

Tasarim ilkesi: dashboard KARAR VERMEZ, gosterir. Ozellikle metrik
sirasi Bolum 15.5'i izler — maksimum drawdown once, getiri en sonda.
Getiriyi en ustte gostermek, 2.000 $ hesapta en yaygin psikolojik
hatayi tesvik eder.

Calistirma:
    streamlit run src/monitoring/dashboard.py
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import pandas as pd  # noqa: E402
import streamlit as st  # noqa: E402

from src.utils.timeutils import DISPLAY_TZ  # noqa: E402

st.set_page_config(page_title="Ruki", page_icon="R", layout="wide")


@st.cache_resource
def _engine():  # noqa: ANN202
    from src.db.session import get_engine

    return get_engine()


@st.cache_data(ttl=30)
def load_trades() -> pd.DataFrame:
    from sqlalchemy import text

    try:
        with _engine().connect() as conn:
            return pd.read_sql(
                text(
                    "SELECT ticker, strategy_versions, regime, direction, entry_price, "
                    "exit_price, size, pnl_usd, realized_spread_usd, error_category, "
                    "guven_skoru, timestamp_open, timestamp_close, exit_reason, "
                    "neden_calismali, neden_yanilmis_olurum, environment "
                    "FROM trades ORDER BY timestamp_open"
                ),
                conn,
            )
    except Exception as exc:  # noqa: BLE001
        st.warning(f"islem defteri okunamadi: {exc}")
        return pd.DataFrame()


@st.cache_data(ttl=30)
def load_equity() -> pd.DataFrame:
    from sqlalchemy import text

    try:
        with _engine().connect() as conn:
            return pd.read_sql(
                text(
                    "SELECT ts, equity_usd, peak_equity_usd, drawdown_pct, "
                    "open_positions, gross_notional_usd, margin_used_usd "
                    "FROM equity_curve ORDER BY ts"
                ),
                conn,
            )
    except Exception:  # noqa: BLE001
        return pd.DataFrame()


@st.cache_data(ttl=60)
def load_candle_stats() -> pd.DataFrame:
    from sqlalchemy import text

    try:
        with _engine().connect() as conn:
            return pd.read_sql(
                text(
                    "SELECT ticker, timeframe, COUNT(*) AS mumlar, "
                    "MIN(ts) AS ilk, MAX(ts) AS son FROM candles "
                    "GROUP BY ticker, timeframe ORDER BY ticker"
                ),
                conn,
            )
    except Exception:  # noqa: BLE001
        return pd.DataFrame()


def _localise(series: pd.Series) -> pd.Series:
    """UTC -> gosterim saati. Ic mantik UTC kalir, yalnizca EKRAN cevrilir."""
    ts = pd.to_datetime(series, utc=True, errors="coerce")
    return ts.dt.tz_convert(DISPLAY_TZ)


# ---------------------------------------------------------------------------

st.title("Ruki — Otonom Islem Sistemi")

# --- ALARMLAR EN USTTE ------------------------------------------------------
# Telegram kaldirildi; sistem otonom calisir ve kullanici GIRIP kontrol eder.
# O akista onaylanmamis kritik bir alarmin sayfanin altinda kalmasi, hic
# gonderilmemesiyle ayni sonucu verir. Bu yuzden en ustte ve kirmizi.
try:
    from src.monitoring.alerts import AlertLog, Severity

    _alert_log = AlertLog()
    _pending = _alert_log.pending()
    if _pending:
        st.error(f"{len(_pending)} ONAYLANMAMIS KRITIK ALARM")
        for _alert in _pending:
            _local = _alert.ts.astimezone(DISPLAY_TZ).strftime("%d.%m %H:%M")
            _repeat = f"  (x{_alert.count})" if _alert.count > 1 else ""
            st.markdown(f"- **{_local}** — {_alert.text}{_repeat}")
        st.caption("Onaylamak icin: `python scripts/status.py --ack`")
    else:
        _recent = _alert_log.recent(5, Severity.WARNING)
        if _recent:
            with st.expander(f"Son {len(_recent)} uyari"):
                for _alert in _recent:
                    st.text(_alert.render())
except Exception as _exc:  # noqa: BLE001
    st.warning(f"Alarm defteri okunamadi: {_exc}")

trades = load_trades()
equity = load_equity()

# --- Ust satir: metrik onceligi Bolum 15.5 ---------------------------------
st.caption("Metrik onceligi (Bolum 15.5): maksimum drawdown -> profit factor -> getiri")

col1, col2, col3, col4, col5 = st.columns(5)

if not equity.empty:
    max_dd = float(equity["drawdown_pct"].max())
    current_equity = float(equity["equity_usd"].iloc[-1])
    start_equity = float(equity["equity_usd"].iloc[0])
else:
    max_dd, current_equity, start_equity = 0.0, 0.0, 0.0

closed = trades[trades["pnl_usd"].notna()] if not trades.empty else pd.DataFrame()

if not closed.empty:
    wins = closed[closed["pnl_usd"] > 0]["pnl_usd"].sum()
    losses = -closed[closed["pnl_usd"] < 0]["pnl_usd"].sum()
    profit_factor = wins / losses if losses > 0 else (999.0 if wins > 0 else 0.0)
    win_rate = len(closed[closed["pnl_usd"] > 0]) / len(closed)
    spread_paid = float(pd.to_numeric(closed["realized_spread_usd"], errors="coerce").fillna(0.0).sum())
else:
    profit_factor, win_rate, spread_paid = 0.0, 0.0, 0.0

col1.metric("Maks drawdown", f"%{max_dd * 100:.2f}", delta="limit %10", delta_color="off")
col2.metric("Profit factor", f"{profit_factor:.2f}", delta="hedef >1.3", delta_color="off")
col3.metric("Kapanmis islem", len(closed))
col4.metric("Kazanma orani", f"%{win_rate * 100:.1f}")
col5.metric(
    "Getiri",
    f"%{((current_equity / start_equity - 1) * 100) if start_equity else 0:.2f}",
    f"{current_equity - start_equity:+.2f} $" if start_equity else None,
)

st.divider()

tabs = st.tabs([
    "Ozkaynak & Drawdown", "Pozisyonlar", "Strateji x Rejim",
    "Kalibrasyon", "Maliyet", "Hata Taksonomisi", "Veri & Saglik",
    "Shadow Mode",
])

# --- 1. Ozkaynak egrisi ----------------------------------------------------
with tabs[0]:
    if equity.empty:
        st.info("Henuz ozkaynak kaydi yok. Sistem calistiginda burasi dolar.")
    else:
        plot = equity.copy()
        plot["ts"] = _localise(plot["ts"])
        st.subheader("Ozkaynak egrisi")
        st.line_chart(plot.set_index("ts")[["equity_usd", "peak_equity_usd"]])

        st.subheader("Drawdown")
        st.caption("Bolum 12.3c circir basamaklari: %2 / %4 / %6 / %8 — %8 ustu yeni pozisyon yok")
        st.area_chart(plot.set_index("ts")[["drawdown_pct"]])

        st.subheader("Maruziyet")
        st.line_chart(plot.set_index("ts")[["gross_notional_usd", "margin_used_usd"]])

# --- 2. Pozisyonlar --------------------------------------------------------
with tabs[1]:
    st.subheader("Acik pozisyonlar ve EX-ANTE gerekceleri")
    st.caption(
        "Bolum 17.1: gerekce pozisyon acilmadan ONCE yazilir. "
        "Sonradan yazilan gerekce her zaman uydurmadir."
    )
    if trades.empty:
        st.info("Islem kaydi yok.")
    else:
        open_positions = trades[trades["timestamp_close"].isna()]
        if open_positions.empty:
            st.success("Acik pozisyon yok. (Sifir sinyal gunu normal ve iyidir — Bolum 10.1)")
        else:
            for _, row in open_positions.iterrows():
                with st.expander(f"{row['ticker']} {row['direction']} @ {row['entry_price']:.2f}"):
                    st.write(f"**Neden calismali:** {row['neden_calismali']}")
                    st.write(f"**Neden yanilmis olurum:** {row['neden_yanilmis_olurum']}")
                    st.write(f"Guven: {row['guven_skoru']:.2f} | Rejim: {row['regime']}")

        st.subheader("Son kapanmis islemler")
        if not closed.empty:
            recent = closed.tail(25).copy()
            recent["acilis"] = _localise(recent["timestamp_open"])
            st.dataframe(
                recent[["acilis", "ticker", "direction", "regime", "pnl_usd",
                        "exit_reason", "error_category"]],
                use_container_width=True,
            )

# --- 3. Strateji x Rejim (Bolum 17.8) --------------------------------------
with tabs[2]:
    st.subheader("Strateji x Rejim performans matrisi")
    st.caption(
        "Bolum 17.8: 'Sistemin en degerli tek tablosu.' Bir strateji 'iyi' "
        "veya 'kotu' degildir — BELIRLI BIR REJIMDE iyidir."
    )
    if closed.empty:
        st.info("Kapanmis islem yok.")
    else:
        rows = []
        for (strategy, regime), group in closed.groupby(
            [closed["strategy_versions"].astype(str), "regime"]
        ):
            wins = group[group["pnl_usd"] > 0]["pnl_usd"].sum()
            losses = -group[group["pnl_usd"] < 0]["pnl_usd"].sum()
            rows.append({
                "strateji": strategy[:40],
                "rejim": regime,
                "profit_factor": round(wins / losses, 3) if losses > 0 else 999.0,
                "islem": len(group),
                "pnl": round(float(group["pnl_usd"].sum()), 2),
            })
        matrix = pd.DataFrame(rows)
        if not matrix.empty:
            st.dataframe(
                matrix.pivot(index="strateji", columns="rejim", values="profit_factor"),
                use_container_width=True,
            )
            st.dataframe(matrix, use_container_width=True)

# --- 4. Kalibrasyon (Bolum 12.3a) ------------------------------------------
with tabs[3]:
    st.subheader("Guven kalibrasyonu")
    st.caption(
        "Bolum 12.3a: Ruki '%70 eminim' dediginde gercekten 100 kerenin "
        "70'inde hakli olmali. En az 200 kapanmis islemde ispatlanana kadar "
        "guven skoru kaldiraca HIC dokunmaz."
    )
    if closed.empty or closed["guven_skoru"].isna().all():
        st.info("Kalibrasyon icin kapanmis islem yok.")
    else:
        from src.signals.calibration import evaluate_calibration

        predictions = closed["guven_skoru"].dropna().tolist()
        outcomes = [1 if p > 0 else 0 for p in closed.loc[closed["guven_skoru"].notna(), "pnl_usd"]]
        result = evaluate_calibration(predictions, outcomes)

        c1, c2, c3 = st.columns(3)
        c1.metric("Brier skoru", f"{result.brier:.4f}", "0 = mukemmel, 0.25 = rastgele")
        c2.metric("Ornek", f"{result.n} / {result.min_required}")
        c3.metric("Kaldirac kilidi", "ACIK" if result.is_unlocked else "KILITLI")

        if result.lock_reason:
            st.warning(result.lock_reason)

        if result.bins:
            st.subheader("Guvenilirlik diyagrami")
            st.caption("Mukemmel kalibrasyonda noktalar 45 derece cizgide olur.")
            st.dataframe(
                pd.DataFrame([
                    {
                        "kova": f"{b.lower:.1f}-{b.upper:.1f}",
                        "tahmin": round(b.mean_predicted, 3),
                        "gerceklesen": round(b.observed_frequency, 3),
                        "fark": round(b.gap, 3),
                        "ornek": b.count,
                    }
                    for b in result.bins
                ]),
                use_container_width=True,
            )

# --- 5. Maliyet ------------------------------------------------------------
with tabs[4]:
    st.subheader("Maliyet — asil dusman")
    st.caption(
        "Bolum 3.3: yilda 200 islem x 1 $ spread = 200 $ = 2.000 $ hesabin %10'u. "
        "Yani sadece basabas kalmak icin %10 kazanmak gerekir."
    )
    if closed.empty:
        st.info("Maliyet kaydi yok.")
    else:
        net_pnl = float(closed["pnl_usd"].sum())
        c1, c2, c3 = st.columns(3)
        c1.metric("Odenen spread", f"{spread_paid:.2f} $")
        c2.metric("Net PnL", f"{net_pnl:+.2f} $")
        c3.metric(
            "Spread / |PnL|",
            f"%{(spread_paid / abs(net_pnl) * 100) if abs(net_pnl) > 1e-9 else 0:.0f}",
        )
        cumulative = closed.copy()
        cumulative["ts"] = _localise(cumulative["timestamp_close"])
        cumulative["kumulatif_spread"] = pd.to_numeric(cumulative["realized_spread_usd"], errors="coerce").fillna(0.0).cumsum()
        cumulative["kumulatif_pnl"] = cumulative["pnl_usd"].cumsum()
        st.line_chart(cumulative.set_index("ts")[["kumulatif_spread", "kumulatif_pnl"]])

# --- 6. Hata taksonomisi (Bolum 17.3) --------------------------------------
with tabs[5]:
    st.subheader("Hata taksonomisi (A-E)")
    st.caption(
        "Bolum 17.3: E = dogru karar, kotu sonuc -> HICBIR SEY YAPMA. "
        "Pozitif beklenen degerli bir sistemde islemlerin %40-55'i zarar eder."
    )
    descriptions = {
        "A": "Strateji mantigi yanlisti -> strateji revizyon adayi",
        "B": "Strateji dogru, rejim yanlisti -> rejim filtresi sikilastir",
        "C": "Yurutme kotuydu -> yurutme modulu duzeltmesi",
        "D": "Pozisyon boyutu yanlisti -> risk motoru ayari",
        "E": "DOGRU KARAR, KOTU SONUC -> HICBIR SEY YAPMA",
    }
    if closed.empty or closed["error_category"].isna().all():
        st.info("Henuz siniflandirilmis kayip yok.")
    else:
        counts = closed["error_category"].value_counts().to_dict()
        cols = st.columns(5)
        for i, code in enumerate("ABCDE"):
            cols[i].metric(f"{code}", counts.get(code, 0))
        for code, text in descriptions.items():
            st.write(f"**{code}** — {text}  (`{counts.get(code, 0)}` islem)")

# --- 7. Veri ve saglik -----------------------------------------------------
with tabs[6]:
    st.subheader("Sistem sagligi")
    from src.monitoring.metrics import REGISTRY

    snapshot = REGISTRY.snapshot()
    c1, c2 = st.columns(2)
    c1.metric("Calisma suresi", f"{snapshot['uptime_seconds'] / 3600:.1f} saat")
    c2.metric("Sayaclar", len(snapshot["counters"]))
    if snapshot["counters"]:
        st.json(snapshot["counters"])
    if snapshot["heartbeats"]:
        st.subheader("Kalp atislari")
        st.dataframe(pd.DataFrame(snapshot["heartbeats"]).T, use_container_width=True)

    st.subheader("Veri tazeligi")
    st.caption(
        "Cron sessizce basarisiz olursa uc ay sonra fark edilir. Gunluk mumda "
        "telafi edilebilir; INTRADAY'DE KALICI KAYIP (kayan ~60 gunluk pencere)."
    )
    try:
        from src.monitoring.data_health import HealthLevel, check_health

        health = check_health()
        banner = {
            HealthLevel.OK: st.success,
            HealthLevel.WARNING: st.warning,
            HealthLevel.CRITICAL: st.error,
        }[health.level]
        banner(f"Veri tazeligi: {health.level.value.upper()}")
        st.dataframe(
            pd.DataFrame([
                {
                    "kaynak": s.budget.name,
                    "yas (gun)": round(s.age_days, 1) if s.age_days is not None else None,
                    "kayit": s.row_count,
                    "durum": s.level.value,
                    "telafi edilebilir": s.budget.is_recoverable,
                }
                for s in health.sources
            ]),
            use_container_width=True,
        )
        for source in health.unrecoverable_at_risk:
            st.error(f"{source.budget.name}: {source.budget.description}")
    except Exception as exc:  # noqa: BLE001
        st.info(f"Saglik kontrolu calistirilamadi: {exc}")

    st.subheader("Veri kapsami")
    stats = load_candle_stats()
    if stats.empty:
        st.info("DB'de mum yok. `scripts/download_history.py` calistirin.")
    else:
        c1, c2, c3 = st.columns(3)
        c1.metric("Sembol", stats["ticker"].nunique())
        c2.metric("Toplam mum", int(stats["mumlar"].sum()))
        c3.metric("En eski", str(stats["ilk"].min())[:10])
        st.dataframe(stats, use_container_width=True)

# --- 8. Shadow mode -------------------------------------------------------
with tabs[7]:
    st.subheader("Shadow mode — sinyaller kaydedilir, ISLEM YAPILMAZ")
    st.caption(
        "Coklu test duzeltmesini asmanin tek mesru yolu ARANMAMIS veridir. "
        "Bonferroni cezasi istatistikten degil ARAMADAN kaynaklanir; "
        "bugunden ileriye biriken temiz orneklem onu cozer."
    )
    try:
        from src.shadow.store import ShadowStore

        store = ShadowStore()
        evaluation = store.evaluate("earnings_drift", required_sample=100)

        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Taze orneklem", f"{evaluation.n} / {evaluation.required_sample}")
        c2.metric("Beklenti", f"{evaluation.expectancy_r:+.4f} R")
        c3.metric("t-istatistigi", f"{evaluation.t_stat:+.2f}")
        c4.metric("Calisma suresi", f"{evaluation.days_running} gun")

        ok, reason = evaluation.verdict()
        (st.success if ok else st.info)(f"KAPI: {'GECTI' if ok else 'BEKLIYOR'} — {reason}")

        if evaluation.backfill_count:
            st.warning(
                f"{evaluation.backfill_count} backfill kaydi DEGERLENDIRMEYE DAHIL DEGIL. "
                "Bu kayitlar parametrelerin secildigi donemden gelir ve coklu test "
                "sorununu cozmez."
            )

        if evaluation.matured:
            rows = pd.DataFrame([
                {
                    "tarih": s.recorded_at.date(),
                    "sembol": s.ticker,
                    "SUE": s.features.get("sue"),
                    "R": s.r_multiple,
                    "cikis": s.exit_reason,
                }
                for s in sorted(evaluation.matured, key=lambda x: x.recorded_at, reverse=True)[:30]
            ])
            st.dataframe(rows, use_container_width=True)
    except Exception as exc:  # noqa: BLE001
        st.info(f"Shadow mode verisi okunamadi: {exc}")

st.divider()
st.caption(
    "Ruki v0.2 — Risk motoru zincirin sonundadir ve mutlak veto yetkisine sahiptir. "
    "Ruki Learn ve Ruki Reflect'in urettigi hicbir sey dogrudan canliya gitmez."
)
