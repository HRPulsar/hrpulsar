"""One constructor for every slowapi limiter in the app.

Limiters default to process-memory counters, which is wrong twice over on a
deployed instance: with ``UVICORN_WORKERS=2`` (times replicas) a "10/min"
login limit is really 10 per worker, and every deploy hands an attacker a
fresh budget. Counting in Redis makes the limit mean what it says, and
``in_memory_fallback_enabled`` keeps the auth surface serving if Redis
blinks instead of failing every request closed.

Every ``Limiter(...)`` goes through here so a new throttle cannot silently
go back to per-process counting (review M15).
"""

from collections.abc import Callable

from jwt import PyJWTError as JWTError
from slowapi import Limiter
from slowapi.util import get_remote_address
from starlette.requests import Request

from app.config import settings
from app.core.client_ip import client_ip
from app.core.security import decode_token


def make_limiter(key_func: Callable[[Request], str]) -> Limiter:
    """A ``Limiter`` counting in Redis, bucketed by endpoint.

    ``key_style="endpoint"`` is load-bearing: slowapi's default ("url")
    buckets by the full request path, so any route carrying an id or token
    in its path would get a fresh bucket per value and never throttle.
    """
    return Limiter(
        key_func=key_func,
        key_style="endpoint",
        storage_uri=settings.redis_url,
        in_memory_fallback_enabled=True,
    )


def user_rate_key(request: Request) -> str:
    """Per-user rate-limit key (falls back to remote address for anonymous calls).

    Result is memoized on `request.state` so we don't re-decode the JWT once
    `get_current_user` has already done it on the same request.
    """
    cached = getattr(request.state, "rate_limit_key", None)
    if cached is not None:
        return cached
    auth = request.headers.get("authorization") or request.headers.get("Authorization")
    if auth and auth.lower().startswith("bearer "):
        token = auth.split(" ", 1)[1].strip()
        try:
            payload = decode_token(token)
            user_id = payload.get("sub")
            if user_id:
                key = f"user:{user_id}"
                request.state.rate_limit_key = key
                return key
        except JWTError:
            pass
    # Trusted-proxy-aware source IP for anonymous callers (review P2-29).
    fallback = client_ip(request) or get_remote_address(request)
    request.state.rate_limit_key = fallback
    return fallback
