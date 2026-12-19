"""Rate-limit, log-privacy and deployment regressions. AWS is never contacted."""
import asyncio
import contextlib
import io
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import AsyncMock, patch
from uuid import uuid4

from fastapi import HTTPException
from starlette.requests import Request
import httpx

from app import main, rate_limit


def request(ip="203.0.113.7", headers=()):
    return Request({"type": "http", "method": "POST", "path": "/generate_summary",
                    "headers": list(headers), "client": (ip, 123), "server": ("test", 80)})


class RateLimitTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        config = patch.dict(os.environ, {"VERCEL": "", "RATE_LIMIT_BACKEND": "memory",
                                         "RATE_LIMIT_REDIS_URL": "", "REDIS_URL": "", "KV_URL": ""})
        config.start()
        self.addCleanup(config.stop)

    async def test_per_ip_limits_retry_after_and_other_ips(self):
        limiter = rate_limit.Limiter(rate_limit.Settings(2, 20, 3, 30, 100))
        await limiter.check("/generate_summary", "203.0.113.1")
        await limiter.check("/generate_summary", "203.0.113.1")
        with self.assertRaises(HTTPException) as raised:
            await limiter.check("/generate_summary", "203.0.113.1")
        self.assertEqual(raised.exception.status_code, 429)
        self.assertGreater(int(raised.exception.headers["Retry-After"]), 0)
        await limiter.check("/generate_summary", "203.0.113.2")
        await limiter.check("/ask", "203.0.113.1")

    async def test_global_daily_limit_combines_routes_and_ips(self):
        limiter = rate_limit.Limiter(rate_limit.Settings(10, 20, 10, 20, 2))
        await limiter.check("/generate_summary", "203.0.113.1")
        await limiter.check("/ask", "203.0.113.2")
        with self.assertRaises(HTTPException) as raised:
            await limiter.check("/ask", "203.0.113.3")
        self.assertEqual(raised.exception.status_code, 429)

    async def test_daily_limit_survives_a_new_minute(self):
        limiter = rate_limit.Limiter(rate_limit.Settings(5, 1, 20, 10, 100))
        with patch.object(rate_limit.time, "time", return_value=86400):
            await limiter.check("/generate_summary", "203.0.113.1")
        with patch.object(rate_limit.time, "time", return_value=86500):
            with self.assertRaises(HTTPException):
                await limiter.check("/generate_summary", "203.0.113.1")
        with patch.object(rate_limit.time, "time", return_value=172800):
            await limiter.check("/generate_summary", "203.0.113.1")

    async def test_vercel_requires_shared_redis_even_if_memory_requested(self):
        with patch.dict(os.environ, {"VERCEL": "1"}):
            for mode in ("auto", "memory", "redis"):
                with patch.dict(os.environ, {"RATE_LIMIT_BACKEND": mode}):
                    with self.assertRaises(RuntimeError):
                        await rate_limit.Limiter().check("/ask", "203.0.113.1")

    async def test_forwarding_headers_are_trusted_only_at_vercel_ingress(self):
        req = request(headers=((b"x-forwarded-for", b"198.51.100.9"),
                               (b"x-vercel-forwarded-for", b"198.51.100.8")))
        self.assertEqual(rate_limit.client_ip(req), "203.0.113.7")
        with patch.dict(os.environ, {"VERCEL": "1"}):
            self.assertEqual(rate_limit.client_ip(req), "198.51.100.8")
            for header in (b"invalid", b"198.51.100.8, 198.51.100.9", b""):
                with self.assertRaises(HTTPException):
                    rate_limit.client_ip(request(headers=((b"x-vercel-forwarded-for", header),)))

    async def test_ip_keys_have_no_raw_ip_and_ipv6_normalizes(self):
        limiter = rate_limit.Limiter()
        buckets = limiter._buckets("/ask", "203.0.113.1", 1)
        self.assertNotIn("203.0.113.1", str(buckets))
        self.assertEqual(rate_limit.client_ip(request("::ffff:192.0.2.1")), "192.0.2.1")

    async def test_429_stops_both_provider_handlers_and_keeps_detail_shape(self):
        limiter = rate_limit.Limiter(rate_limit.Settings(1, 10, 1, 10, 100))
        api = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")
        self.addAsyncCleanup(api.aclose)
        with patch.object(rate_limit, "service", return_value=limiter), \
                patch.object(main.ai, "summarize", AsyncMock(return_value=("Summary", "gemini"))) as summary, \
                patch.object(main.ai, "answer", AsyncMock(return_value=("Answer", "gemini"))) as answer:
            for route, body in (("/generate_summary", {"full_text": "Notes"}),
                                ("/ask", {"question": "Who?", "transcript": "Notes"})):
                self.assertEqual((await api.post(route, json=body)).status_code, 200)
                result = await api.post(route, json=body)
                self.assertEqual(result.status_code, 429)
                self.assertIsInstance(result.json()["detail"], str)
                self.assertIn("retry-after", result.headers)
        summary.assert_awaited_once()
        answer.assert_awaited_once()

    async def test_redis_failure_is_fail_closed_and_redacted(self):
        limiter = rate_limit.Limiter(redis_client=type("Broken", (), {
            "eval": AsyncMock(side_effect=RuntimeError("SECRET redis credential"))
        })())
        limiter._mode = "redis"
        with patch.object(rate_limit, "service", return_value=limiter), \
                self.assertLogs("vani.limits", "WARNING") as logs:
            with self.assertRaises(HTTPException) as raised:
                await rate_limit.enforce(request())
        self.assertEqual(raised.exception.status_code, 503)
        self.assertNotIn("SECRET", str(raised.exception.detail) + str(logs.output))


    async def test_unavailable_guard_stops_both_paid_handlers(self):
        broken = type("BrokenLimiter", (), {"check": AsyncMock(side_effect=RuntimeError("Unavailable"))})()
        api = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")
        self.addAsyncCleanup(api.aclose)
        with patch.object(rate_limit, "service", return_value=broken), \
                patch.object(main.ai, "summarize", new_callable=AsyncMock) as summary, \
                patch.object(main.ai, "answer", new_callable=AsyncMock) as answer:
            for route, body in (("/generate_summary", {"full_text": "Notes"}),
                                ("/ask", {"question": "Who?", "transcript": "Notes"})):
                self.assertEqual((await api.post(route, json=body)).status_code, 503)
        summary.assert_not_awaited()
        answer.assert_not_awaited()

    async def test_contact_logs_neither_identity_nor_message_even_on_failure(self):
        api = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")
        self.addAsyncCleanup(api.aclose)
        body = {"name": "PRIVATE-NAME", "email": "private@example.test", "message": "PRIVATE-MESSAGE"}
        for effect in (False, RuntimeError("private@example.test PRIVATE-MESSAGE")):
            method = AsyncMock(side_effect=effect) if isinstance(effect, Exception) else AsyncMock(return_value=effect)
            output = io.StringIO()
            with patch.object(main.manager, "save_contact_message", method), \
                    contextlib.redirect_stdout(output), self.assertLogs("vani.contact", "INFO") as logs:
                result = await api.post("/contact", json=body)
            self.assertEqual(result.status_code, 503 if isinstance(effect, Exception) else 200)
            for value in body.values():
                self.assertNotIn(value, output.getvalue() + str(logs.output))

    async def test_shipped_script_never_interpolates_server_access_code(self):
        code = "test-only-unique-secret-" + "x" * 40
        api = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")
        self.addAsyncCleanup(api.aclose)
        with patch.dict(os.environ, {"SESSION_STORAGE_API_KEY": code}):
            script = await api.get("/static/js/session_storage.js")
        self.assertEqual(script.status_code, 200)
        self.assertNotIn(code, script.text)
        self.assertNotIn("SESSION_STORAGE_API_KEY", script.text)
        self.assertIn("input.value = ''", script.text)

    async def test_python_version_pin_and_timeout_alias(self):
        self.assertGreaterEqual(sys.version_info[:2], (3, 11))
        self.assertIs(asyncio.TimeoutError, TimeoutError)
        root = Path(__file__).resolve().parent.parent
        self.assertEqual((root / ".python-version").read_text().strip(), "3.12")


