import streamlit as st
import pandas as pd
import numpy as np
import requests
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

# ============================================================
# SHADOW TRADING TEST
# Independent experimental Streamlit app.
# Uses real Twelve Data candles. No broker orders, Telegram,
# Supabase, or connection to the user's AFG GOLD main app.
# Strategy logic is an experimental interpretation of visible
# concepts in the supplied screenshots, not an official clone.
# ============================================================

st.set_page_config(
    page_title="SHADOW TRADING TEST",
    page_icon="🌑",
    layout="wide",
    initial_sidebar_state="expanded",
)

KABUL = ZoneInfo("Asia/Kabul")
API_URL = "https://api.twelvedata.com/time_series"

st.markdown("""
<style>
.stApp {background: radial-gradient(circle at top, #241038 0%, #10091b 42%, #080610 100%); color:#eee6ff;}
section[data-testid="stSidebar"] {background:#100b1b;}
div[data-testid="stMetric"] {background:#171022; border:1px solid #7546a5; padding:12px; border-radius:12px;}
.shadow-card {background:#120c1c; border:1px solid #9b63d4; border-radius:16px; padding:20px; margin:10px 0;}
.shadow-title {color:#c99cff; letter-spacing:3px; font-weight:800;}
.small-muted {color:#b9a9cc; font-size:0.9rem;}
.good {color:#66e6a6; font-weight:700;}
.bad {color:#ff7777; font-weight:700;}
.warn {color:#ffd479; font-weight:700;}
</style>
""", unsafe_allow_html=True)

st.title("🌑 SHADOW TRADING TEST")
st.caption("Independent experimental strategy lab · Real Twelve Data candles · No automatic orders")

with st.sidebar:
    st.header("TEST SETTINGS")
    symbol_label = st.selectbox("Market", ["XAU/USD", "BTC/USD"])
    symbol = symbol_label
    min_score = st.slider("Minimum setup score", 50, 100, 60, 5)
    sweep_lookback = st.slider("Liquidity sweep lookback (M15 candles)", 3, 12, 8)
    st.markdown("---")
    st.caption("The app reads TWELVE_DATA_API_KEY from Streamlit Secrets.")
    st.caption("This test app is separate from AFG GOLD.")

def get_api_key():
    try:
        return st.secrets["TWELVE_DATA_API_KEY"]
    except Exception:
        return None

@st.cache_data(ttl=600, show_spinner=False)
def fetch_candles(symbol, interval, outputsize, api_key):
    params = {
        "symbol": symbol,
        "interval": interval,
        "outputsize": outputsize,
        "timezone": "UTC",
        "apikey": api_key,
    }
    response = requests.get(API_URL, params=params, timeout=25)
    response.raise_for_status()
    payload = response.json()
    if "values" not in payload:
        message = payload.get("message") or payload.get("code") or str(payload)
        raise RuntimeError(f"Twelve Data returned no candles: {message}")
    df = pd.DataFrame(payload["values"])
    required = ["datetime", "open", "high", "low", "close"]
    if not all(col in df.columns for col in required):
        raise RuntimeError("Twelve Data response is missing candle fields.")
    for col in ["open", "high", "low", "close"]:
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["datetime"] = pd.to_datetime(df["datetime"], utc=True, errors="coerce")
    df = df.dropna(subset=required).sort_values("datetime").reset_index(drop=True)
    if len(df) < 60:
        raise RuntimeError(f"Not enough candles for analysis: {len(df)}")
    return df

