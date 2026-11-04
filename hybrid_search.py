import os
os.environ["TOKENIZERS_PARALLELISM"] = "false"

from rank_bm25 import BM25Okapi
import numpy as np

def get_all_chunks() -> tuple[list[str], list[str]]:
    """Pull all documents from ChromaDB."""
    from rag import get_collection
    result = get_collection().get()
    return result["ids"], result["documents"]

def bm25_search(query: str, documents: list[str], top_k: int = 10) -> list[tuple[int, float]]:
    """BM25 keyword search — returns (index, score) pairs."""
    tokenized_docs = [doc.lower().split() for doc in documents]
    tokenized_query = query.lower().split()
    bm25 = BM25Okapi(tokenized_docs)
    scores = bm25.get_scores(tokenized_query)
    top_indices = np.argsort(scores)[::-1][:top_k]
    return [(int(i), float(scores[i])) for i in top_indices]

def hybrid_retrieve(query: str, n_results: int = 5, alpha: float = 0.5) -> list[str]:
    """
    Hybrid search: alpha controls semantic vs keyword weight.
    alpha=1.0 → pure semantic
    alpha=0.0 → pure BM25
    alpha=0.5 → equal blend (default)
    """
    ids, documents = get_all_chunks()
    if not documents:
        return []

    # Semantic scores from ChromaDB
    from rag import get_embed_model
    query_embedding = get_embed_model().encode([query]).tolist()
    from rag import get_collection
    semantic_results = get_collection().query(
        query_embeddings=query_embedding,
        n_results=min(20, len(documents))
    )
    semantic_ids = semantic_results["ids"][0]
    semantic_distances = semantic_results["distances"][0]

    # Normalize semantic scores (distance → similarity, 0-1)
    max_dist = max(semantic_distances) if semantic_distances else 1
    max_dist = max(max_dist, 1e-12)
    semantic_scores = {
        sid: 1 - (dist / max_dist)
        for sid, dist in zip(semantic_ids, semantic_distances)
    }

    # BM25 scores
    bm25_results = bm25_search(query, documents, top_k=20)
    bm25_max = max(score for _, score in bm25_results) if bm25_results else 1
    bm25_scores = {
        ids[idx]: (score / bm25_max if bm25_max > 0 else 0)
        for idx, score in bm25_results
    }

    # Combine scores
    all_ids = set(semantic_scores.keys()) | set(bm25_scores.keys())
    combined = {}
    for doc_id in all_ids:
        sem = semantic_scores.get(doc_id, 0)
        bm25 = bm25_scores.get(doc_id, 0)
        combined[doc_id] = alpha * sem + (1 - alpha) * bm25

    # Sort and return top n
    top_ids = sorted(combined, key=combined.get, reverse=True)[:n_results]
    id_to_doc = dict(zip(ids, documents))
    return [id_to_doc[i] for i in top_ids if i in id_to_doc]


if __name__ == "__main__":
    queries = [
        "stocks with high ROCE",
        "RELIANCE debt to equity ratio",
        "best dividend yield IT sector",
    ]
    for q in queries:
        print(f"\nQ: {q}")
        results = hybrid_retrieve(q, n_results=3)
        for r in results:
            print(f"  - {r[:90]}")
