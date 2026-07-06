import time
import hashlib
import json
import os
import redis
from typing import Optional

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

class RedisCache:
    def __init__(self, ttl_seconds: int = 300):
        self.ttl = ttl_seconds
        self.client = redis.from_url(REDIS_URL, decode_responses=True)
        self._hits = 0
        self._misses = 0

    def _key(self, query: str, history: list) -> str:
        recent_history = history[-2:] if history else []
        payload = json.dumps({
            "query": query.strip().lower(),
            "history": recent_history
        }, sort_keys=True)
        return f"stocksense:query:{hashlib.md5(payload.encode()).hexdigest()}"

    def get(self, query: str, history: list) -> Optional[dict]:
        key = self._key(query, history)
        try:
            value = self.client.get(key)
            if value is None:
                self._misses += 1
                return None
            self._hits += 1
            print(f"[cache] HIT — key={key[-8:]} hits={self._hits}")
            return json.loads(value)
        except Exception as e:
            print(f"[cache] Redis error on get: {e}")
            self._misses += 1
            return None

    def set(self, query: str, history: list, result: dict):
        key = self._key(query, history)
        try:
            self.client.set(key, json.dumps(result), ex=self.ttl)
            print(f"[cache] SET — key={key[-8:]}")
        except Exception as e:
            print(f"[cache] Redis error on set: {e}")

    def stats(self) -> dict:
        try:
            info = self.client.info()
            keys = self.client.dbsize()
            return {
                "hits": self._hits,
                "misses": self._misses,
                "size": keys,
                "hit_rate": round(self._hits / max(self._hits + self._misses, 1), 2),
                "redis_memory_mb": round(info["used_memory"] / 1024 / 1024, 2),
                "redis_connected_clients": info["connected_clients"],
                "backend": "redis"
            }
        except Exception as e:
            return {"error": str(e), "backend": "redis"}

    def clear(self):
        try:
            keys = self.client.keys("stocksense:query:*")
            if keys:
                self.client.delete(*keys)
            self._hits = 0
            self._misses = 0
        except Exception as e:
            print(f"[cache] Redis error on clear: {e}")


# Singleton
cache = RedisCache(ttl_seconds=300)


if __name__ == "__main__":
    c = RedisCache(ttl_seconds=5)

    print("Miss:", c.get("test query", []))
    c.set("test query", [], {"answer": "TCS PE is 15.3"})
    print("Hit:", c.get("test query", []))
    print("Stats:", c.stats())

    print("Waiting 6 seconds for TTL expiry...")
    time.sleep(6)
    print("After TTL:", c.get("test query", []))