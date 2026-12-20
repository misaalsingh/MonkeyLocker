"""Redis client for the CLIP embedding job queue.

Pushes embedding jobs when images are uploaded.
The CLIP worker (separate service) consumes these jobs.
"""

import json
import logging
import os

import redis

log = logging.getLogger(__name__)

REDIS_URL = os.getenv("REDIS_URL", "redis://redis.redis.svc.cluster.local:6379")
QUEUE_NAME = os.getenv("CLIP_QUEUE_NAME", "clip:jobs")


class RedisClient:
    def __init__(self, url: str = None, queue_name: str = None):
        self._url = url or REDIS_URL
        self._queue = queue_name or QUEUE_NAME
        self._client = None

    def _connect(self):
        if self._client is None:
            self._client = redis.from_url(self._url, decode_responses=True)

    def push_embedding_job(self, image_id: int, file_path: str, room_id: str):
        """Push a CLIP embedding job to the Redis queue.

        The CLIP worker will pick this up, generate a vector, and store it in Waldo.
        """
        job = {
            "image_id": image_id,
            "file_path": file_path,
            "room_id": str(room_id),
        }
        try:
            self._connect()
            self._client.lpush(self._queue, json.dumps(job))
            log.info("Pushed CLIP job for image_id=%d to queue '%s'", image_id, self._queue)
        except redis.ConnectionError:
            log.warning("Redis unavailable — skipping CLIP job for image_id=%d", image_id)
        except Exception:
            log.exception("Failed to push CLIP job for image_id=%d", image_id)

    @property
    def available(self) -> bool:
        """Check if Redis is reachable."""
        try:
            self._connect()
            self._client.ping()
            return True
        except Exception:
            return False
