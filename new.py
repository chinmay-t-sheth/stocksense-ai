"""
================================================================================
ADR + WICK + 15-MIN HEIKIN-ASHI DOMINANCE RANKER
================================================================================

ONE TARGET DATE ONLY

Existing metrics retained:
    1. ADR%
    2. Wick Score
    3. Both-side % filter

NEW SORTING METRIC:
    5-minute Heikin-Ashi Daily Peak Consecutive Same-Color Streak

For each of the last 14 trading days:

    5-minute candles
            ↓
    Convert to Heikin-Ashi directly (no resampling)
            ↓
    Scan the full day and find the LONGEST consecutive
    same-color (green OR red) unbroken streak
            ↓
    That streak length = the day's score

The rest of the day can be random / sideways — does not matter.
Only the single longest unbroken streak of the day is captured.

Example:
    G G R R R G G G G G G G G R R R G G
    → longest streak = 9 greens → day score = 9

Final score across 14 days:

    mean(daily_peak_streak) - VARIANCE_PENALTY × std(daily_peak_streak)

Higher score = reliably has a strong unbroken streak EVERY day.
Lucky days (one monster streak, many weak days) are penalized.

IMPORTANT:
    We do NOT care whether the streak is green or red.
    We only care that it is long and happens EVERY day.

================================================================================
"""

import pandas as pd
import numpy as np
import yfinance as yf
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed
import warnings
import pickle
import hashlib
import os

warnings.filterwarnings('ignore')


# =============================================================================
# CONFIG
# =============================================================================

LOOKBACK_DAYS     = 60
INTERVAL          = "5m"

SESSION_START_H   = 9
SESSION_START_M   = 15
SESSION_END_H     = 15
SESSION_END_M     = 30

ADR_PERIOD        = 14

HA_PERIOD         = 14

MIN_ADR_PCT       = 3.3
MIN_BOTH_SIDE_PCT = 50.0

NO_WICK_THRESHOLD = 0.05
PENALTY_ONE_SIDE  = 0.15
PENALTY_BOTH      = 0.30

# Higher = stronger penalty for inconsistent daily streaks
VARIANCE_PENALTY  = 1.0

# Minimum 15-min HA candles required per day (for dominance metric)
MIN_HA_CANDLES_PER_DAY = 20

# Minimum 5-min candles required per day (for streak metric)
MIN_5M_CANDLES_PER_DAY = 10

MAX_WORKERS       = 30
BATCH_SIZE        = 100

CACHE_DIR         = ".cache"

os.makedirs(CACHE_DIR, exist_ok=True)


# =============================================================================
# HELPERS
# =============================================================================

def clean_symbol(sym: str) -> str:
    sym = sym.strip().upper()

    if not sym.endswith('.NS') and not sym.endswith('.BO'):
        sym += '.NS'

    return sym


def _cache_path(symbol: str, target_date: str) -> str:

    key = f"{symbol}_{target_date}"

    h = hashlib.md5(key.encode()).hexdigest()

    return os.path.join(
        CACHE_DIR,
        f"{h}.pkl"
    )


def _apply_session_filter(
    data: pd.DataFrame,
    target_date: str
) -> pd.DataFrame:

    """
    IST conversion + session filter + target date cutoff.
    """

    if data is None or data.empty:
        return pd.DataFrame()

    if isinstance(data.columns, pd.MultiIndex):
        data.columns = data.columns.get_level_values(0)

    if data.index.tz is None:

        data.index = (
            data.index
            .tz_localize('UTC')
            .tz_convert('Asia/Kolkata')
        )

    else:

        data.index = data.index.tz_convert('Asia/Kolkata')

    hhmm = (
        data.index.hour * 100
        + data.index.minute
    )

    start_int = (
        SESSION_START_H * 100
        + SESSION_START_M
    )

    end_int = (
        SESSION_END_H * 100
        + SESSION_END_M
    )

    session_mask = (
        (hhmm >= start_int)
        & (hhmm <= end_int)
    )

    date_obj = datetime.strptime(
        target_date,
        "%Y-%m-%d"
    ).date()

    dates_np = np.array(data.index.date)

    date_mask = dates_np <= date_obj

    combined = session_mask & date_mask

    data = data.iloc[combined]

    return data.dropna(
        subset=[
            'Close',
            'Open',
            'High',
            'Low'
        ]
    )


# =============================================================================
# FETCH — DISK CACHE
# =============================================================================

def fetch_data(
    symbol: str,
    target_date: str
) -> pd.DataFrame | None:

    path = _cache_path(
        symbol,
        target_date
    )

    if os.path.exists(path):

        try:

            with open(path, 'rb') as f:
                return pickle.load(f)

        except Exception:
            pass

    try:

        raw = yf.download(
            clean_symbol(symbol),
            period="60d",
            interval=INTERVAL,
            auto_adjust=True,
            progress=False,
            timeout=15,
        )

        if raw is None or raw.empty:
            return None

        df = _apply_session_filter(
            raw,
            target_date
        )

        if df.empty:
            return None

        with open(path, 'wb') as f:
            pickle.dump(df, f)

        return df

    except Exception:
        return None


# =============================================================================
# BATCH FETCH
# =============================================================================

def fetch_batch(
    symbols: list[str],
    target_date: str
) -> dict[str, pd.DataFrame]:

    result = {}
    need_fetch = []
    clean_map = {}

    for sym in symbols:

        path = _cache_path(
            sym,
            target_date
        )

        if os.path.exists(path):

            try:

                with open(path, 'rb') as f:
                    result[sym] = pickle.load(f)

                continue

            except Exception:
                pass

        need_fetch.append(sym)

        clean_map[
            clean_symbol(sym)
        ] = sym

    if not need_fetch:
        return result

    clean_tickers = [
        clean_symbol(s)
        for s in need_fetch
    ]

    try:

        raw = yf.download(
            tickers=clean_tickers,
            period="60d",
            interval=INTERVAL,
            auto_adjust=True,
            progress=False,
            group_by='ticker',
            timeout=45,
        )

    except Exception:
        return result

    for ct, original in clean_map.items():

        try:

            df_raw = (
                raw
                if len(need_fetch) == 1
                else raw[ct]
            )

            df = _apply_session_filter(
                df_raw.copy(),
                target_date
            )

            if df.empty:
                continue

            path = _cache_path(
                original,
                target_date
            )

            with open(path, 'wb') as f:
                pickle.dump(df, f)

            result[original] = df

        except Exception:
            continue

    return result


