"""Parameterized fallback tests with actual botocore stubs; no AWS traffic."""
import asyncio
import logging
from unittest.mock import AsyncMock

import boto3
from botocore.stub import Stubber
import pytest

from app import ai, summarizer

TEXT = "Priya will review the design tomorrow."
MODEL = "apac.amazon.nova-lite-v1:0"


@pytest.fixture
def stubbed_bedrock(monkeypatch):
    monkeypatch.setenv("USE_BEDROCK", "true")
    monkeypatch.setattr(ai, "SUMMARY_TIMEOUT_S", 1.0)
    provider = summarizer.BedrockProvider(
        summarizer.BedrockSettings("ap-south-1", MODEL, timeout_s=0.5)
    )
    client = boto3.session.Session().client(
        "bedrock-runtime", region_name="ap-south-1",
        aws_access_key_id="testing", aws_secret_access_key="testing",
    )
    provider._client = client
    stub = Stubber(client)
    stub.activate()
    monkeypatch.setattr(summarizer, "_bedrock_provider", lambda: provider)
    try:
        yield stub
        stub.assert_no_pending_responses()
    finally:
        stub.deactivate()
        provider.close()
        client.close()


def expected():
    return {"modelId": MODEL, "messages": [{"role": "user", "content": [{
        "text": ai.SUMMARY_PROMPT.format(transcript=TEXT)
    }]}], "inferenceConfig": {"maxTokens": 768}}


@pytest.mark.parametrize("code,status", [
    ("AccessDeniedException", 403),
    ("ThrottlingException", 429),
    ("ServiceUnavailableException", 503),
    ("ModelTimeoutException", 408),
])
def test_aws_failures_switch_to_gemini_without_leaking_payload(
    code, status, stubbed_bedrock, monkeypatch, caplog
):
    stubbed_bedrock.add_client_error(
        "converse", service_error_code=code, service_message="AWS_PRIVATE_MESSAGE",
        http_status_code=status, expected_params=expected(),
    )
    gemini = AsyncMock(return_value="Gemini summary")
    monkeypatch.setattr(summarizer.GeminiProvider, "summarize", gemini)
    with caplog.at_level(logging.WARNING, logger="vani.summarizer"):
        assert asyncio.run(summarizer.summarize(TEXT)) == ("Gemini summary", "gemini")
    gemini.assert_awaited_once_with(TEXT)
    assert code in caplog.text
    assert "AWS_PRIVATE_MESSAGE" not in caplog.text
    assert TEXT not in caplog.text


@pytest.mark.parametrize("error", [TimeoutError("GEMINI_PRIVATE"), RuntimeError("GEMINI_PRIVATE")])
def test_exhausted_cloud_providers_keep_the_local_summary_contract(
    error, stubbed_bedrock, monkeypatch, caplog
):
    stubbed_bedrock.add_client_error(
        "converse", service_error_code="ServiceUnavailableException",
        service_message="AWS_PRIVATE_MESSAGE", http_status_code=503, expected_params=expected(),
    )
    monkeypatch.setattr(summarizer.GeminiProvider, "summarize", AsyncMock(side_effect=error))
    summary, source = asyncio.run(summarizer.summarize(TEXT))
    assert source == "fallback"
    assert summary == ai.fallback_summary(TEXT)
    assert "Executive Summary:" in summary and "Action Items:" in summary
    assert "PRIVATE" not in caplog.text
