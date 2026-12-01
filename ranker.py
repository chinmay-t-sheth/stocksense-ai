"""
============================================================================
TWO-PASS INTRADAY RANKER: MAGNITUDE (Pass 1) + TREND-PERSISTENCE (Pass 2)
============================================================================

Pass 1 — MAGNITUDE: Measures how aggressively a stock moves intraday.
  For each trading day, captures snap (9:20 AM) and EOD (3:15 PM) prices,
  calculates daily % move, then scores based on frequency of large moves
  (2%+ and 3%+ thresholds) using percentile ranking across all stocks.

Pass 2 — TREND-PERSISTENCE (original): Measures R² trend quality + HA consistency.
  Direction-agnostic; rewards diagonal trending days, penalizes sideways/choppy.

Final combined score = 50% MagNorm + 50% TrendNorm (both percentile-ranked).

Only completed trading sessions are scored: today is excluded until the close,
and days with too few bars are ignored by both passes. All stocks in one result
share the same "as of" date.

The score describes past intraday behaviour. It has not been backtested and is
not a forecast.
============================================================================
"""

import logging
from datetime import datetime, time
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import yfinance as yf

logger = logging.getLogger("stocksense.ranker")
IST = ZoneInfo("Asia/Kolkata")

# ---------------------------------------------------------------------------
# CONFIG
# ---------------------------------------------------------------------------

LOOKBACK_DAYS = 59
INTERVAL = "5m"

MIN_BARS_PER_DAY = 40
MIN_TOTAL_DAYS = 15
MAX_CONSECUTIVE_FAILURES = 25

SESSION_START = time(9, 15)
SESSION_END = time(15, 30)

# ── Magnitude thresholds (Pass 1) ───────────────────────────────────────
SNAP_H, SNAP_M = 9, 20    # 9:20 AM
EOD_H, EOD_M = 15, 15     # 3:15 PM (changed from 3:30 to match Dart)
MIN_MAG_OBS = 5           # minimum valid days for magnitude
MAG_THRESH_2 = 2.0        # 2% threshold
MAG_THRESH_3 = 3.0        # 3% threshold

# Magnitude score weights
W_P2 = 0.50    # pAbs2 weight
W_P3 = 0.30    # pAbs3 weight
W_MABS = 0.20  # meanAbs weight

# ── Trend-persistence (Pass 2) ──────────────────────────────────────────
R2_CURVE_POWER = 2
HA_CURVE_POWER = 3
W_R2 = 0.50
W_HA = 0.50

# ── Final combined weights ──────────────────────────────────────────────
W_MAG = 0.50   # magnitude weight in final combined score
W_TREND = 0.50 # trend-persistence weight in final combined score

