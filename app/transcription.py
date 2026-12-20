"""Authenticated direct-S3 batch uploads. No AWS clients exist until explicitly enabled."""
import base64
from dataclasses import dataclass
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import hmac
import json
import os
from pathlib import PurePath
import re
import threading
import time
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, UUID4, field_validator

try:
    from app import storage
    from app.transcription_provider import AmazonTranscribeProvider, BatchRequest, JobNotFoundError
except ImportError:
    import storage
    from transcription_provider import AmazonTranscribeProvider, BatchRequest, JobNotFoundError

LANGUAGES = {
    "auto": "Auto-detect dominant language", "en-IN": "English (India)", "hi-IN": "Hindi",
    "mr-IN": "Marathi", "ta-IN": "Tamil", "te-IN": "Telugu", "bn-IN": "Bengali",
    "gu-IN": "Gujarati", "kn-IN": "Kannada", "ml-IN": "Malayalam", "en-US": "English (US)",
    "en-GB": "English (UK)", "fr-FR": "French", "de-DE": "German", "es-ES": "Spanish",
}
MIME_TYPES = {"mp3": "audio/mpeg", "wav": "audio/wav", "m4a": "audio/mp4", "flac": "audio/flac"}
MAX_RESULT_BYTES = 10 * 1024 * 1024
MAX_RESPONSE_BYTES = 3 * 1024 * 1024


class BatchInputError(ValueError):
    pass


class ResultExpiredError(RuntimeError):
    pass


class UploadSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    filename: str = Field(min_length=1, max_length=180)
    size_bytes: int = Field(strict=True, ge=1, le=100 * 1024 * 1024)
    language: str = "auto"
    speakers: int = Field(default=2, strict=True, ge=2, le=10)

    @field_validator("filename")
    @classmethod
    def require_extension(cls, value):
        if "/" in value or "\\" in value or PurePath(value).suffix.lower().lstrip(".") not in MIME_TYPES:
            raise ValueError("Choose an mp3, wav, m4a or flac audio file.")
        return value

    @field_validator("language")
    @classmethod
    def known_language(cls, value):
        if value not in LANGUAGES:
            raise ValueError("Choose a listed language or auto-detect.")
        return value


class StartSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")
    upload_ticket: str = Field(min_length=1, max_length=2048)


class Ticket(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Literal[1] = 1
    job_id: UUID4
    media_format: Literal["mp3", "wav", "m4a", "flac"]
    size_bytes: int = Field(strict=True, ge=1, le=100 * 1024 * 1024)
    language: str
    speakers: int = Field(strict=True, ge=2, le=10)
    issued_at: int = Field(strict=True, ge=0)
    expires_at: int = Field(strict=True, ge=0)


def signing_key():
    value = os.getenv("TRANSCRIBE_UPLOAD_SIGNING_KEY", "").strip()
    if len(value.encode("utf-8")) < 32 or hmac.compare_digest(
        value.encode("utf-8"), storage.access_code().encode("utf-8")
    ):
        raise storage.StorageConfigurationError("configure_separate_server_only_upload_signing_key")
    return value


@dataclass(frozen=True)
class BatchSettings:
    s3: storage.S3Settings
    data_access_role: str
    prefix: str = "vani-preview"
    max_bytes: int = 25 * 1024 * 1024
    upload_ttl_s: int = 300
    job_timeout_s: int = 1800

    @classmethod
    def from_env(cls):
        signing_key()
        s3 = storage.S3Settings.from_env()
        region = os.getenv("TRANSCRIBE_REGION", "").strip() or s3.region
        role = os.getenv("TRANSCRIBE_DATA_ACCESS_ROLE_ARN", "").strip()
        prefix = os.getenv("TRANSCRIBE_JOB_PREFIX", "vani-preview").strip()
        if region != s3.region or region.startswith(("cn-", "us-gov-")):
            raise storage.StorageConfigurationError("batch_region_must_match_commercial_s3_region")
        if not re.fullmatch(r"arn:aws:iam::" + s3.owner + r":role/[A-Za-z0-9+=,.@_/-]+", role):
            raise storage.StorageConfigurationError("configure_dedicated_transcribe_data_role")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,39}", prefix):
            raise storage.StorageConfigurationError("invalid_transcription_job_prefix")
        # A separate request timeout still bounds SDK workers, not the background AWS job.
        s3 = storage.S3Settings(s3.bucket, s3.region, s3.owner, s3.url_ttl_s,
                               storage._number("TRANSCRIBE_REQUEST_TIMEOUT_S", 15, 1, 30, float))
        return cls(
            s3, role, prefix,
            storage._number("TRANSCRIBE_MAX_FILE_MB", 25, 1, 100) * 1024 * 1024,
            storage._number("TRANSCRIBE_UPLOAD_TTL_S", 300, 60, 900),
            storage._number("TRANSCRIBE_JOB_TIMEOUT_S", 1800, 60, 7200),
        )


