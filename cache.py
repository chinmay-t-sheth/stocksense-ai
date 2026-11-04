import time
import hashlib
import json
import os
from typing import Optional

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

class RedisCache:
    def __init__(self, ttl_seconds: int = 300, force_memory: bool = False,
                 max_memory_entries: int = 1000, version: str = "v2"):
        self.ttl = ttl_seconds
        self.max_memory_entries = max_memory_entries
        self.version = version
        self._hits = 0
        self._misses = 0
        self._fallback = {}  # in-memory fallback

        try:
            if force_memory:
                raise ConnectionError("memory backend requested")
            import redis
            self.client = redis.from_url(REDIS_URL, decode_responses=True)
            self.client.ping()
            self._redis_available = True
            print("[cache] Redis connected")
        except Exception as e:
            self._redis_available = False
            self.client = None
            print(f"[cache] Redis unavailable — using in-memory fallback: {e}")

    def _key(self, query: str, history: list) -> str:
        recent_history = history[-4:] if history else []
        payload = json.dumps({
            "query": query.strip().lower(),
            "history": recent_history,
            "version": self.version,
        }, sort_keys=True)
        return f"stocksense:query:{hashlib.md5(payload.encode()).hexdigest()}"

    def get(self, query: str, history: list) -> Optional[dict]:
        key = self._key(query, history)
        try:
            if self._redis_available:
                value = self.client.get(key)
                if value is None:
                    self._misses += 1
                    return None
                self._hits += 1
                print(f"[cache] HIT redis — key={key[-8:]}")
                return json.loads(value)
            else:
                self._prune_memory()
                entry = self._fallback.get(key)
                if entry is None or time.time() - entry["ts"] > self.ttl:
                    self._misses += 1
                    return None
                self._hits += 1
                print(f"[cache] HIT memory — key={key[-8:]}")
                return entry["data"]
        except Exception as e:
            print(f"[cache] get error: {e}")
            self._redis_available = False
            self._misses += 1
            return None

    def set(self, query: str, history: list, result: dict):
        key = self._key(query, history)
        try:
            if self._redis_available:
                self.client.set(key, json.dumps(result), ex=self.ttl)
                print(f"[cache] SET redis — key={key[-8:]}")
            else:
                self._prune_memory()
                if len(self._fallback) >= self.max_memory_entries:
                    oldest = min(self._fallback, key=lambda k: self._fallback[k]["ts"])
                    self._fallback.pop(oldest, None)
                self._fallback[key] = {"data": result, "ts": time.time()}
                print(f"[cache] SET memory — key={key[-8:]}")
        except Exception as e:
            print(f"[cache] set error: {e}")
            self._redis_available = False
            self._prune_memory()
            self._fallback[key] = {"data": result, "ts": time.time()}

    def _prune_memory(self):
        now = time.time()
        expired = [key for key, entry in self._fallback.items()
                   if now - entry["ts"] > self.ttl]
        for key in expired:
            self._fallback.pop(key, None)

    def stats(self) -> dict:
        try:
            if self._redis_available:
                info = self.client.info()
                size = sum(1 for _ in self.client.scan_iter(match="stocksense:query:*", count=200))
                return {
                    "hits": self._hits,
                    "misses": self._misses,
                    "size": size,
                    "hit_rate": round(self._hits / max(self._hits + self._misses, 1), 2),
                    "redis_memory_mb": round(info["used_memory"] / 1024 / 1024, 2),
                    "redis_connected_clients": info["connected_clients"],
                    "backend": "redis"
                }
            else:
                return {
                    "hits": self._hits,
                    "misses": self._misses,
                    "size": len(self._fallback),
                    "hit_rate": round(self._hits / max(self._hits + self._misses, 1), 2),
                    "backend": "memory"
                }
        except Exception as e:
            return {"error": str(e)}

    def clear(self):
        try:
            if self._redis_available:
                batch = []
                for key in self.client.scan_iter(match="stocksense:query:*", count=200):
                    batch.append(key)
                    if len(batch) == 200:
                        self.client.delete(*batch)
                        batch.clear()
                if batch:
                    self.client.delete(*batch)
            else:
                self._fallback.clear()
            self._hits = 0
            self._misses = 0
        except Exception as e:
            print(f"[cache] clear error: {e}")

cache = RedisCache(ttl_seconds=300)
