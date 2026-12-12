import hashlib
import hmac
import math
import re
import secrets
import threading
import time
from collections import OrderedDict, deque
from ipaddress import IPv6Address, ip_address

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import HTTPException, Request

SESSION_COOKIE = "playmatch_session"
VISITOR_COOKIE = "playmatch_visitor"
password_hasher = PasswordHasher(time_cost=2, memory_cost=32768, parallelism=2)
DUMMY_HASH = password_hasher.hash(secrets.token_urlsafe(24))


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def capability(visitor: str, run_id: str) -> str:
    return hmac.new(visitor.encode(), run_id.encode(), hashlib.sha256).hexdigest()


def verify_password(hashed: str, password: str) -> bool:
    try:
        return password_hasher.verify(hashed, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def validate_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin and origin.rstrip("/") not in request.app.state.settings.origins:
        raise HTTPException(403, "跨站请求已拒绝")
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise HTTPException(403, "跨站请求已拒绝")


def client_ip(request: Request) -> str:
    """Use only our HTTP peer locally and the authenticated TLS gateway in production."""
    settings = request.app.state.settings
    if settings.playmatch_env != "production":
        return request.client.host if request.client else "unknown"

    secret = settings.playmatch_proxy_secret.get_secret_value()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{32,128}", secret):
        raise HTTPException(503, "站点入口配置暂不可用")
    tokens = request.headers.getlist("x-playmatch-gateway")
    addresses = request.headers.getlist("x-playmatch-client-ip")
    if (
        len(tokens) != 1
        or not hmac.compare_digest(tokens[0].encode(), secret.encode())
        or len(addresses) != 1
        or "%" in addresses[0]
    ):
        raise HTTPException(403, "请从站点入口访问")
    try:
        address = ip_address(addresses[0])
    except ValueError:
        raise HTTPException(403, "请从站点入口访问") from None
    if isinstance(address, IPv6Address) and address.ipv4_mapped:
        return str(address.ipv4_mapped)
    return str(address)


def _throttled(delay: float) -> HTTPException:
    return HTTPException(
        429,
        "请求过于频繁，请稍后重试",
        headers={"Retry-After": str(max(1, math.ceil(delay)))},
    )


class RateLimiter:
    """Bounded per-process sliding windows, served by a single API process."""

    def __init__(self, max_keys: int = 5000):
        if max_keys < 1:
            raise ValueError("max_keys must be positive")
        self._max_keys = max_keys
        self._size = 0
        # Each window is ordered by its last accepted event. Purging one short
        # window must not invalidate an hour-long account limit.
        self._windows: dict[int, OrderedDict[str, deque[float]]] = {}
        self._lock = threading.Lock()

    def _expire(self, now: float) -> None:
        for window, buckets in tuple(self._windows.items()):
            while buckets and next(iter(buckets.values()))[-1] <= now - window:
                buckets.popitem(last=False)
                self._size -= 1
            if not buckets:
                del self._windows[window]

    def check(self, key: str, limit: int, window: int = 60) -> None:
        if min(limit, window) <= 0:
            raise ValueError("limit and window must be positive")
        with self._lock:
            now = time.monotonic()
            self._expire(now)
            buckets = self._windows.get(window)
            if buckets is None or key not in buckets:
                if self._size >= self._max_keys:
                    # Do not evict another client's active quota to admit new keys.
                    free_at = min(
                        next(iter(group.values()))[-1] + seconds
                        for seconds, group in self._windows.items()
                    )
                    raise _throttled(free_at - now)
                if buckets is None:
                    buckets = self._windows[window] = OrderedDict()
                buckets[key] = deque()
                self._size += 1
            queue = buckets[key]
            while queue and queue[0] <= now - window:
                queue.popleft()
            if len(queue) >= limit:
                raise _throttled(queue[-limit] + window - now)
            queue.append(now)
            buckets.move_to_end(key)