# ── Canonical symbol universe for ranking ───────────────────────────────
RANKER_SYMBOLS = [
    "360ONE", "ABB", "APLAPOLLO", "AUBANK", "ADANIENSOL", "ADANIENT",
    "ADANIGREEN", "ADANIPORTS", "ADANIPOWER", "ABCAPITAL", "ALKEM",
    "AMBER", "AMBUJACEM", "ANGELONE", "APOLLOHOSP", "ASHOKLEY",
    "ASIANPAINT", "ASTRAL", "AUROPHARMA", "DMART", "AXISBANK",
    "BSE", "BAJAJ-AUTO", "BAJFINANCE", "BAJAJFINSV", "BAJAJHLDNG",
    "BANDHANBNK", "BANKBARODA", "BANKINDIA", "BDL", "BEL",
    "BHARATFORG", "BHEL", "BPCL", "BHARTIARTL", "BIOCON",
    "BLUESTARCO", "BOSCHLTD", "BRITANNIA", "CGPOWER", "CANBK",
    "CDSL", "CHOLAFIN", "CIPLA", "COALINDIA", "COCHINSHIP",
    "COFORGE", "COLPAL", "CAMS", "CONCOR", "CROMPTON", "CUMMINSIND",
    "DLF", "DABUR", "DALBHARAT", "DELHIVERY", "DIVISLAB", "DIXON",
    "DRREDDY", "ETERNAL", "EICHERMOT", "EXIDEIND", "FORCEMOT",
    "NYKAA", "FORTIS", "GAIL", "GMRAIRPORT", "GLENMARK",
    "GODFRYPHLP", "GODREJCP", "GODREJPROP", "GRASIM", "HCLTECH",
    "HDFCAMC", "HDFCBANK", "HDFCLIFE", "HAVELLS", "HEROMOTOCO",
    "HINDALCO", "HAL", "HINDPETRO", "HINDUNILVR", "HINDZINC",
    "POWERINDIA", "HYUNDAI", "ICICIBANK", "ICICIGI", "ICICIPRULI",
    "IDFCFIRSTB", "ITC", "INDIANB", "IEX", "IOC", "IRFC", "IREDA",
    "INDUSTOWER", "INDUSINDBK", "NAUKRI", "INFY", "INOXWIND",
    "INDIGO", "JINDALSTEL", "JSWENERGY", "JSWSTEEL", "JIOFIN",
    "JUBLFOOD", "KEI", "KPITTECH", "KALYANKJIL", "KAYNES",
    "KFINTECH", "KOTAKBANK", "LTF", "LICHSGFIN", "LTM", "LT",
    "LAURUSLABS", "LICI", "LODHA", "LUPIN", "M&M", "MANAPPURAM",
    "MANKIND", "MARICO", "MARUTI", "MFSL", "MAXHEALTH", "MAZDOCK",
    "MOTILALOFS", "MPHASIS", "MCX", "MUTHOOTFIN", "NBCC", "NHPC",
    "NMDC", "NTPC", "NATIONALUM", "NESTLEIND", "NAM-INDIA", "NUVAMA",
    "OBEROIRLTY", "ONGC", "OIL", "PAYTM", "OFSS", "POLICYBZR",
    "PGEL", "PIIND", "PNBHOUSING", "PAGEIND", "PATANJALI",
    "PERSISTENT", "PETRONET", "PIDILITIND", "POLYCAB", "PFC",
    "POWERGRID", "PREMIERENE", "PRESTIGE", "PNB", "RBLBANK",
    "RECLTD", "RVNL", "RELIANCE", "SBICARD", "SBILIFE",
    "SHREECEM", "SRF", "MOTHERSON", "SHRIRAMFIN", "SIEMENS",
    "SOLARINDS", "SONACOMS", "SBIN", "SAIL", "SUNPHARMA",
    "SUPREMEIND", "SUZLON", "SWIGGY", "TATACONSUM", "TVSMOTOR",
    "TCS", "TATAELXSI", "TMPV", "TATAPOWER", "TATASTEEL", "TECHM",
    "FEDERALBNK", "INDHOTEL", "PHOENIXLTD", "TITAN", "TORNTPHARM",
    "TRENT", "TIINDIA", "UNOMINDA", "UPL", "ULTRACEMCO", "UNIONBANK",
    "UNITDSPR", "VBL", "VEDL", "VMM", "IDEA", "VOLTAS",
    "WAAREEENER", "WIPRO", "YESBANK", "ZYDUSLIFE",
]

# ---------------------------------------------------------------------------
# UTILITY: Percentile ranking
# ---------------------------------------------------------------------------

def percentile_rank(values: list) -> list:
    """
    Rank each value from 0-100 within the list.
    Highest value gets 100, lowest gets 0. Ties get same rank.
    None/NaN entries → 0.
    """
    n = len(values)
    if n <= 1:
        return [50.0] * n

    # Filter valid entries
    indexed = [(i, v) for i, v in enumerate(values) if v is not None and not (isinstance(v, float) and np.isnan(v))]
    if not indexed:
        return [0.0] * n

    indexed.sort(key=lambda x: x[1])
    k = len(indexed)
    ranks = [0.0] * n
    position = 0
    while position < k:
        end = position + 1
        while end < k and indexed[end][1] == indexed[position][1]:
            end += 1
        average_position = (position + end - 1) / 2
        percentile = (average_position / (k - 1)) * 100.0 if k > 1 else 50.0
        for tied in range(position, end):
            ranks[indexed[tied][0]] = percentile
        position = end
    return ranks


def normalize_0_100(values: list) -> list:
    """Normalize a list of numbers to [0, 100]."""
    valid = [v for v in values if v is not None and not (isinstance(v, float) and np.isnan(v))]
    if not valid:
        return [None] * len(values)
    mn, mx = min(valid), max(valid)
    if mx == mn:
        return [50.0 if v is not None and not (isinstance(v, float) and np.isnan(v)) else None
                for v in values]
    return [((v - mn) / (mx - mn) * 100.0)
            if v is not None and not (isinstance(v, float) and np.isnan(v)) else None
            for v in values]


# ---------------------------------------------------------------------------
# DATA
# ---------------------------------------------------------------------------

