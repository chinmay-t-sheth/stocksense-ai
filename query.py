"""The query plan and its deterministic execution.

The language model only proposes a plan. Everything that touches a number
(selecting, filtering, sorting, aggregating, formatting) happens here.
"""

import re
from dataclasses import asdict, dataclass, field
from statistics import median
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from metrics import METRICS, comparable, format_value

INTENTS = ("companies", "screen", "sector_summary", "ranking", "unsupported", "clarify")
BIASES = ("UPWARD", "DOWNWARD", "BOTH SIDES")
RANKING_SCORES = ("combined_score", "mag_norm", "trend_norm")
OPERATORS = {
    "gt": (lambda a, b: a > b, "above"),
    "gte": (lambda a, b: a >= b, "at least"),
    "lt": (lambda a, b: a < b, "below"),
    "lte": (lambda a, b: a <= b, "at most"),
}
MetricKey = Literal["price", "market_cap", "pe", "pb", "roe", "roce", "revenue_growth",
                    "dividend_yield", "debt_to_equity", "week52_high", "week52_low"]
# The model copies the user's number and names its unit; the conversion happens here.
# Market cap is held in crore, and debt to equity as a ratio (times).
UNIT_MULTIPLIERS = {"none": 1, "thousand": 1_000, "lakh": 100_000, "crore": 1,
                    "thousand_crore": 1_000, "lakh_crore": 100_000, "times": 1, "percent": 1}
DEFAULT_COMPANY_METRICS = ["price", "market_cap", "pe", "pb", "roe", "roce",
                           "revenue_growth", "dividend_yield"]
MAX_COMPANIES = 10
MAX_ROWS = 50
MAX_METRICS = 8


class Filter(BaseModel):
    metric: MetricKey
    op: Literal["gt", "gte", "lt", "lte"]
    value: float = Field(allow_inf_nan=False)
    unit: Literal["none", "thousand", "lakh", "crore", "thousand_crore", "lakh_crore",
                  "times", "percent"] = "none"

    @property
    def threshold(self) -> float:
        if self.unit == "percent" and self.metric == "debt_to_equity":
            return self.value / 100  # "under 50%" means under 0.5 times
        return self.value * UNIT_MULTIPLIERS[self.unit]


class QueryPlan(BaseModel):
    intent: Literal["companies", "screen", "sector_summary", "ranking", "unsupported", "clarify"]
    symbols: list[str] = Field(default_factory=list)
    unsupported_companies: list[str] = Field(default_factory=list)
    metrics: list[MetricKey] = Field(default_factory=list)
    sectors: list[str] = Field(default_factory=list)
    industries: list[str] = Field(default_factory=list)
    keywords: list[str] = Field(default_factory=list)
    filters: list[Filter] = Field(default_factory=list)
    sort_by: MetricKey | None = None
    order: Literal["asc", "desc"] = "desc"
    limit: int = 5
    bias: Literal["UPWARD", "DOWNWARD", "BOTH SIDES"] | None = None
    ranking_score: Literal["combined_score", "mag_norm", "trend_norm"] | None = None
    include_description: bool = False
    advice_requested: bool = False
    message: str = ""

    @field_validator("limit")
    @classmethod
    def clamp_limit(cls, value: int) -> int:
        return max(1, min(value, MAX_ROWS))

    @field_validator("symbols", "unsupported_companies", "sectors", "industries", "keywords",
                     "metrics")
    @classmethod
    def unique(cls, values: list) -> list:
        return list(dict.fromkeys(v for v in values if v))[:MAX_ROWS]

    @field_validator("message")
    @classmethod
    def shorten(cls, value: str) -> str:
        return value.strip()[:300]


@dataclass
class Result:
    kind: str
    title: str = ""
    columns: list = field(default_factory=list)  # {key, label, source}
    rows: list = field(default_factory=list)  # {symbol, name, values, display}
    notes: list = field(default_factory=list)
    descriptions: list = field(default_factory=list)  # {symbol, name, text}
    message: str = ""  # set when no written answer is needed
    disclaimer: str = ""  # shown to the user, not sent to the writer

    def to_dict(self) -> dict:
        return asdict(self)

    def symbols(self) -> list[str]:
        return [row["symbol"] for row in self.rows if row.get("symbol")]