def add_indicators(df):
    out = df.copy()
    out["ema20"] = out["close"].ewm(span=20, adjust=False).mean()
    out["ema50"] = out["close"].ewm(span=50, adjust=False).mean()
    delta = out["close"].diff()
    gain = delta.clip(lower=0).ewm(alpha=1/14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1/14, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    out["rsi"] = 100 - (100 / (1 + rs))
    prev_close = out["close"].shift(1)
    tr = pd.concat([
        out["high"] - out["low"],
        (out["high"] - prev_close).abs(),
        (out["low"] - prev_close).abs()
    ], axis=1).max(axis=1)
    out["atr"] = tr.ewm(alpha=1/14, adjust=False).mean()
    return out

def trend_state(df):
    row = df.iloc[-1]
    if row["close"] > row["ema20"] > row["ema50"]:
        return "BULLISH"
    if row["close"] < row["ema20"] < row["ema50"]:
        return "BEARISH"
    return "MIXED"

def find_recent_sweep(df, direction, lookback):
    # Use only completed candles. Compare each candle to the prior
    # 20-candle range, excluding that candle.
    start = max(20, len(df) - lookback)
    for i in range(len(df) - 1, start - 1, -1):
        prior = df.iloc[max(0, i-20):i]
        candle = df.iloc[i]
        if len(prior) < 10:
            continue
        prior_high = prior["high"].max()
        prior_low = prior["low"].min()
        if direction == "BUY" and candle["low"] < prior_low and candle["close"] > prior_low:
            return True, candle["datetime"], float(prior_low), "Sell-side liquidity swept; candle closed back above prior low"
        if direction == "SELL" and candle["high"] > prior_high and candle["close"] < prior_high:
            return True, candle["datetime"], float(prior_high), "Buy-side liquidity swept; candle closed back below prior high"
    return False, None, None, "No qualifying recent liquidity sweep"

def structure_break(df, direction):
    # Latest completed candle closes beyond the preceding 5-candle range.
    if len(df) < 10:
        return False, "Not enough M15 candles for structure check"
    last = df.iloc[-1]
    prior = df.iloc[-6:-1]
    if direction == "BUY":
        ok = last["close"] > prior["high"].max()
        return bool(ok), "M15 close broke above the previous 5-candle high" if ok else "Waiting for M15 close above recent swing high"
    ok = last["close"] < prior["low"].min()
    return bool(ok), "M15 close broke below the previous 5-candle low" if ok else "Waiting for M15 close below recent swing low"

def premium_discount(df, direction):
    sample = df.tail(50)
    high = float(sample["high"].max())
    low = float(sample["low"].min())
    mid = (high + low) / 2
    price = float(df.iloc[-1]["close"])
    if direction == "BUY":
        ok = price <= mid
        label = "DISCOUNT" if ok else "PREMIUM"
    else:
        ok = price >= mid
        label = "PREMIUM" if ok else "DISCOUNT"
    return ok, label, low, mid, high

def find_fvg(df, direction):
    # Three-candle imbalance scan. Return the most recent matching zone.
    found = None
    start = max(2, len(df) - 40)
    for i in range(start, len(df)):
        a = df.iloc[i-2]
        c = df.iloc[i]
        if direction == "BUY" and c["low"] > a["high"]:
            found = (float(a["high"]), float(c["low"]), c["datetime"])
        elif direction == "SELL" and c["high"] < a["low"]:
            found = (float(c["high"]), float(a["low"]), c["datetime"])
    return found

def analyze(data, sweep_lookback, min_score):
    d1, h4, h1, m15 = [add_indicators(x) for x in data]
    trends = {
        "D1": trend_state(d1),
        "H4": trend_state(h4),
        "H1": trend_state(h1),
        "M15": trend_state(m15),
    }

    # D1 defines the directional bias. H4 may be aligned or temporarily
    # mixed, but an opposite H4 trend is still a hard block.
    if trends["D1"] == "BULLISH":
        direction = "BUY"
        opposite = "BEARISH"
    elif trends["D1"] == "BEARISH":
        direction = "SELL"
        opposite = "BULLISH"
    else:
        direction = None
        opposite = None

    if direction is None:
        return {
            "valid": False, "direction": None, "score": 0,
            "trends": trends,
            "reasons": [
                f"Daily bias is MIXED (D1={trends['D1']}).",
                "Wait for D1 to establish a clear bullish or bearish bias."
            ],
            "watch": "No trade while the daily direction is unclear.",
            "m15": m15
        }

    h4_ok = trends["H4"] == ("BULLISH" if direction == "BUY" else "BEARISH")
    h4_mixed = trends["H4"] == "MIXED"
    h4_allowed = h4_ok or h4_mixed
    h1_ok = trends["H1"] == ("BULLISH" if direction == "BUY" else "BEARISH")
    m15_ok = trends["M15"] == ("BULLISH" if direction == "BUY" else "BEARISH")

    sweep_ok, sweep_time, sweep_level, sweep_note = find_recent_sweep(m15, direction, sweep_lookback)
    bos_ok, bos_note = structure_break(m15, direction)
    pd_ok, pd_label, range_low, midpoint, range_high = premium_discount(m15, direction)
    fvg = find_fvg(m15, direction)

    last = m15.iloc[-1]
    rsi = float(last["rsi"]) if pd.notna(last["rsi"]) else 50.0
    rsi_ok = (rsi < 75) if direction == "BUY" else (rsi > 25)

    checks = [
        ("D1 directional bias", True, f"Daily bias is {trends['D1']}"),
        ("H4 trend filter", h4_allowed, "Aligned" if h4_ok else ("Mixed — allowed only with lower-timeframe confirmation" if h4_mixed else f"Opposite H4 trend: {trends['H4']}")),
        ("H1 confirmation", h1_ok, f"H1 trend is {trends['H1']}"),
        ("M15 confirmation", m15_ok, f"M15 trend is {trends['M15']}"),
        ("Recent liquidity sweep", sweep_ok, sweep_note),
        ("M15 structure break", bos_ok, bos_note),
        ("Premium / Discount", pd_ok, f"Price is in {pd_label}"),
        ("RSI chase filter", rsi_ok, f"M15 RSI = {rsi:.1f}"),
        ("FVG context", fvg is not None, "Matching imbalance found" if fvg else "No matching FVG in recent 40 candles"),
    ]
    weights = {
        "D1 directional bias": 15,
        "H4 trend filter": 10,
        "H1 confirmation": 15,
        "M15 confirmation": 10,
        "Recent liquidity sweep": 20,
        "M15 structure break": 15,
        "Premium / Discount": 10,
        "RSI chase filter": 3,
        "FVG context": 2,
    }
    score = sum(weights[name] for name, ok, _ in checks if ok)
    # H4 MIXED receives half credit, never full trend-confirmation credit.
    if h4_mixed:
        score += weights["H4 trend filter"] // 2

    hard_gates = h4_allowed and h1_ok and m15_ok and sweep_ok and bos_ok and pd_ok
    valid = hard_gates and score >= min_score

    reasons = [f"{name}: {'PASS' if ok else 'WAIT'} — {detail}" for name, ok, detail in checks]
    if not h4_allowed:
        watch = f"Blocked: H4 is opposite to the D1 {direction} bias. Wait for H4 to turn aligned or mixed."
    elif not (h1_ok and m15_ok):
        watch = "Wait for both H1 and M15 to confirm the D1 direction. H4 MIXED alone does not create a trade."
    elif not (sweep_ok and bos_ok and pd_ok):
        watch = "Trend is acceptable, but wait for the remaining entry confirmations: liquidity sweep, M15 structure break, and correct premium/discount location."
    elif score < min_score:
        watch = f"Setup structure is aligned, but score {score}/100 is below your threshold {min_score}. Wait for further confirmation."
    else:
        watch = "All experimental gates passed. Research signal only; verify entry, stop, and risk manually."

    atr = float(last["atr"]) if pd.notna(last["atr"]) else 0.0
    fvg_text = "No matching FVG found"
    if fvg:
        fvg_text = f"{fvg[0]:,.5f} – {fvg[1]:,.5f}"
    return {
        "valid": valid, "direction": direction, "score": min(score, 100),
        "trends": trends, "reasons": reasons, "watch": watch,
        "price": float(last["close"]), "rsi": rsi, "atr": atr,
        "pd_label": pd_label, "range_low": range_low,
        "midpoint": midpoint, "range_high": range_high,
        "sweep_time": sweep_time, "sweep_level": sweep_level,
        "fvg_text": fvg_text, "m15": m15,
    }

api_key = get_api_key()
if not api_key:
    st.error("Twelve Data API key was not found. Add TWELVE_DATA_API_KEY in this app's Streamlit Secrets.")
    st.info("This is a separate test app. Adding a secret here does not change the AFG GOLD app.")
    st.stop()

intervals = [
    ("D1", "1day", 180),
    ("H4", "4h", 240),
    ("H1", "1h", 300),
    ("M15", "15min", 300),
]
try:
    with st.spinner(f"Loading real {symbol} candles from Twelve Data..."):
        frames = [fetch_candles(symbol, interval, size, api_key) for _, interval, size in intervals]
    result = analyze(frames, sweep_lookback, min_score)
except Exception as exc:
    st.error(f"Market data / analysis error: {exc}")
    st.warning("Check the Twelve Data plan limits, symbol availability, and API key in this separate app.")
    st.stop()

now_kabul = datetime.now(timezone.utc).astimezone(KABUL)
st.caption(f"Market: {symbol} · Analysis time (Kabul): {now_kabul:%Y-%m-%d %H:%M:%S}")

c1, c2, c3, c4 = st.columns(4)
for col, (tf, _, _) in zip([c1, c2, c3, c4], intervals):
    col.metric(tf + " TREND", result["trends"][tf])

st.markdown("---")
if result["valid"]:
    st.success(f"EXPERIMENTAL {result['direction']} SETUP · SCORE {result['score']}/100")
else:
    st.warning(f"NO VALID SHADOW SETUP · {symbol} · WAIT FOR CONFIRMATION")
    if result["direction"]:
        st.caption(f"Potential direction: {result['direction']} · Setup score: {result['score']}/100")

if result["direction"] is None:
    for reason in result["reasons"]:
        st.write("• " + reason)
    st.info(result["watch"])
else:
    a, b, c = st.columns(3)
    a.metric("M15 last close", f"{result['price']:,.5f}")
    b.metric("M15 RSI", f"{result['rsi']:.1f}")
    c.metric("M15 ATR", f"{result['atr']:.5f}")
    st.markdown('<div class="shadow-card">', unsafe_allow_html=True)
    st.markdown("**WHY / RULE CHECKLIST**")
    for reason in result["reasons"]:
        st.write("• " + reason)
    st.markdown(f"**WATCH:** {result['watch']}")
    st.markdown('</div>', unsafe_allow_html=True)
    st.write(f"**50% range:** Low {result['range_low']:,.5f} · Mid {result['midpoint']:,.5f} · High {result['range_high']:,.5f}")
    st.write(f"**Current location:** {result['pd_label']}")
    st.write(f"**Recent matching FVG:** {result['fvg_text']}")
    if result["sweep_time"] is not None:
        sweep_kabul = result["sweep_time"].to_pydatetime().astimezone(KABUL)
        st.write(f"**Liquidity sweep:** {sweep_kabul:%Y-%m-%d %H:%M} Kabul · level {result['sweep_level']:,.5f}")

st.markdown("---")
st.subheader("Recent M15 candles")
chart_df = result["m15"].tail(80).set_index("datetime")
st.line_chart(chart_df[["close", "ema20", "ema50"]], height=300)

with st.expander("How this test strategy works / limitations"):
    st.markdown("""
    - **Daily bias:** D1 must be clearly bullish or bearish.
    - **H4 filter:** H4 may align or be MIXED; an opposite H4 trend blocks a setup. If H4 is MIXED, H1 and M15 must both confirm D1.
    - **H1 + M15 confirmation:** both must agree with the D1 direction.
    - **Liquidity sweep:** a recent M15 candle must pierce the prior 20-candle high/low and close back inside.
    - **BOS:** the latest M15 candle must close beyond the preceding five-candle range.
    - **No forced signals:** the liquidity sweep, BOS, and premium/discount checks remain mandatory.
    - **Premium/Discount:** buys are allowed only in the lower half of the recent 50-candle range; sells only in the upper half.
    - **FVG:** a three-candle imbalance is scored as supporting context, not treated as proof of an institutional order.
    - The score is a rule checklist score, **not** win probability or expected return.
    - The visible screenshots mention proprietary labels such as SBK and SG. Their exact definitions are unknown, so this test does not pretend to reproduce them.
    - This app is for research and paper testing only. Candle-based sweep detection does not prove actual broker fills or institutional activity.
    """)

st.caption("SHADOW TRADING TEST · Independent app · No orders are placed · Not financial advice")
