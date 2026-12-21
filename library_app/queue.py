"""Optional Redis queue adapter with a database fallback."""

import json
import os


class RedisJobQueue:
    def __init__(self, url=None, client=None):
        self.url = url or os.environ.get("LIBRARY_REDIS_URL", "")
        if not self.url and client is None:
            raise ValueError("LIBRARY_REDIS_URL is not configured.")
        if client is not None:
            self.client = client
        else:
            try:
                import redis
            except ImportError as exc:
                raise RuntimeError("Install the redis dependency to use the Redis queue.") from exc
            self.client = redis.Redis.from_url(self.url, decode_responses=True)

    def enqueue(self, queue_name, payload):
        return self.client.lpush(f"library:{queue_name}", json.dumps(payload, separators=(",", ":")))

    def dequeue(self, queue_name):
        raw = self.client.rpop(f"library:{queue_name}")
        return json.loads(raw) if raw else None

    def ping(self):
        return bool(self.client.ping())


def configured_queue():
    url = os.environ.get("LIBRARY_REDIS_URL", "")
    return RedisJobQueue(url=url) if url else None


def queue_status():
    try:
        queue = configured_queue()
        if queue is None:
            return {"configured": False, "available": False}
        queue.ping()
        return {"configured": True, "available": True}
    except (ImportError, OSError, RuntimeError, ValueError):
        return {"configured": True, "available": False}