def clean_symbol(symbol: str) -> str:
    symbol = str(symbol).strip().upper()
    if not symbol.endswith('.NS') and not symbol.endswith('.BO'):
        symbol += '.NS'
    return symbol


def fetch_intraday(symbol: str) -> pd.DataFrame:
    try:
        data = yf.download(
            clean_symbol(symbol),
            period=f"{LOOKBACK_DAYS}d",
            interval=INTERVAL,
            auto_adjust=True,
            progress=False,
            timeout=15,
        )
        if data is None or data.empty:
            return None

        if isinstance(data.columns, pd.MultiIndex):
            data.columns = data.columns.get_level_values(0)

        data = data.dropna()
        if len(data) < MIN_BARS_PER_DAY * MIN_TOTAL_DAYS:
            return None

        for col in ['Open', 'High', 'Low', 'Close']:
            if col in data.columns and isinstance(data[col], pd.DataFrame):
                data[col] = data[col].iloc[:, 0]

        if 'Open' not in data.columns:
            data['Open'] = data['Close'].shift(1).fillna(data['Close'])
        if 'High' not in data.columns:
            data['High'] = data[['Open', 'Close']].max(axis=1)
        if 'Low' not in data.columns:
            data['Low'] = data[['Open', 'Close']].min(axis=1)

        return data
    except Exception as exc:
        logger.warning("Intraday download failed for %s: %s", symbol, exc)
        return None


# ---------------------------------------------------------------------------
# PASS 1: MAGNITUDE LOGIC
# ---------------------------------------------------------------------------

def to_ist(index: pd.DatetimeIndex) -> pd.DatetimeIndex:
    """Convert bar timestamps to India time. Naive timestamps are treated as UTC."""
    if index.tz is None:
        index = index.tz_localize('UTC')
    return index.tz_convert('Asia/Kolkata')


def completed_sessions(data: pd.DataFrame, now: datetime = None) -> pd.DataFrame:
    """Keep regular-hours bars from sessions that are finished and long enough.

    Without this, a run during market hours would score a few minutes of today
    as if it were a whole trading day.
    """
    now = (now or datetime.now(IST)).astimezone(IST)
    idx = to_ist(data.index)
    times = pd.Series(idx.time, index=data.index)
    dates = pd.Series(idx.date, index=data.index)
    in_session = (times >= SESSION_START) & (times <= SESSION_END)
    if now.time() < SESSION_END:
        in_session &= dates != now.date()
    bars = dates[in_session].value_counts()
    full_days = set(bars[bars >= MIN_BARS_PER_DAY].index)
    return data[in_session & dates.isin(full_days)]


def compute_magnitude(data: pd.DataFrame) -> dict:
    """
    Compute magnitude stats for one stock.
    For each trading day: snap price (≥9:20 AM) and EOD price (≤3:15 PM).
    Returns daily % moves and derived statistics.
    """
    idx_ist = to_ist(data.index)

    df = data.copy()
    df['date'] = idx_ist.date
    df['time'] = idx_ist.time

    # Group by date (sorted)
    by_date = {d: grp for d, grp in df.groupby('date', sort=True)}
    dates = sorted(by_date.keys())

    if len(dates) < MIN_MAG_OBS:
        return None

    moves = []
    for date in dates:
        day_data = by_date[date]
        day_data = day_data.sort_values('time')

        # Snap price: first bar at or after 9:20 AM
        snap = None
        for _, row in day_data.iterrows():
            t = row['time']
            if t.hour > SNAP_H or (t.hour == SNAP_H and t.minute >= SNAP_M):
                snap = row['Close']
                break
        if snap is None and len(day_data) > 0:
            snap = day_data.iloc[0]['Close']

        # EOD price: last bar at or before 3:15 PM
        eod = None
        for _, row in day_data.iterrows():
            t = row['time']
            if t.hour < EOD_H or (t.hour == EOD_H and t.minute <= EOD_M):
                eod = row['Close']
        if eod is None and len(day_data) > 0:
            eod = day_data.iloc[-1]['Close']

        if snap is not None and eod is not None and snap > 0:
            move_pct = (eod - snap) / snap * 100.0
            moves.append(move_pct)

    n_valid = len(moves)
    if n_valid < MIN_MAG_OBS:
        return None

    moves = np.array(moves)

    # Count stats
    p_abs2 = np.sum(np.abs(moves) > MAG_THRESH_2) / n_valid
    p_abs3 = np.sum(np.abs(moves) > MAG_THRESH_3) / n_valid
    p_up2 = np.sum(moves > MAG_THRESH_2) / n_valid
    p_down2 = np.sum(moves < -MAG_THRESH_2) / n_valid
    p_up3 = np.sum(moves > MAG_THRESH_3) / n_valid
    p_down3 = np.sum(moves < -MAG_THRESH_3) / n_valid
    mean_abs = np.mean(np.abs(moves))
    mean_ret = np.mean(moves)
    std_ret = np.std(moves, ddof=1) if n_valid > 1 else 0.0
    max_up = np.max(moves)
    max_down = np.min(moves)

    # Bias detection (1.4x threshold, same as Dart)
    if p_up2 > p_down2 * 1.4:
        bias = 'UPWARD'
    elif p_down2 > p_up2 * 1.4:
        bias = 'DOWNWARD'
    else:
        bias = 'BOTH SIDES'

    return {
        'n_days': n_valid,
        'p_abs2': round(p_abs2, 4),
        'p_abs3': round(p_abs3, 4),
        'p_up2': round(p_up2, 4),
        'p_down2': round(p_down2, 4),
        'p_up3': round(p_up3, 4),
        'p_down3': round(p_down3, 4),
        'mean_abs': round(mean_abs, 4),
        'mean_ret': round(mean_ret, 4),
        'std_ret': round(std_ret, 4),
        'max_up': round(max_up, 2),
        'max_down': round(max_down, 2),
        'mag_bias': bias,
        'mag_score_raw': 0.0,  # filled after percentile ranking
    }


