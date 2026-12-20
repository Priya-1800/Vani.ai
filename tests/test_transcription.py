"""Direct upload, protected batch API and real boto3 request-schema tests."""
import base64
from datetime import datetime, timedelta, timezone
import io
import json
import os
import unittest
from unittest.mock import ANY, AsyncMock, Mock, patch
from uuid import UUID

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from botocore.stub import Stubber
import httpx

from app import main, rate_limit, storage, transcription as batch
from app.transcription_provider import AmazonTranscribeProvider, BatchRequest, JobNotFoundError, ProviderJob
from app.transcript_parser import parse_transcribe
from test_storage import private_client
from test_transcript_parser import sample

ID = "3f466cf8-9811-4213-aa3d-253b2f55d473"
ATTEMPT = "4f466cf8-9811-4213-aa3d-253b2f55d473"
OWNER = "111122223333"
BUCKET = "vani-unit-test-sessions"
ROLE = f"arn:aws:iam::{OWNER}:role/VaniTranscribeData"
CODE = "test-only-batch-access-code-" + "x" * 40
SIGNING = "test-only-server-signing-key-" + "y" * 40


def lifecycle():
    return {"Rules": [
        {"ID": prefix.strip("/"), "Status": "Enabled", "Filter": {"Prefix": prefix}, "Expiration": {"Days": days}}
        for prefix, days in (("sessions/", 7), ("uploads/", 3), ("audio/", 3), ("transcriptions/", 7))
    ]}


def fake_s3():
    client = private_client()
    client.get_bucket_lifecycle_configuration.return_value = lifecycle()
    client.head_object.return_value = {
        "ContentLength": 2048, "ContentType": "audio/mpeg", "ServerSideEncryption": "AES256",
        "Metadata": {"upload-id": ID}, "ETag": '"uploaded-etag"',
    }
    client.generate_presigned_post.return_value = {
        "url": f"https://{BUCKET}.s3.ap-south-1.amazonaws.com",
        "fields": {"key": f"uploads/{ID}/source.mp3"},
    }
    client.get_object.side_effect = lambda **_: {
        "Body": io.BytesIO(json.dumps(sample()).encode()), "ContentLength": 2048, "ServerSideEncryption": "AES256"
    }
    return client


def job(status="IN_PROGRESS", media=None, age=0, failure=""):
    return ProviderJob("vani-preview-" + ID, status, datetime.now(timezone.utc) - timedelta(seconds=age),
                       media or f"s3://{BUCKET}/audio/{ID}/{ATTEMPT}.mp3", "en-IN", failure)


def wire_job(status="IN_PROGRESS"):
    value = job(status)
    return {"TranscriptionJob": {
        "TranscriptionJobName": value.name, "TranscriptionJobStatus": status,
        "CreationTime": value.created_at, "Media": {"MediaFileUri": value.media_uri}, "LanguageCode": "en-IN",
    }}


class BatchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = patch.dict(os.environ, {
            "USE_TRANSCRIBE": "true", "USE_S3": "false", "S3_BUCKET": BUCKET,
            "S3_REGION": "ap-south-1", "S3_EXPECTED_BUCKET_OWNER": OWNER,
            "SESSION_STORAGE_API_KEY": CODE, "TRANSCRIBE_DATA_ACCESS_ROLE_ARN": ROLE,
            "TRANSCRIBE_UPLOAD_SIGNING_KEY": SIGNING,
            "TRANSCRIBE_JOB_PREFIX": "vani-preview", "TRANSCRIBE_REGION": "",
            "RATE_LIMIT_BACKEND": "memory", "VERCEL": "",
        })
        env.start()
        self.addCleanup(env.stop)
        batch.service.cache_clear()
        self.addCleanup(batch.service.cache_clear)
        guard = patch.object(main.rate_limit, "enforce", new_callable=AsyncMock)
        guard.start()
        self.addCleanup(guard.stop)

    async def asyncSetUp(self):
        self.api = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")
        self.addAsyncCleanup(self.api.aclose)
        self.headers = {"Authorization": "Bearer " + CODE}

    def service(self, client=None, provider=None):
        provider = provider or Mock()
        provider.status.side_effect = JobNotFoundError()
        provider.start.return_value = job()
        provider.result.side_effect = lambda load: parse_transcribe(load())
        service = batch.BatchService(batch.BatchSettings.from_env(), provider)
        service._client = client or fake_s3()
        self.addCleanup(service.close)
        return service

    def ticket(self, **changes):
        now = int(batch.time.time())
        values = dict(job_id=UUID(ID), media_format="mp3", size_bytes=2048, language="auto",
                      speakers=3, issued_at=now, expires_at=now + 300)
        values.update(changes)
        return batch.make_ticket(batch.Ticket(**values))

    def stub_s3(self):
        client = boto3.client("s3", region_name="ap-south-1",
                              endpoint_url="https://s3.ap-south-1.amazonaws.com",
                              aws_access_key_id="testing", aws_secret_access_key="testing",
                              config=Config(signature_version="s3v4", s3={"addressing_style": "virtual"}))
        service = self.service(client)
        stub = Stubber(client)
        stub.activate()
        self.addCleanup(stub.deactivate)
        fake = fake_s3()
        expected = {"Bucket": BUCKET, "ExpectedBucketOwner": OWNER}
        for method in ("get_bucket_location", "get_public_access_block", "get_bucket_ownership_controls",
                       "get_bucket_encryption", "get_bucket_versioning", "get_bucket_lifecycle_configuration",
                       "get_bucket_lifecycle_configuration"):
            stub.add_response(method, getattr(fake, method).return_value, expected)
        return service, stub

    async def test_disabled_endpoints_never_initialize_aws_or_limiter(self):
        with patch.dict(os.environ, {"USE_TRANSCRIBE": "false"}), patch.object(batch, "service") as factory:
            self.assertEqual((await self.api.get("/transcribe/config")).json(), {"enabled": False})
            for path, body in (("/transcribe/upload", {"filename": "x.mp3", "size_bytes": 2048}),
                               ("/transcribe/start", {"upload_ticket": "test"})):
                self.assertEqual((await self.api.post(path, json=body, headers=self.headers)).status_code, 503)
            self.assertEqual((await self.api.get("/transcribe/" + ID, headers=self.headers)).status_code, 503)
            factory.assert_not_called()

    async def test_session_flag_is_independent_and_config_does_not_expose_secrets(self):
        with patch.object(batch, "service", side_effect=AssertionError("No SDK initialization")):
            response = await self.api.get("/transcribe/config")
        self.assertTrue(response.json()["enabled"])
        for value in (CODE, SIGNING, BUCKET, OWNER, ROLE):
            self.assertNotIn(value, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")

    async def test_missing_role_or_wrong_account_disables_capability(self):
        for value in ("", "arn:aws:iam::999999999999:role/Other"):
            with patch.dict(os.environ, {"TRANSCRIBE_DATA_ACCESS_ROLE_ARN": value}):
                self.assertFalse(batch.configured())

    async def test_missing_or_wrong_code_stops_all_private_routes(self):
        with patch.object(batch, "service") as factory:
            for headers in ({}, {"Authorization": "Bearer wrong"}):
                self.assertEqual((await self.api.post("/transcribe/upload", headers=headers,
                    json={"filename": "x.mp3", "size_bytes": 2048})).status_code, 401)
                self.assertEqual((await self.api.post("/transcribe/start", headers=headers,
                    json={"upload_ticket": "test"})).status_code, 401)
                self.assertEqual((await self.api.get("/transcribe/" + ID, headers=headers)).status_code, 401)
            factory.assert_not_called()

    async def test_unsupported_inputs_are_rejected_before_aws(self):
        with patch.object(batch, "service") as factory:
            for values in ({"filename": "x.exe"}, {"speakers": 1}, {"speakers": 11},
                           {"language": "invented"}, {"size_bytes": 0}, {"filename": "../x.mp3"},
                           {"audio": "no-file-bytes"}):
                body = {"filename": "x.mp3", "size_bytes": 2048, **values}
                self.assertEqual((await self.api.post("/transcribe/upload", json=body,
                                                     headers=self.headers)).status_code, 422)
            self.assertEqual((await self.api.get("/transcribe/not-a-uuid", headers=self.headers)).status_code, 422)
            factory.assert_not_called()

    async def test_exact_size_encrypted_post_policy_and_region_with_real_signer(self):
        service, stub = self.stub_s3()
        with patch.object(batch, "uuid4", return_value=UUID(ID)):
            result = await service.upload(batch.UploadSpec(filename="private-meeting.mp3", size_bytes=2048))
        policy = json.loads(base64.b64decode(result["upload"]["fields"]["policy"]))
        self.assertIn(["content-length-range", 2048, 2048], policy["conditions"])
        self.assertIn({"x-amz-server-side-encryption": "AES256"}, policy["conditions"])
        self.assertIn({"key": f"uploads/{ID}/source.mp3"}, policy["conditions"])
        self.assertEqual(result["upload"]["url"], f"https://{BUCKET}.s3.ap-south-1.amazonaws.com/")
        self.assertNotIn(CODE, json.dumps(result))
        self.assertNotIn(SIGNING, json.dumps(result))
        self.assertNotIn("private-meeting", json.dumps(result))
        stub.assert_no_pending_responses()

    async def test_configured_max_size_is_enforced_before_signing(self):
        service = self.service()
        with self.assertRaises(batch.BatchInputError):
            await service.upload(batch.UploadSpec(filename="x.mp3", size_bytes=service.batch.max_bytes + 1))
        service._client.generate_presigned_post.assert_not_called()

    async def test_ticket_cannot_be_changed_or_reused_after_expiry(self):
        service = self.service()
        token = self.ticket()
        self.assertEqual(batch.read_ticket(token, service.batch).speakers, 3)
        for bad in (token + "x", "bad.signature", self.ticket(expires_at=int(batch.time.time()) - 1)):
            with self.assertRaises(batch.BatchInputError):
                await service.start(bad)
        service._client.copy_object.assert_not_called()

    async def test_missing_lifecycle_rule_stops_before_signing(self):
        client = fake_s3()
        client.get_bucket_lifecycle_configuration.return_value["Rules"] = lifecycle()["Rules"][:1]
        service = self.service(client)
        with self.assertRaises(storage.StorageConfigurationError):
            await service.upload(batch.UploadSpec(filename="x.mp3", size_bytes=2048))
        client.generate_presigned_post.assert_not_called()

    async def test_start_seals_an_owner_checked_copy_and_passes_bound_settings(self):
        service, stub = self.stub_s3()
        source = f"uploads/{ID}/source.mp3"
        sealed = f"audio/{ID}/{ATTEMPT}.mp3"
        stub.add_response("head_object", fake_s3().head_object.return_value,
                          {"Bucket": BUCKET, "Key": source, "ExpectedBucketOwner": OWNER})
        stub.add_response("copy_object", {"CopyObjectResult": {"ETag": '"sealed-etag"'}}, {
            "Bucket": BUCKET, "Key": sealed, "CopySource": {"Bucket": BUCKET, "Key": source},
            "CopySourceIfMatch": '"uploaded-etag"', "MetadataDirective": "REPLACE",
            "Metadata": {"upload-id": ID}, "ContentType": "audio/mpeg", "CacheControl": "private, no-store",
            "ServerSideEncryption": "AES256", "ExpectedBucketOwner": OWNER, "ExpectedSourceBucketOwner": OWNER,
        })
        with patch.object(batch, "uuid4", return_value=UUID(ATTEMPT)):
            result = await service.start(self.ticket())
        self.assertEqual(result["status"], "IN_PROGRESS")
        request = service.provider.start.call_args.args[0]
        self.assertEqual(request.media_uri, f"s3://{BUCKET}/{sealed}")
        self.assertEqual((request.language, request.speakers), ("auto", 3))
        self.assertEqual(request.result_key, f"transcriptions/{ID}/result.json")
        stub.assert_no_pending_responses()

    async def test_duplicate_start_reuses_job_without_copying_or_another_start(self):
        service = self.service()
        service.provider.status.side_effect = None
        service.provider.status.return_value = job()
        result = await service.start(self.ticket())
        self.assertEqual(result["job_id"], ID)
        service._client.copy_object.assert_not_called()
        service.provider.start.assert_not_called()

    async def test_mismatched_upload_metadata_is_not_submitted(self):
        for field, value in (("ContentLength", 2049), ("ContentType", "text/plain"),
                             ("ServerSideEncryption", "aws:kms"), ("Metadata", {})):
            client = fake_s3()
            client.head_object.return_value[field] = value
            service = self.service(client)
            with self.assertRaises(batch.BatchInputError):
                await service.start(self.ticket())
            service.provider.start.assert_not_called()

    async def test_completed_result_reads_only_the_derived_private_key(self):
        service = self.service()
        service.provider.status.side_effect = None
        service.provider.status.return_value = job("COMPLETED")
        result = await service.status(ID)
        self.assertEqual([g["speaker"] for g in result["result"]["segments"]], [1, 2])
        service._client.get_object.assert_called_once_with(
            Bucket=BUCKET, Key=f"transcriptions/{ID}/result.json", ExpectedBucketOwner=OWNER)

    async def test_failed_job_and_timeout_never_return_raw_provider_text(self):
        service = self.service()
        service.provider.status.side_effect = None
        service.provider.status.return_value = job("FAILED", failure="PRIVATE private@example.test unsupported codec")
        result = await service.status(ID)
        self.assertEqual(result["status"], "FAILED")
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertNotIn("@", result["message"])
        service.provider.status.return_value = job(age=2000)
        result = await service.status(ID)
        self.assertEqual(result["status"], "TIMED_OUT")
        self.assertIn("not cancelled", result["message"])

    async def test_result_response_is_bounded_for_the_host(self):
        service = self.service()
        service.provider.status.side_effect = None
        service.provider.status.return_value = job("COMPLETED")
        service.provider.result.side_effect = None
        service.provider.result.return_value = {
            "text": "x" * (batch.MAX_RESPONSE_BYTES + 1), "segments": [], "srt": "", "language": None
        }
        with self.assertRaises(batch.BatchInputError):
            await service.status(ID)

    async def test_upload_signing_key_is_server_only_and_must_differ_from_presenter_code(self):
        for value in ("", CODE):
            with patch.dict(os.environ, {"TRANSCRIBE_UPLOAD_SIGNING_KEY": value}):
                self.assertFalse(batch.configured())
        script = (await self.api.get("/static/js/audio_upload.js")).text
        self.assertNotIn(SIGNING, script)
        self.assertNotIn("TRANSCRIBE_UPLOAD_SIGNING_KEY", script)

    async def test_job_from_another_bucket_is_never_read(self):
        service = self.service()
        service.provider.status.side_effect = None
        service.provider.status.return_value = job("COMPLETED", media="s3://other/audio/input.mp3")
        with self.assertRaises(storage.StorageConfigurationError):
            await service.status(ID)
        service._client.get_object.assert_not_called()

    async def test_expired_result_is_safe_and_oversized_result_is_closed(self):
        service = self.service()
        service.provider.status.side_effect = None
        service.provider.status.return_value = job("COMPLETED")
        service._client.get_object.side_effect = ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        with self.assertRaises(batch.ResultExpiredError):
            await service.status(ID)
        stream = io.BytesIO(b"{}")
        service._client.get_object.side_effect = None
        service._client.get_object.return_value = {"Body": stream, "ContentLength": batch.MAX_RESULT_BYTES + 1,
                                                   "ServerSideEncryption": "AES256"}
        with self.assertRaises(batch.BatchInputError):
            await service.status(ID)
        self.assertTrue(stream.closed)

    async def test_api_status_and_start_preserve_new_route_contracts(self):
        fake = Mock()
        fake.start = AsyncMock(return_value={"job_id": ID, "status": "IN_PROGRESS"})
        fake.status = AsyncMock(return_value={"job_id": ID, "status": "IN_PROGRESS"})
        with patch.object(batch, "service", return_value=fake):
            started = await self.api.post("/transcribe/start", json={"upload_ticket": "ticket"}, headers=self.headers)
            self.assertEqual(started.status_code, 202)
            self.assertEqual((await self.api.get("/transcribe/" + ID, headers=self.headers)).json()["status"], "IN_PROGRESS")
            self.assertEqual(started.headers["cache-control"], "no-store")

    async def test_batch_limits_are_separate_from_public_summary_allowance(self):
        limiter = rate_limit.Limiter(rate_limit.Settings(upload_hour=1, start_hour=1, poll_minute=2))
        await limiter.check("/transcribe/upload", "192.0.2.1")
        await limiter.check("/transcribe/start", "192.0.2.1")
        await limiter.check("/generate_summary", "192.0.2.1")
        for path in ("/transcribe/upload", "/transcribe/start"):
            with self.assertRaises(main.HTTPException) as caught:
                await limiter.check(path, "192.0.2.1")
            self.assertEqual(caught.exception.status_code, 429)


class ProviderTests(unittest.TestCase):
    def provider(self):
        provider = AmazonTranscribeProvider("ap-south-1")
        provider._client = boto3.client("transcribe", region_name="ap-south-1",
                                        aws_access_key_id="testing", aws_secret_access_key="testing")
        stub = Stubber(provider._client)
        stub.activate()
        self.addCleanup(stub.deactivate)
        return provider, stub

    def test_auto_and_manual_language_start_use_diarization_and_data_role(self):
        for language in ("auto", "mr-IN"):
            provider, stub = self.provider()
            request = BatchRequest("vani-preview-" + ID, job().media_uri, "mp3", language, 3,
                                   BUCKET, f"transcriptions/{ID}/result.json", ROLE)
            expected = {
                "TranscriptionJobName": request.name, "Media": {"MediaFileUri": request.media_uri},
                "MediaFormat": "mp3", "OutputBucketName": BUCKET, "OutputKey": request.result_key,
                "Settings": {"ShowSpeakerLabels": True, "MaxSpeakerLabels": 3},
                "JobExecutionSettings": {"AllowDeferredExecution": False, "DataAccessRoleArn": ROLE},
                "Tags": [{"Key": "vani-project", "Value": "Vani.ai"}],
                **({"IdentifyLanguage": True} if language == "auto" else {"LanguageCode": language}),
            }
            stub.add_response("start_transcription_job", wire_job(), expected)
            self.assertEqual(provider.start(request).status, "IN_PROGRESS")
            stub.assert_no_pending_responses()

    def test_native_conflict_reuses_existing_job(self):
        provider, stub = self.provider()
        request = BatchRequest("vani-preview-" + ID, job().media_uri, "mp3", "auto", 2,
                               BUCKET, f"transcriptions/{ID}/result.json", ROLE)
        stub.add_client_error("start_transcription_job", service_error_code="ConflictException",
                              service_message="Already exists", http_status_code=400)
        stub.add_response("get_transcription_job", wire_job(), {"TranscriptionJobName": request.name})
        self.assertEqual(provider.start(request).name, request.name)
        stub.assert_no_pending_responses()

    def test_missing_job_get_maps_to_not_found(self):
        provider, stub = self.provider()
        stub.add_client_error("get_transcription_job", service_error_code="BadRequestException",
                              service_message="Job not found", http_status_code=400,
                              expected_params={"TranscriptionJobName": "vani-preview-" + ID})
        with self.assertRaises(JobNotFoundError):
            provider.status("vani-preview-" + ID)
        stub.assert_no_pending_responses()
