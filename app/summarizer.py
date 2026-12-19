"""Optional summary providers; AWS stays completely idle unless explicitly enabled."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
import logging
import os
import threading
import time
from typing import Protocol

if __package__:
    from . import ai
else:  # Vercel's flat-module entry point
    import ai

logger = logging.getLogger("vani.summarizer")
logger.setLevel(logging.INFO)


class SummaryProvider(Protocol):
    name: str

    async def summarize(self, transcript: str) -> str:
        """Return plain summary text, or raise so another provider can be tried."""
        ...


class ProviderResponseError(RuntimeError):
    """A provider returned empty, filtered or truncated text."""


class BedrockConfigurationError(RuntimeError):
    def __init__(self, reason: str):
        self.reason = reason
        super().__init__(reason)


class BedrockBusyError(RuntimeError):
    """The bounded worker pool is full; use Gemini instead of queuing more work."""


@dataclass(frozen=True)
class BedrockSettings:
    region: str
    model_id: str
    timeout_s: float = 6.0
    max_output_tokens: int = 768

    @classmethod
    def from_env(cls):
        region = os.getenv("AWS_REGION", "").strip() or os.getenv("AWS_DEFAULT_REGION", "").strip()
        model = os.getenv("BEDROCK_MODEL_ID", "").strip()
        if not region:
            raise BedrockConfigurationError("missing_aws_region")
        if not model:
            raise BedrockConfigurationError("missing_bedrock_model_id")
        return cls(
            region=region,
            model_id=model,
            timeout_s=ai._setting("BEDROCK_TIMEOUT_S", 6.0, 0.1, 20.0),
            max_output_tokens=ai._setting("BEDROCK_MAX_OUTPUT_TOKENS", 768, 64, 2048, int),
        )


class GeminiProvider:
    name = "gemini"

    async def summarize(self, transcript: str) -> str:
        # Reuse Phase 1's async client, model refresh, retries and attempt limits.
        return await ai._summary_gemini(ai.SUMMARY_PROMPT.format(transcript=transcript))


class BedrockProvider:
    name = "bedrock"
    MAX_INFLIGHT = 2  # per process; a timed-out thread still occupies its slot

    def __init__(self, settings: BedrockSettings):
        self.settings = settings
        self._executor = ThreadPoolExecutor(
            max_workers=self.MAX_INFLIGHT, thread_name_prefix="vani-bedrock"
        )
        self._slots = threading.BoundedSemaphore(self.MAX_INFLIGHT)
        self._client_lock = threading.Lock()
        self._client = None

    def _get_client(self):
        # SDK import and credential discovery can perform blocking work.
        # Both happen inside the worker, never on the caption event loop.
        with self._client_lock:
            if self._client is None:
                import boto3
                from botocore.config import Config

                self._client = boto3.client(
                    "bedrock-runtime",
                    region_name=self.settings.region,
                    config=Config(
                        connect_timeout=min(2.0, self.settings.timeout_s),
                        read_timeout=min(5.0, self.settings.timeout_s),
                        retries={"total_max_attempts": 1, "mode": "standard"},
                        max_pool_connections=self.MAX_INFLIGHT,
                    ),
                )
        return self._client

    def _invoke(self, transcript: str) -> str:
        try:
            result = self._get_client().converse(
                modelId=self.settings.model_id,
                messages=[{
                    "role": "user",
                    "content": [{"text": ai.SUMMARY_PROMPT.format(transcript=transcript)}],
                }],
                inferenceConfig={"maxTokens": self.settings.max_output_tokens},
            )
            if result.get("stopReason") in {"max_tokens", "guardrail_intervened", "content_filtered"}:
                raise ProviderResponseError("Bedrock did not return a complete summary")
            blocks = result.get("output", {}).get("message", {}).get("content", [])
            text = "\n".join(
                block["text"] for block in blocks
                if isinstance(block, dict) and isinstance(block.get("text"), str)
            ).strip()
            if not text:
                raise ProviderResponseError("Bedrock returned no summary text")
            return text
        finally:
            # Release only when blocking work actually stops, not on async timeout.
            self._slots.release()

    @staticmethod
    def _consume_completion(future):
        # A late failure after timeout must not produce an unhandled-future warning.
        if not future.cancelled():
            future.exception()

    async def summarize(self, transcript: str) -> str:
        if not self._slots.acquire(blocking=False):
            raise BedrockBusyError("Bedrock workers are busy")
        try:
            future = asyncio.get_running_loop().run_in_executor(
                self._executor, self._invoke, transcript
            )
        except BaseException:
            self._slots.release()
            raise
        future.add_done_callback(self._consume_completion)
        # Cancellation/timeout cannot stop boto3's running thread. Shielding keeps
        # its completion observable while the reserved slot remains occupied.
        return await asyncio.wait_for(asyncio.shield(future), self.settings.timeout_s)

    def close(self):
        """Nonblocking shutdown; existing calls retain their slots until finished."""
        self._executor.shutdown(wait=False)


@lru_cache(maxsize=1)
def _bedrock_provider() -> BedrockProvider:
    # No client, credential lookup or thread is created while USE_BEDROCK=false.
    return BedrockProvider(BedrockSettings.from_env())


def _bedrock_enabled() -> bool:
    value = os.getenv("USE_BEDROCK", "false").strip().lower()
    if value not in {"true", "false", ""}:
        logger.warning("invalid_feature_flag name=USE_BEDROCK treating_as=false")
    return value == "true"


def _failure_reason(exc) -> str:
    if isinstance(exc, BedrockConfigurationError):
        return exc.reason
    # Log known AWS error codes, never raw provider messages or response payloads.
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        error = response.get("Error")
        code = error.get("Code") if isinstance(error, dict) else None
        if code in {
            "AccessDeniedException", "ValidationException", "ThrottlingException",
            "ServiceUnavailableException", "InternalServerException",
            "ModelTimeoutException", "ModelNotReadyException",
            "ExpiredTokenException", "UnrecognizedClientException",
        }:
            return code
    return type(exc).__name__


async def _use(provider: SummaryProvider, transcript: str) -> str:
    started = time.perf_counter()
    try:
        text = await provider.summarize(transcript)
        if not isinstance(text, str) or not text.strip():
            raise ProviderResponseError("Provider returned no summary text")
        logger.info(
            "summary_provider_completed provider=%s latency_ms=%d",
            provider.name, int((time.perf_counter() - started) * 1000),
        )
        return text.strip()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning(
            "summary_provider_failed provider=%s reason=%s latency_ms=%d",
            provider.name, _failure_reason(exc), int((time.perf_counter() - started) * 1000),
        )
        raise


async def summarize(transcript: str) -> tuple[str, str]:
    """Keep the endpoint's (text, source) contract and existing extractive fallback."""
    try:
        # Shared budget includes Bedrock plus Gemini's retries/backoff.
        async with asyncio.timeout(ai.SUMMARY_TIMEOUT_S):
            if _bedrock_enabled():
                try:
                    provider = _bedrock_provider()
                    # Reserve at least half the original budget for Gemini.
                    budget = min(provider.settings.timeout_s, ai.SUMMARY_TIMEOUT_S / 2)
                    async with asyncio.timeout(budget):
                        return await _use(provider, transcript), provider.name
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.warning(
                        "summary_switch from=bedrock to=gemini reason=%s", _failure_reason(exc)
                    )
            try:
                provider = GeminiProvider()
                return await _use(provider, transcript), provider.name
            except asyncio.CancelledError:
                raise
            except Exception:
                pass  # provider failure was logged safely by _use()
    except TimeoutError:
        logger.warning("summary_budget_exhausted action=extractive_fallback")
    logger.info("summary_provider_completed provider=extractive source=fallback")
    return ai.fallback_summary(transcript), "fallback"
