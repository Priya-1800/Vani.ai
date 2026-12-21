# Resume and interview notes

These statements describe code implemented on aws-integration, with AWS disabled and verified through SDK stubs/component tests. They do not claim a live AWS deployment.

## Resume bullet

Extended Vani.ai, a FastAPI/WebSocket multilingual captioning platform, with asynchronous AI summaries, configurable Bedrock/Gemini fallback, private S3 sessions and direct-upload speaker transcription; added scoped IAM examples, shared request limits and automated pytest regressions.

Optional supporting bullet: validated provider failures, speaker/timestamp parsing, upload constraints and caption responsiveness with 111 Python tests and 11 frontend component tests, including disposable local Redis and mocked AWS services.

## A short interview explanation

“Vani.ai streams multilingual captions through FastAPI WebSockets and Speechmatics, with on-device Whisper fallback. I extended summaries so slow AI calls yield to caption processing. The provider layer can try Bedrock, fall back to Gemini, then produce an extractive result.

“I added private session snapshots and direct browser-to-S3 audio uploads. A batch provider starts Transcribe and converts speaker/word timestamps into readable text and TXT/SRT/JSON exports. Scoped IAM examples, shared limits, signed upload constraints and retention rules help control access and usage.

“I verified the code with SDK stubs and a disposable Redis service. AWS is still disabled under the project's no-out-of-pocket requirement; actual credits and live permissions need verification.”

## Decisions to explain

| Question | Honest answer |
| --- | --- |
| Why async and bounded threads? | Gemini uses async I/O. Blocking boto3 runs in bounded workers so caption tasks can progress. A timeout cannot kill a running SDK call. |
| Why provider interfaces? | Routes retain their contract while SDK behavior stays in adapters. Speechmatics batch is a future adapter, not implemented. |
| Why direct upload and a protected copy? | Audio avoids FastAPI body limits. Signed forms bind exact size/key/encryption; unique ETag-checked processing copies protect job input from upload reuse. |
| Duplicate jobs? | Stable IDs/native conflicts reuse an existing job. A new upload ID is a new job; copy retries can leave private objects until expiry. |
| Who owns a session? | One trusted group shares a code; there are no per-user accounts. Download URLs are bearer permissions until expiry. |
| What do tests prove? | Functional contracts, SDK schemas, failure paths, parser boundaries and Redis counters; not actual IAM/CORS or model accuracy. |
| Why Resource=\"*\" on start? | StartTranscriptionJob lacks job-resource scoping; region/output/tag conditions narrow it. Get-job and PassRole permissions are separately scoped. |
| Is it guaranteed free? | AWS stays off until actual eligibility is verified. Limits, timeouts and budget emails are not dollar caps. |
| Future improvements? | Account validation under the cost constraint, per-user ownership, refreshed Python OIDC credentials and real browser/audio tests. |

The project brief states publication at ImCReTE 2026. Credit Vaishali Nikalje for frontend/UI collaboration. Avoid claiming production AWS deployment, India-only processing, measured accuracy/latency gains or sole ownership of every original feature.
