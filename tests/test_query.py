import json

import pytest

from config import BASE_DIR
from query import Filter, QueryPlan, execute
from universe import SYMBOLS

SNAPSHOT = json.loads((BASE_DIR / "stock_data_snapshot.json").read_text())


def plan(intent, **fields):
    return QueryPlan(intent=intent, **fields)


def test_highest_roe_matches_the_source_data(companies):
    """The earlier similarity search returned RELIANCE, TCS and INFY for this."""
    expected = sorted(SYMBOLS, key=lambda s: SNAPSHOT[s]["roe"], reverse=True)[:5]
    result = execute(plan("screen", sort_by="roe", limit=5), companies)
    assert result.symbols() == expected
    assert result.rows[0]["display"]["roe"] == "81.59%"


def test_filters_and_industry_are_applied_exactly(companies):
    result = execute(plan("screen", industries=["Banks - Regional"], limit=50, sort_by="pe",
                          order="asc", filters=[Filter(metric="pe", op="lt", value=15)]), companies)
    expected = sorted(
        (s for s in SYMBOLS if SNAPSHOT[s]["industry"] == "Banks - Regional"
         and 0 < SNAPSHOT[s]["pe_ratio"] < 15), key=lambda s: SNAPSHOT[s]["pe_ratio"])
    assert expected and result.symbols() == expected


def test_missing_and_negative_values_are_excluded_and_reported(companies):
    companies[0]["pe"] = None
    companies[1]["pe"] = -4.0
    result = execute(plan("screen", sort_by="pe", order="asc", limit=50), companies)
    assert companies[0]["symbol"] not in result.symbols()
    assert companies[1]["symbol"] not in result.symbols()
    assert any("2 left out" in note for note in result.notes)


def test_no_match_gives_a_clear_message(companies):
    result = execute(plan("screen", filters=[Filter(metric="roe", op="gt", value=10000)]), companies)
    assert result.kind == "message" and "No covered company" in result.message


def test_keywords_match_whole_word_starts_only(companies):
    result = execute(plan("screen", keywords=["two-wheeler", "motorcycle"], limit=50), companies)
    assert {"HEROMOTOCO", "TVSMOTOR"} <= set(result.symbols())
    assert "TCS" not in result.symbols()
    assert execute(plan("screen", keywords=["otorcycle"]), companies).kind == "message"


@pytest.mark.parametrize("keyword", ["two-wheelers", "two wheeler", "Two-Wheeler"])
def test_spelling_variants_find_the_same_companies(companies, keyword):
    """The live model sent only "two-wheelers", which missed "two wheelers"."""
    found = set(execute(plan("screen", keywords=[keyword], limit=50), companies).symbols())
    assert {"HEROMOTOCO", "BAJAJ-AUTO"} <= found and "MARUTI" not in found


def test_industry_narrows_a_product_search_to_makers(companies):
    """Lenders also mention two-wheelers, because they finance them."""
    everyone = execute(plan("screen", keywords=["two wheeler"], limit=50), companies).symbols()
    makers = execute(plan("screen", industries=["Auto Manufacturers"], limit=50,
                          keywords=["two wheeler", "motorcycle"]), companies).symbols()
    assert {"HEROMOTOCO", "BAJAJ-AUTO", "TVSMOTOR", "EICHERMOT"} == set(makers)
    assert set(everyone) - set(makers), "expected at least one non-maker to mention them"


@pytest.mark.parametrize("sort_by", [None, "market_cap"])
def test_makers_rank_above_companies_that_only_finance_the_product(companies, sort_by):
    """The exact plan the live model produced listed four lenders before any maker."""
    result = execute(plan("screen", keywords=["two wheeler", "motorcycle", "scooter"],
                          sort_by=sort_by, limit=4), companies)
    assert set(result.symbols()) <= {"HEROMOTOCO", "BAJAJ-AUTO", "TVSMOTOR", "EICHERMOT",
                                     "HDFCBANK", "KOTAKBANK", "AXISBANK", "BAJAJFINSV"}
    assert result.symbols()[0] in {"HEROMOTOCO", "BAJAJ-AUTO", "TVSMOTOR", "EICHERMOT"}
    assert any("finance or supply" in note for note in result.notes)


def test_blank_keyword_matches_nothing(companies):
    assert execute(plan("screen", keywords=["  - "]), companies).kind == "message"


def test_market_cap_is_in_crore(companies):
    row = execute(plan("companies", symbols=["RELIANCE"], metrics=["market_cap"]), companies).rows[0]
    assert row["values"]["market_cap"] == pytest.approx(SNAPSHOT["RELIANCE"]["market_cap"] / 1e7)
    assert row["display"]["market_cap"] == "₹17,88,046 Cr"


def test_comparison_keeps_every_named_company(companies):
    result = execute(plan("companies", symbols=["TCS", "INFY", "WIPRO"]), companies)
    assert result.symbols() == ["TCS", "INFY", "WIPRO"]
    assert any("snapshot" in note.lower() for note in result.notes)


def test_unknown_company_is_not_substituted(companies):
    result = execute(plan("companies", unsupported_companies=["HDFC Life"]), companies)
    assert result.kind == "message" and "HDFC Life" in result.message
    screened = execute(plan("screen", unsupported_companies=["Zomato"]), companies)
    assert screened.kind == "message" and "Zomato" in screened.message