# =============================================================================
# SHARED DAILY AGGREGATION
# =============================================================================

def _build_daily_bars(
    data: pd.DataFrame,
    target_date: str
):

    """
    Returns daily high / low / close for historical days.
    Used by ADR.
    """

    date_obj = datetime.strptime(
        target_date,
        "%Y-%m-%d"
    ).date()

    ordinals = np.array(
        [
            d.toordinal()
            for d in data.index.date
        ],
        dtype=np.int32
    )

    target_ord = date_obj.toordinal()

    mask = ordinals != target_ord

    if not mask.any():
        return None

    hi = data['High'].values[mask]
    lo = data['Low'].values[mask]
    cl = data['Close'].values[mask]

    ords_hist = ordinals[mask]

    unique_ords, inv = np.unique(
        ords_hist,
        return_inverse=True
    )

    n = len(unique_ords)

    daily_high = np.full(
        n,
        -np.inf,
        dtype=np.float64
    )

    daily_low = np.full(
        n,
        np.inf,
        dtype=np.float64
    )

    daily_close = np.full(
        n,
        np.nan,
        dtype=np.float64
    )

    np.maximum.at(
        daily_high,
        inv,
        hi
    )

    np.minimum.at(
        daily_low,
        inv,
        lo
    )

    for g in range(n):

        idx = np.where(inv == g)[0]

        daily_close[g] = cl[idx[-1]]

    return (
        unique_ords,
        daily_high,
        daily_low,
        daily_close
    )


# =============================================================================
# METRIC 1 — ADR%
# =============================================================================

def compute_adr(daily_bars) -> float | None:

    if daily_bars is None:
        return None

    (
        _,
        daily_high,
        daily_low,
        daily_close
    ) = daily_bars

    prev_close = np.roll(
        daily_close,
        1
    )

    prev_close[0] = np.nan

    range_pct = (
        (daily_high - daily_low)
        / prev_close
        * 100.0
    )

    valid = (
        np.isfinite(range_pct)
        & (range_pct > 0)
    )

    if valid.sum() < 10:
        return None

    valid_pct = range_pct[valid]

    adr_slice = (
        valid_pct[-ADR_PERIOD:]
        if len(valid_pct) >= ADR_PERIOD
        else valid_pct
    )

    if len(adr_slice) < 10:
        return None

    return round(
        float(adr_slice.mean()),
        4
    )


# =============================================================================
# METRIC 2 — WICK SCORE
# =============================================================================

def compute_wick_score(
    data: pd.DataFrame,
    target_date: str
) -> dict | None:

    date_obj = datetime.strptime(
        target_date,
        "%Y-%m-%d"
    ).date()

    ordinals = np.array(
        [
            d.toordinal()
            for d in data.index.date
        ],
        dtype=np.int32
    )

    target_ord = date_obj.toordinal()

    past_ords = np.unique(
        ordinals[
            ordinals != target_ord
        ]
    )

    if len(past_ords) < 10:
        return None

    last_14_ords = past_ords[-ADR_PERIOD:]

    in_window = np.isin(
        ordinals,
        last_14_ords
    )

    if not in_window.any():
        return None

    hi = data['High'].values[
        in_window
    ].astype(np.float32)

    lo = data['Low'].values[
        in_window
    ].astype(np.float32)

    op = data['Open'].values[
        in_window
    ].astype(np.float32)

    cl = data['Close'].values[
        in_window
    ].astype(np.float32)

    candle_range = hi - lo

    upper_wick = (
        hi - np.maximum(op, cl)
    )

    lower_wick = (
        np.minimum(op, cl) - lo
    )

    np.clip(
        upper_wick,
        0,
        None,
        out=upper_wick
    )

    np.clip(
        lower_wick,
        0,
        None,
        out=lower_wick
    )

    valid = candle_range > 0

    if valid.sum() < 50:
        return None

    candle_range = candle_range[valid]
    upper_wick = upper_wick[valid]
    lower_wick = lower_wick[valid]

    wick_ratio = np.clip(
        (
            upper_wick
            + lower_wick
        )
        / candle_range,
        0.0,
        1.0
    ).astype(np.float32)

    thresh = np.float32(
        NO_WICK_THRESHOLD
    )

    has_upper = (
        upper_wick
        > thresh * candle_range
    )

    has_lower = (
        lower_wick
        > thresh * candle_range
    )

    no_wick_m = (
        ~has_upper
        & ~has_lower
    )

    one_side_m = (
        has_upper
        ^ has_lower
    )

    both_side_m = (
        has_upper
        & has_lower
    )

    penalty = np.select(
        [
            no_wick_m,
            one_side_m,
            both_side_m
        ],
        [
            np.float32(0.0),
            np.float32(PENALTY_ONE_SIDE),
            np.float32(PENALTY_BOTH)
        ],
        default=np.float32(0.0)
    )

    candle_score = (
        1.0
        - wick_ratio
        - penalty
    )

    return {
        'wick_score':
            round(
                float(candle_score.mean()),
                4
            ),

        'avg_wick_ratio':
            round(
                float(wick_ratio.mean()),
                4
            ),

        'no_wick_pct':
            round(
                float(no_wick_m.mean()) * 100,
                1
            ),

        'one_side_pct':
            round(
                float(one_side_m.mean()) * 100,
                1
            ),

        'both_pct':
            round(
                float(both_side_m.mean()) * 100,
                1
            ),

        'candle_count':
            int(valid.sum()),
    }


# =============================================================================
# METRIC 3 — 15-MIN HEIKIN-ASHI DAILY DOMINANCE
# =============================================================================