def enabled():
    return os.getenv("USE_TRANSCRIBE", "false").strip().lower() == "true"


def configured():
    if not enabled():
        return False
    try:
        storage.access_code()
        BatchSettings.from_env()
        return True
    except storage.StorageConfigurationError:
        return False


def _encode(data):
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _sign(payload):
    key = hmac.new(signing_key().encode("utf-8"), b"vani-upload-ticket-v1", hashlib.sha256).digest()
    return _encode(hmac.new(key, payload.encode("ascii"), hashlib.sha256).digest())


def make_ticket(ticket):
    payload = _encode(json.dumps(ticket.model_dump(mode="json"), sort_keys=True,
                                 separators=(",", ":")).encode("utf-8"))
    return payload + "." + _sign(payload)


def read_ticket(value, settings):
    try:
        if len(value) > 2048:
            raise ValueError
        payload, signature = value.split(".")
        if not hmac.compare_digest(signature, _sign(payload)):
            raise ValueError
        ticket = Ticket.model_validate_json(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        now = int(time.time())
        if (ticket.language not in LANGUAGES or ticket.size_bytes > settings.max_bytes
                or ticket.issued_at > now + 30 or ticket.expires_at <= now
                or not 0 < ticket.expires_at - ticket.issued_at <= 900):
            raise ValueError
        return ticket
    except (ValueError, TypeError, UnicodeError):
        raise BatchInputError("Upload permission is invalid or expired. Choose the file and request a new upload.") from None


def _job_id(value):
    return storage.canonical_id(value)


def failure_message(reason):
    lower = reason.lower()
    if any(word in lower for word in ("format", "codec", "corrupt", "decode", "sample rate")):
        return "The audio format could not be read. Export a valid mp3, wav, m4a or flac file and try again."
    if "language" in lower:
        return "The selected language or language detection failed. Choose the spoken language and try again."
    return "Transcription failed. Check the audio file, selected language and AWS bucket/role permissions."


class BatchService(storage.S3Storage):
    def __init__(self, settings, provider=None):
        super().__init__(settings.s3)
        self.batch = settings
        self.provider = provider or AmazonTranscribeProvider(settings.s3.region)
        self._batch_private_until = 0.0
        self._batch_lock = threading.Lock()

    def _get_client(self):
        with self._client_lock:
            if self._client is None:
                import boto3
                from botocore.config import Config
                self._client = boto3.session.Session().client(
                    "s3", region_name=self.settings.region,
                    endpoint_url=f"https://s3.{self.settings.region}.amazonaws.com",
                    config=Config(signature_version="s3v4", connect_timeout=2, read_timeout=5,
                                  retries={"total_max_attempts": 1}, max_pool_connections=2,
                                  s3={"addressing_style": "virtual"}),
                )
        return self._client

    def _ensure_batch_private(self, client):
        self._ensure_private(client)
        with self._batch_lock:
            if time.monotonic() < self._batch_private_until:
                return
            rules = client.get_bucket_lifecycle_configuration(
                Bucket=self.settings.bucket, ExpectedBucketOwner=self.settings.owner
            ).get("Rules", [])
            for prefix, days in (("uploads/", 3), ("audio/", 3), ("transcriptions/", 7)):
                if not any(
                    rule.get("Status") == "Enabled"
                    and rule.get("Filter") == {"Prefix": prefix}
                    and rule.get("Expiration", {}).get("Days") == days
                    for rule in rules
                ):
                    raise storage.StorageConfigurationError("configure_batch_audio_and_result_retention")
            self._batch_private_until = time.monotonic() + self.PRIVACY_CACHE_S

    def _upload(self, spec):
        if spec.size_bytes > self.batch.max_bytes:
            raise BatchInputError(f"The file exceeds the {self.batch.max_bytes // (1024*1024)} MB upload limit.")
        client = self._get_client()
        self._ensure_batch_private(client)
        now, job_id = int(time.time()), str(uuid4())
        fmt = PurePath(spec.filename).suffix.lower().lstrip(".")
        ticket = Ticket(job_id=UUID(job_id), media_format=fmt, size_bytes=spec.size_bytes,
                        language=spec.language, speakers=spec.speakers, issued_at=now,
                        expires_at=now + self.batch.upload_ttl_s)
        fields = {"Content-Type": MIME_TYPES[fmt], "x-amz-server-side-encryption": "AES256",
                  "x-amz-meta-upload-id": job_id, "success_action_status": "201"}
        post = client.generate_presigned_post(
            Bucket=self.settings.bucket, Key=f"uploads/{job_id}/source.{fmt}",
            Fields=fields, Conditions=[*({key: value} for key, value in fields.items()),
                                      ["content-length-range", spec.size_bytes, spec.size_bytes]],
            ExpiresIn=self.batch.upload_ttl_s,
        )
        return {"job_id": job_id, "upload": post, "upload_ticket": make_ticket(ticket),
                "expires_in": self.batch.upload_ttl_s, "max_bytes": self.batch.max_bytes}

    def _job_name(self, job_id):
        return f"{self.batch.prefix}-{job_id}"

    def _result_key(self, job_id):
        return f"transcriptions/{job_id}/result.json"

    def _validate_job(self, job_id, job):
        prefix = f"s3://{self.settings.bucket}/audio/{job_id}/"
        suffix = job.media_uri.removeprefix(prefix)
        if (job.name != self._job_name(job_id) or not job.media_uri.startswith(prefix)
                or not re.fullmatch(r"[a-f0-9-]{36}\.(mp3|wav|m4a|flac)", suffix)):
            raise storage.StorageConfigurationError("job_does_not_belong_to_this_deployment")

    def _load_result(self, job_id):
        client = self._get_client()
        try:
            response = client.get_object(Bucket=self.settings.bucket, Key=self._result_key(job_id),
                                         ExpectedBucketOwner=self.settings.owner)
        except Exception as exc:
            if getattr(exc, "response", {}).get("Error", {}).get("Code") in {"NoSuchKey", "404", "NotFound"}:
                raise ResultExpiredError("The result is unavailable or has expired under the retention rule.") from None
            raise
        body = response["Body"]
        try:
            if (response.get("ServerSideEncryption") != "AES256"
                    or response.get("ContentLength", MAX_RESULT_BYTES + 1) > MAX_RESULT_BYTES):
                raise BatchInputError("The transcription result is too large or is not encrypted as expected.")
            data = body.read(MAX_RESULT_BYTES + 1)
            if len(data) > MAX_RESULT_BYTES:
                raise BatchInputError("The transcription result is too large to display.")
            return json.loads(data)
        finally:
            body.close()

    def _response(self, job_id, job):
        self._validate_job(job_id, job)
        status = job.status
        if status not in {"QUEUED", "IN_PROGRESS", "COMPLETED", "FAILED"}:
            raise ValueError("Unknown provider job state")
        if status in {"QUEUED", "IN_PROGRESS"} and (
            datetime.now(timezone.utc) - job.created_at
        ).total_seconds() > self.batch.job_timeout_s:
            return {"job_id": job_id, "status": "TIMED_OUT",
                    "message": "Waiting timed out. AWS may still process and bill this job; it was not cancelled."}
        result = {"job_id": job_id, "status": status}
        if status == "FAILED":
            result["message"] = failure_message(job.failure)
        elif status == "COMPLETED":
            transcript = self.provider.result(lambda: self._load_result(job_id))
            transcript["language"] = transcript.get("language") or job.language
            if len(json.dumps(transcript, ensure_ascii=False).encode("utf-8")) > MAX_RESPONSE_BYTES:
                raise BatchInputError("The transcript is too large for this page. Ask the owner to retrieve the private result JSON.")
            result["result"] = transcript
            if not transcript["segments"]:
                result["message"] = "No speech was detected in this file."
        return result

    def _start(self, ticket):
        job_id = str(ticket.job_id)
        client = self._get_client()
        self._ensure_batch_private(client)
        try:
            return self._response(job_id, self.provider.status(self._job_name(job_id)))
        except JobNotFoundError:
            pass
        source_key = f"uploads/{job_id}/source.{ticket.media_format}"
        try:
            head = client.head_object(Bucket=self.settings.bucket, Key=source_key,
                                      ExpectedBucketOwner=self.settings.owner)
        except Exception as exc:
            if getattr(exc, "response", {}).get("Error", {}).get("Code") in {"404", "NoSuchKey", "NotFound"}:
                raise BatchInputError("The upload has not finished or has expired. Upload the file before starting.") from None
            raise
        if (head.get("ContentLength") != ticket.size_bytes
                or head.get("ContentType") != MIME_TYPES[ticket.media_format]
                or head.get("ServerSideEncryption") != "AES256"
                or head.get("Metadata", {}).get("upload-id") != job_id):
            raise BatchInputError("The uploaded file does not match its upload permission. Request a new upload.")
        # Each attempt seals a unique server-only copy. Reusing the POST cannot alter
        # an in-flight job's input. Duplicate job names reuse AWS's existing job.
        sealed = f"audio/{job_id}/{uuid4()}.{ticket.media_format}"
        client.copy_object(
            Bucket=self.settings.bucket, Key=sealed,
            CopySource={"Bucket": self.settings.bucket, "Key": source_key},
            CopySourceIfMatch=head["ETag"], MetadataDirective="REPLACE",
            Metadata={"upload-id": job_id}, ContentType=MIME_TYPES[ticket.media_format],
            CacheControl="private, no-store", ServerSideEncryption="AES256",
            ExpectedBucketOwner=self.settings.owner, ExpectedSourceBucketOwner=self.settings.owner,
        )
        request = BatchRequest(
            name=self._job_name(job_id), media_uri=f"s3://{self.settings.bucket}/{sealed}",
            media_format=ticket.media_format, language=ticket.language, speakers=ticket.speakers,
            bucket=self.settings.bucket, result_key=self._result_key(job_id),
            data_access_role=self.batch.data_access_role,
        )
        return self._response(job_id, self.provider.start(request))

    def _status(self, job_id):
        client = self._get_client()
        self._ensure_batch_private(client)
        return self._response(job_id, self.provider.status(self._job_name(job_id)))

    async def upload(self, spec):
        return await self._run(self._upload, spec)

    async def start(self, value):
        return await self._run(self._start, read_ticket(value, self.batch))

    async def status(self, job_id):
        return await self._run(self._status, _job_id(job_id))


@lru_cache(maxsize=1)
def service():
    return BatchService(BatchSettings.from_env())
