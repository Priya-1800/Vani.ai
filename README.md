# Vani.ai

Real-time multilingual captioning for talks and meetings, built with FastAPI and WebSockets. A presenter streams microphone audio, viewers join a room for live captions, and the transcript can become an executive summary with action items.

**Live demo:** [vani-ai-kappa.vercel.app](https://vani-ai-kappa.vercel.app)

Built by **Priya Thakur** (AI/ML, backend, systems and research) and **Vaishali Nikalje** (frontend and UI/UX) as a final-year capstone. The project was published at **ImCReTE 2026** in the paper *“Vani.ai Next Generation Multilingual Streaming Using Websockets and Edge Fallback”*.

**Integration status:** Phases 0–5 are implemented on `aws-integration` in [draft PR #9](https://github.com/Priya-1800/Vani.ai/pull/9). Production `main` remains unmerged and unchanged by this work. AWS flags default to false; no live AWS resources or billable calls were created. Account eligibility, credits and live permissions remain unverified.

## Features

- **Live captions:** partial and final Speechmatics results, streamed to the presenter and everyone in the same room.
- **Speaker labels:** Speechmatics speaker diarization displays labels such as “Speaker 1”.
- **Custom glossary:** domain terms are sent as Speechmatics `additional_vocab`.
- **50+ language choices:** the frontend offers more than 50 language choices. Recognition depends on Speechmatics support for the selected language; audience translation runs separately in the browser.
- **On-device Whisper fallback:** the presenter loads `whisper-base.en`; a network-offline event navigates to the edge page, which uses `whisper-tiny.en`. These existing models are **English-only**. Download and open the edge page while online first: a first-time model/CDN download cannot work without a connection. Browser caching, available memory and device speed affect offline operation; this is not a guarantee of uninterrupted captioning or offline audience delivery.
- **Summaries and action items:** `POST /generate_summary` uses Gemini by default or optional Bedrock, with a basic extractive fallback when cloud providers are unavailable.
- **Audience tools:** transcript Q&A, reactions, browser-local history and TXT export.
- **Optional private snapshots:** explicit encrypted S3 JSON saves with a completion marker and expiring downloads.
- **Optional audio-file transcription:** direct browser-to-S3 uploads, speaker numbers/timestamps and TXT/SRT/JSON exports; disabled by default.

## Architecture today

```mermaid
flowchart TD
    P["Presenter browser"] -->|"16 kHz PCM: /ws/audio"| A["FastAPI: app/main.py"]
    A <-->|"AudioPipeline: app/processor.py"| S["Speechmatics live API"]
    A --> M["ConnectionManager: app/connection.py"]
    M <-->|"Optional cross-instance pub/sub"| R["Redis"]
    M -->|"/ws/audience/{room}"| U["Audience browsers"]
    P -->|"POST /generate_summary"| A
    U -->|"POST /ask"| A
    A -->|"USE_S3=true + access code"| C["Session storage: app/storage.py"]
    C --> S3["Private S3 session JSON"]
    P -->|"Presigned download"| S3
    A --> H["Provider selection: app/summarizer.py"]
    H -->|"Default or fallback"| G["Gemini: app/ai.py"]
    H -->|"USE_BEDROCK=true"| B["Bedrock Converse"]
    P -->|"Offline event: edge_test.html"| E["Whisper in the browser"]
```

The diagram above covers live captions, summaries and snapshots. The Phase 4 diagram below completes the architecture with the direct-upload batch path. Optional AWS services are implemented but disabled.

Audience translation currently sends caption text from the browser to a Google Translate endpoint. Redis is optional for a single local process; use it when presenter and audience connections can land on different processes or serverless instances.

## Repository layout

| Path | Purpose |
| --- | --- |
| `app/main.py` | FastAPI entry point, HTML routes, HTTP endpoints and WebSockets |
| `app/ai.py` | Async Gemini calls, model selection and text-only fallback |
| `app/summarizer.py` | Summary provider interface, Bedrock Converse and provider fallback |
| `app/storage.py` | Private S3 session snapshots and short-lived download links |
| `app/transcription.py` | Signed direct uploads, protected input copies and batch orchestration |
| `app/transcription_provider.py` | Batch provider contract and Amazon Transcribe adapter |
| `app/transcript_parser.py` | Speaker/timestamp normalization and TXT/SRT data |
| `static/upload.html` | Audio selection, status polling and local downloads |
| `app/processor.py` | Speechmatics audio pipeline and caption/speaker parsing |
| `app/connection.py` | Room connections, reactions and optional Redis pub/sub |
| `app/database.py` | Empty placeholder; no database setup is required |
| `static/index.html` | Committed landing page, served at `/` and `/index.html` |
| `static/presenter.html`, `static/audience.html` | Presenter and viewer interfaces |
| `edge_test.html` | On-device Whisper test/fallback page |
| `static/css/`, `static/js/`, `static/assets/` | Committed frontend resources |
| `requirements.txt` | Production backend dependencies |
| `requirements-dev.txt`, `pytest.ini`, `tests/` | Isolated pytest, SDK-stub and frontend component tests |
| `docs/`, `iam/`, `infra/` | Setup, validation, scoped IAM and retention/CORS examples |
| `.env.example` | Safe configuration template; contains no credentials |

The backend lives inside `app/`, not at the repository root. Start it as `app.main:app`.

## Local setup

These commands select the unmerged integration branch so a fresh clone includes these changes. Use the pinned Python **3.12** (the code requires at least 3.11), Git, and a modern browser with microphone and WebAssembly support.

### Windows PowerShell

```powershell
git clone https://github.com/Priya-1800/Vani.ai.git
cd Vani.ai
git switch aws-integration
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
# Edit .env in your editor; keep your real keys private.
.\.venv\Scripts\python.exe -X utf8 -m uvicorn app.main:app --reload
```

CI and Vercel read `.python-version`, pinned to 3.12. Calling the virtual environment's Python directly avoids PowerShell activation-policy issues. UTF-8 mode keeps the existing emoji log messages working in Windows terminals.

### macOS / Linux

```bash
git clone https://github.com/Priya-1800/Vani.ai.git
cd Vani.ai
git switch aws-integration
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
# Edit .env in your editor; keep your real keys private.
.venv/bin/python -X utf8 -m uvicorn app.main:app --reload
```

### Try it

1. Open [http://localhost:8000/](http://localhost:8000/). Allow the microphone when requested. Use localhost locally and HTTPS on hosted sites.
2. Add your Speechmatics API key and real-time WebSocket URL to `.env`, then restart the server. Add `GEMINI_API_KEY` for AI summaries/Q&A. No AWS account is needed for the existing app.
3. Open `/presenter.html`, generate an invite code, choose the spoken language and optional glossary, and start the microphone.
4. Open `/audience.html` in another tab, enter the same code, and join. Choose a translation language if needed.
5. Stop the session and generate a summary. The frontend marks a basic fallback summary when Gemini is unavailable.
6. To try local Whisper, open `/edge_test.html` while online, boot the local model and allow it to finish downloading before testing offline.

You can open the pages and use the extractive summary fallback without provider credentials. **Cloud live captions require Speechmatics credentials.** Edge fallback requires its browser-side dependencies to be available.

## Environment variables

The [complete environment inventory](docs/environment-and-resources.md) lists all 47 active settings: 43 added and four reused, plus aliases/test settings and the removed unused `APP_API_KEY`.

Copy `.env.example` to `.env`; never commit the filled-in file. The backend reads configuration from environment variables using python-dotenv locally. Hosting secrets belong in the host's environment settings.

| Variable | Default | Purpose |
| --- | --- | --- |
| `SPEECHMATICS_API_KEY` | Empty | Required for cloud live captioning |
| `SPEECHMATICS_URL` | Empty | Real-time WebSocket endpoint for your Speechmatics region |
| `GEMINI_API_KEY` | Empty | Summaries and audience Q&A; absent/failed calls use extractive fallback |
| `GEMINI_MODEL` | Empty | Optional preferred model, such as `gemini-2.5-flash` if available to your key. The existing helper chooses an available Flash model when needed |
| `SUMMARY_TIMEOUT_S` | `25` | Total summary provider budget in seconds, including discovery and backoff (0.1–120) |
| `SUMMARY_ATTEMPT_TIMEOUT_S` | `10` | Per-attempt timeout in seconds (0.1–60), bounded by the total budget |
| `SUMMARY_MAX_ATTEMPTS` | `2` | Total attempts including the original request (1–3) |
| `SUMMARY_RETRY_BASE_S` | `0.5` | Initial exponential retry delay in seconds (0–5); delay is capped at 5 seconds |
| `REDIS_URL` | Empty | Optional locally; required to share room messages across processes/instances |
| `KV_URL` | Empty | Legacy Redis URL alias, used only if `REDIS_URL` is absent |
| `USE_BEDROCK` | `false` | Opt-in Bedrock-first summaries with Gemini fallback |
| `AWS_REGION` | Unset; template uses `ap-south-1` | Bedrock API region; `AWS_DEFAULT_REGION` is a fallback alias |
| `BEDROCK_MODEL_ID` | Empty | Explicit Converse-compatible model ID or inference profile ID/ARN |
| `BEDROCK_TIMEOUT_S` | `6` | Bedrock wait in seconds (0.1–20), capped at half the overall summary budget |
| `BEDROCK_MAX_OUTPUT_TOKENS` | `768` | Generated-token cap (64–2048) |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN` | Empty | Optional server-only credentials; boto3 also supports roles and temporary credentials |
| `AWS_PROFILE` | Unset | Optional local credential/SSO profile; template example is commented out |
| `USE_S3` | `false` | Optional, access-code-protected cloud session snapshots |
| `S3_REGION` | Template: `ap-south-1` | Bucket region; falls back to AWS_REGION/AWS_DEFAULT_REGION if absent |
| `S3_BUCKET` | Empty | Dedicated dotless, lowercase bucket name |
| `S3_EXPECTED_BUCKET_OWNER` | Empty | Expected 12-digit account ID, required to prevent using the wrong bucket owner |
| `SESSION_STORAGE_API_KEY` | Empty | Separate server-configured host access code, at least 32 bytes; not an AWS credential |
| `S3_PRESIGNED_URL_TTL_S` | `300` | Requested download lifetime (60–900 seconds) |
| `S3_TIMEOUT_S` | `10` | Server wait for a cloud operation (1–30 seconds) |
| `S3_MAX_TRANSCRIPT_CHARS` | `500000` | Cloud transcript limit (1,000–2,000,000 characters); summary API retains its 60,000-character limit |
| `USE_TRANSCRIBE` | `false` | Optional direct-S3 audio upload and batch speaker transcription |
| `TRANSCRIBE_REGION` | `ap-south-1` | Must match the S3 bucket region |
| `TRANSCRIBE_DATA_ACCESS_ROLE_ARN` | `Empty` | Dedicated service data role in the same account |
| `TRANSCRIBE_JOB_PREFIX` | `vani-preview` | Stable deployment job prefix; align IAM reads |
| `TRANSCRIBE_UPLOAD_SIGNING_KEY` | `Empty` | Distinct server-only secret, at least 32 bytes; never share |
| `TRANSCRIBE_MAX_FILE_MB` | `25` | File size limit, 1–100 MB |
| `TRANSCRIBE_UPLOAD_TTL_S` | `300` | Signed upload lifetime, 60–900 seconds |
| `TRANSCRIBE_REQUEST_TIMEOUT_S` | `15` | AWS worker wait, 1–30 seconds |
| `TRANSCRIBE_JOB_TIMEOUT_S` | `1800` | Waiting deadline, 60–7200 seconds; does not cancel AWS |
| `TRANSCRIBE_UPLOADS_PER_HOUR` | `5` | Signed-upload requests per IP/hour |
| `TRANSCRIBE_STARTS_PER_HOUR` | `3` | Start requests per IP/hour |
| `TRANSCRIBE_STARTS_PER_DAY` | `10` | Global start requests/day; upload cap is twice this |
| `TRANSCRIBE_POLLS_PER_MINUTE` | `60` | Status requests per IP/minute |

`.gitignore` ignores `.env` and `.env*` while explicitly allowing `.env.example`. The AI routes remain public, with per-IP minute/day limits and a shared combined daily allowance. Vercel requires shared Redis counters and fails closed if they are unavailable; local single-process development can use bounded in-memory counters. See the security guide before exposing paid providers. The old `APP_API_KEY` template entry was removed because it did not protect those endpoints.

## API compatibility

| Route | Transport | Existing request / response |
| --- | --- | --- |
| `/`, `/index.html`, `/presenter.html`, `/audience.html`, `/edge_test.html`, `/legal.html`, `/upload.html` | GET | HTML pages |
| `/ws/audio` | WebSocket | First send `{"source":"en","target":"hi","glossary":[],"room":"default"}`, then binary PCM |
| `/ws/audience/{room}` | WebSocket | Captions for a room; viewers may send reactions |
| `/generate_summary` | POST | `{"full_text":"..."}` → `{"summary":"...","source":"gemini"}` or source `"bedrock"` / `"fallback"` |
| `/ask` | POST | `{"question":"...","transcript":"..."}` → `{"answer":"...","source":"..."}` |
| `/contact` | POST | `{"name":"...","email":"...","message":"..."}` → `{"ok":true}` |
| `/transcribe/config` | GET | Disabled flag or non-secret upload capabilities; no AWS client |
| `/transcribe/upload` | POST | Authenticated metadata → signed S3 form, upload ticket and job ID |
| `/transcribe/start` | POST | Authenticated upload ticket → 202 with job ID/status |
| `/transcribe/{job_id}` | GET | Authenticated status; normalized transcript/SRT on completion |
| `/docs` | GET | Interactive FastAPI documentation |

Summary input must contain non-whitespace text and be at most 60,000 characters. The Phase 1 behavior below preserves existing response formats.

## Reliable summaries (Phase 1)

Gemini model discovery and generation use the SDK's async client, so waiting for a summary yields to caption WebSocket tasks.

- The default is **up to 2 attempts**, with **10 seconds per attempt** and **25 seconds total** including model discovery and retry delays. Retries wait asynchronously with exponential backoff. Invalid environment settings produce a warning and use the documented defaults.
- Temporary transport failures, timeouts, rate limits and selected server errors can be retried. Authentication/permission failures are not retried. An unavailable model can trigger one cache refresh, within the same attempt limit and total budget.
- Empty, whitespace-only, missing/non-string or over-60,000-character transcripts return HTTP **422**, retaining FastAPI's existing `{"detail": [...]}` structure.
- Success still returns `{"summary": "...", "source": "gemini"}`. Missing keys, failed attempts or exhausted timeouts retain the existing extractive fallback with `"source": "fallback"`. No new success fields were added.
- If the application itself cannot produce even a fallback, it returns HTTP **503** with a safe `{"detail": "..."}` message. Raw provider errors are not sent to the browser.
- Logs record completion latency, provider/source, attempt failures and validation rejections. These new summary logs do not include transcript text, API keys or raw provider error messages. Request cancellation is propagated and does not trigger a fallback or another attempt.

**Costs:** a retry can incur another Gemini inference charge. The default permits at most two generation requests per summary, plus model-list requests when discovery/refresh is needed. Disabling SDK retries prevents hidden extra attempts. A request that times out locally may still be processed and billed by the provider. Set `SUMMARY_MAX_ATTEMPTS=1` to disable application retries. No AWS resources, IAM permissions or AWS calls are involved in this phase.

### Run the complete test suite (Phase 5)

The canonical runner is pytest 9. It collects the existing unittest regressions and adds native parameterized pytest cases. Test tooling is separate from production dependencies.

Windows PowerShell:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -X utf8 -m pytest
node --test tests/test_cloud_ui.cjs tests/test_audio_upload.cjs
```

macOS/Linux:

```bash
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -X utf8 -m pytest
node --test tests/test_cloud_ui.cjs tests/test_audio_upload.cjs
```

Use Node 24 for frontend component tests. Phase 5 CI passed **111 Python tests and 11 frontend tests**. The Python suite uses fake credentials, disables real dotenv loading and blocks external connections with pytest-socket; only localhost/Unix sockets are allowed. SDK stubs exercise AWS request schemas and failures without contacting AWS.

CI starts disposable Redis 7 to verify shared counters. Locally, that integration case is skipped unless `TEST_RATE_LIMIT_REDIS_URL` points to a disposable localhost Redis database (CI uses database 15). Never use a database containing useful data. Non-local test Redis URLs are rejected.

Coverage includes caption delivery during pending summaries, deadlines/retries/cancellation, Bedrock→Gemini→extractive fallback, authorization, safe logs, snapshot completion, signed upload bounds, protected copies, duplicate jobs and speaker/timestamp/SRT parsing. Frontend tests use a fake DOM/fetch; they do not establish real browser CORS, microphone or visual behavior.

See [Phase 5 validation](docs/phase5-validation.md) for evidence and limitations. No AWS credentials or paid inference are required.

## Optional Bedrock summaries (Phase 2)

`app/summarizer.py` defines one async provider interface. Gemini reuses the Phase 1 helper. With `USE_BEDROCK=true`, Bedrock Converse runs first in a bounded thread pool; errors, empty/truncated responses, a busy pool or a timeout lead to Gemini. If neither provider succeeds, the existing extractive fallback is returned.

The JSON keys stay `summary` and `source`; a successful Bedrock result has `"source": "bedrock"`. The presenter already accepts this provider value. Its loading/fallback messages now use neutral AI wording.

The shared `SUMMARY_TIMEOUT_S` deadline covers the whole provider chain. Bedrock gets at most `BEDROCK_TIMEOUT_S` or half that overall budget, whichever is smaller, leaving time for Gemini. Two Bedrock threads per process is the hard cap. A locally timed-out AWS call can still finish and be billed; its slot stays occupied until it actually finishes.

AWS clients and credentials are loaded only when Bedrock is explicitly enabled. Missing AWS configuration does not prevent the existing app from working. The template chooses Mumbai (`ap-south-1`) as the API region, keeps the model ID blank and leaves the feature disabled. APAC/global inference profiles can process transcripts outside India; choosing a Mumbai endpoint alone does not promise India-only processing.

A model invocation can incur token charges. A fallback can incur both a Bedrock charge and Gemini charges. No AWS resources are provisioned by this code.

Follow [the Mumbai Bedrock setup guide](docs/aws-bedrock-setup.md) for exact console steps, model access/routing, credential options, costs and cleanup. The scoped runtime policy is [bedrock-nova-lite-mumbai.example.json](iam/bedrock-nova-lite-mumbai.example.json); replace its example account ID before applying it. See [Phase 2 validation](docs/phase2-validation.md) for the 30-test result and host limitations.

## Optional private session snapshots (Phase 3)

Local Save/History remains available. When `USE_S3=true` and storage is fully configured, the presenter also sees **Save to cloud**. This first saves locally, then explicitly asks for the host's cloud access code before uploading a snapshot. No recording/transcript is uploaded automatically on Stop, summary generation or page close.

`app/storage.py` stores `transcript.json`, `summary.json`, and a final `complete.json` marker beneath `sessions/{server_generated_session_id}/`. Links are served only for snapshots with the marker and both documents. Each save creates a new snapshot; it does not overwrite a previous save. A summary not generated yet is stored as empty text with a null source.

The server checks the expected bucket owner, region, all four public-access blocks, disabled ACLs, SSE-S3, disabled bucket versioning and an enabled seven-day lifecycle rule for `sessions/`. AWS work runs in two bounded worker threads per process, so it yields to caption tasks. Privacy checks are cached for at most 60 seconds per process. Uploads explicitly request `AES256` SSE-S3 and conditional creation.

New endpoints:
- `GET /storage/config`: reports only whether optional storage is configured; initializes no AWS client.
- `POST /sessions`: requires `Authorization: Bearer <cloud-access-code>`; saves a snapshot and returns its ID, transcript/summary download URLs and requested expiry.
- `GET /sessions/{session_id}/downloads`: requires the same code; verifies both files exist and creates fresh links.

`/generate_summary` retains its existing response. The new routes require a separate, server-only `SESSION_STORAGE_API_KEY`; browser users enter that code, never AWS credentials. This is a shared trusted-host access code, not per-user accounts: all holders are authorized to access saved sessions. Download links are bearer credentials and work without the access code until they expire, normally up to 5 minutes. Temporary AWS credentials may shorten that time.

Saved browser history retains only the cloud session ID/reference, not access codes or signed URLs. Its cloud-download action asks for the code again. Deleting browser history does not delete S3 objects. The required lifecycle rule makes cloud files eligible for deletion after seven days; S3 deletion is asynchronous and has no exact completion deadline. Link expiry does not delete files or downloaded copies.

No bucket or policy is created automatically. Leave storage disabled until the private bucket and scoped IAM policy are ready. S3 storage, requests and data transfer can incur charges. A failed/timed-out multi-object save can leave a partial or completed snapshot; local Save is preserved and no download links are returned for an incomplete pair.

Follow [the Mumbai S3 setup guide](docs/aws-s3-session-setup.md) for exact console steps, the access code, environment settings, cost planning and cleanup. Customize the [runtime IAM policy](iam/s3-session-storage.example.json) and [defensive bucket policy](iam/s3-session-bucket-policy.example.json) for your dedicated bucket. See [Phase 3 validation](docs/phase3-validation.md) for checks and remaining limitations.

## Optional audio-file transcription (Phase 4)

Open **Upload audio** from the home page or presenter sidebar. When explicitly configured/enabled, upload MP3/WAV/M4A/FLAC (25 MB default), choose one of 14 listed languages or auto-detection of the dominant language, and choose 2–10 expected maximum speakers. Live-caption language support is unchanged.

The browser sends file bytes directly to a private regional S3 endpoint using a size-bound, encrypted presigned POST. FastAPI handles metadata, opaque signed tickets and text results. The trusted-host access code goes only to FastAPI; a separate server-only signing key protects upload tickets. No code or ticket is saved in browser storage.

A unique, ETag-checked S3 copy protects a job's input from upload reuse. Amazon Transcribe runs asynchronously through a provider interface with speaker labels enabled. The page polls status and exports TXT, millisecond SRT and normalized JSON using local browser downloads. Retrying the same ID reuses a job; a new upload is a new job and can incur another charge.

```mermaid
flowchart TD
    U["Upload page"] -->|"Metadata and status"| A["FastAPI"]
    U -->|"Direct signed file POST"| I["Private S3 audio"]
    A -->|"Start with protected input"| T["Amazon Transcribe"]
    I --> T
    T --> O["Private S3 result JSON"]
    O --> A
    A -->|"Speaker transcript + downloads"| U
```

All private routes require the shared host code and Redis-backed limits on Vercel. This remains group access, not per-user accounts. Uploaded audio and processing copies expire after 3 days; results after 7 days, using required prefix lifecycle rules. S3 deletion is asynchronous. Stopping the page or timing out does not cancel or stop billing for an AWS job. The app does not enforce an audio-duration or dollar limit.

**No paid AWS usage has been authorized or performed. USE_TRANSCRIBE remains false.** The page displays a disabled notice until account eligibility and private AWS setup are verified. USE_S3 can remain false because batch transcription has its own feature flag.

Follow [the Mumbai Transcribe setup guide](docs/aws-transcribe-setup.md) for exact console instructions, CORS, IAM/runtime/service-role policies, all environment variables, cost considerations and cleanup. [Phase 4 validation](docs/phase4-validation.md) records tests and limits. A future Speechmatics batch adapter can use the provider contract; it is not implemented here.

## Data and privacy

Presenter history is saved to this browser's localStorage when the presenter uses Save. Audience history is saved locally when leaving/closing the viewer page. Settings and profile also stay in localStorage. Clearing browser storage removes this history; there are no user accounts or cross-device history.

Live-caption audio is sent to Speechmatics; summaries send transcript text to the configured provider(s), and Q&A sends it to Gemini; audience translation sends caption text to the translation service. Once loaded, the edge Whisper model processes audio on the device, but initial model/library downloads require network access. Local mode does not broadcast captions to disconnected audience devices.

If Redis is configured, room messages pass through it and the contact form retains up to 500 messages in `vani:contact`. Without Redis, contact messages are not retained. Contact logs contain status/error types only, without names, emails or message text. AI IP-derived rate counters expire within about one day. Existing code can log room/glossary information and provider errors. Avoid confidential recordings or messages without participants' consent.

**Optional S3 snapshots and gated audio-file transcription are implemented.** Live audio is not recorded by the live-caption route; explicitly uploaded files use Transcribe and the separate retention rules above. Neither AWS feature is enabled by default.

## Security fixes and free-only operation

**No out-of-pocket AWS spending is authorized.** Keep all AWS flags false. No account budget, lifecycle rule, IAM identity, S3 object or model request is created automatically. AWS credits cover eligible usage only; verify the actual account plan, balance and expiry before considering a live test. Do not upgrade to Paid to run this project.

See [security validation](docs/security-validation.md) for historical checks and [Phase 5 validation](docs/phase5-validation.md) for the current 111 Python / 11 frontend results, and [security and free-usage setup](docs/security-and-free-usage.md) for zero-spend email alerts (free without actions/reports), per-IP/global AI limits, Vercel shared-Redis requirements, scoped IAM policies, seven-day retention and credential rotation/OIDC limitations. Gemini/Speechmatics and any existing Redis host have separate quotas and billing; AWS credits do not establish that those services are free.

The AI limits default to summary 5/minute and 30/day per IP, Q&A 20/minute and 100/day per IP, and 200 requests/day combined across all clients when Redis is used. These are request limits, not a dollar cap. Excess requests receive 429 with Retry-After. Captions and existing successful API response shapes are unchanged.

## Deployment and costs

The existing demo uses Vercel. Its workflow in `.github/workflows/deploy.yml` deploys pushes to `main`; pull requests targeting `main` can create previews. Work on `aws-integration` is kept separate from production.

For the existing deployment:

1. Use `vercel link` and configure repository Actions secrets `VERCEL_TOKEN`, `VERCEL_ORG_ID` and `VERCEL_PROJECT_ID`.
2. Set Speechmatics/Gemini keys and `REDIS_URL` in the Vercel project's environment variables. Keep preview credentials separate from production credentials.
3. Ensure Fluid compute is enabled for WebSocket hosting. See [Vercel's WebSocket documentation](https://vercel.com/docs/functions/websockets).
4. `vercel.json` currently requests a 300-second function duration. Browsers already reconnect after socket drops; a new Speechmatics session can restart speaker numbering and lose some audio around reconnection.

**Potential charges today:** Speechmatics audio processing, Gemini requests, Redis operations/storage, and hosting usage, depending on your accounts and allowances. Whisper has no inference API bill, but uses device CPU/memory and downloads model files.

**AWS resources created through Phase 5: none.** No live IAM policy, budget, bucket, object or batch job was provisioned. Setup files are examples, not deployed resources. Optional Bedrock summaries are implemented in Phase 2; its setup guide includes console instructions, a scoped policy, costs and cleanup. Private S3 snapshots are implemented in Phase 3; direct audio upload/Transcribe is implemented behind its disabled flag in Phase 4.

## AWS setup, cost planning and handover

Mumbai (`ap-south-1`) is the chosen region for this Pune-based project. Verify model routing: cross-region profiles can process outside India. Keep flags false under the no-out-of-pocket-cost requirement. These guides contain exact console steps and scoped IAM examples for a later eligible setup; none has been applied to the account.

| Setup | Console instructions and least-privilege examples |
| --- | --- |
| Bedrock access, availability and routing | [Bedrock guide](docs/aws-bedrock-setup.md), [runtime policy](iam/bedrock-nova-lite-mumbai.example.json) |
| Private sessions and retention | [S3 guide](docs/aws-s3-session-setup.md), [runtime policy](iam/s3-session-storage.example.json), [bucket policy](iam/s3-session-bucket-policy.example.json) |
| Uploads, CORS and batch Transcribe | [Transcribe guide](docs/aws-transcribe-setup.md), [runtime policy](iam/transcribe-runtime.example.json), [data role](iam/transcribe-data-access.example.json), [trust](iam/transcribe-service-trust.example.json) |
| Limits, credentials and free email-only alerts | [Security/free-only guide](docs/security-and-free-usage.md) |
| Estimates and safe removal | [Costs and cleanup](docs/costs-and-cleanup.md) |
| Every setting and resource | [Final inventory](docs/environment-and-resources.md) |
| Resume and interview explanation | [Resume/interview notes](docs/resume-and-interview.md) |

The cost guide uses explicitly assumed planning rates, not a verified Mumbai quote or spending cap. Actual credits, plan, model entitlement and third-party quotas need private verification before activation. Request limits, timeouts and budget emails do not guarantee zero spending. A flag does not revoke issued S3 permissions or stop running jobs.

## Phased AWS integration

| Phase | Scope |
| --- | --- |
| 0 | Repository hygiene, setup documentation and tracked-file checks |
| 1 | Reliable summaries without blocking caption streams |
| 2 | Bedrock/Gemini provider interface and fallback |
| 3 | Private S3 session storage and download links |
| 4 | Direct-to-S3 audio uploads and batch transcription |
| 5 | Completed: pytest, isolated SDK-stub regressions, final architecture/setup/cost/cleanup documentation |

Phases were implemented with separate approvals. Phase 5 is complete; the PR remains draft and unmerged for review. AWS activation and a real AWS smoke test remain pending because free-only eligibility and credentials are unverified. Existing successful API response formats are preserved.

## Authors

Priya Thakur · [GitHub](https://github.com/Priya-1800) · [LinkedIn](https://www.linkedin.com/in/priya-thakur-8701a1272)

Vaishali Nikalje · Frontend and UI/UX

A license file is not currently included in this repository.