def _column(key: str) -> dict:
    metric = METRICS[key]
    return {"key": key, "label": metric.label, "source": metric.source}


def _row(company: dict, keys: list[str]) -> dict:
    return {
        "symbol": company["symbol"],
        "name": company["name"],
        "values": {key: company.get(key) for key in keys},
        "display": {key: format_value(METRICS[key].unit, company.get(key)) for key in keys},
    }


def _freshness_notes(companies: list[dict]) -> list[str]:
    if not companies:
        return []
    notes = []
    dates = sorted(c["fetched_at"][:10] for c in companies)
    if dates[0] == dates[-1]:
        notes.append(f"Company data fetched on {dates[0]}.")
    else:
        notes.append(f"Company data fetched between {dates[0]} and {dates[-1]}.")
    snapshot = [c["symbol"] for c in companies if c["source"] == "snapshot"]
    stale = [c["symbol"] for c in companies if c["stale"] and c["source"] != "snapshot"]
    if snapshot:
        shown = ", ".join(snapshot) if len(snapshot) <= 5 else f"{len(snapshot)} companies"
        notes.append(f"Saved snapshot (not live) used for: {shown}.")
    if stale:
        shown = ", ".join(stale) if len(stale) <= 5 else f"{len(stale)} companies"
        notes.append(f"Data older than 24 hours for: {shown}.")
    return notes


def _unsupported_note(names: list[str]) -> str:
    return f"Not covered, so left out: {', '.join(names[:5])}."


def coverage_message(companies: list[dict]) -> str:
    return (f"I can answer about {len(companies)} NSE companies: their fundamentals, comparisons, "
            "screens, sector summaries, business descriptions and a historical intraday ranking. "
            "I don't have news, forecasts, price-return history or other companies.")


_JOINERS = r"[\s\-\u2010-\u2013]"


def _pattern(keyword: str) -> re.Pattern | None:
    """Match a word start, ignoring hyphen/space spelling and a plural ending.

    "two-wheelers" also finds "two wheeler".
    """
    parts = [part for part in re.split(f"{_JOINERS}+", keyword.strip()) if part]
    if not parts:
        return None
    last = parts[-1]
    if len(last) > 3 and last.lower().endswith("s") and not last.lower().endswith("ss"):
        parts[-1] = last[:-1]
    body = f"{_JOINERS}*".join(re.escape(part) for part in parts)
    return re.compile(rf"(?<![a-z0-9]){body}", re.IGNORECASE)


def _first_match(text: str, keywords: list[str]) -> re.Match | None:
    patterns = filter(None, map(_pattern, keywords))
    matches = [match for pattern in patterns if (match := pattern.search(text))]
    return min(matches, key=lambda match: match.start()) if matches else None


def _keyword_hits(company: dict, keywords: list[str]) -> int:
    """How many different search terms the company's description contains."""
    haystack = " ".join(filter(None, (company["name"], company.get("industry"),
                                      company.get("summary"))))
    patterns = {pattern.pattern: pattern for pattern in filter(None, map(_pattern, keywords))}
    return sum(bool(pattern.search(haystack)) for pattern in patterns.values())


def _excerpt(text: str, keywords: list[str], width: int = 240) -> str:
    """The part of a description that shows why the company matched."""
    first = _first_match(text, keywords)
    if first is None:
        return text[: 2 * width]
    start, end = max(0, first.start() - width), min(len(text), first.end() + width)
    return ("…" if start else "") + text[start:end].strip() + ("…" if end < len(text) else "")


