"""Gemini helpers for the meeting summary and the audience Q&A bot.

Both features fall back to a simple text-only answer when Gemini is not
configured or the call fails, so the buttons always return something useful
and say which path produced it.
"""
import asyncio
import logging
import math
import os
import re
import time

import httpx

from google import genai
from google.genai import types
from google.genai import errors as genai_errors

logger = logging.getLogger("vani.ai")
logger.setLevel(logging.INFO)


def _setting(name, default, minimum, maximum, convert=float):
    """Invalid environment values must not disable deadlines or prevent startup."""
    try:
        value = convert(os.getenv(name, str(default)))
        if not math.isfinite(value) or not minimum <= value <= maximum:
            raise ValueError
        return value
    except (TypeError, ValueError, OverflowError):
        logger.warning("invalid_summary_setting name=%s using_default=%s", name, default)
        return default


SUMMARY_TIMEOUT_S = _setting("SUMMARY_TIMEOUT_S", 25.0, 0.1, 120.0)
SUMMARY_ATTEMPT_TIMEOUT_S = _setting("SUMMARY_ATTEMPT_TIMEOUT_S", 10.0, 0.1, 60.0)
SUMMARY_MAX_ATTEMPTS = _setting("SUMMARY_MAX_ATTEMPTS", 2, 1, 3, int)
SUMMARY_RETRY_BASE_S = _setting("SUMMARY_RETRY_BASE_S", 0.5, 0.0, 5.0)


class GeminiNotConfiguredError(RuntimeError):
    """Gemini cannot be called until its environment key is configured."""


class EmptyGenerationError(RuntimeError):
    """A successful provider response contained no usable text."""


GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
# Prefer a configured model; discover another available Flash model if needed.
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "").strip()
GEMINI_TIMEOUT_S = 25

_client = (
    genai.Client(
        api_key=GEMINI_API_KEY,
        # App-level summary retries are bounded; avoid multiplying them in the SDK.
        http_options=types.HttpOptions(
            timeout=60_000, retry_options=types.HttpRetryOptions(attempts=1)
        ),
    )
    if GEMINI_API_KEY else None
)
_model_name = None  # cached choice for this function instance
_STABLE_FLASH = re.compile(r"^gemini-(\d+(?:\.\d+)*)-flash$")

SUMMARY_PROMPT = """You are an AI assistant for a global engineering team.
Read the following meeting transcript and generate:
1. A short executive summary.
2. A bulleted list of Action Items.

Use plain text with "Executive Summary:" and "Action Items:" headings.

Transcript:
{transcript}
"""

ASK_PROMPT = """You answer questions from people watching a live talk.
Answer ONLY from the transcript below. If the answer is not in the transcript,
say that the speaker has not covered it yet. Keep the answer under 80 words.

Transcript:
{transcript}

Question: {question}
"""

ACTION_HINTS = re.compile(
    r"\b(will|need to|needs to|should|must|have to|has to|let's|lets|todo|to-do|action|follow up|deadline|by (monday|tuesday|wednesday|thursday|friday|tomorrow|next week))\b",
    re.IGNORECASE,
)
STOPWORDS = set(
    "a an the and or but if of to in on at for with by from is are was were be been it this that "
    "these those i you he she we they what who whom which when where why how do does did can could "
    "would should will shall may might about as into than then there here so not no yes your my our".split()
)


def choose_model(available, pinned=""):
    """Pick a model from the names this key can use for generateContent.

    The pinned GEMINI_MODEL wins if it's available; otherwise the highest-versioned
    stable flash model (no -lite/-preview/-image suffix); otherwise any flash model.
    """
    if pinned and pinned in available:
        return pinned
    stable = []
    for name in available:
        match = _STABLE_FLASH.match(name)
        if match:
            stable.append((tuple(int(x) for x in match.group(1).split(".")), name))
    if stable:
        return max(stable)[1]
    flash = sorted(n for n in available if n.startswith("gemini-") and "flash" in n)
    if flash:
        return flash[-1]
    raise RuntimeError("No Gemini text model is available for this API key")


async def _resolve_model():
    global _model_name
    if _model_name is None:
        available = []
        async for model in await _client.aio.models.list():
            if "generateContent" in (model.supported_actions or []):
                available.append(model.name.removeprefix("models/"))
        _model_name = choose_model(available, GEMINI_MODEL)
        if GEMINI_MODEL and _model_name != GEMINI_MODEL:
            logger.warning("preferred_gemini_model_unavailable using=%s", _model_name)
        logger.info("gemini_model_selected model=%s", _model_name)
    return _model_name


