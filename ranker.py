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
============================================================================
"""

import pandas as pd
import numpy as np
import yfinance as yf
from datetime import datetime, time
import warnings

warnings.filterwarnings('ignore')

# ---------------------------------------------------------------------------
# CONFIG
# ---------------------------------------------------------------------------

LOOKBACK_DAYS = 59
INTERVAL = "5m"

MIN_BARS_PER_DAY = 40
MIN_TOTAL_DAYS = 15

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

# Quick-rank subset for live/startup use (top liquid names)
QUICK_RANK_SYMBOLS = [
    "RELIANCE", "TCS", "INFY", "HDFCBANK", "ICICIBANK",
    "AXISBANK", "SBIN", "BAJFINANCE", "KOTAKBANK", "LT",
    "WIPRO", "HCLTECH", "TECHM", "MARUTI", "TITAN",
    "SUNPHARMA", "DRREDDY", "CIPLA", "ITC", "HINDUNILVR",
    "ADANIPORTS", "NTPC", "POWERGRID", "TATASTEEL", "JSWSTEEL",
    "BHARTIARTL", "INDUSINDBK", "TATAPOWER", "COALINDIA", "ONGC",
    "BAJAJ-AUTO", "HEROMOTOCO", "EICHERMOT", "TVSMOTOR", "M&M",
    "DLF", "GODREJPROP", "OBEROIRLTY", "TRENT", "DIXON",
    "POLYCAB", "HAL", "BEL", "JINDALSTEL", "HINDALCO",
    "VEDL", "BPCL", "GAIL", "PERSISTENT", "COFORGE",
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
    except Exception:
        return None


# ---------------------------------------------------------------------------
# PASS 1: MAGNITUDE LOGIC
# ---------------------------------------------------------------------------

def get_date_key(dt):
    """Return a date object from a datetime (timezone-aware or naive)."""
    if hasattr(dt, 'date'):
        return dt.date()
    return dt


def get_hour_minute(dt):
    """Return (hour, minute) tuple from datetime, handling IST conversion."""
    return dt.hour, dt.minute


def compute_magnitude(data: pd.DataFrame) -> dict:
    """
    Compute magnitude stats for one stock.
    For each trading day: snap price (≥9:20 AM) and EOD price (≤3:15 PM).
    Returns daily % moves and derived statistics.
    """
    idx = data.index
    if idx.tz is None:
        idx_ist = idx.tz_localize('UTC').tz_convert('Asia/Kolkata')
    else:
        idx_ist = idx.tz_convert('Asia/Kolkata')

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
    idx = data.index

    if idx.tz is None:
        idx_ist = idx.tz_localize('UTC').tz_convert('Asia/Kolkata')
    else:
        idx_ist = idx.tz_convert('Asia/Kolkata')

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

def analyze_symbol_full(symbol: str) -> dict:
    """
    Fetches data once and runs BOTH magnitude (Pass 1) and
    trend-persistence (Pass 2) analyses.
    """
    data = fetch_intraday(symbol)
    if data is None:
        return None

    mag_result = compute_magnitude(data)
    trend_result = analyze_daily_sessions(data)

    if mag_result is None and trend_result is None:
        return None

    idx = data.index
    idx_ist = idx.tz_localize('UTC').tz_convert('Asia/Kolkata') if idx.tz is None else idx.tz_convert('Asia/Kolkata')
    counts = pd.Series(idx_ist.date).value_counts()
    complete_dates = sorted(day for day, count in counts.items() if count >= MIN_BARS_PER_DAY)
    result = {
        'symbol': symbol.replace('.NS', '').replace('.BO', ''),
        'data_as_of': complete_dates[-1] if complete_dates else None,
    }

    if mag_result:
        result.update({f'mag_{k}': v for k, v in mag_result.items()})
    else:
        result['mag_score_raw'] = None

    if trend_result:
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


def run(symbols: list, export_path: str = None) -> pd.DataFrame:
    results = []
    print(f"\n{'='*110}")
    print(f"TWO-PASS RANKER: Magnitude + Trend-Persistence ({INTERVAL}, {LOOKBACK_DAYS}d)")
    print(f"Pass 1 — Magnitude: {W_P2*100:.0f}% pAbs2 + {W_P3*100:.0f}% pAbs3 + {W_MABS*100:.0f}% meanAbs")
    print(f"Pass 2 — Trend:     {W_R2*100:.0f}% R² + {W_HA*100:.0f}% HA consistency")
    print(f"Final:  {W_MAG*100:.0f}% MagNorm + {W_TREND*100:.0f}% TrendNorm")
    print(f"{'='*110}\n")

    mag_failures = []
    trend_failures = []

    for i, sym in enumerate(symbols):
        print(f"  [{i+1:3d}/{len(symbols)}] {sym:<15}", end=" ")
        r = analyze_symbol_full(sym)
        if r is None:
            print("-- insufficient data (both passes)")
            mag_failures.append(sym)
            trend_failures.append(sym)
            continue

        has_mag = r.get('mag_p_abs2') is not None
        has_trend = 'r2_consistency' in r

        if not has_mag:
            mag_failures.append(sym)
        if not has_trend:
            trend_failures.append(sym)
        if not has_mag or not has_trend:
            print("-- incomplete result (both passes are required)")
            continue

        mag_str = f"Mag:{r.get('mag_mag_bias', 'N/A'):<10}" if has_mag else "Mag:--        "
        trend_str = f"Trend:{r.get('trend_direction', 'N/A'):<5}" if has_trend else "Trend:--  "
        print(f"OK {mag_str} {trend_str} "
              f"pAbs2:{r.get('mag_p_abs2', '-'):.3f} "
              f"R²:{r.get('avg_r2', '-'):.3f}")

        results.append(r)

    if not results:
        print("\nNo stocks produced valid results.")
        return None

    # ── PASS 1: Magnitude percentile ranking ─────────────────────────────
    # Compute magnitude score for each stock
    p2s = [r.get('mag_p_abs2') for r in results]
    p3s = [r.get('mag_p_abs3') for r in results]
    mabss = [r.get('mag_mean_abs') for r in results]

    # Percentile rank each component
    pct_p2 = percentile_rank(p2s)
    pct_p3 = percentile_rank(p3s)
    pct_mabs = percentile_rank(mabss)

    # Weighted magnitude score
    mag_scores = [pct_p2[i] * W_P2 + pct_p3[i] * W_P3 + pct_mabs[i] * W_MABS for i in range(len(results))]
    for i, r in enumerate(results):
        r['mag_score'] = round(mag_scores[i], 2)

    # ── PASS 2: Trend-persistence percentile ranking ─────────────────────
    r2_raws = [r.get('r2_consistency') for r in results]
    ha_raws = [r.get('ha_consistency') for r in results]

    r2_pcts = percentile_rank(r2_raws)
    ha_pcts = percentile_rank(ha_raws)

    for i, r in enumerate(results):
        r['r2_percentile'] = round(r2_pcts[i], 1)
        r['ha_percentile'] = round(ha_pcts[i], 1)
        r['trend_score'] = round(r2_pcts[i] * W_R2 + ha_pcts[i] * W_HA, 1)

    # ── COMBINED: 50% MagNorm + 50% TrendNorm ────────────────────────────
    mag_valid = [r['mag_score'] for r in results]
    trend_valid = [r.get('trend_score') for r in results]

    mag_norms = normalize_0_100(mag_valid)
    trend_norms = normalize_0_100(trend_valid)

    for i, r in enumerate(results):
        r['mag_norm'] = round(mag_norms[i], 1)
        r['trend_norm'] = round(trend_norms[i], 1)
        r['combined_score'] = round(mag_norms[i] * W_MAG + trend_norms[i] * W_TREND, 1)

    # ── Build DataFrame ──────────────────────────────────────────────────
    df = pd.DataFrame(results)
    df = df.sort_values('combined_score', ascending=False).reset_index(drop=True)
    df.insert(0, 'Rank', df.index + 1)

    if export_path:
        df.to_csv(export_path, index=False)

    print("\n" + "=" * 130)
    print("FINAL RANKINGS — 50% Magnitude + 50% Trend-Persistence")
    print("=" * 130)

    display_cols = [
        'Rank', 'symbol', 'combined_score',
        'mag_norm', 'trend_norm',
        'mag_score', 'mag_mag_bias', 'mag_p_abs2', 'mag_p_abs3', 'mag_mean_abs',
        'trend_score', 'trend_direction',
        'r2_percentile', 'ha_percentile',
        'avg_r2', 'avg_ha_score', 'total_days'
    ]
    # Only show columns that exist
    available_cols = [c for c in display_cols if c in df.columns]
    print(df[available_cols].to_string(index=False))

    if mag_failures:
        print(f"\nPass 1 (Magnitude) failures: {len(mag_failures)} — {mag_failures}")
    if trend_failures:
        print(f"Pass 2 (Trend) failures:      {len(trend_failures)} — {trend_failures}")
    if export_path:
        print(f"\nSaved: {export_path}")
    return df


if __name__ == "__main__":
    choice = input("Symbols (comma-separated) or press Enter for default list: ").strip()
    syms = [s.strip().upper() for s in choice.split(",") if s.strip()] if choice else RANKER_SYMBOLS
    run(syms)

def get_top_stocks(symbols: list = None, top_n: int = 10, quick: bool = False) -> list[dict]:
    """
    Run ranker and return top_n stocks as list of dicts.
    
    Args:
        symbols: Custom symbol list. Defaults to RANKER_SYMBOLS or QUICK_RANK_SYMBOLS.
        top_n: Number of top stocks to return.
        quick: If True, uses the smaller QUICK_RANK_SYMBOLS list (~50 stocks, ~2 min).
               If False, uses the full RANKER_SYMBOLS list (~200 stocks, ~10 min).
    """
    if symbols is None:
        symbols = QUICK_RANK_SYMBOLS if quick else RANKER_SYMBOLS
    df = run(symbols)
    if df is None or df.empty:
        return []
    return df.head(top_n).to_dict(orient='records')


def get_rankings_from_db(db, top_n: int = 20, target_date=None) -> list[dict]:
    """Fetch one latest completed ranking run, never a mixture of runs."""
    from datetime import date
    target_date = target_date or date.today()
    try:
        from database import RankingRun, StockRanking
        run = db.query(RankingRun).filter(
            RankingRun.status == "complete",
            RankingRun.run_date <= target_date,
        ).order_by(RankingRun.run_date.desc(), RankingRun.completed_at.desc()).first()
        if run is None:
            return []
        rows = db.query(StockRanking).filter(
            StockRanking.run_id == run.run_id
        ).order_by(StockRanking.rank).limit(max(1, min(top_n, 200))).all()

        return [
            {
                "rank": r.rank,
                "run_id": run.run_id,
                "as_of": str(run.as_of_date or run.run_date),
                "stale": run.run_date != target_date,
                "symbol": r.symbol,
                "combined_score": r.combined_score,
                "mag_norm": r.mag_norm,
                "trend_norm": r.trend_norm,
                "mag_bias": r.mag_bias,
                "trend_direction": r.trend_direction,
                "avg_r2": r.avg_r2,
                "avg_ha_score": r.avg_ha_score,
                "mag_p_abs2": r.mag_p_abs2,
                "ranked_at": str(r.ranked_at)
            }
            for r in rows
        ]
    except Exception as e:
        print(f"[ranker] DB fetch failed: {e}")
        return []