def _pool(plan: QueryPlan, companies: list[dict]) -> tuple[list[dict], list[str]]:
    """Companies matching the plan's selection, and a description of that selection."""
    pool, scope = companies, []
    if plan.symbols:
        pool = [c for c in pool if c["symbol"] in plan.symbols]
        scope.append(", ".join(plan.symbols))
    if plan.sectors:
        pool = [c for c in pool if c.get("sector") in plan.sectors]
        scope.append(" or ".join(plan.sectors))
    if plan.industries:
        pool = [c for c in pool if c.get("industry") in plan.industries]
        scope.append(" or ".join(plan.industries))
    if plan.keywords:
        pool = [c for c in pool if _keyword_hits(c, plan.keywords)]
        scope.append("description mentions " + " or ".join(plan.keywords))
    return pool, scope


def _companies(plan: QueryPlan, companies: list[dict]) -> Result:
    by_symbol = {c["symbol"]: c for c in companies}
    chosen = [by_symbol[s] for s in plan.symbols if s in by_symbol][:MAX_COMPANIES]
    if not chosen:
        if plan.unsupported_companies:
            names = ", ".join(plan.unsupported_companies[:5])
            return Result("message", message=f"I don't have data for {names}. "
                                             f"{coverage_message(companies)}")
        return Result("message", message="Which company do you mean? For example: "
                                         "\"Compare TCS and Infosys\".")
    if plan.sort_by:  # "which of these is highest" reads best with the answer on top
        key, descending = plan.sort_by, plan.order == "desc"
        usable = sorted((c for c in chosen if comparable(key, c.get(key))),
                        key=lambda c: c[key], reverse=descending)
        chosen = usable + [c for c in chosen if c not in usable]
    wants_description = plan.include_description
    keys = list(plan.metrics) or ([] if wants_description else DEFAULT_COMPANY_METRICS)
    if plan.sort_by:
        keys = list(dict.fromkeys([plan.sort_by, *keys]))
    keys = (keys or ["price", "market_cap"])[:MAX_METRICS]
    result = Result(
        "companies",
        title=" vs ".join(c["symbol"] for c in chosen),
        columns=[_column(k) for k in keys],
        rows=[_row(c, keys) for c in chosen],
    )
    if wants_description:
        result.descriptions = [
            {"symbol": c["symbol"], "name": c["name"],
             "text": f"{c.get('sector') or 'Unknown sector'}, "
                     f"{c.get('industry') or 'unknown industry'}. "
                     f"{c['summary'] or 'No description available.'}"}
            for c in chosen
        ]
    result.notes += _freshness_notes(chosen)
    return result


def _screen(plan: QueryPlan, companies: list[dict]) -> Result:
    pool, scope = _pool(plan, companies)
    if not pool:
        what = "; ".join(scope) or "that selection"
        return Result("message", message=f"None of the covered companies match {what}.")

    matched = pool
    conditions = []
    for item in plan.filters:
        test, words = OPERATORS[item.op]
        matched = [c for c in matched
                   if comparable(item.metric, c.get(item.metric))
                   and test(c[item.metric], item.threshold)]
        metric = METRICS[item.metric]
        conditions.append(f"{metric.label} {words} {format_value(metric.unit, item.threshold)}")

    sort_key = plan.sort_by or (plan.filters[0].metric if plan.filters else "market_cap")
    rankable = [c for c in matched if comparable(sort_key, c.get(sort_key))]
    without_value = len(matched) - len(rankable)
    # Symbol breaks ties so that the same question always gives the same order.
    rankable.sort(key=lambda c: c["symbol"])
    rankable.sort(key=lambda c: c[sort_key], reverse=plan.order == "desc")
    # A company matching several synonyms is far likelier to make the product than one
    # mentioning a single word (a lender that finances it), so those come first.
    strong = {c["symbol"] for c in rankable if _keyword_hits(c, plan.keywords) > 1}
    rankable.sort(key=lambda c: c["symbol"] in strong, reverse=True)
    shown = rankable[:plan.limit]

    keys = [sort_key, *(f.metric for f in plan.filters), *plan.metrics, "price", "market_cap"]
    keys = list(dict.fromkeys(keys))[:MAX_METRICS]
    direction = "highest" if plan.order == "desc" else "lowest"
    selection = "; ".join(scope + conditions)
    if not shown:
        return Result("message", message="No covered company matches "
                                         f"{selection or 'that screen'}.")
    ordering = f"{METRICS[sort_key].label}, {direction} first"
    if strong and len(strong) < len(rankable):
        ordering = f"Closest description matches, then {ordering}"
    result = Result(
        "screen",
        title=ordering + (f" ({selection})" if selection else ""),
        columns=[_column(k) for k in keys],
        rows=[_row(c, keys) for c in shown],
    )
    result.notes.append(f"Showing {len(shown)} of {len(rankable)} qualifying companies.")
    if without_value:
        result.notes.append(f"{without_value} left out for having no usable "
                            f"{METRICS[sort_key].label} value.")
    if plan.keywords:
        result.notes.append("Found by words in business descriptions: a company may finance or "
                            "supply a product rather than make it.")
        result.descriptions = [{"symbol": c["symbol"], "name": c["name"],
                                "text": _excerpt(c["summary"], plan.keywords)}
                               for c in shown[:5]]
    result.notes += _freshness_notes(shown)
    return result


