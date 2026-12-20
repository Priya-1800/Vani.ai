"""Async shared rate limits for public paid-AI routes; no provider call on denial."""
import asyncio
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import ipaddress
import logging
import os
import re
import threading
import time

from fastapi import HTTPException, Request

logger = logging.getLogger("vani.limits")

# All keys share a Redis Cluster hash slot. Check all limits before incrementing any.
SCRIPT = """
for i, key in ipairs(KEYS) do
  if tonumber(redis.call('GET', key) or '0') >= tonumber(ARGV[2*i-1]) then
    return math.max(1, redis.call('TTL', key))
  end
end
for i, key in ipairs(KEYS) do
  local count = redis.call('INCR', key)
  if count == 1 then redis.call('EXPIRE', key, tonumber(ARGV[2*i])) end
end
return 0
"""


def positive(name, default):
    try:
        value = int(os.getenv(name, str(default)))
        if not 1 <= value <= 100_000:
            raise ValueError
        return value
    except (TypeError, ValueError):
        logger.warning("invalid_rate_limit_setting name=%s using_default=%s", name, default)
        return default


def client_ip(request):
    # Never trust caller-supplied forwarding headers on a direct/local deployment.
    # Vercel overwrites this header at its own ingress.
    raw = (request.headers.get("x-vercel-forwarded-for", "") if os.getenv("VERCEL") == "1"
           else request.client.host if request.client else "")
    try:
        address = ipaddress.ip_address(raw.strip())
        if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
            address = address.ipv4_mapped
        return address.compressed
    except ValueError:
        raise HTTPException(503, "AI request identity could not be verified.") from None


@dataclass(frozen=True)
class Settings:
    summary_minute: int = 5
    summary_day: int = 30
    ask_minute: int = 20
    ask_day: int = 100
    global_day: int = 200
    upload_hour: int = 5
    start_hour: int = 3
    transcription_day: int = 10
    poll_minute: int = 60

    @classmethod
    def from_env(cls):
        return cls(*(positive(name, default) for name, default in (
            ("SUMMARY_RATE_PER_MINUTE", 5), ("SUMMARY_RATE_PER_DAY", 30),
            ("ASK_RATE_PER_MINUTE", 20), ("ASK_RATE_PER_DAY", 100),
            ("AI_GLOBAL_RATE_PER_DAY", 200),
            ("TRANSCRIBE_UPLOADS_PER_HOUR", 5), ("TRANSCRIBE_STARTS_PER_HOUR", 3),
            ("TRANSCRIBE_STARTS_PER_DAY", 10), ("TRANSCRIBE_POLLS_PER_MINUTE", 60),
        )))