# ---------------------------------------------------------------------------
# PASS 2: TREND-PERSISTENCE (original logic, unchanged)
# ---------------------------------------------------------------------------

def calculate_heikin_ashi(df: pd.DataFrame) -> pd.DataFrame:
    ha = pd.DataFrame(index=df.index)
    ha['HA_Close'] = (df['Open'] + df['High'] + df['Low'] + df['Close']) / 4.0

    ha_open = np.empty(len(df))
    ha_open[0] = (df['Open'].iloc[0] + df['Close'].iloc[0]) / 2.0
    ha_close_vals = ha['HA_Close'].values
    for i in range(1, len(df)):
        ha_open[i] = (ha_open[i - 1] + ha_close_vals[i - 1]) / 2.0
    ha['HA_Open'] = ha_open

    ha['HA_High'] = np.maximum.reduce([df['High'].values, ha['HA_Open'].values, ha['HA_Close'].values])
    ha['HA_Low'] = np.minimum.reduce([df['Low'].values, ha['HA_Open'].values, ha['HA_Close'].values])

    ha['HA_Color'] = 0
    ha.loc[ha['HA_Close'] > ha['HA_Open'], 'HA_Color'] = 1
    ha.loc[ha['HA_Close'] < ha['HA_Open'], 'HA_Color'] = -1

    return ha


def calculate_ha_consistency(ha_colors: np.ndarray) -> dict:
    n = len(ha_colors)
    if n < 2:
        return {'avg_streak': 0, 'max_streak': 0, 'n_flips': 0, 'ha_score': 0}

    streaks = []
    current_streak = 1
    current_color = ha_colors[0]

    for i in range(1, n):
        if ha_colors[i] == current_color and ha_colors[i] != 0:
            current_streak += 1
        else:
            if current_color != 0:
                streaks.append(current_streak)
            current_streak = 1
            current_color = ha_colors[i]

    if current_color != 0:
        streaks.append(current_streak)

    if not streaks:
        return {'avg_streak': 0, 'max_streak': 0, 'n_flips': 0, 'ha_score': 0}

    avg_streak = np.mean(streaks)
    max_streak = max(streaks)
    n_flips = len(streaks) - 1
    ha_score = max_streak / n

    return {
        'avg_streak': round(avg_streak, 2),
        'max_streak': max_streak,
        'n_flips': n_flips,
        'ha_score': round(ha_score, 4),
    }


