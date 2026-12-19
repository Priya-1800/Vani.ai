# Phase 3 validation — 19 December 2026

The [GitHub Actions run](https://github.com/Priya-1800/Vani.ai/actions/runs/50511467768) for commit `8b9066e` passed **45 Python tests and 4 JavaScript component tests**.

The GitHub runner checked out a fresh repository, installed `requirements.txt`, and ran Python 3.12's standard asyncio/unittest runner on Ubuntu, plus Node 24's built-in test runner. This verifies dependency installation and in-process application imports as well as the regression suite. No special local asyncio harness was used for this CI result.

## What is covered

- The 30 previous summary/provider regressions, including existing JSON responses, Bedrock/Gemini fallback, bounded retries/timeouts, cancellation and caption WebSocket delivery.
- 15 storage tests: disabled/unconfigured flags do not initialize AWS; incorrect/missing app access codes cannot save/sign; configuration responses contain no credentials; transcript/source/ID validation.
- Actual boto3/botocore Stubber validation of encrypted conditional PUTs, expected-owner headers and both-object HEAD checks; real SigV4 URL generation with fake credentials. Download links require only the browser's host header and have the configured expiry.
- Unicode transcript/summary metadata preservation, private-bucket checks and cache expiry, safe partial-failure behavior, redacted failure logging and useful timeout messages.
- Real bounded worker threads remain occupied until timed-out work finishes. An in-process audience receives a caption while an S3 write is deliberately blocked. A separate SDK Session/client is initialized inside an S3 worker and reused.
- Four JavaScript VM/component checks: disabled/offline storage stays hidden, codes travel in the Authorization header and are cleared, failed saves show an error without replacing saved metadata, and refreshing links does not create another snapshot.

## Reproduce

From the repository root, after installing application dependencies:

```bash
python -X utf8 -m unittest discover -s tests -v
node --test tests/test_cloud_ui.cjs
```

Use an isolated test environment with Gemini/Redis credentials unset, AWS metadata disabled and AWS flags false, as shown in [the test workflow](../.github/workflows/tests.yml). Tests enable individual features with patched settings and fake clients/credentials. The workflow has read-only repository permissions and receives no application secrets.

## Limits

No real S3 bucket, AWS identity/policy, model request or paid AWS resource was created or exercised by these tests. AWS request schemas and signed-URL parameters are checked; applying the IAM policy and downloading a real object from your account still require the setup guide's smoke check.

The JavaScript tests use a fake DOM and mocked fetch; they do not establish complete browser interaction, microphone capture, Whisper inference or live-provider quality. The bucket/IAM examples were checked for JSON syntax and scope, but have not been evaluated in your AWS account.

The [core Phase 3 preview build](https://github.com/Priya-1800/Vani.ai/actions/runs/50510588145) completed successfully. Preview builds do not enable S3 by themselves or prove live AWS access.

`USE_S3=false` remains the template default; `.env` remains ignored. No production merge was performed. Follow [the Mumbai S3 setup guide](aws-s3-session-setup.md) before enabling storage in a controlled preview.