class Limiter:
    def __init__(self, settings=None, redis_client=None):
        self.settings = settings or Settings.from_env()
        self._redis = redis_client
        self._memory = {}
        self._lock = threading.Lock()
        self._next_cleanup = 0
        self._mode = os.getenv("RATE_LIMIT_BACKEND", "auto").strip().lower()
        self._url = (os.getenv("RATE_LIMIT_REDIS_URL") or os.getenv("REDIS_URL")
                     or os.getenv("KV_URL") or "")
        self._vercel = os.getenv("VERCEL") == "1"
        self._namespace = os.getenv("RATE_LIMIT_NAMESPACE", "vani-ai").strip()
        if self._mode not in {"auto", "redis", "memory"}:
            raise ValueError("Invalid rate-limit backend")
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", self._namespace):
            raise ValueError("Invalid rate-limit namespace")

    def _buckets(self, route, identity, now):
        minute, day = ((self.settings.summary_minute, self.settings.summary_day)
                       if route == "/generate_summary"
                       else (self.settings.ask_minute, self.settings.ask_day))
        # Pseudonymous, short-lived counters. No IP or transcript is logged.
        digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
        prefix = "{" + self._namespace + "}:"
        if route.startswith("/transcribe/"):
            if route == "/transcribe/upload":
                kind, maximum, window = "upload", self.settings.upload_hour, 3600
            elif route == "/transcribe/start":
                kind, maximum, window = "start", self.settings.start_hour, 3600
            else:
                kind, maximum, window = "poll", self.settings.poll_minute, 60
            buckets = [(prefix + kind + ":" + digest + ":" + str(now // window),
                        maximum, window + 1 - now % window)]
            if kind != "poll":
                cap = self.settings.transcription_day * (2 if kind == "upload" else 1)
                buckets.append((prefix + "batch-" + kind + ":day:" + str(now // 86400),
                                cap, 86401 - now % 86400))
            return buckets
        route_id = "summary" if route == "/generate_summary" else "ask"
        return [
            (prefix + route_id + ":" + digest + ":60:" + str(now // 60), minute, 61 - now % 60),
            (prefix + route_id + ":" + digest + ":day:" + str(now // 86400), day, 86401 - now % 86400),
            (prefix + "global:day:" + str(now // 86400), self.settings.global_day, 86401 - now % 86400),
        ]

    def _memory_check(self, buckets, now):
        with self._lock:
            if now >= self._next_cleanup:
                self._memory = {key: value for key, value in self._memory.items() if value[1] > now}
                self._next_cleanup = now + 60
            for key, maximum, ttl in buckets:
                count, expires = self._memory.get(key, (0, now + ttl))
                if expires > now and count >= maximum:
                    return max(1, expires - now)
            if len(self._memory) + len(buckets) > 8192:
                raise RuntimeError("Rate-limit counter capacity reached")
            for key, _, ttl in buckets:
                count, expires = self._memory.get(key, (0, now + ttl))
                self._memory[key] = (count + 1 if expires > now else 1, now + ttl)
        return 0

    async def check(self, route, identity):
        buckets = self._buckets(route, identity, int(time.time()))
        use_redis = self._redis is not None or self._mode == "redis" or bool(self._url)
        # Memory counters cannot protect multiple Vercel instances. Fail closed.
        if self._vercel and (not use_redis or self._mode == "memory"):
            raise RuntimeError("Shared Redis rate limits are required on Vercel")
        if self._mode == "memory" and not self._vercel:
            use_redis = False
        if use_redis:
            if self._redis is None:
                if not self._url:
                    raise RuntimeError("Redis rate-limit configuration is missing")
                from redis.asyncio import Redis
                from redis.backoff import NoBackoff
                from redis.asyncio.retry import Retry
                self._redis = Redis.from_url(
                    self._url, decode_responses=True, socket_connect_timeout=1,
                    socket_timeout=1, retry=Retry(NoBackoff(), 0),
                )
            arguments = [item for _, maximum, ttl in buckets for item in (maximum, ttl)]
            retry_after = await asyncio.wait_for(
                self._redis.eval(SCRIPT, len(buckets), *(key for key, _, _ in buckets), *arguments), 1.5
            )
        else:
            retry_after = self._memory_check(buckets, int(time.time()))
        if int(retry_after) > 0:
            raise HTTPException(
                429, "Too many AI requests. Please try again later.",
                headers={"Retry-After": str(int(retry_after)), "Cache-Control": "no-store"},
            )

    async def close(self):
        if self._redis is not None:
            await self._redis.aclose()


@lru_cache(maxsize=1)
def service():
    return Limiter()


async def enforce(request: Request):
    try:
        await service().check(request.url.path, client_ip(request))
    except (HTTPException, asyncio.CancelledError):
        raise
    except Exception as exc:
        logger.warning("ai_rate_limit_unavailable error_type=%s", type(exc).__name__)
        message = ("Transcription requests" if request.url.path.startswith("/transcribe/") else "AI requests")
        raise HTTPException(
            503, message + " are temporarily unavailable. Please try again shortly.",
            headers={"Cache-Control": "no-store"},
        ) from None
