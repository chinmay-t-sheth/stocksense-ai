import time
import hashlib
import json
from typing import Optional

class QueryCache:
    def __init__(self, ttl_seconds: int = 300):
        """
        In-memory cache with TTL.
        ttl_seconds: how long a cached result stays valid (default 5 minutes)
        """
        self._store: dict = {}
        self.ttl = ttl_seconds
        self.hits = 0
        self.misses = 0

    def _key(self, query: str, history: list) -> str:
        """Hash query + last 2 history turns into a cache key."""
        recent_history = history[-2:] if history else []
        payload = json.dumps({
            "query": query.strip().lower(),
            "history": recent_history
        }, sort_keys=True)
        return hashlib.md5(payload.encode()).hexdigest()

    def get(self, query: str, history: list) -> Optional[dict]:
        key = self._key(query, history)
        entry = self._store.get(key)
        if entry is None:
            self.misses += 1
            return None
        if time.time() - entry["timestamp"] > self.ttl:
            del self._store[key]
            self.misses += 1
            return None
        self.hits += 1
        print(f"[cache] HIT — key={key[:8]}... hits={self.hits} misses={self.misses}")
        return entry["result"]

    def set(self, query: str, history: list, result: dict):
        key = self._key(query, history)
        self._store[key] = {
            "result": result,
            "timestamp": time.time()
        }
        print(f"[cache] SET — key={key[:8]}... store_size={len(self._store)}")

    def stats(self) -> dict:
        return {
            "hits": self.hits,
            "misses": self.misses,
            "size": len(self._store),
            "hit_rate": round(self.hits / max(self.hits + self.misses, 1), 2)
        }

    def clear(self):
        self._store.clear()
        self.hits = 0
        self.misses = 0


# Singleton instance — shared across all requests
cache = QueryCache(ttl_seconds=300)


if __name__ == "__main__":
    c = QueryCache(ttl_seconds=5)

    # Simulate cache miss then hit
    result = {"answer": "TCS has PE of 15.3", "query_type": "single_stock"}

    print("First get (miss):", c.get("Tell me about TCS", []))
    c.set("Tell me about TCS", [], result)
    print("Second get (hit):", c.get("Tell me about TCS", []))

    # Test TTL expiry
    print("\nWaiting 6 seconds for TTL expiry...")
    time.sleep(6)
    print("After TTL (miss):", c.get("Tell me about TCS", []))

    print("\nStats:", c.stats())