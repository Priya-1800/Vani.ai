"""Explicit, access-code-protected snapshots in a private SSE-S3 bucket."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
import json
import logging
import math
import os
import re
import threading
import time
from typing import Literal
from uuid import UUID, uuid4

from pydantic import AwareDatetime, BaseModel, Field, field_validator

logger = logging.getLogger("vani.storage")
logger.setLevel(logging.INFO)


class StorageConfigurationError(RuntimeError):
    pass


class StorageBusyError(RuntimeError):
    pass


class SessionNotFoundError(RuntimeError):
    pass


def _number(name, default, minimum, maximum, convert=int):
    try:
        value = convert(os.getenv(name, str(default)))
        if not math.isfinite(value) or not minimum <= value <= maximum:
            raise ValueError
        return value
    except (TypeError, ValueError, OverflowError):
        logger.warning("invalid_storage_setting name=%s using_default=%s", name, default)
        return default


MAX_TRANSCRIPT_CHARS = _number("S3_MAX_TRANSCRIPT_CHARS", 500_000, 1000, 2_000_000)


class SessionPayload(BaseModel):
    full_text: str = Field(min_length=1, max_length=MAX_TRANSCRIPT_CHARS)
    summary: str = Field(default="", max_length=60_000)
    summary_source: Literal["gemini", "bedrock", "fallback"] | None = None
    local_session_id: str = Field(default="", max_length=128)
    room: str = Field(default="", max_length=40)
    language: str = Field(default="", max_length=80)
    host: str = Field(default="", max_length=120)
    started_at: AwareDatetime | None = None

    @field_validator("full_text")
    @classmethod
    def require_text(cls, value):
        if not value.strip():
            raise ValueError("Transcript must contain non-whitespace text.")
        return value


def flag_enabled():
    value = os.getenv("USE_S3", "false").strip().lower()
    if value not in {"true", "false", ""}:
        logger.warning("invalid_feature_flag name=USE_S3 treating_as=false")
    return value == "true"


def access_code():
    # This is an application access code, never an AWS credential.
    code = os.getenv("SESSION_STORAGE_API_KEY", "").strip()
    if len(code.encode("utf-8")) < 32:
        raise StorageConfigurationError("storage_access_code_missing_or_too_short")
    return code


@dataclass(frozen=True)
class S3Settings:
    bucket: str
    region: str
    owner: str
    url_ttl_s: int = 300
    timeout_s: float = 10.0

    @classmethod
    def from_env(cls):
        bucket = os.getenv("S3_BUCKET", "").strip()
        region = (os.getenv("S3_REGION", "").strip() or os.getenv("AWS_REGION", "").strip()
                  or os.getenv("AWS_DEFAULT_REGION", "").strip())
        owner = os.getenv("S3_EXPECTED_BUCKET_OWNER", "").strip()
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,61}[a-z0-9]", bucket):
            raise StorageConfigurationError("configure_a_dotless_s3_bucket_name")
        if not re.fullmatch(r"[a-z]{2}(?:-[a-z]+)+-\d", region):
            raise StorageConfigurationError("storage_region_missing_or_invalid")
        if not re.fullmatch(r"\d{12}", owner):
            raise StorageConfigurationError("configure_12_digit_expected_bucket_owner")
        return cls(bucket, region, owner,
                   _number("S3_PRESIGNED_URL_TTL_S", 300, 60, 900),
                   _number("S3_TIMEOUT_S", 10.0, 1.0, 30.0, float))


def configured():
    if not flag_enabled():
        return False
    try:
        access_code()
        S3Settings.from_env()
        return True
    except StorageConfigurationError:
        return False


def failure_reason(exc):
    known = {
        "configure_a_dotless_s3_bucket_name", "storage_region_missing_or_invalid",
        "configure_12_digit_expected_bucket_owner", "bucket_region_does_not_match_storage_region",
        "bucket_must_block_all_public_access", "bucket_must_disable_acls", "bucket_must_use_sse_s3",
        "storage_access_code_missing_or_too_short", "bucket_must_expire_sessions_after_7_days",
        "bucket_must_have_versioning_disabled",
    }
    if isinstance(exc, StorageConfigurationError) and str(exc) in known:
        return str(exc)
    response = getattr(exc, "response", None)
    error = response.get("Error", {}) if isinstance(response, dict) else {}
    code = error.get("Code")
    if code in {"AccessDenied", "NoSuchBucket", "InvalidAccessKeyId", "ExpiredToken", "SlowDown",
                "RequestTimeout", "NoSuchPublicAccessBlockConfiguration", "NoSuchLifecycleConfiguration",
                "ServerSideEncryptionConfigurationNotFoundError"}:
        return code
    return type(exc).__name__


def canonical_id(value):
    try:
        result = UUID(str(value))
        if result.version != 4:
            raise ValueError
        return str(result)
    except (ValueError, TypeError, AttributeError):
        raise ValueError("Invalid session ID") from None


class S3Storage:
    MAX_INFLIGHT = 2
    PRIVACY_CACHE_S = 60

    def __init__(self, settings):
        self.settings = settings
        self._client = None
        self._client_lock = threading.Lock()
        self._privacy_lock = threading.Lock()
        self._private_until = 0.0
        self._slots = threading.BoundedSemaphore(self.MAX_INFLIGHT)
        self._executor = ThreadPoolExecutor(max_workers=self.MAX_INFLIGHT,
                                            thread_name_prefix="vani-s3")

    def _get_client(self):
        with self._client_lock:
            if self._client is None:
                import boto3
                from botocore.config import Config
                # Keep SDK session construction inside this worker, separate from Bedrock.
                self._client = boto3.session.Session().client(
                    "s3", region_name=self.settings.region,
                    config=Config(signature_version="s3v4", connect_timeout=2,
                                  read_timeout=5, retries={"total_max_attempts": 1},
                                  max_pool_connections=self.MAX_INFLIGHT),
                )
        return self._client

    def _ensure_private(self, client):
        with self._privacy_lock:
            if time.monotonic() < self._private_until:
                return
            args = {"Bucket": self.settings.bucket, "ExpectedBucketOwner": self.settings.owner}
            location = client.get_bucket_location(**args).get("LocationConstraint")
            actual = {"EU": "eu-west-1", None: "us-east-1"}.get(location, location)
            if actual != self.settings.region:
                raise StorageConfigurationError("bucket_region_does_not_match_storage_region")
            block = client.get_public_access_block(**args).get("PublicAccessBlockConfiguration", {})
            if not all(block.get(key) is True for key in (
                "BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets"
            )):
                raise StorageConfigurationError("bucket_must_block_all_public_access")
            ownership = client.get_bucket_ownership_controls(**args).get("OwnershipControls", {}).get("Rules", [])
            if not ownership or any(rule.get("ObjectOwnership") != "BucketOwnerEnforced" for rule in ownership):
                raise StorageConfigurationError("bucket_must_disable_acls")
            rules = client.get_bucket_encryption(**args).get("ServerSideEncryptionConfiguration", {}).get("Rules", [])
            if not rules or any(rule.get("ApplyServerSideEncryptionByDefault", {}).get("SSEAlgorithm") != "AES256"
                                for rule in rules):
                raise StorageConfigurationError("bucket_must_use_sse_s3")
            if client.get_bucket_versioning(**args).get("Status") in {"Enabled", "Suspended"}:
                raise StorageConfigurationError("bucket_must_have_versioning_disabled")
            lifecycle = client.get_bucket_lifecycle_configuration(**args).get("Rules", [])
            retained = any(
                rule.get("Status") == "Enabled"
                and rule.get("Filter", {}).get("Prefix", rule.get("Prefix")) == "sessions/"
                and set(rule.get("Filter", {"Prefix": "sessions/"})) == {"Prefix"}
                and rule.get("Expiration", {}).get("Days") == 7
                for rule in lifecycle
            )
            if not retained:
                raise StorageConfigurationError("bucket_must_expire_sessions_after_7_days")
            self._private_until = time.monotonic() + self.PRIVACY_CACHE_S

    def _urls(self, client, session_id):
        # Ownership was checked before signing. Browser GET links must not require
        # extra signed headers such as ExpectedBucketOwner.
        return {
            kind: client.generate_presigned_url(
                "get_object",
                Params={
                    "Bucket": self.settings.bucket,
                    "Key": f"sessions/{session_id}/{kind}.json",
                    "ResponseContentType": "application/json",
                    "ResponseCacheControl": "private, no-store",
                    "ResponseContentDisposition": f'attachment; filename="Vani_{session_id}_{kind}.json"',
                },
                ExpiresIn=self.settings.url_ttl_s,
                HttpMethod="GET",
            )
            for kind in ("transcript", "summary")
        }

    def _save(self, payload, session_id):
        client = self._get_client()
        self._ensure_private(client)
        data = payload.model_dump(mode="json")
        saved_at = datetime.now(timezone.utc).isoformat()
        common = {"schema_version": 1, "session_id": session_id, "saved_at": saved_at}
        documents = {
            "transcript": {
                **common, "full_text": data["full_text"],
                "metadata": {key: data[key] for key in
                             ("local_session_id", "room", "language", "host", "started_at")},
            },
            "summary": {**common, "summary": data["summary"], "source": data["summary_source"]},
            # Written last: incomplete pairs cannot be served by the application.
            "complete": {**common, "files": ["transcript.json", "summary.json"]},
        }
        for kind, document in documents.items():
            client.put_object(
                Bucket=self.settings.bucket, Key=f"sessions/{session_id}/{kind}.json",
                Body=json.dumps(document, ensure_ascii=False).encode("utf-8"),
                ContentType="application/json", CacheControl="private, no-store", ServerSideEncryption="AES256",
                ExpectedBucketOwner=self.settings.owner, IfNoneMatch="*",
            )
        return {"session_id": session_id, "downloads": self._urls(client, session_id),
                "expires_in": self.settings.url_ttl_s}

    def _downloads(self, session_id):
        client = self._get_client()
        self._ensure_private(client)
        for kind in ("complete", "transcript", "summary"):
            try:
                client.head_object(Bucket=self.settings.bucket,
                                   Key=f"sessions/{session_id}/{kind}.json",
                                   ExpectedBucketOwner=self.settings.owner)
            except Exception as exc:
                error = getattr(exc, "response", {}).get("Error", {}).get("Code")
                if error in {"404", "NoSuchKey", "NotFound"}:
                    raise SessionNotFoundError("Session files not found") from None
                raise
        return {"session_id": session_id, "downloads": self._urls(client, session_id),
                "expires_in": self.settings.url_ttl_s}

    def _work(self, action, args):
        try:
            return action(*args)
        finally:
            self._slots.release()

    @staticmethod
    def _consume(future):
        if not future.cancelled():
            future.exception()

    async def _run(self, action, *args):
        if not self._slots.acquire(blocking=False):
            raise StorageBusyError("Cloud storage is busy")
        try:
            future = asyncio.get_running_loop().run_in_executor(self._executor, self._work, action, args)
        except BaseException:
            self._slots.release()
            raise
        future.add_done_callback(self._consume)
        return await asyncio.wait_for(asyncio.shield(future), self.settings.timeout_s)

    async def save(self, payload):
        return await self._run(self._save, payload, str(uuid4()))

    async def downloads(self, session_id):
        return await self._run(self._downloads, canonical_id(session_id))

    def close(self):
        self._executor.shutdown(wait=False)


@lru_cache(maxsize=1)
def service():
    return S3Storage(S3Settings.from_env())