def test_partially_covered_comparison_says_what_is_missing(companies):
    result = execute(plan("companies", symbols=["TCS"], unsupported_companies=["Zomato"]), companies)
    assert result.symbols() == ["TCS"] and "Zomato" in result.notes[0]


def test_advice_is_refused_but_facts_are_given(companies):
    result = execute(plan("companies", symbols=["TCS"], advice_requested=True), companies)
    assert result.rows and "can't advise" in result.disclaimer


@pytest.mark.parametrize("metric, value, unit, threshold", [
    ("market_cap", 5, "lakh_crore", 500_000),
    ("market_cap", 20, "thousand_crore", 20_000),
    ("market_cap", 800, "crore", 800),
    ("price", 5, "thousand", 5_000),
    ("debt_to_equity", 0.5, "times", 0.5),
    ("debt_to_equity", 50, "percent", 0.5),
    ("roe", 15, "percent", 15),
    ("pe", 15, "none", 15),
])
def test_units_are_converted_in_code(metric, value, unit, threshold):
    assert Filter(metric=metric, op="gt", value=value, unit=unit).threshold == threshold


def test_five_lakh_crore_is_not_five_crore(companies):
    """The live model once applied this as "above 5 crore"."""
    result = execute(plan("screen", limit=50, sort_by="market_cap", filters=[
        Filter(metric="market_cap", op="gt", value=5, unit="lakh_crore")]), companies)
    assert result.rows and all(row["values"]["market_cap"] > 500_000 for row in result.rows)
    assert len(result.rows) < 50 and "₹5,00,000 Cr" in result.title


def test_keyword_matches_show_the_evidence(companies):
    result = execute(plan("screen", keywords=["motorcycle"], limit=5), companies)
    assert result.descriptions
    assert all("motorcycle" in item["text"].lower() for item in result.descriptions)


def test_debt_to_equity_is_a_ratio(companies):
    row = execute(plan("companies", symbols=["RELIANCE"], metrics=["debt_to_equity"]),
                  companies).rows[0]
    assert row["values"]["debt_to_equity"] == pytest.approx(
        SNAPSHOT["RELIANCE"]["debt_to_equity"] / 100)
    assert row["display"]["debt_to_equity"] == "0.37"


def test_comparison_with_a_sort_figure_puts_the_leader_first(companies):
    result = execute(plan("companies", symbols=["TCS", "INFY", "WIPRO"],
                          sort_by="dividend_yield"), companies)
    values = [row["values"]["dividend_yield"] for row in result.rows]
    assert values == sorted(values, reverse=True) and result.columns[0]["key"] == "dividend_yield"


def test_advice_question_marked_unsupported_still_shows_facts(companies):
    """Seen from the live model for "Should I buy Reliance now?"."""
    result = execute(plan("unsupported", symbols=["RELIANCE"], advice_requested=True), companies)
    assert result.symbols() == ["RELIANCE"] and result.disclaimer


def test_product_search_marked_as_sector_summary_lists_companies(companies):
    """Seen from the live model for "Which companies make two-wheelers?"."""
    result = execute(plan("sector_summary", keywords=["two-wheeler", "motorcycle"]), companies)
    assert result.kind == "screen" and "HEROMOTOCO" in result.symbols()


def test_sector_summary_uses_medians(companies):
    result = execute(plan("sector_summary", sectors=["Technology"]), companies)
    tech = sorted(SNAPSHOT[s]["pe_ratio"] for s in SYMBOLS if SNAPSHOT[s]["sector"] == "Technology")
    median = (tech[3] + tech[4]) / 2 if len(tech) == 8 else tech[len(tech) // 2]
    assert result.rows[0]["values"]["companies"] == len(tech)
    assert result.rows[0]["values"]["pe"] == pytest.approx(median)


def ranking(stale=False):
    def row(rank, symbol, combined, movement, trend, bias):
        return {"rank": rank, "symbol": symbol, "combined_score": combined, "mag_norm": movement,
                "trend_norm": trend, "mag_bias": bias, "trend_direction": "UP", "avg_r2": 0.5,
                "avg_ha_score": 0.2, "mag_p_abs2": 0.1}
    return {"as_of": "2026-11-27", "stale": stale, "universe_size": 208, "result_count": 3,
            "rows": [row(1, "TCS", 90, 50, 100, "UPWARD"), row(2, "SUZLON", 80, 100, 20, "DOWNWARD"),
                     row(3, "INFY", 10, 5, 5, "UPWARD")]}


def test_ranking_can_order_by_movement_and_filter_bias(companies):
    result = execute(plan("ranking", ranking_score="mag_norm", limit=3), companies, ranking())
    assert result.symbols() == ["SUZLON", "TCS", "INFY"]
    result = execute(plan("ranking", bias="UPWARD", order="asc"), companies, ranking(stale=True))
    assert result.symbols() == ["INFY", "TCS"]
    assert any("out of date" in note for note in result.notes)


def test_an_old_run_with_a_missing_score_still_reads(companies):
    old = ranking()
    old["rows"][0]["combined_score"] = None
    assert execute(plan("ranking"), companies, old).symbols()[-1] == "TCS"


def test_missing_ranking_is_explained_not_computed(companies):
    result = execute(plan("ranking"), companies, None)
    assert result.kind == "message" and "No intraday ranking" in result.message


def test_limit_is_clamped():
    assert plan("screen", limit=10_000).limit == 50
    assert plan("screen", limit=-3).limit == 1