def analyze_daily_sessions(data: pd.DataFrame) -> dict:
    idx_ist = to_ist(data.index)

    df = data.copy()
    df['date'] = idx_ist.date
    df['time'] = idx_ist.time

    session_mask = (df['time'] >= SESSION_START) & (df['time'] <= SESSION_END)
    session_data = df[session_mask].copy()

    if len(session_data) < MIN_BARS_PER_DAY * MIN_TOTAL_DAYS:
        return None

    daily_results = []
    trading_days = session_data.groupby('date')

    if len(trading_days) < MIN_TOTAL_DAYS:
        return None

    for date, day_data in trading_days:
        n_bars = len(day_data)
        if n_bars < MIN_BARS_PER_DAY:
            continue

        day_closes = day_data['Close'].values

        x = np.arange(n_bars, dtype=float)
        y_norm = (day_closes - day_closes[0]) / day_closes[0] * 100.0

        slope, intercept = np.polyfit(x, y_norm, 1)
        y_pred = slope * x + intercept

        ss_res = np.sum((y_norm - y_pred) ** 2)
        ss_tot = np.sum((y_norm - np.mean(y_norm)) ** 2)
        r2 = 1.0 - (ss_res / ss_tot) if ss_tot > 0 else 0.0
        r2 = max(0.0, min(r2, 1.0))

        total_move_pct = slope * n_bars
        direction = 'UP' if total_move_pct > 0 else 'DOWN'

        penalized_r2 = r2 ** R2_CURVE_POWER

        ha_df = calculate_heikin_ashi(day_data)
        ha_colors = ha_df['HA_Color'].values
        ha_result = calculate_ha_consistency(ha_colors)

        ha_score = ha_result['ha_score']
        penalized_ha_score = ha_score ** HA_CURVE_POWER

        daily_results.append({
            'date': date,
            'direction': direction,
            'r2': r2,
            'penalized_r2': penalized_r2,
            'ha_score': ha_score,
            'penalized_ha_score': penalized_ha_score,
            'ha_avg_streak': ha_result['avg_streak'],
            'ha_max_streak': ha_result['max_streak'],
            'ha_n_flips': ha_result['n_flips'],
            'move_%': total_move_pct,
            'n_bars': n_bars,
        })

    if not daily_results:
        return None

    n_days = len(daily_results)

    r2_values = [d['r2'] for d in daily_results]
    avg_r2 = np.mean(r2_values)
    std_r2 = np.std(r2_values)

    penalized_r2_values = [d['penalized_r2'] for d in daily_results]
    avg_penalized_r2 = np.mean(penalized_r2_values)
    r2_consistency = avg_penalized_r2 * (1 - std_r2)

    ha_scores = [d['ha_score'] for d in daily_results]
    avg_ha_score = np.mean(ha_scores)
    std_ha_score = np.std(ha_scores)

    penalized_ha_values = [d['penalized_ha_score'] for d in daily_results]
    avg_penalized_ha = np.mean(penalized_ha_values)
    ha_consistency = avg_penalized_ha * (1 - std_ha_score)

    avg_ha_streak_all = np.mean([d['ha_avg_streak'] for d in daily_results])
    avg_ha_flips_all = np.mean([d['ha_n_flips'] for d in daily_results])

    move_values = [d['move_%'] for d in daily_results]
    avg_abs_move = np.mean([abs(m) for m in move_values])

    up_days = sum(1 for d in daily_results if d['direction'] == 'UP')
    down_days = sum(1 for d in daily_results if d['direction'] == 'DOWN')
    dominant_direction = 'UP' if up_days > down_days else ('DOWN' if down_days > up_days else 'MIXED')

    return {
        'dominant_direction': dominant_direction,
        'total_days': n_days,
        'r2_consistency': round(r2_consistency, 6),
        'avg_r2': round(avg_r2, 4),
        'std_r2': round(std_r2, 4),
        'ha_consistency': round(ha_consistency, 6),
        'avg_ha_score': round(avg_ha_score, 4),
        'std_ha_score': round(std_ha_score, 4),
        'avg_ha_streak': round(avg_ha_streak_all, 2),
        'avg_ha_flips': round(avg_ha_flips_all, 1),
        'avg_abs_move_%': round(avg_abs_move, 2),
        'up_days': up_days,
        'down_days': down_days,
    }


# ---------------------------------------------------------------------------
# RUNNER (updated for two-pass)
# ---------------------------------------------------------------------------

