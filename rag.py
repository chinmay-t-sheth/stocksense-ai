import os
os.environ["TOKENIZERS_PARALLELISM"] = "false"

import chromadb
from sentence_transformers import SentenceTransformer
from data import get_stock_data, STOCKS
import json

# Load HuggingFace embedding model locally
EMBED_MODEL = SentenceTransformer("all-MiniLM-L6-v2")

# ChromaDB persistent client
chroma_client = chromadb.PersistentClient(path="./chroma_db")
collection = chroma_client.get_or_create_collection(name="stocks")

def chunk_stock(data: dict) -> list[dict]:
    symbol = data["symbol"]
    chunks = []

    chunks.append({
        "id": f"{symbol}_overview",
        "text": (
            f"{data['name']} ({symbol}) is in the {data['sector']} sector, "
            f"{data['industry']} industry. "
            f"Current price: ₹{data['current_price']}. "
            f"Market cap: ₹{data['market_cap']}. "
            f"52-week range: ₹{data['52w_low']} - ₹{data['52w_high']}."
        )
    })

    screener = data.get("screener_ratios", {})
    chunks.append({
        "id": f"{symbol}_valuation",
        "text": (
            f"{symbol} valuation: PE ratio {data['pe_ratio']}, "
            f"PB ratio {data['pb_ratio']}, "
            f"ROE {data['roe']}, "
            f"Debt to equity {data['debt_to_equity']}. "
            f"Screener ROCE: {screener.get('ROCE', 'N/A')}, "
            f"Screener ROE: {screener.get('ROE', 'N/A')}, "
            f"Dividend yield: {screener.get('Dividend Yield', 'N/A')}."
        )
    })

    chunks.append({
        "id": f"{symbol}_growth",
        "text": (
            f"{symbol} growth metrics: "
            f"Revenue growth {data['revenue_growth']}, "
            f"Stock PE from Screener: {screener.get('Stock P/E', 'N/A')}."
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
    embeddings = EMBED_MODEL.encode(texts, show_progress_bar=True).tolist()

    collection.upsert(
        ids=ids,
        documents=texts,
        embeddings=embeddings
    )
    print(f"Indexed {len(texts)} chunks into ChromaDB.")

def retrieve(query: str, n_results: int = 5) -> list[str]:
    try:
        from hybrid_search import hybrid_retrieve
        from reranker import rerank
        # Fetch more candidates than needed, then rerank down to n_results
        candidates = hybrid_retrieve(query, n_results=n_results * 2)
        return rerank(query, candidates, top_k=n_results)
    except Exception as e:
        print(f"[retriever] rerank failed, falling back to hybrid: {e}")
        try:
            from hybrid_search import hybrid_retrieve
            return hybrid_retrieve(query, n_results=n_results)
        except Exception as e2:
            print(f"[retriever] hybrid failed, falling back to semantic: {e2}")
            try:
                query_embedding = EMBED_MODEL.encode([query]).tolist()
                results = collection.query(
                    query_embeddings=query_embedding,
                    n_results=n_results
                )
                return results["documents"][0]
            except Exception as e3:
                print(f"[retriever] error: {e3}")
                return []

if __name__ == "__main__":
    print("\n--- Retrieval test ---")
    results = retrieve("RELIANCE debt to equity")
    for r in results:
        print('-', r[:80])