# Phase 4 validation — 20 December 2026

The [Phase 4 GitHub Actions run](https://github.com/Priya-1800/Vani.ai/actions/runs/50586641957) passed **93 Python tests and 11 frontend tests** for commit `158ddb0`. This includes the previous 60 Python regressions, ten parser cases and 23 batch/provider cases, including the bounded response and separate server-only signing key checks. The real shared-Redis integration case ran in CI.

The [Vercel Phase 4 preview build](https://github.com/Priya-1800/Vani.ai/actions/runs/50586641988) succeeded with Python 3.12. A separate CI step checks flat-module imports with AWS disabled and confirms that boto3 is not imported. This also fixes a missing rate_limit import in the older flat fallback path.

Coverage includes:
- Speakers numbered from one, Unicode/punctuation alignment using speaker segments and word items, missing/invalid labels, silence, decimal timestamps, millisecond SRT carry and zero-duration cues.
- Real boto3 SigV4 POST policies with exact byte limits, encryption and fixed object keys; real botocore request-schema stubs for owner-checked HEAD/COPY and Transcribe start/get/conflict calls.
- Feature-off behavior without AWS initialization; independent USE_TRANSCRIBE/USE_S3 flags; access-code checks; unsupported files/languages/speaker counts; signed-ticket tampering/expiry and required retention.
- Unique protected input copies and duplicate job reuse; expected result-key reads; wrong-bucket rejection; safe failures/timeouts; expired/oversized results and private cache headers.
- Frontend checks that metadata alone goes to FastAPI, file bytes alone go to S3 without the host code, no browser storage is used, all three downloads are generated locally, failures clear credentials, and last-job recovery does not start another job.
- Existing live-caption WebSocket, Gemini/Bedrock summary, S3 session and real shared-Redis tests remain in the suite.

No actual S3 bucket, CORS rule, lifecycle rule, IAM role, job, audio upload, provider inference or paid service was created/exercised. Policies were checked as JSON and against documented action/resource support, not evaluated in an AWS account.

The local Windows host uses a timer-only asyncio harness with real worker threads and SDK stubs because its socket event-loop setup is restricted. The principal evidence is standard Ubuntu/Python 3.12 CI, including a real temporary Redis service. The local harness also passed 93 cases with only the real-Redis case skipped. Local Python syntax and JavaScript checks passed; the new frontend component tests run under Node without paid services.

The preview deployment URL was emitted by the successful build, but the browser retrieval tool could not open its page/API. Full visual interaction, a real browser-to-S3 CORS exchange, live IAM/Transcribe behavior and transcription accuracy remain unverified. Do not treat a green build as evidence of live AWS access.

Run the committed suite on a normal machine:
```bash
python -X utf8 -m unittest discover -s tests -v
node --test tests/test_cloud_ui.cjs tests/test_audio_upload.cjs
```

Use the isolated environment in the CI workflow; its AWS feature flags remain false, keys are empty and service calls are stubbed. The integration test uses the workflow's disposable Redis container.

Current free-only constraint: USE_TRANSCRIBE=false; no AWS resources were provisioned. Verify the actual account plan, eligible credits, private bucket, policies and retention before any future live test. See [setup and cost/cleanup guidance](aws-transcribe-setup.md).
