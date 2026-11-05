import os
os.environ["TOKENIZERS_PARALLELISM"] = "false"

import chromadb
from data import get_stock_data, get_snapshot_data, STOCKS
import json
import re

_embed_model = None
_native_retrieval_available = None


def get_embed_model():
    """Load the embedding model only when indexing or retrieval needs it."""
    global _embed_model
    if _embed_model is None:
        from sentence_transformers import SentenceTransformer
        _embed_model = SentenceTransformer("all-MiniLM-L6-v2")
    return _embed_model

chroma_client = None
collection = None


def get_collection():
    """Open Chroma lazily so API health/auth routes do not require ML binaries."""
    global chroma_client, collection
    if collection is None:
        chroma_client = chromadb.PersistentClient(path="./chroma_db")
        collection = chroma_client.get_or_create_collection(name="stocks")
    return collection

def chunk_stock(data: dict) -> list[dict]:
    symbol = data.get("symbol", "UNKNOWN")
    chunks = []
    provenance = (
        f" Source: {data.get('source', 'unknown')}; "
        f"fetched at: {data.get('fetched_at', 'unknown')}; "
        f"stale: {bool(data.get('stale', False))}."
    )

    chunks.append({
        "id": f"{symbol}_overview",
        "text": (
            f"{data.get('name', symbol)} ({symbol}) is in the {data.get('sector', 'unknown')} sector, "
            f"{data.get('industry', 'unknown')} industry. "
            f"Current price: ₹{data.get('current_price', 'N/A')}. "
            f"Market cap: ₹{data.get('market_cap', 'N/A')}. "
            f"52-week range: ₹{data.get('52w_low', 'N/A')} - ₹{data.get('52w_high', 'N/A')}."
            f"{provenance}"
        )
    })

    screener = data.get("screener_ratios", {})
    chunks.append({
        "id": f"{symbol}_valuation",
        "text": (
            f"{symbol} valuation: PE ratio {data.get('pe_ratio', 'N/A')}, "
            f"PB ratio {data.get('pb_ratio', 'N/A')}, "
            f"ROE {data.get('roe', 'N/A')}, "
            f"Debt to equity {data.get('debt_to_equity', 'N/A')}. "
            f"Screener ROCE: {screener.get('ROCE', 'N/A')}, "
            f"Screener ROE: {screener.get('ROE', 'N/A')}, "
            f"Dividend yield: {screener.get('Dividend Yield', 'N/A')}."
            f"{provenance}"
        )
    })

    chunks.append({
        "id": f"{symbol}_growth",
        "text": (
            f"{symbol} growth metrics: "
            f"Revenue growth {data.get('revenue_growth', 'N/A')}, "
            f"Stock PE from Screener: {screener.get('Stock P/E', 'N/A')}."
            f"{provenance}"
        )
    })

    if data.get("summary"):
        chunks.append({
            "id": f"{symbol}_summary",
            "text": f"{symbol} business: {data['summary']}"
        })

    return chunks

def build_index(symbols: list[str] = None):
    if symbols is None:
        symbols = STOCKS

    all_chunks = []
    for sym in symbols:
        print(f"Fetching {sym}...")
        data = get_stock_data(sym)
        chunks = chunk_stock(data)
        all_chunks.extend(chunks)

    texts = [c["text"] for c in all_chunks]
    ids = [c["id"] for c in all_chunks]

    print(f"Embedding {len(texts)} chunks...")
    embeddings = get_embed_model().encode(texts, show_progress_bar=True).tolist()

    active_collection = get_collection()
    active_collection.upsert(
        ids=ids,
        documents=texts,
        embeddings=embeddings
    )
    if set(symbols) == set(STOCKS):
        existing_ids = set(active_collection.get(include=[]).get("ids", []))
        stale_ids = sorted(existing_ids - set(ids))
        if stale_ids:
            active_collection.delete(ids=stale_ids)
    print(f"Indexed {len(texts)} chunks into ChromaDB.")


def lexical_snapshot_retrieve(query: str, n_results: int = 5) -> list[str]:
    """Dependency-free fallback over bundled records when native ML is unavailable."""
    query_tokens = set(re.findall(r"[a-z0-9-]+", query.casefold()))
    scored = []
    for symbol in STOCKS:
        record = get_snapshot_data(symbol, "native retrieval unavailable")
        if not record:
            continue
        for chunk in chunk_stock(record):
            text = chunk["text"]
            tokens = set(re.findall(r"[a-z0-9-]+", text.casefold()))
            overlap = len(query_tokens & tokens)
            if symbol.casefold() in query_tokens:
                overlap += 10
            scored.append((overlap, text))
    scored.sort(key=lambda item: item[0], reverse=True)
    return [text for score, text in scored[:n_results] if score > 0]


def retrieval_backend_status() -> str:
    """Report semantic availability without making the lexical fallback non-ready."""
    global _native_retrieval_available
    if _native_retrieval_available is False:
        return "lexical-fallback"
    try:
        if get_collection().count() == 0:
            _native_retrieval_available = False
            return "lexical-fallback"
        get_embed_model()
        _native_retrieval_available = True
        return "semantic"
    except Exception:
        _native_retrieval_available = False
        return "lexical-fallback"

def retrieve(query: str, n_results: int = 5) -> list[str]:
    global _native_retrieval_available
    if _native_retrieval_available is False:
        return lexical_snapshot_retrieve(query, n_results=n_results)
    try:
        from hybrid_search import hybrid_retrieve
        from reranker import rerank
        # Fetch more candidates than needed, then rerank down to n_results
        candidates = hybrid_retrieve(query, n_results=n_results * 2)
        if not candidates:
            print("[retriever] native index returned no candidates; using lexical snapshot fallback")
            return lexical_snapshot_retrieve(query, n_results=n_results)
        results = rerank(query, candidates, top_k=n_results)
        _native_retrieval_available = True
        return results
    except Exception as e:
        print(f"[retriever] rerank failed, falling back to hybrid: {e}")
        try:
            from hybrid_search import hybrid_retrieve
            return hybrid_retrieve(query, n_results=n_results)
        except Exception as e2:
            print(f"[retriever] hybrid failed, using lexical snapshot fallback: {e2}")
            _native_retrieval_available = False
            return lexical_snapshot_retrieve(query, n_results=n_results)

if __name__ == "__main__":
    print("\n--- Retrieval test ---")
    results = retrieve("RELIANCE debt to equity")
    for r in results:
        print('-', r[:80])