def compute_ha_dominance(
    data: pd.DataFrame,
    target_date: str
) -> dict | None:

    """
    15-MINUTE HEIKIN-ASHI COLOR DOMINANCE
    Each day independently scored.
    Daily dominance = max(green%, red%).
    Final = mean - VARIANCE_PENALTY * std
    """

    date_obj = datetime.strptime(
        target_date,
        "%Y-%m-%d"
    ).date()

    df = data.copy()

    if df.empty:
        return None

    if df.index.tz is None:
        df.index = (
            df.index
            .tz_localize('UTC')
            .tz_convert('Asia/Kolkata')
        )
    else:
        df.index = df.index.tz_convert('Asia/Kolkata')

    dates = np.array(df.index.date)
    df = df[dates != date_obj].copy()

    if df.empty:
        return None

    unique_dates = sorted(set(df.index.date))

    if len(unique_dates) < 10:
        return None

    last_dates = unique_dates[-HA_PERIOD:]

    daily_dominance = []
    daily_green_pct = []
    daily_red_pct = []
    daily_colors = []

    for day in last_dates:

        day_df = df[df.index.date == day].copy()

        if day_df.empty:
            continue

        bars_15m = (
            day_df[['Open', 'High', 'Low', 'Close']]
            .resample(
                '15min',
                origin='start_day',
                offset='15min'
            )
            .agg({
                'Open': 'first',
                'High': 'max',
                'Low': 'min',
                'Close': 'last'
            })
            .dropna()
        )

        if len(bars_15m) < MIN_HA_CANDLES_PER_DAY:
            continue

        ha_close = (
            bars_15m['Open']
            + bars_15m['High']
            + bars_15m['Low']
            + bars_15m['Close']
        ) / 4.0

        ha_open = np.empty(len(bars_15m), dtype=np.float64)

        ha_open[0] = (
            bars_15m['Open'].iloc[0]
            + bars_15m['Close'].iloc[0]
        ) / 2.0

        for i in range(1, len(bars_15m)):
            ha_open[i] = (
                ha_open[i - 1]
                + ha_close.iloc[i - 1]
            ) / 2.0

        green = ha_close.values > ha_open
        red   = ha_close.values < ha_open

        green_count = int(green.sum())
        red_count   = int(red.sum())
        valid_count = green_count + red_count

        if valid_count < MIN_HA_CANDLES_PER_DAY:
            continue

        green_ratio = green_count / valid_count
        red_ratio   = red_count   / valid_count
        dominance   = max(green_ratio, red_ratio)

        daily_dominance.append(float(dominance))
        daily_green_pct.append(float(green_ratio * 100))
        daily_red_pct.append(float(red_ratio * 100))

        if green_ratio > red_ratio:
            daily_colors.append('GREEN')
        elif red_ratio > green_ratio:
            daily_colors.append('RED')
        else:
            daily_colors.append('BALANCED')

    if len(daily_dominance) < 10:
        return None

    dom_arr  = np.array(daily_dominance, dtype=np.float64)
    mean_dom = float(dom_arr.mean())
    std_dom  = float(dom_arr.std(ddof=1)) if len(dom_arr) > 1 else 0.0
    score    = mean_dom - VARIANCE_PENALTY * std_dom
    worst    = float(dom_arr.min())

    return {
        'ha_dom_score':      round(score,    4),
        'ha_dom_mean':       round(mean_dom, 4),
        'ha_dom_std':        round(std_dom,  4),
        'ha_dom_worst_day':  round(worst,    4),
        'ha_dom_mean_%':     round(mean_dom * 100, 2),
        'ha_dom_worst_%':    round(worst    * 100, 2),
        'ha_days':           len(daily_dominance),
        'ha_daily_dominance':[round(x * 100, 1) for x in daily_dominance],
        'ha_daily_colors':   daily_colors,
        'ha_avg_green_%':    round(float(np.mean(daily_green_pct)), 1),
        'ha_avg_red_%':      round(float(np.mean(daily_red_pct)),   1),
    }


# =============================================================================
# SORTING METRIC — 5-MIN HA PEAK CONSECUTIVE SAME-COLOR STREAK
# =============================================================================

