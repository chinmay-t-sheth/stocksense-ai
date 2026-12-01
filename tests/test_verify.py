import pytest

from metrics import format_value, indian_grouping
from verify import verify

FACTS = "TCS | Price: ₹2,600.20; Market cap: ₹9,39,862 Cr; ROE: 45.57%; P/E: 18.23"


@pytest.mark.parametrize("answer", [
    "TCS trades at ₹2,600.20 with ROE of 45.57%.",
    "Its market cap is ₹9,39,862 Cr and P/E 18.23.",
    "ROE is about 45.6% and P/E about 18.",
    "1. TCS: P/E 18.23\n2. nothing else",
])
def test_faithful_figures_pass(answer):
    assert verify(answer, FACTS)["status"] == "verified"


@pytest.mark.parametrize("answer, bad", [
    ("TCS ROE is 51.80%.", "51.80"),
    ("Market cap is ₹9.4 lakh crore.", "9.4"),
    ("Revenue grew 7%.", "7"),
    ("The price is ₹5.", "5"),
    ("ROE is 45.99%.", "45.99"),
])
def test_invented_or_converted_figures_are_reported(answer, bad):
    result = verify(answer, FACTS)
    assert result["status"] == "unverified" and result["unverified"] == [bad]


def test_counts_and_fixed_terms_are_not_figures():
    answer = "Both of these 2 companies are below their 52-week high on 5-minute data."
    assert verify(answer, FACTS) == {"status": "no_figures", "checked": 0, "unverified": []}


def test_numbers_from_the_question_are_allowed():
    assert verify("None has P/E under 15.", FACTS, "P/E under 15?")["status"] == "verified"


def test_indian_number_format():
    assert indian_grouping(939862) == "9,39,862"
    assert indian_grouping(-12345678.5, 2) == "-1,23,45,678.50"
    assert format_value("pct", None) == "not available"