SECTOR_COLUMNS = (
    ("companies", "Companies", "count"),
    ("market_cap", "Total market cap", "crore"),
    ("pe", "Median P/E", "ratio"),
    ("roe", "Median ROE", "pct"),
    ("revenue_growth", "Median revenue growth", "pct"),
    ("dividend_yield", "Median dividend yield", "pct"),
)


def _sector_summary(plan: QueryPlan, companies: list[dict]) -> Result:
    pool, _ = _pool(plan, companies)
    groups: dict[str, list[dict]] = {}
    for company in pool:
        groups.setdefault(company.get("sector") or "Unknown", []).append(company)
    if not groups:
        return Result("message", message="None of the covered companies match that sector.")

    rows = []
    for sector, members in groups.items():
        values = {"companies": len(members)}
        for key, _, _ in SECTOR_COLUMNS[1:]:
            usable = [c[key] for c in members if comparable(key, c.get(key))]
            if not usable:
                values[key] = None
            else:
                values[key] = sum(usable) if key == "market_cap" else median(usable)
        rows.append({
            "symbol": "", "name": sector, "values": values,
            "display": {key: format_value(unit, values[key]) for key, _, unit in SECTOR_COLUMNS},
        })
    sort_key = plan.sort_by if plan.sort_by in {c[0] for c in SECTOR_COLUMNS} else "market_cap"
    descending = plan.order == "desc"
    rows.sort(key=lambda r: r["name"])
    with_value = sorted((r for r in rows if r["values"][sort_key] is not None),
                        key=lambda r: r["values"][sort_key], reverse=descending)
    rows = with_value + [r for r in rows if r["values"][sort_key] is None]
    return Result(
        "sector_summary",
        title="Sector summary",
        columns=[{"key": key, "label": label, "source": "Calculated"}
                 for key, label, _ in SECTOR_COLUMNS],
        rows=rows,
        notes=["Figures cover only the companies listed in this tool, not whole sectors.",
               "No price-return history is included."] + _freshness_notes(pool),
    )


RANKING_COLUMNS = (
    ("rank", "Rank", "count"),
    ("combined_score", "Combined score", "score"),
    ("mag_norm", "Movement score", "score"),
    ("trend_norm", "Trend score", "score"),
    ("mag_bias", "Large-move bias", "text"),
    ("trend_direction", "Trend direction", "text"),
    ("avg_r2", "Average R²", "ratio"),
    ("avg_ha_score", "Average streak share", "ratio"),
)


