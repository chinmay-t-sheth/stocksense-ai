"""The one place that defines each figure: its label, unit, source and display format."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Metric:
    key: str
    label: str
    unit: str  # inr, crore, ratio, pct, text, score, count
    source: str
    positive_only: bool = False  # zero or negative values are not comparable


_YAHOO = "Yahoo Finance"
_SCREENER = "Screener.in"

METRICS: dict[str, Metric] = {m.key: m for m in (
    Metric("price", "Price", "inr", _YAHOO, positive_only=True),
    Metric("market_cap", "Market cap", "crore", _YAHOO, positive_only=True),
    Metric("pe", "P/E", "ratio", _YAHOO, positive_only=True),
    Metric("pb", "P/B", "ratio", _YAHOO, positive_only=True),
    Metric("roe", "ROE", "pct", _YAHOO),
    Metric("roce", "ROCE", "pct", _SCREENER),
    Metric("revenue_growth", "Revenue growth (YoY)", "pct", _YAHOO),
    Metric("dividend_yield", "Dividend yield", "pct", _SCREENER),
    Metric("debt_to_equity", "Debt to equity (times)", "ratio", _YAHOO),
    Metric("week52_high", "52-week high", "inr", _YAHOO, positive_only=True),
    Metric("week52_low", "52-week low", "inr", _YAHOO, positive_only=True),
)}

METRIC_KEYS: tuple[str, ...] = tuple(METRICS)


def indian_grouping(value: float, decimals: int = 0) -> str:
    """Format 939862 as 9,39,862."""
    sign = "-" if value < 0 else ""
    whole, _, fraction = f"{abs(value):.{decimals}f}".partition(".")
    if len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        groups.insert(0, head)
        whole = ",".join(groups) + "," + tail
    return sign + whole + (f".{fraction}" if fraction else "")


def format_value(unit: str, value) -> str:
    if value is None or value == "":
        return "not available"
    if unit == "text":
        return str(value)
    if unit == "inr":
        return f"₹{indian_grouping(value, 2)}"
    if unit == "crore":
        return f"₹{indian_grouping(value)} Cr"
    if unit == "pct":
        return f"{value:.2f}%"
    if unit == "ratio":
        return f"{value:.2f}"
    if unit == "score":
        return f"{value:.1f}"
    return f"{int(value)}"


def comparable(key: str, value) -> bool:
    """Whether a value may be used to filter, sort or aggregate."""
    if value is None:
        return False
    return value > 0 if METRICS[key].positive_only else True