def analyze_symbol_full(symbol: str, now: datetime = None) -> dict:
    """
    Fetches data once and runs BOTH magnitude (Pass 1) and
    trend-persistence (Pass 2) analyses on completed sessions.
    Returns None unless both passes succeed.
    """
    data = fetch_intraday(symbol)
    if data is None:
        return None
    data = completed_sessions(data, now)
    if data.empty:
        return None

    mag_result = compute_magnitude(data)
    trend_result = analyze_daily_sessions(data)
    if mag_result is None or trend_result is None:
        return None

    result = {
        'symbol': symbol.replace('.NS', '').replace('.BO', ''),
        'data_as_of': max(to_ist(data.index).date),
    }
    result.update({f'mag_{k}': v for k, v in mag_result.items()})
    result.update({
        'trend_direction': trend_result['dominant_direction'],
        'r2_consistency': trend_result['r2_consistency'],
        'ha_consistency': trend_result['ha_consistency'],
        'avg_r2': trend_result['avg_r2'],
        'avg_ha_score': trend_result['avg_ha_score'],
        'avg_ha_streak': trend_result['avg_ha_streak'],
        'total_days': trend_result['total_days'],
        'up_days': trend_result['up_days'],
        'down_days': trend_result['down_days'],
    })
    return result


def same_session(results: list) -> list:
    """Drop stocks whose latest session differs from the most common one.

    Scores are relative to each other, so they must cover the same period.
    """
    if not results:
        return []
    dates = [r['data_as_of'] for r in results]
    common = max(set(dates), key=lambda day: (dates.count(day), day))
    return [r for r in results if r['data_as_of'] == common]


def score(results: list) -> pd.DataFrame:
    """Turn per-stock measurements into ranked, comparable scores."""
    results = [dict(r) for r in results]

    # ── PASS 1: Magnitude percentile ranking ─────────────────────────────
    pct_p2 = percentile_rank([r.get('mag_p_abs2') for r in results])
    pct_p3 = percentile_rank([r.get('mag_p_abs3') for r in results])
    pct_mabs = percentile_rank([r.get('mag_mean_abs') for r in results])

    for i, r in enumerate(results):
        r['mag_score'] = round(pct_p2[i] * W_P2 + pct_p3[i] * W_P3 + pct_mabs[i] * W_MABS, 2)

    # ── PASS 2: Trend-persistence percentile ranking ─────────────────────
    r2_pcts = percentile_rank([r.get('r2_consistency') for r in results])
    ha_pcts = percentile_rank([r.get('ha_consistency') for r in results])

    for i, r in enumerate(results):
        r['r2_percentile'] = round(r2_pcts[i], 1)
        r['ha_percentile'] = round(ha_pcts[i], 1)
        r['trend_score'] = round(r2_pcts[i] * W_R2 + ha_pcts[i] * W_HA, 1)

    # ── COMBINED: 50% MagNorm + 50% TrendNorm ────────────────────────────
    mag_norms = normalize_0_100([r['mag_score'] for r in results])
    trend_norms = normalize_0_100([r['trend_score'] for r in results])

    for i, r in enumerate(results):
        r['mag_norm'] = round(mag_norms[i], 1)
        r['trend_norm'] = round(trend_norms[i], 1)
        r['combined_score'] = round(mag_norms[i] * W_MAG + trend_norms[i] * W_TREND, 1)

    df = pd.DataFrame(results)
    df = df.sort_values(['combined_score', 'symbol'], ascending=[False, True]).reset_index(drop=True)
    df.insert(0, 'Rank', df.index + 1)
    return df


class ProviderOutage(RuntimeError):
    """Downloads keep failing, so continuing would only waste time."""


def analyze_many(symbols: list, now: datetime = None) -> tuple:
    """Return (results, failed symbols). Stops early during a provider outage."""
    results, failures = [], []
    consecutive = 0
    for position, symbol in enumerate(symbols, start=1):
        result = analyze_symbol_full(symbol, now)
        if result is None:
            failures.append(symbol)
            consecutive += 1
            if consecutive >= MAX_CONSECUTIVE_FAILURES:
                raise ProviderOutage(f"{consecutive} stocks in a row had no usable data; "
                                     "the data provider appears to be unavailable")
        else:
            results.append(result)
            consecutive = 0
        if position % 25 == 0:
            logger.info("Ranking progress: %d/%d", position, len(symbols))
    return results, failures


def run(symbols: list, now: datetime = None) -> pd.DataFrame:
    """Rank the given symbols. Returns None when no symbol produces a result."""
    results, failures = analyze_many(symbols, now)
    if failures and results:
        # Single downloads fail now and then; try each of those once more.
        retried, failures = analyze_many(failures, now)
        results += retried

    aligned = same_session(results)
    excluded = len(results) - len(aligned)
    if failures or excluded:
        logger.warning("Ranking skipped %d symbols without usable data (%s) and %d with an older "
                       "latest session", len(failures), ", ".join(failures[:20]), excluded)
    if not aligned:
        return None
    return score(aligned)
