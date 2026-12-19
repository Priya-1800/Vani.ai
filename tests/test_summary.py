"""Network-free Phase 1 regressions. Run: python -m unittest discover -s tests -v."""
import asyncio
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, call, patch

import httpx
from google.genai import errors as genai_errors

from app import ai, main


def api_error(code, message="private provider response"):
    error_type = genai_errors.ServerError if code >= 500 else genai_errors.ClientError
    return error_type(code, {"error": {"code": code, "message": message}})


class SummaryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        guard = patch.object(main.rate_limit, "enforce", new_callable=AsyncMock)
        guard.start()
        self.addCleanup(guard.stop)
        env = patch.dict(os.environ, {"USE_BEDROCK": "false"})
        env.start()
        self.addCleanup(env.stop)
        settings = patch.multiple(
            ai, _client=object(), _model_name="gemini-test-flash",
            SUMMARY_TIMEOUT_S=1.0, SUMMARY_ATTEMPT_TIMEOUT_S=0.2,
            SUMMARY_MAX_ATTEMPTS=2, SUMMARY_RETRY_BASE_S=0.001,
        )
        settings.start()
        self.addCleanup(settings.stop)

    async def asyncSetUp(self):
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://test"
        )
        self.addAsyncCleanup(self.client.aclose)

    async def test_async_sdk_and_existing_success_shape(self):
        class Models:
            def __aiter__(self):
                self.items = iter([SimpleNamespace(
                    name="models/gemini-2.5-flash", supported_actions=["generateContent"]
                )])
                return self

            async def __anext__(self):
                try:
                    return next(self.items)
                except StopIteration:
                    raise StopAsyncIteration

        models = SimpleNamespace(
            list=AsyncMock(return_value=Models()),
            generate_content=AsyncMock(return_value=SimpleNamespace(text="Meeting summary")),
        )
        client = SimpleNamespace(aio=SimpleNamespace(models=models))
        with patch.object(ai, "_client", client), patch.object(ai, "_model_name", None):
            response = await self.client.post("/generate_summary", json={"full_text": "A real transcript."})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"summary": "Meeting summary", "source": "gemini"})
        models.list.assert_awaited_once()
        models.generate_content.assert_awaited_once()

    async def test_invalid_transcripts_keep_standard_422_detail(self):
        invalid = [{}, {"full_text": ""}, {"full_text": " \t\n"},
                   {"full_text": "x" * 60001}, {"full_text": None}, {"full_text": 10}]
        with patch.object(ai, "summarize", new_callable=AsyncMock) as summarize:
            for body in invalid:
                with self.subTest(body_type=type(body.get("full_text")).__name__):
                    response = await self.client.post("/generate_summary", json=body)
                    self.assertEqual(response.status_code, 422)
                    self.assertIsInstance(response.json()["detail"], list)
            summarize.assert_not_awaited()

    async def test_60000_character_boundary_is_accepted(self):
        with patch.object(ai, "summarize", AsyncMock(return_value=("summary", "gemini"))):
            response = await self.client.post("/generate_summary", json={"full_text": "x" * 60000})
        self.assertEqual(response.status_code, 200)

    async def test_missing_key_returns_existing_fallback_without_attempt(self):
        with patch.object(ai, "_client", None), patch.object(ai, "_generate", new_callable=AsyncMock) as generate:
            response = await self.client.post("/generate_summary", json={"full_text": "Priya will write the notes."})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), {"summary", "source"})
        self.assertEqual(response.json()["source"], "fallback")
        generate.assert_not_awaited()

    async def test_transient_errors_retry_with_exponential_backoff(self):
        generate = AsyncMock(side_effect=[api_error(503), api_error(429), "recovered"])
        with patch.object(ai, "_generate", generate), patch.object(ai, "SUMMARY_MAX_ATTEMPTS", 3), \
                patch.object(ai, "SUMMARY_RETRY_BASE_S", 0.5), \
                patch.object(ai.asyncio, "sleep", new_callable=AsyncMock) as sleep:
            result = await ai.summarize("We reviewed the launch.")
        self.assertEqual(result, ("recovered", "gemini"))
        self.assertEqual(generate.await_count, 3)
        self.assertEqual(sleep.await_args_list, [call(0.5), call(1.0)])

    async def test_authentication_error_is_not_retried_or_exposed(self):
        generate = AsyncMock(side_effect=api_error(403, "SECRET provider text"))
        with patch.object(ai, "_generate", generate), self.assertLogs("vani.ai", "WARNING") as logs:
            response = await self.client.post("/generate_summary", json={"full_text": "Private meeting notes."})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["source"], "fallback")
        self.assertEqual(generate.await_count, 1)
        self.assertNotIn("SECRET", "\n".join(logs.output))
        self.assertNotIn("Private meeting notes", "\n".join(logs.output))

    async def test_retry_exhaustion_uses_existing_fallback(self):
        generate = AsyncMock(side_effect=api_error(503))
        with patch.object(ai, "_generate", generate):
            result = await ai.summarize("Priya will write the notes.")
        self.assertEqual(result[1], "fallback")
        self.assertEqual(generate.await_count, 2)

    async def test_empty_provider_text_is_retried(self):
        models = SimpleNamespace(generate_content=AsyncMock(side_effect=[
            SimpleNamespace(text="   "), SimpleNamespace(text="Recovered summary")
        ]))
        with patch.object(ai, "_client", SimpleNamespace(aio=SimpleNamespace(models=models))):
            result = await ai.summarize("We discussed the launch.")
        self.assertEqual(result, ("Recovered summary", "gemini"))
        self.assertEqual(models.generate_content.await_count, 2)

    async def test_missing_model_refresh_is_bounded(self):
        cached = []

        async def generate(_prompt):
            cached.append(ai._model_name)
            raise api_error(404)

        with patch.object(ai, "_generate", side_effect=generate), patch.object(ai, "SUMMARY_MAX_ATTEMPTS", 3):
            result = await ai.summarize("We discussed the launch.")
        self.assertEqual(result[1], "fallback")
        self.assertEqual(cached, ["gemini-test-flash", None])

    async def test_attempt_timeout_cancels_attempt_before_retry(self):
        calls = 0
        cancelled = asyncio.Event()

        async def generate(_prompt):
            nonlocal calls
            calls += 1
            if calls == 1:
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
            return "Recovered summary"

        with patch.object(ai, "_generate", side_effect=generate), \
                patch.object(ai, "SUMMARY_ATTEMPT_TIMEOUT_S", 0.01):
            result = await ai.summarize("We discussed the launch.")
        self.assertTrue(cancelled.is_set())
        self.assertEqual(result, ("Recovered summary", "gemini"))
        self.assertEqual(calls, 2)

    async def test_total_deadline_includes_backoff(self):
        generate = AsyncMock(side_effect=api_error(503))
        started = time.perf_counter()
        with patch.object(ai, "_generate", generate), patch.object(ai, "SUMMARY_TIMEOUT_S", 0.02), \
                patch.object(ai, "SUMMARY_RETRY_BASE_S", 1.0):
            result = await ai.summarize("We discussed the launch.")
        self.assertEqual(result[1], "fallback")
        self.assertEqual(generate.await_count, 1)
        self.assertLess(time.perf_counter() - started, 0.5)

    async def test_total_deadline_cancels_inflight_generation(self):
        cancelled = asyncio.Event()

        async def generate(_prompt):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        with patch.object(ai, "_generate", side_effect=generate) as generate_mock, \
                patch.object(ai, "SUMMARY_TIMEOUT_S", 0.01), \
                patch.object(ai, "SUMMARY_ATTEMPT_TIMEOUT_S", 0.2):
            result = await ai.summarize("We discussed the launch.")
        self.assertTrue(cancelled.is_set())
        self.assertEqual(result[1], "fallback")
        self.assertEqual(generate_mock.await_count, 1)

    async def test_cancellation_does_not_retry_or_create_fallback(self):
        started = asyncio.Event()

        async def generate(_prompt):
            started.set()
            await asyncio.Event().wait()

        with patch.object(ai, "_generate", side_effect=generate) as generate_mock, \
                patch.object(ai, "fallback_summary") as fallback:
            task = asyncio.create_task(ai.summarize("We discussed the launch."))
            await asyncio.wait_for(started.wait(), 0.5)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertEqual(generate_mock.await_count, 1)
            fallback.assert_not_called()

    async def test_summary_wait_does_not_block_audience_websocket(self):
        started, release = asyncio.Event(), asyncio.Event()
        incoming, outgoing = asyncio.Queue(), asyncio.Queue()

        async def generate(_prompt):
            started.set()
            await release.wait()
            return "Completed summary"

        scope = {
            "type": "websocket", "asgi": {"version": "3.0"},
            "scheme": "ws", "path": "/ws/audience/phase1-test", "raw_path": b"/ws/audience/phase1-test",
            "root_path": "", "query_string": b"", "headers": [], "subprotocols": [],
            "client": ("test", 123), "server": ("test", 80),
        }
        with patch.object(ai, "_generate", side_effect=generate), \
                patch.object(main.manager, "_client", return_value=None):
            summary = asyncio.create_task(self.client.post("/generate_summary", json={"full_text": "Meeting notes."}))
            websocket = asyncio.create_task(main.app(scope, incoming.get, outgoing.put))
            try:
                await asyncio.wait_for(started.wait(), 0.5)
                incoming.put_nowait({"type": "websocket.connect"})
                self.assertEqual((await asyncio.wait_for(outgoing.get(), 0.5))["type"], "websocket.accept")
                await main.manager.broadcast("phase1-test", "live caption")
                message = await asyncio.wait_for(outgoing.get(), 0.5)
                self.assertEqual(message, {"type": "websocket.send", "text": "live caption"})
                self.assertFalse(summary.done())
            finally:
                release.set()
                incoming.put_nowait({"type": "websocket.disconnect", "code": 1000})
                await asyncio.wait_for(websocket, 0.5)
                response = await asyncio.wait_for(summary, 0.5)
        self.assertEqual(response.json()["source"], "gemini")

    async def test_unexpected_error_uses_safe_standard_detail(self):
        with patch.object(ai, "summarize", AsyncMock(side_effect=RuntimeError("SECRET transcript"))), \
                self.assertLogs("vani.summary", "ERROR") as logs:
            response = await self.client.post("/generate_summary", json={"full_text": "Meeting notes."})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(set(response.json()), {"detail"})
        self.assertIsInstance(response.json()["detail"], str)
        self.assertNotIn("SECRET", response.text + "\n".join(logs.output))

    async def test_completion_logs_source_and_latency(self):
        with patch.object(ai, "summarize", AsyncMock(return_value=("summary", "gemini"))), \
                self.assertLogs("vani.summary", "INFO") as logs:
            await self.client.post("/generate_summary", json={"full_text": "PRIVATE NOTES"})
        output = "\n".join(logs.output)
        self.assertIn("source=gemini", output)
        self.assertIn("latency_ms=", output)
        self.assertNotIn("PRIVATE NOTES", output)


if __name__ == "__main__":
    unittest.main()