def compute_ha_streak(
    data: pd.DataFrame,
    target_date: str
) -> dict | None:

    """
    ---------------------------------------------------------------------------
    5-MIN HEIKIN-ASHI DAILY PEAK CONSECUTIVE SAME-COLOR STREAK
    ---------------------------------------------------------------------------

    For each of the last 14 trading days:

        1. Take raw 5-minute candles (no resampling).
        2. Convert to Heikin-Ashi.
        3. Scan the full day for the LONGEST unbroken run of the
           same HA color (green or red — direction does NOT matter).
        4. That longest run = the day's peak streak score.

    The rest of the day can be totally random / sideways.
    Only the single best unbroken streak of that day is captured.

    Example:
        G G R R R G G G G G G G G R R R G G
        → longest streak = 9 (greens) → day score = 9

    Final score across 14 days:

        mean(daily_peak_streak)
        -
        VARIANCE_PENALTY × std(daily_peak_streak)

    Stocks that have a strong streak EVERY day rank first.
    Stocks with one lucky long streak but many weak days rank lower.
    ---------------------------------------------------------------------------
    """

    date_obj = datetime.strptime(
        target_date,
        "%Y-%m-%d"
    ).date()

    df = data.copy()

    if df.empty:
        return None

    # -------------------------------------------------------------------------
    # Ensure IST
    # -------------------------------------------------------------------------

    if df.index.tz is None:
        df.index = (
            df.index
            .tz_localize('UTC')
            .tz_convert('Asia/Kolkata')
        )
    else:
        df.index = df.index.tz_convert('Asia/Kolkata')

    # -------------------------------------------------------------------------
    # Remove target date
    # -------------------------------------------------------------------------

    dates = np.array(df.index.date)
    df = df[dates != date_obj].copy()

    if df.empty:
        return None

    # -------------------------------------------------------------------------
    # Get last 14 historical trading days
    # -------------------------------------------------------------------------

    unique_dates = sorted(set(df.index.date))

    if len(unique_dates) < 10:
        return None

    last_dates = unique_dates[-HA_PERIOD:]

    daily_peak_streaks = []
    daily_streak_colors = []

    # -------------------------------------------------------------------------
    # Process EACH DAY independently
    # -------------------------------------------------------------------------

    for day in last_dates:

        day_df = df[df.index.date == day].copy()

        if len(day_df) < MIN_5M_CANDLES_PER_DAY:
            continue

        # -------------------------------------------------------------
        # Heikin-Ashi on raw 5-min candles
        # -------------------------------------------------------------

        op = day_df['Open'].values.astype(np.float64)
        hi = day_df['High'].values.astype(np.float64)
        lo = day_df['Low'].values.astype(np.float64)
        cl = day_df['Close'].values.astype(np.float64)

        n = len(op)

        ha_close = (op + hi + lo + cl) / 4.0

        ha_open = np.empty(n, dtype=np.float64)

        ha_open[0] = (op[0] + cl[0]) / 2.0

        for i in range(1, n):
            ha_open[i] = (
                ha_open[i - 1]
                + ha_close[i - 1]
            ) / 2.0

        # -------------------------------------------------------------
        # Color array
        #   1  = green  (ha_close > ha_open)
        #  -1  = red    (ha_close < ha_open)
        #   0  = doji   (ha_close == ha_open) → breaks streak
        # -------------------------------------------------------------

        colors = np.where(
            ha_close > ha_open,  1,
            np.where(
                ha_close < ha_open, -1, 0
            )
        )

        # -------------------------------------------------------------
        # Find longest consecutive same-color run
        # Doji resets the streak.
        # -------------------------------------------------------------

        max_streak     = 0
        current_streak = 0
        current_color  = 0
        best_color     = 0

        for c in colors:

            if c == 0:
                # doji — reset
                current_streak = 0
                current_color  = 0
                continue

            if c == current_color:
                current_streak += 1
            else:
                current_color  = c
                current_streak = 1

            if current_streak > max_streak:
                max_streak = current_streak
                best_color = current_color

        if max_streak < 3:
            # not meaningful — skip this day
            continue

        daily_peak_streaks.append(float(max_streak))

        daily_streak_colors.append(
            'GREEN' if best_color == 1 else 'RED'
        )

    # -------------------------------------------------------------------------
    # Need enough valid days
    # -------------------------------------------------------------------------

    if len(daily_peak_streaks) < 10:
        return None

    # -------------------------------------------------------------------------
    # Final consistency score
    # -------------------------------------------------------------------------

    arr = np.array(daily_peak_streaks, dtype=np.float64)

    mean_streak = float(arr.mean())

    std_streak = (
        float(arr.std(ddof=1))
        if len(arr) > 1
        else 0.0
    )

    score = mean_streak - VARIANCE_PENALTY * std_streak

    worst_streak = float(arr.min())

    return {

        # PRIMARY SORTING SCORE
        'ha_streak_score':
            round(score, 4),

        # Average peak streak across days
        'ha_streak_mean':
            round(mean_streak, 2),

        # Consistency (lower = more consistent)
        'ha_streak_std':
            round(std_streak, 2),

        # Weakest day
        'ha_streak_worst':
            int(worst_streak),

        # Number of valid days used
        'ha_streak_days':
            len(daily_peak_streaks),

        # Per-day breakdown
        'ha_daily_streaks':
            [int(x) for x in daily_peak_streaks],

        'ha_streak_colors':
            daily_streak_colors,
    }


# =============================================================================
# PER-STOCK ANALYSIS
# =============================================================================

def analyze(
    symbol: str,
    target_date: str,
    data: pd.DataFrame | None = None
) -> dict | None:

    if data is None:
        data = fetch_data(symbol, target_date)

    if data is None or data.empty:
        return None

    # -------------------------------------------------------------------------
    # ADR
    # -------------------------------------------------------------------------

    daily_bars = _build_daily_bars(data, target_date)
    adr = compute_adr(daily_bars)

    if adr is None or adr < MIN_ADR_PCT:
        return None

    # -------------------------------------------------------------------------
    # WICK
    # -------------------------------------------------------------------------

    ws = compute_wick_score(data, target_date)

    if ws is None:
        return None

    # -------------------------------------------------------------------------
    # 15-MIN HA DOMINANCE
    # -------------------------------------------------------------------------

    ha = compute_ha_dominance(data, target_date)

    if ha is None:
        return None

    # -------------------------------------------------------------------------
    # 5-MIN HA STREAK (SORTING METRIC)
    # -------------------------------------------------------------------------

    streak = compute_ha_streak(data, target_date)

    if streak is None:
        return None

    # -------------------------------------------------------------------------
    # RESULT
    # -------------------------------------------------------------------------

    return {

        'symbol':
            symbol
            .replace('.NS', '')
            .replace('.BO', ''),

        'adr%':
            adr,

        # ---------------------------------------------------------------------
        # SORTING METRIC — 5-MIN HA PEAK STREAK
        # ---------------------------------------------------------------------

        'ha_streak_score':
            streak['ha_streak_score'],

        'ha_streak_mean':
            streak['ha_streak_mean'],

        'ha_streak_std':
            streak['ha_streak_std'],

        'ha_streak_worst':
            streak['ha_streak_worst'],

        'ha_streak_days':
            streak['ha_streak_days'],

        # ---------------------------------------------------------------------
        # 15-MIN HA DOMINANCE
        # ---------------------------------------------------------------------

        'ha_dom_score':
            ha['ha_dom_score'],

        'ha_dom_mean_%':
            ha['ha_dom_mean_%'],

        'ha_dom_worst_%':
            ha['ha_dom_worst_%'],

        'ha_days':
            ha['ha_days'],

        'ha_avg_green_%':
            ha['ha_avg_green_%'],

        'ha_avg_red_%':
            ha['ha_avg_red_%'],

        # ---------------------------------------------------------------------
        # WICK
        # ---------------------------------------------------------------------

        'wick_score':
            ws['wick_score'],

        'avg_wick_ratio':
            ws['avg_wick_ratio'],

        'no_wick_%':
            ws['no_wick_pct'],

        'one_side_%':
            ws['one_side_pct'],

        'both_side_%':
            ws['both_pct'],

        'candles':
            ws['candle_count'],
    }


# =============================================================================
# THREAD WORKER
# =============================================================================

