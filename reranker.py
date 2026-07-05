import os
os.environ["TOKENIZERS_PARALLELISM"] = "false"

from sentence_transformers import CrossEncoder

# Lightweight cross-encoder — fast on CPU
MODEL_NAME = "cross-encoder/ms-marco-MiniLM-L-6-v2"
_model = None

def get_model() -> CrossEncoder:
    global _model
    if _model is None:
        print("[reranker] loading cross-encoder model...")
        _model = CrossEncoder(MODEL_NAME)
    return _model

def rerank(query: str, chunks: list[str], top_k: int = 5) -> list[str]:
    """
    Re-score retrieved chunks using cross-encoder.
    Returns top_k chunks sorted by relevance to query.
    """
    if not chunks:
        return []

    model = get_model()
    pairs = [(query, chunk) for chunk in chunks]
    scores = model.predict(pairs)

    # Sort chunks by score descending
    ranked = sorted(zip(scores, chunks), key=lambda x: x[0], reverse=True)
    return [chunk for _, chunk in ranked[:top_k]]


if __name__ == "__main__":
    from rag import retrieve

    query = "which IT stock has the best return on equity"
    print(f"Query: {query}\n")

    # Without reranking
    chunks = retrieve(query, n_results=8)
    print("Before reranking:")
    for c in chunks[:3]:
        print(f"  - {c[:80]}")

    print("\nAfter reranking:")
    reranked = rerank(query, chunks, top_k=3)
    for c in reranked:
        print(f"  - {c[:80]}")