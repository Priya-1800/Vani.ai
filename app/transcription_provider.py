"""Batch transcription provider contract; Amazon implementation is optional and lazy."""
from dataclasses import dataclass
from datetime import datetime, timezone
import threading
from typing import Callable, Protocol

try:
    from app.transcript_parser import parse_transcribe
except ImportError:
    from transcript_parser import parse_transcribe


class JobNotFoundError(RuntimeError):
    pass


@dataclass(frozen=True)
class BatchRequest:
    name: str
    media_uri: str
    media_format: str
    language: str
    speakers: int
    bucket: str
    result_key: str
    data_access_role: str


@dataclass(frozen=True)
class ProviderJob:
    name: str
    status: str
    created_at: datetime
    media_uri: str
    language: str | None = None
    failure: str = ""


class BatchProvider(Protocol):
    def start(self, request: BatchRequest) -> ProviderJob: ...
    def status(self, name: str) -> ProviderJob: ...
    def result(self, load_json: Callable[[], dict]) -> dict: ...


class AmazonTranscribeProvider:
    def __init__(self, region):
        self.region = region
        self._client = None
        self._lock = threading.Lock()

    def client(self):
        with self._lock:
            if self._client is None:
                import boto3
                from botocore.config import Config
                self._client = boto3.session.Session().client(
                    "transcribe", region_name=self.region,
                    config=Config(connect_timeout=2, read_timeout=5,
                                  retries={"total_max_attempts": 1}, max_pool_connections=2),
                )
        return self._client

    @staticmethod
    def normalize(response):
        job = response["TranscriptionJob"]
        created = job["CreationTime"]
        if not isinstance(created, datetime):
            raise ValueError("Invalid provider job time")
        return ProviderJob(
            name=job["TranscriptionJobName"], status=job["TranscriptionJobStatus"],
            created_at=created.replace(tzinfo=timezone.utc) if created.tzinfo is None else created,
            media_uri=job.get("Media", {}).get("MediaFileUri", ""),
            language=job.get("LanguageCode"), failure=job.get("FailureReason", ""),
        )

    def start(self, request):
        options = {
            "TranscriptionJobName": request.name,
            "Media": {"MediaFileUri": request.media_uri},
            "MediaFormat": request.media_format,
            "OutputBucketName": request.bucket,
            "OutputKey": request.result_key,
            "Settings": {"ShowSpeakerLabels": True, "MaxSpeakerLabels": request.speakers},
            "JobExecutionSettings": {"AllowDeferredExecution": False,
                                     "DataAccessRoleArn": request.data_access_role},
            "Tags": [{"Key": "vani-project", "Value": "Vani.ai"}],
        }
        if request.language == "auto":
            options["IdentifyLanguage"] = True
        else:
            options["LanguageCode"] = request.language
        try:
            return self.normalize(self.client().start_transcription_job(**options))
        except Exception as exc:
            if getattr(exc, "response", {}).get("Error", {}).get("Code") == "ConflictException":
                return self.status(request.name)  # Same ID never starts a second job.
            raise

    def status(self, name):
        try:
            return self.normalize(self.client().get_transcription_job(TranscriptionJobName=name))
        except Exception as exc:
            if getattr(exc, "response", {}).get("Error", {}).get("Code") == "BadRequestException":
                raise JobNotFoundError("Transcription job not found.") from None
            raise

    def result(self, load_json):
        return parse_transcribe(load_json())