def _worker(
    sym: str,
    target_date: str,
    prefetched: dict
) -> tuple[str, dict | None]:

    data = prefetched.get(sym)

    result = analyze(
        sym,
        target_date,
        data=data
    )

    return sym, result


# =============================================================================
# CHUNKING
# =============================================================================

def _chunked(lst: list, n: int):

    for i in range(0, len(lst), n):
        yield lst[i:i + n]


# =============================================================================
# MAIN
# =============================================================================

def run(symbols: list, target_date: str):

    print(f"\n{'=' * 120}")

    print(
        f"📊 ADR + WICK + 15-MIN HA DOMINANCE + 5-MIN HA STREAK RANKER"
        f" | {target_date}"
    )

    print()

    print(
        f"    ADR%         : 14-day Average Daily Range | Filter >= {MIN_ADR_PCT}%"
    )

    print(
        "    Wick Score   : All 5-min candles in last 14 trading days"
    )

    print(
        f"    HA Dominance : 15-min Heikin-Ashi | Last {HA_PERIOD} days"
        f" | Daily dominance = max(Green%, Red%)"
    )

    print(
        f"    HA Streak    : 5-min Heikin-Ashi | Last {HA_PERIOD} days"
    )

    print(
        "                   Each day → find LONGEST unbroken same-color streak"
    )

    print(
        "                   Rest of day can be random — only peak streak counts"
    )

    print(
        "                   Green OR red — direction does not matter"
    )

    print(
        f"                   Score = mean(daily peak streak)"
        f" - {VARIANCE_PENALTY}×std"
    )

    print(
        "                   Consistent high streak EVERY day = high rank"
    )

    print(
        f"    Rank         : ha_streak_score DESCENDING"
    )

    print(
        f"    Auto-filter  : both_side_% > {MIN_BOTH_SIDE_PCT}%"
    )

    print(
        f"    Workers      : {MAX_WORKERS} | Batch: {BATCH_SIZE} | Cache: {CACHE_DIR}/"
    )

    print(f"{'=' * 120}\n")

    # =========================================================================
    # PHASE 1 — PREFETCH
    # =========================================================================

    print(
        f"⬇️   Prefetching {len(symbols)} symbols "
        f"in batches of {BATCH_SIZE}...",
        flush=True
    )

    prefetched = {}

    for batch in _chunked(symbols, BATCH_SIZE):
        prefetched.update(fetch_batch(batch, target_date))

    cache_hits = sum(1 for s in symbols if s in prefetched)

    print(
        f"    ✅ Cache/batch hits : {cache_hits}/{len(symbols)} "
        f"({len(symbols) - cache_hits} freshly downloaded)\n"
    )

    # =========================================================================
    # PHASE 2 — COMPUTE
    # =========================================================================

    print(
        f"⚙️   Computing metrics with {MAX_WORKERS} parallel threads...\n"
    )

    rows    = []
    rejects = []
    done    = 0

    with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:

        futures = {
            executor.submit(_worker, sym, target_date, prefetched): sym
            for sym in symbols
        }

        for future in as_completed(futures):

            sym  = futures[future]
            done += 1

            try:
                _, r = future.result()
            except Exception:
                r = None

            if r:

                status = (
                    f"OK  "
                    f"ADR={r['adr%']:.2f}%  "
                    f"streak={r['ha_streak_score']:.2f} "
                    f"(mean={r['ha_streak_mean']:.1f} "
                    f"std={r['ha_streak_std']:.1f} "
                    f"worst={r['ha_streak_worst']})  "
                    f"HA_dom={r['ha_dom_mean_%']:.1f}%  "
                    f"wick={r['wick_score']:.4f}  "
                    f"both={r['both_side_%']:.1f}%"
                )

                rows.append(r)

            else:

                status = (
                    "-- skipped "
                    "(no data / ADR / insufficient HA bars)"
                )

                rejects.append(sym)

            print(
                f"  [{done:3d}/{len(symbols)}] {sym:<15} {status}",
                flush=True
            )

    # =========================================================================
    # PHASE 3 — RANK
    # =========================================================================

    if not rows:
        print("\n❌ No valid results.")
        return None

    df = pd.DataFrame(rows)

    # =========================================================================
    # PRIMARY SORT
    #
    # ha_streak_score = mean(daily peak streak) - VARIANCE_PENALTY * std
    #
    # Higher = reliably has a long unbroken same-color streak every day
    # =========================================================================

    df = df.sort_values(
        'ha_streak_score',
        ascending=False
    ).reset_index(drop=True)

    df.insert(0, 'Rank', df.index + 1)

    pd.set_option('display.max_columns', None)
    pd.set_option('display.width', 300)
    pd.set_option('display.float_format', '{:.4f}'.format)

    # =========================================================================
    # FINAL LIST
    # =========================================================================

    print(f"\n{'=' * 120}")

    print(
        f"🏆 FINAL RANKED LIST | {len(df)} stocks | {target_date}"
    )

    print(
        "    Sorted by 5-min HA Peak Consecutive Same-Color Streak (14-day consistency)"
    )

    print(
        f"    Streak Score = mean(daily peak streak) - {VARIANCE_PENALTY}×std"
    )

    print(
        "    High consistent streak EVERY day = ranks first"
    )

    print(f"{'=' * 120}")

    print(df.to_string(index=False))

    # =========================================================================
    # AVERAGES
    # =========================================================================

    print("\n📈 Averages across ranked stocks:")

    print(f"   ADR%              : {df['adr%'].mean():.2f}%")
    print(f"   HA Streak Score   : {df['ha_streak_score'].mean():.2f}")
    print(f"   HA Streak Mean    : {df['ha_streak_mean'].mean():.2f} candles")
    print(f"   HA Streak Std     : {df['ha_streak_std'].mean():.2f}")
    print(f"   HA Streak Worst   : {df['ha_streak_worst'].mean():.1f} candles")
    print(f"   HA Dom Mean       : {df['ha_dom_mean_%'].mean():.2f}%")
    print(f"   HA Dom Worst      : {df['ha_dom_worst_%'].mean():.2f}%")
    print(f"   Wick Score        : {df['wick_score'].mean():.4f}")
    print(f"   Both-Side %       : {df['both_side_%'].mean():.1f}%")

    # =========================================================================
    # BOTH-SIDE FILTER
    # =========================================================================

    print(f"\n{'=' * 120}")

    print(f"🎯 AUTO-FILTER | both_side_% > {MIN_BOTH_SIDE_PCT}%")

    print(f"{'=' * 120}")

    df_filtered = df[
        df['both_side_%'] > MIN_BOTH_SIDE_PCT
    ].copy().reset_index(drop=True)

    df_filtered['Rank'] = df_filtered.index + 1

    if df_filtered.empty:

        print(
            f"⚠️ No stocks passed both_side_% > {MIN_BOTH_SIDE_PCT}% filter."
        )

    else:

        print(
            f"✅ {len(df_filtered)} stock(s) with both_side_% > {MIN_BOTH_SIDE_PCT}%\n"
        )

        print(df_filtered.to_string(index=False))

    # =========================================================================
    # SAVE
    # =========================================================================

    fname   = f"adr_wick_ha_streak_{target_date.replace('-', '')}.csv"
    fname_f = f"adr_wick_ha_streak_{target_date.replace('-', '')}_both50.csv"

    df.to_csv(fname, index=False)
    df_filtered.to_csv(fname_f, index=False)

    print(f"\n💾 Saved: {fname}")
    print(f"💾 Saved: {fname_f}")

    if rejects:
        print(
            f"\n⚠️ Skipped ({len(rejects)}): "
            f"ADR / no data / thin HA history"
        )

    return df_filtered


