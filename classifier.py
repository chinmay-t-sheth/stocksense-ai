import re

from data import STOCKS

QUERY_TYPES = ["single_stock", "comparison", "sector", "trend", "ranking"]

# Known NSE symbols and company names
STOCK_KEYWORDS = [
    "reliance", "tcs", "infosys", "infy", "hdfc", "icici", "wipro",
    "axisbank", "sbin", "sbi", "bajfinance", "maruti", "titan",
    "nestleind", "nestle", "hindunilvr", "itc", "ltim", "sunpharma",
    "drreddy", "tatamotors", "tata motors", "coalindia", "ongc"
]

ALIASES = {symbol.lower(): symbol for symbol in STOCKS}
ALIASES.update({
    "infosys": "INFY",
    "hdfc": "HDFCBANK",
    "hdfc bank": "HDFCBANK",
    "icici": "ICICIBANK",
    "icici bank": "ICICIBANK",
    "sbi": "SBIN",
    "state bank of india": "SBIN",
    "nestle": "NESTLEIND",
    "tata motors": "TMPV",
    "bajaj auto": "BAJAJ-AUTO",
    "larsen and toubro": "LT",
})

COMPARISON_KEYWORDS = ["vs", "versus", "compare", "better", "which is", "difference between"]

SECTOR_KEYWORDS = [
    "sector", "industry", "banking", "it sector", "pharma", "fmcg",
    "auto", "energy", "metal", "realty", "infrastructure", "nifty bank",
    "nifty it", "nifty pharma"
]

TREND_KEYWORDS = [
    "trend", "market trend", "market outlook", "outlook", "rally", "bull", "bear",
    "nifty", "sensex"
]

RANKING_KEYWORDS = [
    "best stocks", "top stocks", "rank", "ranking", "momentum",
    "intraday", "which stocks to trade", "strongest stocks",
    "most volatile", "high momentum", "best to trade today"
]

def extract_entities(query: str) -> list[str]:
    """Return canonical supported symbols in order of first mention."""
    q = query.casefold()
    matches = []
    for alias, symbol in ALIASES.items():
        pattern = rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9])"
        match = re.search(pattern, q)
        if match:
            matches.append((match.start(), -len(alias), symbol))

    entities = []
    for _, _, symbol in sorted(matches):
        if symbol in STOCKS and symbol not in entities:
            entities.append(symbol)
    return entities


def classify_query(query: str) -> dict:
    q = query.casefold().strip()
    entities = extract_entities(query)

    if any(kw in q for kw in RANKING_KEYWORDS):
        return {"query_type": "ranking", "confidence": 0.95, "entities": entities}

    if any(kw in q for kw in COMPARISON_KEYWORDS):
        return {"query_type": "comparison", "confidence": 0.95, "entities": entities}

    if any(kw in q for kw in SECTOR_KEYWORDS):
        return {"query_type": "sector", "confidence": 0.9, "entities": entities}

    if any(kw in q for kw in TREND_KEYWORDS):
        return {"query_type": "trend", "confidence": 0.9, "entities": entities}

    if entities:
        return {"query_type": "single_stock", "confidence": 0.95, "entities": entities}

    return {"query_type": "unknown", "confidence": 0.5, "entities": []}


if __name__ == "__main__":
    test_queries = [
        "Tell me about Reliance Industries",
        "Compare TCS and Infosys",
        "How is the banking sector performing?",
        "Which stocks have momentum right now?",
        "Is HDFC better than ICICI?",
        "What is the outlook for pharma sector?",
    ]

    for q in test_queries:
        result = classify_query(q)
        print(f"Q: {q}")
        print(f"R: {result}")
        print()