@unittest.skipUnless(os.getenv("TEST_RATE_LIMIT_REDIS_URL"), "CI supplies an isolated real Redis service")
class SharedRedisTests(unittest.IsolatedAsyncioTestCase):
    async def test_atomic_lua_limit_across_two_instances(self):
        namespace = "test-" + uuid4().hex
        with patch.dict(os.environ, {
            "RATE_LIMIT_NAMESPACE": namespace, "RATE_LIMIT_BACKEND": "redis",
            "RATE_LIMIT_REDIS_URL": os.environ["TEST_RATE_LIMIT_REDIS_URL"],
        }):
            limiters = [rate_limit.Limiter(rate_limit.Settings(100, 100, 100, 100, 4))
                        for _ in range(2)]
        for limiter in limiters:
            self.addAsyncCleanup(limiter.close)
        results = await asyncio.gather(*(
            limiters[i % 2].check("/ask" if i % 2 else "/generate_summary", f"192.0.2.{i+1}")
            for i in range(20)
        ), return_exceptions=True)
        self.assertEqual(sum(result is None for result in results), 4)
        rejected = [result for result in results if result is not None]
        self.assertEqual(len(rejected), 16)
        self.assertTrue(all(isinstance(exc, HTTPException) and exc.status_code == 429 for exc in rejected))