# =============================================================================
# ENTRY POINT
# =============================================================================

if __name__ == "__main__":

    DEFAULT = [
       "360ONE", "3MINDIA", "AAVAS", "ACMESOLAR", "AGI", "ASKAUTOLTD", "AUBANK", "AWFIS",
               "AADHARHFC", "AARTIDRUGS", "AARTIIND", "AARTIPHARM", "ABB", "ABBOTINDIA", "ACC",
               "ACE", "ACUTAAS", "ADANIENSOL", "ADANIENT", "ADANIGREEN", "ADANIPORTS", "ADANIPOWER",
               "ATGL", "AWL", "ABCAPITAL", "ABFRL", "ABREL", "ABSLAMC", "AVL", "ADVENZYMES",
               "AEGISLOG", "AETHER", "AFCONS", "AFFLE", "AHLUCONT", "AIAENG", "AJANTPHARM", "AKUMS",
               "APLLTD", "ALIVUS", "ALKEM", "ALKYLAMINE", "ALLCARGO", "ABDL",
               "ALOKINDS", "ARE&M", "AMBER", "AMBUJACEM", "ANANDRATHI", "TARC", "ANANTRAJ",
               "ANGELONE", "APARINDS", "PARKHOTELS", "APLAPOLLO", "APOLLOHOSP", "APOLLOTYRE",
               "APTUS", "ACI", "ARVINDFASN", "ARVIND", "ASAHIINDIA", "ASHOKLEY", "ASHOKA",
               "ASIANPAINT", "ASTERDM", "ASTRAMICRO", "ASTRAL", "ASTRAZEN", "ATUL", "AURIONPRO",
               "AUROPHARMA", "AIIL", "AVALON", "AVANTIFEED", "DMART", "AXISBANK", "AZAD", "BSE",
               "BAJAJ-AUTO", "BAJFINANCE", "BAJAJFINSV", "BAJAJHIND", "BAJAJHLDNG", "BAJAJHFL",
               "BALAMINES", "BALKRISIND", "BALRAMCHIN", "BALUFORGE", "BANCOINDIA", "BANDHANBNK",
               "BANKBARODA", "BANKINDIA", "MAHABANK", "BANSALWIRE", "BASF", "BATAINDIA", "BAYERCROP",
               "BEML", "BERGEPAINT", "BEPL", "BBL", "BDL", "BEL", "BHARATFORG", "BHEL", "BPCL",
               "BHARTIARTL", "BHARTIHEXA", "BIKAJI", "BIOCON", "BIRLACORPN", "BSOFT", "BLS",
               "BLUEDART", "BLUEJET", "BLUESTARCO", "BBTC", "BOMDYEING", "BOROLTD", "BORORENEW",
               "BOSCHLTD", "FIRSTCRY", "BRIGADE", "BRITANNIA", "MAPMYINDIA", "CGPOWER", "CIEINDIA",
               "CMSINFO", "CSBBANK", "CAMPUS", "CANFINHOME", "CANBK", "CAPLIPOINT", "CGCL",
               "CARBORUNIV", "CARTRADE", "CASTROLIND", "CCL", "CEATLTD", "CEIGALL", "CELLO",
               "CEMPRO", "CENTRALBK", "CDSL", "CENTURYPLY", "CERA", "CESC", "CHALET", "CHAMBLFERT",
               "CHEMPLASTS", "CHENNPETRO", "CHOICEIN", "CHOLAHLDNG", "CHOLAFIN",
               "CIPLA", "CUB", "CLEAN", "COALINDIA", "COCHINSHIP", "COFORGE", "COHANCE", "COLPAL",
               "CAMS", "CONCORDBIO", "CONCOR", "COROMANDEL", "CRAFTSMAN", "CREDITACC", "CRISIL",
               "CROMPTON", "CUMMINSIND", "CYIENTDLM", "CYIENT", "DBREALTY", "DCXINDIA", "DABUR",
               "DALBHARAT", "DATAPATTNS", "DATAMATICS", "DCBBANK", "DCMSHRIRAM", "DEEPAKFERT",
               "DEEPAKNTR", "DELHIVERY", "DEVYANI", "DBL", "DCAL", "DIVISLAB", "DIXON",
               "DLF", "DODLA", "DOMS", "LALPATHLAB", "DRREDDY", "DYNAMATECH", "EPL", "EASEMYTRIP",
               "ECLERX", "EDELWEISS", "EICHERMOT", "EIDPARRY", "EIHOTEL", "ELECON", "EMIL",
               "ELECTCAST", "ELGIEQUIP", "EMAMILTD", "EMBDL", "EMCURE", "ENDURANCE", "ENGINERSIN",
               "ENTERO", "EIEL", "EPIGRAL", "EQUITASBNK", "ERIS", "ESCORTS", "ETERNAL", "ETHOSLTD",
               "EUREKAFORB", "EXIDEIND", "NYKAA", "FDC", "FACT", "FIEMIND", "FINEORG", "FCL",
               "FINCABLES", "FINPIPE", "FSL", "FIVESTAR", "FORCEMOT", "FORTIS", "GRINFRA", "GVT&D",
               "GMMPFAUDLR", "GMRAIRPORT", "GMRP&UI", "GABRIEL", "GAIL", "GANESHHOU", "GANECOS",
               "GRSE", "GRWRHITECH", "GARFIBRES", "GATEWAY", "GICRE", "GHCL", "GILLETTE", "GLAND",
               "GLAXO", "GLENMARK", "MEDANTA", "GODIGIT", "GPIL", "GODFRYPHLP", "GODREJAGRO",
               "GODREJCP", "GODREJIND", "GODREJPROP", "GOKEX", "GOPAL", "GRANULES", "GRAPHITE",
               "GRASIM", "GRAVITA", "GREAVESCOT", "GREENPANEL", "GREENPLY", "GAEL", "FLUOROCHEM",
               "GMDCLTD", "GNFC", "GPPL", "GSFC", "GULFOILLUB", "HGINFRA",
               "HBLENGINE", "HDFCAMC", "HDFCLIFE", "HAPPSTMNDS", "HATHWAY", "HAVELLS", "HCLTECH",
               "HDFCBANK", "HCG", "HEG", "HEIDELBERG", "HEMIPROP", "HERITGFOOD", "HEROMOTOCO",
               "HIKAL", "HFCL", "HSCL", "HINDALCO", "HAL", "HCC", "HINDCOPPER", "HINDPETRO",
               "HINDUNILVR", "HINDZINC", "POWERINDIA", "HOMEFIRST", "HONASA", "HONAUT", "HUDCO",
               "HYUNDAI", "ICICIGI", "IDFCFIRSTB", "IIFLCAPS", "ISGEC", "ICICIBANK", "ICICIPRULI",
               "IDBI", "IDEA", "IFBIND", "IFCI", "IIFL", "IMAGICAA", "INDGN", "INDIAGLYCO",
               "INDIASHLTR", "INDIAMART", "INDIANB", "IEX", "IMFA", "IOC", "IOB", "IRCTC", "IRFC",
               "IREDA", "INDIGOPNTS", "ICIL", "IGL", "INDUSTOWER", "INDUSINDBK",
               "NAUKRI", "INFY", "INGERRAND", "INNOVACAP", "INOXGREEN", "INOXINDIA", "INOXWIND",
               "INTELLECT", "INDIGO", "IGIL", "IKS", "IONEXCHANG", "IPCALAB", "IRB", "IRCON",
               "ITC", "ITI", "JKIL", "JSWINFRA", "JTLIND", "JAIBALAJI", "JAICORPLTD", "JISLJALEQS",
               "JPPOWER", "JAMNAAUTO", "JSFB", "JBMA", "JINDALSAW", "JSL",
               "JINDALSTEL", "JINDWORLD", "JIOFIN", "JKCEMENT", "JKLAKSHMI", "JKPAPER", "JKTYRE",
               "JMFINANCIL", "JSWENERGY", "JSWHL", "JSWSTEEL", "JUBLFOOD", "JUBLINGREA",
               "JUBLPHARMA", "JWL", "JUSTDIAL", "JYOTHYLAB", "JYOTICNC", "KPRMILL", "KFINTECH",
               "KPIGREEN", "KPITTECH", "KSB", "KAJARIACER", "KPIL", "KALYANKJIL", "KSL",
               "KANSAINER", "KARURVYSYA", "KSCL", "KAYNES", "KEC", "KEI", "KIRLOSBROS", "KIRLOSENG",
               "KIRLPNU", "KNRCON", "KOTAKBANK", "KRBL", "KIMS", "LTFOODS", "LTF", "LTTS", "LMW",
               "LT", "LATENTVIEW", "LAURUSLABS", "LXCHEM", "IXIGO", "LEMONTREE", "LICHSGFIN",
               "LICI", "LINDEINDIA", "LLOYDSENGG", "LLOYDSENT", "LLOYDSME", "LUPIN", "LUXIND",
               "MSTCLTD", "MTARTECH", "LODHA", "MGL", "MAHSCOOTER", "MAHSEAMLES", "M&MFIN", "M&M",
               "MAHLIFE", "MANINFRA", "MANAPPURAM", "MRPL", "MANKIND", "MARICO", "MARKSANS",
               "MARUTI", "MASTEK", "MAXESTATES", "MFSL", "MAXHEALTH", "MAZDOCK", "MEDPLUS",
               "METROPOLIS", "MINDACORP", "MIDHANI", "MMTC", "MOIL", "MOTHERSON", "MSUMI",
               "MOTILALOFS", "MPHASIS", "MRF", "BECTORFOOD", "MCX", "MUTHOOTFIN", "NSLNISP",
               "NTPCGREEN", "NH", "NATCOPHARM", "NATIONALUM", "NFL", "NAVA", "NAVINFLUOR", "NAZARA",
               "NBCC", "NCC", "NEOGEN", "NESCO", "NESTLEIND", "NETWEB", "NETWORK18", "NEULANDLAB",
               "NIACL", "NEWGEN", "NHPC", "NAM-INDIA", "NIVABUPA", "NLCINDIA", "NMDC", "NOCIL",
               "NTPC", "NUVAMA", "NUVOCO", "OBEROIRLTY", "ONGC", "OIL", "OLAELEC", "OLECTRA",
               "PAYTM", "OPTIEMUS", "OFSS", "ORCHPHARMA", "ORIENTCEM", "PNGJL", "POLICYBZR",
               "PCBL", "PTCIL", "PVRINOX", "PAGEIND", "PAISALO", "PARADEEP", "PARAS", "PATANJALI",
               "PATELENG", "PCJEWELLER", "PGIL", "PERSISTENT", "PETRONET", "PFIZER", "PGEL",
               "PIIND", "PIDILITIND", "PPLPHARMA", "PNBHOUSING", "PNCINFRA", "POLYMED",
               "POLYCAB", "POLYPLEX", "POONAWALLA", "PFC", "POWERGRID", "POWERMECH", "PRAJIND",
               "PREMIERENE", "PRESTIGE", "PRICOLLTD", "PRINCEPIPE", "PRSMJOHNSN", "PRUDENT",
               "PTC", "PNB", "RRKABEL", "RHIM", "RADICO", "RVNL", "RAILTEL", "RAIN", "RAINBOW",
               "RAJESHEXPO", "RALLIS", "RKFORGE", "RCF", "RATEGAIN", "RTNINDIA", "RTNPOWER",
               "RAYMONDLSL", "RAYMOND", "RBLBANK", "REDINGTON", "REDTAPE", "REFEX", "RELIANCE",
               "RELINFRA", "RPOWER", "RELIGARE", "RESPONIND", "RBA", "RITES", "ROSSARI", "ROUTE",
               "RECLTD", "SBFC", "SBICARD", "SBILIFE", "SAFARI", "SAGILITY", "SAILIFE", "SAMHI",
               "SAMMAANCAP", "SANOFICONR", "SANOFI", "SANSERA", "SAPPHIRE", "SARDAEN", "SAREGAMA",
               "SCHAEFFLER", "SCHNEIDER", "SENCO", "SHAILY", "SHAKTIPUMP", "SHARDACROP",
               "SHAREINDIA", "SFL", "SHILPAMED", "SCI", "SBCL", "SHOPERSTOP", "SHREECEM", "RENUKA",
               "SHRIRAMFIN", "SHRIPISTON", "SHYAMMETL", "SIEMENS", "SIGNATURE", "SJVN", "SKFINDIA",
               "SKIPPER", "SOBHA", "SOLARINDS", "SONACOMS", "SONATSOFTW", "SPANDANA", "SRF",
               "STARCEMENT", "STARHEALTH", "SBIN", "SAIL", "SWSOLAR", "STLTECH", "STAR",
               "STYLAMIND", "SUBROS", "SUDARSCHEM", "SULA", "SUMICHEM", "SPARC", "SUNPHARMA",
               "SUNTV", "SUNDARMFIN", "SUNDRMFAST", "SUNFLAG", "SUNTECK", "SUPRAJIT", "SUPREMEIND",
               "SUPRIYA", "SURYAROSNI", "SUZLON", "SWANCORP", "SWIGGY", "SYMPHONY", "SYNGENE",
               "SYRMA", "TATACONSUM", "TBOTEK", "TVSSCS", "TANLA", "TATACHEM", "TATACOMM", "TCS",
               "TATAELXSI", "TATAINVEST", "TMPV", "TATAPOWER", "TATASTEEL", "TATATECH", "TTML",
               "TDPOWERSYS", "TEAMLEASE", "TECHM", "TECHNOE", "TIIL", "TEGA", "TEJASNET", "TEXRAIL",
               "THANGAMAYL", "ANUP", "FEDERALBNK", "GESHIP", "INDIACEM", "INDHOTEL", "J&KBANK",
               "KTKBANK", "ORISSAMINE", "PHOENIXLTD", "RAMCOCEM", "SOUTHBANK", "THERMAX",
               "TIRUMALCHM", "THOMASCOOK", "TI", "TIMETECHNO", "TIMKEN", "TIPSMUSIC", "TITAGARH",
               "TITAN", "TORNTPHARM", "TORNTPOWER", "TARIL", "TRANSRAILL", "TRENT", "TRIDENT",
               "TRIVENI", "TRITURBINE", "TIINDIA", "TVSMOTOR", "UTIAMC", "UCOBANK", "UJJIVANSFB",
               "ULTRACEMCO", "UNIMECH", "UNIONBANK", "UBL", "UNITDSPR", "UNOMINDA", "UPL",
               "USHAMART", "VGUARD", "VMART", "WABAG", "VAIBHAVGBL", "VTL", "VARROC", "VBL",
               "MANYAVAR", "VEDL", "VENTIVE", "VENUSPIPES", "VESUVIUS", "VIJAYA", "VIPIND", "VMM",
               "VOLTAMP", "VOLTAS", "VSTIND", "WAAREEENER", "WEBELSOLAR", "WELCORP", "WELENT",
               "WELSPUNLIV", "WESTLIFE", "WHIRLPOOL", "WIPRO", "WOCKPHARMA", "WONDERLA",
               "YATHARTH", "YESBANK", "ZFCVINDIA", "ZAGGLE", "ZEEL", "ZENTEC", "ZENSARTECH",
               "BLACKBUCK", "ZYDUSLIFE", "ZYDUSWELL", "EMUDHRA"
    ]

    print("\n" + "=" * 120)
    print("📊 ADR + WICK + 15-MIN HA DOMINANCE + 5-MIN HA STREAK RANKER")
    print("    ADR >= 3.3%")
    print("    15-min Heikin-Ashi daily color dominance (diagnostic)")
    print("    5-min Heikin-Ashi daily peak consecutive same-color streak (SORTING)")
    print("    Every day judged independently")
    print("    Green OR red — direction does not matter")
    print("    Rest of day can be random — only the peak streak of the day counts")
    print("    High streak consistently EVERY day = high rank")
    print(f"    Score = mean(daily peak streak) - {VARIANCE_PENALTY}×std")
    print(f"    Sort = ha_streak_score DESC")
    print(f"    Auto-filter = both_side_% > {MIN_BOTH_SIDE_PCT}%")
    print("=" * 120)

    choice = input(
        "\nSymbols (comma-separated) or Enter for default list: "
    ).strip()

    syms = (
        [s.strip().upper() for s in choice.split(",") if s.strip()]
        if choice
        else DEFAULT
    )

    date_input = input("Target date (YYYY-MM-DD): ").strip()

    try:
        datetime.strptime(date_input, "%Y-%m-%d")
    except ValueError:
        print("❌ Invalid date. Use YYYY-MM-DD")
        exit()

    run(syms, date_input)
 