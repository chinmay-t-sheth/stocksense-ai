from datetime import date, datetime

import numpy as np
import pandas as pd
import pytest

import ranker
from ranker import (calculate_ha_consistency, completed_sessions, compute_magnitude,
                    normalize_0_100, percentile_rank, same_session, score)

IST = ranker.IST


def bars(days, count=75, start_price=100.0, end_price=104.0):
    index, closes = [], []
    for day in days:
        times = pd.date_range(f"{day} 09:15", periods=count, freq="5min", tz="Asia/Kolkata")
        index.extend(times)
        closes.extend(np.linspace(start_price, end_price, count))
    close = np.array(closes)
    return pd.DataFrame({"Open": close, "High": close, "Low": close, "Close": close},
                        index=pd.DatetimeIndex(index))


DAYS = [d.date().isoformat() for d in pd.bdate_range("2026-11-02", periods=20)]


def test_partial_today_is_not_scored():
    data = pd.concat([bars(DAYS[:5]), bars([DAYS[5]], count=3, end_price=100.02)])
    morning = datetime.fromisoformat(DAYS[5] + "T09:30").replace(tzinfo=IST)
    result = compute_magnitude(completed_sessions(data, morning))
    assert result["n_days"] == 5 and result["p_abs2"] == 1.0


def test_long_but_unfinished_today_is_excluded_until_the_close():
    data = bars(DAYS[:6], count=75)
    midday = datetime.fromisoformat(DAYS[5] + "T13:00").replace(tzinfo=IST)
    evening = datetime.fromisoformat(DAYS[5] + "T16:00").replace(tzinfo=IST)
    assert max(ranker.to_ist(completed_sessions(data, midday).index).date) == date.fromisoformat(DAYS[4])
    assert max(ranker.to_ist(completed_sessions(data, evening).index).date) == date.fromisoformat(DAYS[5])


def test_short_sessions_are_ignored():
    data = pd.concat([bars(DAYS[:2]), bars([DAYS[2]], count=10)])
    now = datetime(2026, 12, 31, tzinfo=IST)
    assert len(set(ranker.to_ist(completed_sessions(data, now).index).date)) == 2


def test_thresholds_are_strict():
    data = bars(DAYS[:5])
    data["Close"] = np.where(data.index.strftime("%H:%M") == "15:15", 102.0, 100.0)
    result = compute_magnitude(data)
    assert result["mean_abs"] == 2.0 and result["p_abs2"] == 0.0


def test_percentiles_and_normalisation():
    assert percentile_rank([1.0, 2.0, 2.0, 3.0]) == [0.0, 50.0, 50.0, 100.0]
    assert percentile_rank([None, 5.0, 7.0]) == [0.0, 0.0, 100.0]
    assert normalize_0_100([1.0, None, np.nan, 3.0]) == [0.0, None, None, 100.0]
    assert normalize_0_100([4.0, 4.0]) == [50.0, 50.0]


def test_heikin_ashi_streak_share():
    result = calculate_ha_consistency(np.array([1, 1, 1, -1, -1]))
    assert result["max_streak"] == 3 and result["ha_score"] == 0.6


def test_symbols_from_an_older_session_are_dropped():
    results = [{"symbol": s, "data_as_of": date(2026, 11, d)} for s, d in
               [("A", 27), ("B", 27), ("C", 20)]]
    assert [r["symbol"] for r in same_session(results)] == ["A", "B"]


def test_full_calculation_on_synthetic_data(monkeypatch):
    frames = {"UP": bars(DAYS, end_price=106.0), "FLAT": bars(DAYS, end_price=100.5)}
    monkeypatch.setattr(ranker, "fetch_intraday", lambda s: frames.get(s))
    frame = ranker.run(["FLAT", "UP", "MISSING"], now=datetime(2026, 12, 31, tzinfo=IST))
    assert list(frame["symbol"]) == ["UP", "FLAT"]
    assert list(frame["Rank"]) == [1, 2]
    assert frame["data_as_of"].iloc[0] == date.fromisoformat(DAYS[-1])
    assert frame["combined_score"].between(0, 100).all()


def test_no_usable_symbol_returns_none(monkeypatch):
    monkeypatch.setattr(ranker, "fetch_intraday", lambda _s: None)
    assert ranker.run(["A"]) is None


def test_one_failed_download_is_retried(monkeypatch):
    attempts = []

    def flaky(symbol):
        attempts.append(symbol)
        if symbol == "FLAKY" and attempts.count("FLAKY") == 1:
            return None
        return bars(DAYS)

    monkeypatch.setattr(ranker, "fetch_intraday", flaky)
    frame = ranker.run(["OK", "FLAKY"], now=datetime(2026, 12, 31, tzinfo=IST))
    assert sorted(frame["symbol"]) == ["FLAKY", "OK"] and attempts.count("FLAKY") == 2


def test_provider_outage_stops_early(monkeypatch):
    attempts = []
    monkeypatch.setattr(ranker, "fetch_intraday", lambda s: attempts.append(s))
    with pytest.raises(ranker.ProviderOutage):
        ranker.run([f"S{i}" for i in range(100)])
    assert len(attempts) == ranker.MAX_CONSECUTIVE_FAILURES


def test_score_does_not_change_its_input():
    row = {"symbol": "A", "mag_p_abs2": 0.1, "mag_p_abs3": 0.0, "mag_mean_abs": 1.0,
           "r2_consistency": 0.2, "ha_consistency": 0.1}
    original = dict(row)
    assert score([row])["combined_score"].iloc[0] == pytest.approx(50.0)
    assert row == original