async def _generate(prompt: str) -> str:
    model = await _resolve_model()
    response = await _client.aio.models.generate_content(model=model, contents=prompt)
    text = (response.text or "").strip()
    if not text:
        raise EmptyGenerationError("Gemini returned an empty response")
    return text


async def _gemini(prompt: str) -> str:
    global _model_name
    if not _client:
        raise GeminiNotConfiguredError("GEMINI_API_KEY is not set")
    try:
        return await asyncio.wait_for(_generate(prompt), GEMINI_TIMEOUT_S)
    except genai_errors.ClientError as e:
        if getattr(e, "code", None) != 404:
            raise
        # The cached model was retired while this instance was running: pick again once.
        _model_name = None
        return await asyncio.wait_for(_generate(prompt), GEMINI_TIMEOUT_S)


def _status_code(exc):
    return exc.code if isinstance(exc, genai_errors.APIError) else None


def _retryable(exc):
    return isinstance(exc, (TimeoutError, httpx.TransportError, EmptyGenerationError)) or (
        _status_code(exc) in {408, 429, 500, 502, 503, 504}
    )


async def _summary_gemini(prompt: str) -> str:
    """One deadline covers model discovery, attempts and nonblocking backoff."""
    global _model_name
    if _client is None:
        raise GeminiNotConfiguredError("GEMINI_API_KEY is not set")
    refreshed_model = False
    async with asyncio.timeout(SUMMARY_TIMEOUT_S):
        for attempt in range(1, SUMMARY_MAX_ATTEMPTS + 1):
            started = time.perf_counter()
            try:
                return await asyncio.wait_for(
                    _generate(prompt), timeout=SUMMARY_ATTEMPT_TIMEOUT_S
                )
            except asyncio.CancelledError:
                # Propagate task cancellation instead of scheduling another paid call.
                raise
            except Exception as exc:
                refresh = _status_code(exc) == 404 and not refreshed_model
                if refresh:
                    _model_name = None
                    refreshed_model = True
                retry = attempt < SUMMARY_MAX_ATTEMPTS and (refresh or _retryable(exc))
                logger.warning(
                    "summary_attempt_failed provider=gemini attempt=%d status=%s "
                    "error_type=%s retry=%s latency_ms=%d",
                    attempt, _status_code(exc), type(exc).__name__, retry,
                    int((time.perf_counter() - started) * 1000),
                )
                if not retry:
                    raise
                delay = min(SUMMARY_RETRY_BASE_S * (2 ** (attempt - 1)), 5.0)
                await asyncio.sleep(delay)
    raise RuntimeError("Summary attempt limit exhausted")


def _sentences(text: str):
    parts = re.split(r"(?<=[.!?])\s+", text.strip())
    return [p.strip() for p in parts if len(p.strip().split()) >= 3]


def fallback_summary(transcript: str) -> str:
    sentences = _sentences(transcript) or [transcript.strip()]
    overview = " ".join(sentences[:3])
    actions = [s for s in sentences if ACTION_HINTS.search(s)][:6]
    lines = ["Executive Summary:", overview, "", "Action Items:"]
    lines += [f"• {a}" for a in actions] if actions else ["• No explicit action items were mentioned."]
    return "\n".join(lines)


def fallback_answer(transcript: str, question: str) -> str:
    words = {w for w in re.findall(r"[a-zA-Z0-9']+", question.lower()) if w not in STOPWORDS and len(w) > 2}
    if not words:
        return "Please ask a more specific question about the talk."
    scored = []
    for sentence in _sentences(transcript):
        overlap = len(words & set(re.findall(r"[a-zA-Z0-9']+", sentence.lower())))
        if overlap:
            scored.append((overlap, sentence))
    if not scored:
        return "The speaker hasn't covered that yet, as far as the transcript shows."
    scored.sort(key=lambda x: -x[0])
    return "From the transcript: " + " ".join(s for _, s in scored[:2])


async def summarize(transcript: str):
    """Preserve (summary_text, source), including the existing local fallback."""
    try:
        return await _summary_gemini(SUMMARY_PROMPT.format(transcript=transcript)), "gemini"
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        logger.warning(
            "summary_fallback provider=gemini status=%s error_type=%s",
            _status_code(exc), type(exc).__name__,
        )
        return fallback_summary(transcript), "fallback"


async def answer(transcript: str, question: str):
    """Returns (answer_text, source) where source is 'gemini' or 'fallback'."""
    try:
        return await _gemini(ASK_PROMPT.format(transcript=transcript, question=question)), "gemini"
    except Exception as exc:
        logger.warning(
            "answer_fallback provider=gemini status=%s error_type=%s",
            _status_code(exc), type(exc).__name__,
        )
        return fallback_answer(transcript, question), "fallback"
