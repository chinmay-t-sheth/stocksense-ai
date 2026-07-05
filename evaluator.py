GROUNDING_PHRASES = [
    "based on the data",
    "according to",
    "the retrieved",
    "shows that",
    "indicates",
    "reports",
    "current price",
    "pe ratio",
    "roe",
    "revenue growth",
]

HALLUCINATION_PHRASES = [
    "i think",
    "i believe",
    "probably",
    "might be",
    "could be",
    "i'm not sure",
    "i don't know",
    "as far as i know",
]

def score_confidence(answer: str, retrieved_chunks: list[str]) -> dict:
    answer_lower = answer.lower()

    # Grounding score — how much of the answer references retrieved data
    grounding_hits = sum(1 for p in GROUNDING_PHRASES if p in answer_lower)
    grounding_score = min(grounding_hits / 3, 1.0)  # cap at 1.0

    # Hallucination penalty
    hallucination_hits = sum(1 for p in HALLUCINATION_PHRASES if p in answer_lower)
    hallucination_penalty = min(hallucination_hits * 0.2, 0.6)

    # Context coverage — did the answer use terms from retrieved chunks
    chunk_text = " ".join(retrieved_chunks).lower()
    answer_words = set(answer_lower.split())
    chunk_words = set(chunk_text.split())
    overlap = len(answer_words & chunk_words)
    coverage_score = min(overlap / 50, 1.0)  # 50 word overlap = full score

    # Final score
    raw_score = (grounding_score * 0.4) + (coverage_score * 0.6) - hallucination_penalty
    final_score = round(max(0.0, min(raw_score, 1.0)), 2)

    # Label
    if final_score >= 0.7:
        label = "high"
    elif final_score >= 0.4:
        label = "medium"
    else:
        label = "low"

    return {
        "confidence_score": final_score,
        "confidence_label": label,
        "grounding_score": round(grounding_score, 2),
        "coverage_score": round(coverage_score, 2),
        "hallucination_hits": hallucination_hits,
    }


if __name__ == "__main__":
    # Simulate what agent will produce
    mock_chunks = [
        "TCS valuation: PE ratio 15.37, ROE 0.48, Debt to equity 10.38.",
        "TCS growth metrics: Revenue growth 0.096, Stock PE: 14.5.",
        "Tata Consultancy Services is in the Technology sector.",
    ]

    good_answer = (
        "Based on the data, TCS shows strong fundamentals. "
        "The current PE ratio is 15.37 and ROE indicates 48% return on equity. "
        "Revenue growth of 9.6% shows consistent performance. "
        "According to Screener, ROCE stands at 63%."
    )

    weak_answer = (
        "I think TCS is probably a good stock. "
        "It might be worth investing but I'm not sure about the valuation. "
        "Could be a good long term bet."
    )

    print("Good answer:")
    print(score_confidence(good_answer, mock_chunks))
    print()
    print("Weak answer:")
    print(score_confidence(weak_answer, mock_chunks))