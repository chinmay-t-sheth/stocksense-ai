from pathlib import Path

import ranker


def _valid(symbol):
    return {
        "symbol": symbol,
        "mag_p_abs2": 0.5,
        "mag_p_abs3": 0.2,
        "mag_mean_abs": 2.1,
        "mag_mag_bias": "BOTH SIDES",
        "r2_consistency": 0.5,
        "ha_consistency": 0.4,
        "avg_r2": 0.6,
        "avg_ha_score": 0.3,
        "trend_direction": "MIXED",
        "total_days": 20,
        "up_days": 10,
        "down_days": 10,
    }


def test_run_skips_partial_results_and_has_no_implicit_csv(monkeypatch, tmp_path):
    values = {"GOOD": _valid("GOOD"), "PARTIAL": {"symbol": "PARTIAL", "mag_p_abs2": 0.5}}
    monkeypatch.setattr(ranker, "analyze_symbol_full", lambda symbol: values[symbol])
    monkeypatch.chdir(tmp_path)
    result = ranker.run(["GOOD", "PARTIAL"])
    assert result["symbol"].tolist() == ["GOOD"]
    assert not list(Path(tmp_path).glob("ranker_*.csv"))
