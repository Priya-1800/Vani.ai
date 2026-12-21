"""Bedrock/Gemini provider tests. All AWS calls use stubs or fake clients."""
import asyncio
import os
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import boto3
from botocore.stub import Stubber
import httpx

from app import ai, main, summarizer


def aws_response(*texts, stop_reason="end_turn"):
    return {
        "output": {"message": {"role": "assistant", "content": [{"text": text} for text in texts]}},
        "stopReason": stop_reason,
        "usage": {"inputTokens": 50, "outputTokens": 10, "totalTokens": 60},
        "metrics": {"latencyMs": 2},
    }


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        guard = patch.object(main.rate_limit, "enforce", new_callable=AsyncMock)
        guard.start()
        self.addCleanup(guard.stop)
        env = patch.dict(os.environ, {
            "USE_BEDROCK": "true", "AWS_REGION": "ap-south-1",
            "AWS_DEFAULT_REGION": "", "BEDROCK_MODEL_ID": "apac.amazon.nova-lite-v1:0",
        })
        env.start()
        self.addCleanup(env.stop)
        timeout = patch.object(ai, "SUMMARY_TIMEOUT_S", 1.0)
        timeout.start()
        self.addCleanup(timeout.stop)
        summarizer._bedrock_provider.cache_clear()
        self.addCleanup(summarizer._bedrock_provider.cache_clear)

    async def asyncSetUp(self):
        self.client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main.app), base_url="http://test"
        )
        self.addAsyncCleanup(self.client.aclose)

    def provider(self, timeout=0.5):
        provider = summarizer.BedrockProvider(summarizer.BedrockSettings(
            region="ap-south-1", model_id="apac.amazon.nova-lite-v1:0",
            timeout_s=timeout, max_output_tokens=768,
        ))
        self.addCleanup(provider.close)
        return provider

    def stubbed_provider(self):
        provider = self.provider()
        # Fake test credentials prevent metadata/credential discovery. Stubber
        # intercepts every request; these values cannot authorize an AWS call.
        client = boto3.client(
            "bedrock-runtime", region_name="ap-south-1",
            aws_access_key_id="testing", aws_secret_access_key="testing",
        )
        provider._client = client
        stubber = Stubber(client)
        stubber.activate()
        self.addCleanup(stubber.deactivate)
        return provider, stubber

    def expected(self, transcript):
        return {
            "modelId": "apac.amazon.nova-lite-v1:0",
            "messages": [{"role": "user", "content": [{
                "text": ai.SUMMARY_PROMPT.format(transcript=transcript),
            }]}],
            "inferenceConfig": {"maxTokens": 768},
        }

    async def test_disabled_flag_never_initializes_aws(self):
        with patch.dict(os.environ, {"USE_BEDROCK": "false"}), \
                patch.object(summarizer, "_bedrock_provider", side_effect=AssertionError("AWS must stay idle")), \
                patch.object(summarizer.GeminiProvider, "summarize", AsyncMock(return_value="Gemini summary")):
            response = await self.client.post("/generate_summary", json={"full_text": "Meeting notes."})
        self.assertEqual(response.json(), {"summary": "Gemini summary", "source": "gemini"})

    async def test_invalid_flag_fails_closed(self):
        with patch.dict(os.environ, {"USE_BEDROCK": "yes"}), \
                patch.object(summarizer, "_bedrock_provider") as aws, \
                patch.object(summarizer.GeminiProvider, "summarize", AsyncMock(return_value="Gemini summary")):
            result = await summarizer.summarize("Meeting notes.")
        self.assertEqual(result[1], "gemini")
        aws.assert_not_called()

    async def test_missing_model_configuration_uses_gemini(self):
        with patch.dict(os.environ, {"BEDROCK_MODEL_ID": ""}), \
                patch.object(summarizer.GeminiProvider, "summarize", AsyncMock(return_value="Gemini summary")), \
                self.assertLogs("vani.summarizer", "WARNING") as logs:
            result = await summarizer.summarize("Meeting notes.")
        self.assertEqual(result, ("Gemini summary", "gemini"))
        self.assertIn("missing_bedrock_model_id", "\n".join(logs.output))

    async def test_missing_region_uses_gemini(self):
        with patch.dict(os.environ, {"AWS_REGION": "", "AWS_DEFAULT_REGION": ""}), \
                patch.object(summarizer.GeminiProvider, "summarize", AsyncMock(return_value="Gemini summary")):
            result = await summarizer.summarize("Meeting notes.")
        self.assertEqual(result[1], "gemini")

    async def test_converse_request_and_success_json_with_aws_stubber(self):
        provider, stubber = self.stubbed_provider()
        transcript = "Priya will prepare the notes."
        stubber.add_response("converse", aws_response("Executive Summary:", "Action Items: prepare notes"),
                             self.expected(transcript))
        with patch.object(summarizer, "_bedrock_provider", return_value=provider), \
                patch.object(summarizer.GeminiProvider, "summarize", new_callable=AsyncMock) as gemini, \
                self.assertLogs("vani.summarizer", "INFO") as logs:
            response = await self.client.post("/generate_summary", json={"full_text": transcript})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {
            "summary": "Executive Summary:\nAction Items: prepare notes", "source": "bedrock",
        })
        gemini.assert_not_awaited()
        stubber.assert_no_pending_responses()
        self.assertIn("provider=bedrock", "\n".join(logs.output))
        self.assertNotIn(transcript, "\n".join(logs.output))

    async def test_aws_access_denied_falls_back_without_exposing_provider_message(self):
        provider, stubber = self.stubbed_provider()
        transcript = "PRIVATE meeting transcript."
        stubber.add_client_error(
            "converse", service_error_code="AccessDeniedException",
            service_message="SECRET provider payload", http_status_code=403,
            expected_params=self.expected(transcript),
        )
        with patch.object(summarizer, "_bedrock_provider", return_value=provider), \
                patch.object(summarizer.GeminiProvider, "summarize", AsyncMock(return_value="Gemini summary")) as gemini, \
                self.assertLogs("vani.summarizer", "WARNING") as logs:
            response = await self.client.post("/generate_summary", json={"full_text": transcript})
        self.assertEqual(response.json(), {"summary": "Gemini summary", "source": "gemini"})
        gemini.assert_awaited_once_with(transcript)
        stubber.assert_no_pending_responses()
        output = "\n".join(logs.output) + response.text
        self.assertIn("AccessDeniedException", output)
        self.assertNotIn("SECRET", output)
        self.assertNotIn("PRIVATE", output)

    async def test_bedrock_timeout_still_attempts_gemini(self):
        async def slow(_transcript):
            await asyncio.Event().wait()

        provider = SimpleNamespace(
            name="bedrock", settings=SimpleNamespace(timeout_s=0.01),
            summarize=AsyncMock(side_effect=slow),
        )
        with patch.object(summarizer, "_bedrock_provider", return_value=provider), \
                patch.object(summarizer.GeminiProvider, "summarize", AsyncMock(return_value="Gemini summary")) as gemini:
            result = await summarizer.summarize("Meeting notes.")
        self.assertEqual(result, ("Gemini summary", "gemini"))
        gemini.assert_awaited_once()

    async def test_bedrock_cannot_consume_gemini_reserved_budget(self):
        async def slow(_transcript):
            await asyncio.Event().wait()

        provider = SimpleNamespace(
            name="bedrock", settings=SimpleNamespace(timeout_s=20),
            summarize=AsyncMock(side_effect=slow),
        )
        started = time.perf_counter()
        with patch.object(ai, "SUMMARY_TIMEOUT_S", 0.1), \
                patch.object(summarizer, "_bedrock_provider", return_value=provider), \
                patch.object(summarizer.GeminiProvider, "summarize", AsyncMock(return_value="Gemini summary")):
            result = await summarizer.summarize("Meeting notes.")
        self.assertEqual(result, ("Gemini summary", "gemini"))
        self.assertLess(time.perf_counter() - started, 0.5)

    async def test_both_providers_fail_preserves_extractive_fallback(self):
        provider = SimpleNamespace(
            name="bedrock", settings=SimpleNamespace(timeout_s=0.1),
            summarize=AsyncMock(side_effect=RuntimeError("SECRET bedrock error")),
        )
        with patch.object(summarizer, "_bedrock_provider", return_value=provider), \
                patch.object(summarizer.GeminiProvider, "summarize", AsyncMock(side_effect=RuntimeError("SECRET Gemini error"))), \
                self.assertLogs("vani.summarizer", "INFO") as logs:
            response = await self.client.post("/generate_summary", json={"full_text": "Priya will write the notes."})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()), {"summary", "source"})
        self.assertEqual(response.json()["source"], "fallback")
        self.assertIn("Action Items:", response.json()["summary"])
        self.assertNotIn("SECRET", "\n".join(logs.output) + response.text)

    async def test_empty_or_truncated_bedrock_output_uses_gemini(self):
        for response in (aws_response("   "), aws_response("Partial", stop_reason="max_tokens")):
            with self.subTest(response=response):
                provider, stubber = self.stubbed_provider()
                stubber.add_response("converse", response, self.expected("Meeting notes."))
                with patch.object(summarizer, "_bedrock_provider", return_value=provider), \
                        patch.object(summarizer.GeminiProvider, "summarize", AsyncMock(return_value="Gemini summary")):
                    result = await summarizer.summarize("Meeting notes.")
                self.assertEqual(result, ("Gemini summary", "gemini"))
                stubber.assert_no_pending_responses()

    async def test_request_cancellation_does_not_switch_providers(self):
        started = asyncio.Event()

        async def slow(_transcript):
            started.set()
            await asyncio.Event().wait()

        provider = SimpleNamespace(
            name="bedrock", settings=SimpleNamespace(timeout_s=1),
            summarize=AsyncMock(side_effect=slow),
        )
        with patch.object(summarizer, "_bedrock_provider", return_value=provider), \
                patch.object(summarizer.GeminiProvider, "summarize", new_callable=AsyncMock) as gemini, \
                patch.object(ai, "fallback_summary") as fallback:
            task = asyncio.create_task(summarizer.summarize("Meeting notes."))
            await asyncio.wait_for(started.wait(), 0.5)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            gemini.assert_not_awaited()
            fallback.assert_not_called()

    async def test_sdk_client_uses_region_and_disables_hidden_retries(self):
        provider = self.provider()
        fake = Mock()
        fake.converse.return_value = aws_response("Bedrock summary")
        with patch("boto3.client", return_value=fake) as create:
            result = await provider.summarize("Meeting notes.")
        self.assertEqual(result, "Bedrock summary")
        create.assert_called_once()
        self.assertEqual(create.call_args.args, ("bedrock-runtime",))
        self.assertEqual(create.call_args.kwargs["region_name"], "ap-south-1")
        self.assertEqual(create.call_args.kwargs["config"].retries["total_max_attempts"], 1)

    async def test_timed_out_threads_remain_bounded_and_late_failures_are_consumed(self):
        provider = self.provider(timeout=0.02)
        release = threading.Event()
        both_done = threading.Event()
        lock = threading.Lock()
        completed = 0
        count = 0

        def blocking(**_kwargs):
            nonlocal count, completed
            with lock:
                count += 1
                current = count
            if current <= 2:
                try:
                    release.wait(timeout=1)
                    raise RuntimeError("SECRET late failure")
                finally:
                    with lock:
                        completed += 1
                        if completed == 2:
                            both_done.set()
            return aws_response("Recovered capacity")

        provider._client = SimpleNamespace(converse=blocking)
        unexpected = []
        loop = asyncio.get_running_loop()
        old_handler = loop.get_exception_handler()
        loop.set_exception_handler(lambda _loop, context: unexpected.append(context))
        try:
            results = await asyncio.gather(
                provider.summarize("First"), provider.summarize("Second"), return_exceptions=True
            )
            self.assertTrue(all(isinstance(result, TimeoutError) for result in results))
            with self.assertRaises(summarizer.BedrockBusyError):
                await provider.summarize("Third")
            self.assertEqual(count, 2)
            release.set()
            deadline = loop.time() + 0.5
            while not both_done.is_set() and loop.time() < deadline:
                await asyncio.sleep(0.005)
            self.assertTrue(both_done.is_set())
            await asyncio.sleep(0.01)
            self.assertEqual(await provider.summarize("Fourth"), "Recovered capacity")
            self.assertEqual(unexpected, [])
        finally:
            release.set()
            loop.set_exception_handler(old_handler)

    async def test_blocking_boto3_call_does_not_block_audience_captions(self):
        provider = self.provider(timeout=0.8)
        entered, release = threading.Event(), threading.Event()
        incoming, outgoing = asyncio.Queue(), asyncio.Queue()

        def blocking(**_kwargs):
            entered.set()
            release.wait(timeout=1)
            return aws_response("Bedrock summary")

        provider._client = SimpleNamespace(converse=blocking)
        scope = {
            "type": "websocket", "asgi": {"version": "3.0"},
            "scheme": "ws", "path": "/ws/audience/phase2-test", "raw_path": b"/ws/audience/phase2-test",
            "root_path": "", "query_string": b"", "headers": [], "subprotocols": [],
            "client": ("test", 123), "server": ("test", 80),
        }
        with patch.object(summarizer, "_bedrock_provider", return_value=provider), \
                patch.object(main.manager, "_client", return_value=None):
            summary = asyncio.create_task(self.client.post("/generate_summary", json={"full_text": "Meeting notes."}))
            websocket = asyncio.create_task(main.app(scope, incoming.get, outgoing.put))
            try:
                deadline = asyncio.get_running_loop().time() + 0.5
                while not entered.is_set() and asyncio.get_running_loop().time() < deadline:
                    await asyncio.sleep(0.005)
                self.assertTrue(entered.is_set())
                incoming.put_nowait({"type": "websocket.connect"})
                self.assertEqual((await asyncio.wait_for(outgoing.get(), 0.5))["type"], "websocket.accept")
                await main.manager.broadcast("phase2-test", "live caption")
                self.assertEqual(await asyncio.wait_for(outgoing.get(), 0.5), {
                    "type": "websocket.send", "text": "live caption",
                })
                self.assertFalse(summary.done())
            finally:
                release.set()
                incoming.put_nowait({"type": "websocket.disconnect", "code": 1000})
                await asyncio.wait_for(websocket, 0.5)
                response = await asyncio.wait_for(summary, 0.5)
        self.assertEqual(response.json()["source"], "bedrock")


if __name__ == "__main__":
    unittest.main()
