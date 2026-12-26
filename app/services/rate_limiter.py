"""Small process-local sliding-window limiter for public and expensive endpoints."""

from __future__ import annotations

import hashlib
import os
from datetime import datetime, timezone

import math
import threading
import time
from collections import defaultdict, deque
from typing import Deque, Dict, Optional, Tuple


class SlidingWindowRateLimiter:
    """Thread-safe limiter suitable for a single Render web-service process."""

    def __init__(self) -> None:
        self._events: Dict[str, Deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, limit: int, window_seconds: int) -> Tuple[bool, Optional[int]]:
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            events = self._events[key]
            while events and events[0] <= cutoff:
                events.popleft()
            if len(events) >= limit:
                retry_after = max(1, math.ceil(window_seconds - (now - events[0])))
                return False, retry_after
            events.append(now)
            return True, None



class ConfiguredLimiter:
    """Mongo fixed windows shared across instances, optional for local development."""
    def __init__(self):
        self.local = SlidingWindowRateLimiter()
        self._indexed = False

    def check(self,key,limit,window_seconds):
        if os.getenv("VOICE_SHARED_RATE_LIMITS","").lower() not in ("1","true","yes"):
            return self.local.check(key,limit,window_seconds)
        from pymongo.errors import DuplicateKeyError
        from pymongo import ReturnDocument
        from app.database.mongodb import get_database
        now=time.time(); window=max(1,window_seconds); bucket=int(now//window); end=(bucket+1)*window
        ident=hashlib.sha256(f"{key}:{bucket}:{window}".encode()).hexdigest()
        try:
            col=get_database().http_rate_windows
            if not self._indexed:
                col.create_index("expires",expireAfterSeconds=0);self._indexed=True
            try:
                r=col.find_one_and_update({"_id":ident,"count":{"$lt":limit}},{"$inc":{"count":1},
                    "$setOnInsert":{"expires":datetime.fromtimestamp(end+60,timezone.utc)}},
                    upsert=True,return_document=ReturnDocument.AFTER)
            except DuplicateKeyError:
                r=None
            return (True,None) if r else (False,max(1,math.ceil(end-now)))
        except Exception:
            return False,10  # configured multi-instance mode fails closed


rate_limiter = ConfiguredLimiter()