def _ranking(plan: QueryPlan, companies: list[dict], ranking: dict | None) -> Result:
    if ranking is None:
        return Result("message", message="No intraday ranking has been published yet. It is "
                                         "calculated in the background, usually after market close.")
    names = {c["symbol"]: c["name"] for c in companies}
    rows = ranking["rows"]
    wanted = set(plan.symbols)
    if plan.sectors or plan.industries:
        pool, _ = _pool(plan, companies)
        wanted = {c["symbol"] for c in pool}
        if not wanted:
            return Result("message", message="None of the covered companies match that sector.")
    if wanted:
        rows = [r for r in rows if r["symbol"] in wanted]
    if plan.bias:
        rows = [r for r in rows if r["mag_bias"] == plan.bias]
    # The stored order is by combined score; re-order when another score was asked for.
    score_key = plan.ranking_score or "combined_score"
    rows = sorted(rows, key=lambda r: r["rank"])
    # Runs stored by earlier versions may lack a score; those go last.
    rows.sort(key=lambda r: (r[score_key] is not None, r[score_key] or 0), reverse=True)
    if plan.order == "asc":
        rows.reverse()
    shown = rows[:plan.limit]
    if not shown:
        return Result("message", message="The latest ranking has no entry matching that request "
                                         f"(data as of {ranking['as_of']}).")
    labels = {key: label for key, label, _ in RANKING_COLUMNS}
    ordering = f"{labels[score_key].lower()}, " \
               f"{'lowest' if plan.order == 'asc' else 'highest'} first"
    result = Result(
        "ranking",
        title=f"Intraday ranking by {ordering}, data as of {ranking['as_of']}",
        columns=[{"key": key, "label": label, "source": "Calculated"}
                 for key, label, _ in RANKING_COLUMNS],
        rows=[{
            "symbol": r["symbol"], "name": names.get(r["symbol"], ""),
            "values": {key: r.get(key) for key, _, _ in RANKING_COLUMNS},
            "display": {key: format_value(unit, r.get(key)) for key, _, unit in RANKING_COLUMNS},
        } for r in shown],
        notes=[
            f"Ranked {ranking['result_count']} of {ranking['universe_size']} stocks on past "
            f"5-minute price movement. Data as of {ranking['as_of']}.",
            "Movement score reflects how often daily moves were large; trend score reflects how "
            "steadily prices moved. This is history, not a forecast or a trade signal.",
        ],
    )
    if plan.sectors or plan.industries:
        result.notes.append("The sector filter covers only the companies this tool has "
                            "fundamentals for.")
    if ranking["stale"]:
        result.notes.append("A newer trading session may exist, so this ranking may be out of date.")
    return result


def _corrected(plan: QueryPlan) -> QueryPlan:
    """Fix intent choices that contradict the rest of the plan."""
    # Asking for advice about a covered company still deserves the facts.
    if plan.advice_requested and plan.symbols and plan.intent in {"unsupported", "clarify"}:
        return plan.model_copy(update={"intent": "companies"})
    # Keywords look for particular companies, which a sector summary cannot show.
    if plan.intent == "sector_summary" and plan.keywords:
        return plan.model_copy(update={"intent": "screen"})
    return plan


def execute(plan: QueryPlan, companies: list[dict], ranking: dict | None = None) -> Result:
    plan = _corrected(plan)
    if plan.intent == "unsupported":
        extra = coverage_message(companies)
        if plan.unsupported_companies:
            extra = f"I don't have data for {', '.join(plan.unsupported_companies[:5])}. {extra}"
            return Result("message", message=extra)
        return Result("message", message=f"{plan.message} {extra}".strip())
    if plan.intent == "clarify":
        return Result("message", message=plan.message or "Which company or figure do you mean?")

    # A screen must not silently widen to every company when the named ones are unknown.
    if plan.unsupported_companies and not plan.symbols and plan.intent in {"screen", "ranking"} \
            and not (plan.sectors or plan.industries or plan.keywords):
        return _companies(plan, companies)

    if plan.intent == "companies":
        result = _companies(plan, companies)
    elif plan.intent == "screen":
        result = _screen(plan, companies)
    elif plan.intent == "sector_summary":
        result = _sector_summary(plan, companies)
    else:
        result = _ranking(plan, companies, ranking)

    if result.kind != "message":
        if plan.unsupported_companies:
            result.notes.insert(0, _unsupported_note(plan.unsupported_companies))
        if plan.advice_requested:
            result.disclaimer = ("This tool can't advise whether to buy, sell or hold, or "
                                 "predict prices. These are the facts it has.")
    return result
