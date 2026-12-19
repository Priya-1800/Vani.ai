"""Private S3 snapshot tests; fake credentials and Stubber prevent AWS traffic."""
import asyncio
import json
import os
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import ANY, AsyncMock, Mock, patch
from urllib.parse import parse_qs, urlparse
from uuid import UUID

import boto3
from botocore.exceptions import ClientError
from botocore.stub import Stubber
import httpx

from app import main, storage

ID = "3f466cf8-9811-4213-aa3d-253b2f55d473"
OWNER = "111122223333"
BUCKET = "vani-unit-test-sessions"
CODE = "test-only-cloud-code-" + "x" * 40


def private_client():
    client = Mock()
    client.get_bucket_location.return_value = {"LocationConstraint": "ap-south-1"}
    client.get_public_access_block.return_value = {"PublicAccessBlockConfiguration": {
        key: True for key in ("BlockPublicAcls", "IgnorePublicAcls", "BlockPublicPolicy", "RestrictPublicBuckets")
    }}
    client.get_bucket_ownership_controls.return_value = {"OwnershipControls": {
        "Rules": [{"ObjectOwnership": "BucketOwnerEnforced"}]
    }}
    client.get_bucket_encryption.return_value = {"ServerSideEncryptionConfiguration": {
        "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]
    }}
    client.get_bucket_versioning.return_value = {}
    client.get_bucket_lifecycle_configuration.return_value = {"Rules": [{
        "ID": "vani-session-retention-7-days", "Status": "Enabled",
        "Filter": {"Prefix": "sessions/"}, "Expiration": {"Days": 7},
    }]}
    client.head_object.return_value = {"ContentLength": 1}
    client.generate_presigned_url.return_value = "https://example.test/download?fake-signature=true"
    return client


class StorageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        env = patch.dict(os.environ, {
            "USE_S3": "true", "S3_BUCKET": BUCKET, "S3_REGION": "ap-south-1",
            "S3_EXPECTED_BUCKET_OWNER": OWNER, "SESSION_STORAGE_API_KEY": CODE,
        })
        env.start()
        self.addCleanup(env.stop)
        storage.service.cache_clear()
        self.addCleanup(storage.service.cache_clear)

    async def asyncSetUp(self):
        self.api = httpx.AsyncClient(transport=httpx.ASGITransport(app=main.app), base_url="http://test")
        self.addAsyncCleanup(self.api.aclose)
        self.headers = {"Authorization": "Bearer " + CODE}

    def service(self, client=None, timeout=1):
        service = storage.S3Storage(storage.S3Settings(BUCKET, "ap-south-1", OWNER, 300, timeout))
        service._client = client or private_client()
        self.addCleanup(service.close)
        return service

    def stub_service(self):
        # Test-only credentials; every service request is intercepted by Stubber.
        client = boto3.client("s3", region_name="ap-south-1",
                              aws_access_key_id="testing", aws_secret_access_key="testing",
                              config=__import__("botocore.config", fromlist=["Config"]).Config(signature_version="s3v4"))
        service = self.service(client)
        stub = Stubber(client)
        stub.activate()
        self.addCleanup(stub.deactivate)
        args = {"Bucket": BUCKET, "ExpectedBucketOwner": OWNER}
        fake = private_client()
        for method in ("get_bucket_location", "get_public_access_block",
                       "get_bucket_ownership_controls", "get_bucket_encryption",
                       "get_bucket_versioning", "get_bucket_lifecycle_configuration"):
            stub.add_response(method, getattr(fake, method).return_value, args)
        return service, stub


    async def test_sdk_session_is_created_in_worker_and_client_is_reused(self):
        service = storage.S3Storage(storage.S3Settings(BUCKET, "ap-south-1", OWNER))
        self.addCleanup(service.close)
        client = private_client()
        sdk_session = Mock()
        sdk_session.client.return_value = client
        caller = threading.get_ident()
        created_on = []

        def new_session():
            created_on.append(threading.get_ident())
            return sdk_session

        with patch("boto3.session.Session", side_effect=new_session) as factory:
            await service.save(storage.SessionPayload(full_text="First snapshot"))
            await service.save(storage.SessionPayload(full_text="Second snapshot"))
        factory.assert_called_once_with()
        self.assertNotEqual(created_on[0], caller)
        sdk_session.client.assert_called_once()
        options = sdk_session.client.call_args.kwargs
        self.assertEqual(options["region_name"], "ap-south-1")
        self.assertEqual(options["config"].signature_version, "s3v4")
        self.assertEqual(options["config"].retries["total_max_attempts"], 1)


    async def test_missing_completion_marker_prevents_downloads_for_partial_pair(self):
        client = private_client()
        client.head_object.side_effect = ClientError({"Error": {"Code": "404"}}, "HeadObject")
        service = self.service(client)
        with patch.object(storage, "service", return_value=service):
            response = await self.api.get(f"/sessions/{ID}/downloads", headers=self.headers)
        self.assertEqual(response.status_code, 404)
        self.assertTrue(client.head_object.call_args.kwargs["Key"].endswith("/complete.json"))
        client.generate_presigned_url.assert_not_called()

    async def test_completion_marker_is_written_only_after_both_documents(self):
        client = private_client()
        client.put_object.side_effect = [None, None, RuntimeError("marker failure")]
        service = self.service(client)
        with self.assertRaises(RuntimeError):
            await service.save(storage.SessionPayload(full_text="Notes"))
        keys = [call.kwargs["Key"].rsplit("/", 1)[-1] for call in client.put_object.call_args_list]
        self.assertEqual(keys, ["transcript.json", "summary.json", "complete.json"])
        client.generate_presigned_url.assert_not_called()

    async def test_disabled_and_unconfigured_storage_never_initialize_aws(self):
        with patch.object(storage, "service", side_effect=AssertionError("Must stay idle")) as factory:
            for config in ({"USE_S3": "false"}, {"USE_S3": "true", "SESSION_STORAGE_API_KEY": ""}):
                with patch.dict(os.environ, config):
                    response = await self.api.get("/storage/config")
                    self.assertEqual(response.json(), {"enabled": False})
                    response = await self.api.post("/sessions", json={"full_text": "Meeting notes."},
                                                   headers=self.headers)
                    self.assertEqual(response.status_code, 503)
            factory.assert_not_called()

    async def test_missing_or_wrong_access_code_cannot_sign_or_save(self):
        with patch.object(storage, "service") as factory:
            for headers in ({}, {"Authorization": "Bearer wrong-code"}):
                self.assertEqual((await self.api.post("/sessions", json={"full_text": "Notes"},
                                                      headers=headers)).status_code, 401)
                self.assertEqual((await self.api.get(f"/sessions/{ID}/downloads",
                                                     headers=headers)).status_code, 401)
            factory.assert_not_called()

    async def test_capability_response_contains_no_configuration_or_secret(self):
        response = await self.api.get("/storage/config")
        self.assertEqual(response.json(), {"enabled": True})
        self.assertEqual(response.headers["cache-control"], "no-store")
        for secret in (BUCKET, OWNER, CODE):
            self.assertNotIn(secret, response.text)

    async def test_invalid_payload_or_session_id_is_rejected_before_s3(self):
        with patch.object(storage, "service") as factory:
            for body in ({"full_text": "  "}, {"full_text": "x" * (storage.MAX_TRANSCRIPT_CHARS + 1)},
                         {"full_text": "Notes", "summary_source": "unknown"}):
                response = await self.api.post("/sessions", json=body, headers=self.headers)
                self.assertEqual(response.status_code, 422)
            response = await self.api.get("/sessions/not-a-uuid/downloads", headers=self.headers)
            self.assertEqual(response.status_code, 422)
            factory.assert_not_called()
        for value in ("../other", "sessions/foo", "00000000-0000-1000-8000-000000000000"):
            with self.assertRaises(ValueError):
                storage.canonical_id(value)

    async def test_encrypted_pair_and_browser_usable_presigned_urls_with_stubber(self):
        service, stub = self.stub_service()
        for kind in ("transcript", "summary", "complete"):
            stub.add_response("put_object", {"ETag": '"test-etag"', "ServerSideEncryption": "AES256"}, {
                "Bucket": BUCKET, "Key": f"sessions/{ID}/{kind}.json", "Body": ANY,
                "ContentType": "application/json", "CacheControl": "private, no-store", "ServerSideEncryption": "AES256",
                "ExpectedBucketOwner": OWNER, "IfNoneMatch": "*",
            })
        with patch.object(storage, "service", return_value=service), \
                patch.object(storage, "uuid4", return_value=UUID(ID)):
            response = await self.api.post("/sessions", headers=self.headers, json={
                "full_text": "नमस्कार. Meeting notes.", "summary": "Action items.", "summary_source": "gemini",
            })
        self.assertEqual(response.status_code, 201)
        self.assertEqual(response.headers["cache-control"], "no-store")
        data = response.json()
        self.assertEqual(data["session_id"], ID)
        self.assertEqual(data["expires_in"], 300)
        for url in data["downloads"].values():
            parsed = urlparse(url)
            self.assertEqual(parsed.scheme, "https")
            query = parse_qs(parsed.query)
            self.assertEqual(query["X-Amz-SignedHeaders"], ["host"])
            self.assertEqual(query["X-Amz-Expires"], ["300"])
            self.assertIn("attachment", query["response-content-disposition"][0])
        stub.assert_no_pending_responses()

    async def test_saved_json_preserves_text_summary_and_metadata_without_access_code(self):
        client = private_client()
        service = self.service(client)
        payload = storage.SessionPayload(full_text="नमस्कार.", summary="Summary", summary_source="bedrock",
                                         local_session_id="browser-id", room="ABC-DEF")
        with patch.object(storage, "uuid4", return_value=UUID(ID)):
            result = await service.save(payload)
        self.assertEqual(result["session_id"], ID)
        documents = [json.loads(call.kwargs["Body"]) for call in client.put_object.call_args_list]
        self.assertEqual(documents[0]["full_text"], "नमस्कार.")
        self.assertEqual(documents[0]["metadata"]["local_session_id"], "browser-id")
        self.assertEqual(documents[1]["summary"], "Summary")
        self.assertEqual(documents[1]["source"], "bedrock")
        self.assertNotIn(CODE, json.dumps(documents))

    async def test_links_can_be_refreshed_only_for_a_complete_session(self):
        service, stub = self.stub_service()
        for kind in ("complete", "transcript", "summary"):
            stub.add_response("head_object", {"ContentLength": 50}, {
                "Bucket": BUCKET, "Key": f"sessions/{ID}/{kind}.json", "ExpectedBucketOwner": OWNER,
            })
        with patch.object(storage, "service", return_value=service):
            response = await self.api.get(f"/sessions/{ID}/downloads", headers=self.headers)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.json()["downloads"]), {"transcript", "summary"})
        stub.assert_no_pending_responses()

    async def test_unsafe_bucket_configuration_stops_before_upload_or_signing(self):
        changes = [
            ("get_bucket_versioning", {"Status": "Enabled"}),
            ("get_bucket_lifecycle_configuration", {"Rules": []}),
            ("get_bucket_location", {"LocationConstraint": "us-west-2"}),
            ("get_public_access_block", {"PublicAccessBlockConfiguration": {"BlockPublicAcls": True}}),
            ("get_bucket_ownership_controls", {"OwnershipControls": {"Rules": [{"ObjectOwnership": "ObjectWriter"}]}}),
            ("get_bucket_encryption", {"ServerSideEncryptionConfiguration": {"Rules": [{
                "ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "aws:kms"}
            }]}}),
        ]
        for method, response in changes:
            with self.subTest(method=method):
                client = private_client()
                getattr(client, method).return_value = response
                service = self.service(client)
                with self.assertRaises(storage.StorageConfigurationError):
                    await service.save(storage.SessionPayload(full_text="Notes"))
                client.put_object.assert_not_called()
                client.generate_presigned_url.assert_not_called()

    async def test_privacy_cache_rechecks_and_rejects_later_public_configuration(self):
        client = private_client()
        service = self.service(client)
        payload = storage.SessionPayload(full_text="Notes")
        await service.save(payload)
        await service.save(payload)
        self.assertEqual(client.get_public_access_block.call_count, 1)
        service._private_until = 0
        client.get_public_access_block.return_value = {"PublicAccessBlockConfiguration": {}}
        with self.assertRaises(storage.StorageConfigurationError):
            await service.save(payload)
        self.assertEqual(client.put_object.call_count, 6)

    async def test_partial_write_failure_returns_no_download_links_or_raw_error(self):
        client = private_client()
        client.put_object.side_effect = [None, ClientError({
            "Error": {"Code": "AccessDenied", "Message": "SECRET provider text"}
        }, "PutObject")]
        service = self.service(client)
        with patch.object(storage, "service", return_value=service), \
                self.assertLogs("vani.storage", "WARNING") as logs:
            response = await self.api.post("/sessions", json={"full_text": "PRIVATE notes"}, headers=self.headers)
        self.assertEqual(response.status_code, 503)
        client.generate_presigned_url.assert_not_called()
        self.assertNotIn("SECRET", response.text + "\n".join(logs.output))
        self.assertNotIn("PRIVATE", "\n".join(logs.output))
        self.assertNotIn(CODE, "\n".join(logs.output))

    async def test_missing_session_returns_safe_404_when_reported_by_s3(self):
        client = private_client()
        client.head_object.side_effect = ClientError({"Error": {"Code": "404", "Message": "hidden"}}, "HeadObject")
        service = self.service(client)
        with patch.object(storage, "service", return_value=service):
            response = await self.api.get(f"/sessions/{ID}/downloads", headers=self.headers)
        self.assertEqual(response.status_code, 404)
        client.generate_presigned_url.assert_not_called()

    async def test_timeout_does_not_release_running_worker_slots(self):
        client = private_client()
        service = self.service(client, timeout=0.02)
        release = threading.Event()
        count = 0
        lock = threading.Lock()

        def blocked_put(**_kwargs):
            nonlocal count
            with lock:
                count += 1
            release.wait(timeout=1)
            raise RuntimeError("SECRET late failure")

        client.put_object.side_effect = blocked_put
        try:
            results = await asyncio.gather(
                service.save(storage.SessionPayload(full_text="First")),
                service.save(storage.SessionPayload(full_text="Second")), return_exceptions=True,
            )
            self.assertTrue(all(isinstance(result, TimeoutError) for result in results))
            with self.assertRaises(storage.StorageBusyError):
                await service.save(storage.SessionPayload(full_text="Third"))
            self.assertEqual(count, 2)
        finally:
            release.set()
            await asyncio.sleep(0.03)

    async def test_timeout_api_message_preserves_local_copy_and_does_not_claim_failure(self):
        fake = SimpleNamespace(save=AsyncMock(side_effect=TimeoutError))
        with patch.object(storage, "service", return_value=fake):
            response = await self.api.post("/sessions", json={"full_text": "Notes"}, headers=self.headers)
        self.assertEqual(response.status_code, 504)
        self.assertIn("may have completed", response.json()["detail"])

    async def test_slow_s3_save_does_not_block_audience_captions(self):
        client = private_client()
        service = self.service(client)
        entered, release = threading.Event(), threading.Event()
        incoming, outgoing = asyncio.Queue(), asyncio.Queue()

        def slow_put(**_kwargs):
            entered.set()
            release.wait(timeout=1)
            return {"ETag": '"test"'}

        client.put_object.side_effect = slow_put
        scope = {
            "type": "websocket", "asgi": {"version": "3.0"}, "scheme": "ws",
            "path": "/ws/audience/phase3-test", "raw_path": b"/ws/audience/phase3-test",
            "root_path": "", "query_string": b"", "headers": [], "subprotocols": [],
            "client": ("test", 123), "server": ("test", 80),
        }
        with patch.object(storage, "service", return_value=service), \
                patch.object(main.manager, "_client", return_value=None):
            save = asyncio.create_task(self.api.post("/sessions", json={"full_text": "Meeting notes."},
                                                    headers=self.headers))
            websocket = asyncio.create_task(main.app(scope, incoming.get, outgoing.put))
            try:
                deadline = asyncio.get_running_loop().time() + 0.5
                while not entered.is_set() and asyncio.get_running_loop().time() < deadline:
                    await asyncio.sleep(0.005)
                self.assertTrue(entered.is_set())
                incoming.put_nowait({"type": "websocket.connect"})
                self.assertEqual((await asyncio.wait_for(outgoing.get(), 0.5))["type"], "websocket.accept")
                await main.manager.broadcast("phase3-test", "live caption")
                self.assertEqual(await asyncio.wait_for(outgoing.get(), 0.5), {
                    "type": "websocket.send", "text": "live caption",
                })
                self.assertFalse(save.done())
            finally:
                release.set()
                incoming.put_nowait({"type": "websocket.disconnect", "code": 1000})
                await asyncio.wait_for(websocket, 0.5)
                response = await asyncio.wait_for(save, 0.5)
        self.assertEqual(response.status_code, 201)


if __name__ == "__main__":
    unittest.main()
