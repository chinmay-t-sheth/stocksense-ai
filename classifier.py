import re

QUERY_TYPES = ["single_stock", "comparison", "sector", "trend"]

# Known NSE symbols and company names
STOCK_KEYWORDS = [
    "reliance", "tcs", "infosys", "infy", "hdfc", "icici", "wipro",
    "axisbank", "sbin", "sbi", "bajfinance", "maruti", "titan",
    "nestleind", "nestle", "hindunilvr", "itc", "ltim", "sunpharma",
    "drreddy", "tatamotors", "tata motors", "coalindia", "ongc"
]

COMPARISON_KEYWORDS = ["vs", "versus", "compare", "better", "which is", "difference between"]

SECTOR_KEYWORDS = [
    "sector", "industry", "banking", "it sector", "pharma", "fmcg",
    "auto", "energy", "metal", "realty", "infrastructure", "nifty bank",
    "nifty it", "nifty pharma"
]

TREND_KEYWORDS = [
    "momentum", "trend", "market", "outlook", "rally", "bull", "bear",
    "which stocks", "best stocks", "top stocks", "nifty", "sensex"
]

def classify_query(query: str) -> dict:
    q = query.lower()

    # Comparison check first (before single stock)
    if any(kw in q for kw in COMPARISON_KEYWORDS):
        entities = [s.upper() for s in STOCK_KEYWORDS if s in q]
        return {"query_type": "comparison", "confidence": 0.95, "entities": entities}

    # Sector check
    if any(kw in q for kw in SECTOR_KEYWORDS):
        return {"query_type": "sector", "confidence": 0.9, "entities": []}

    # Trend check
    if any(kw in q for kw in TREND_KEYWORDS):
        return {"query_type": "trend", "confidence": 0.9, "entities": []}

    # Single stock check
    matched = [s.upper() for s in STOCK_KEYWORDS if s in q]
    if matched:
        return {"query_type": "single_stock", "confidence": 0.95, "entities": matched}

    # Default fallback
    return {"query_type": "single_stock", "confidence": 0.5, "entities": []}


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