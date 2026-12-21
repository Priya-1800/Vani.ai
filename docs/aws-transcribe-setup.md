# Phase 4: private audio upload and batch transcription

**Current setting: USE_TRANSCRIBE=false. No AWS resources or jobs are created by this change.** The user requires no out-of-pocket spending. Treat the console steps below as a setup guide for a future, separately verified Free-plan/credit-eligible experiment, not an instruction to enable billing now. If AWS asks you to upgrade, enable paid-only features, accept a model subscription or buy a plan, stop.

## What the feature does

Open /upload.html from the home page or presenter sidebar. Choose MP3, WAV, M4A or FLAC; choose a listed language or automatic dominant-language detection; choose 2–10 expected maximum speakers. This setting is an upper bound, not a guarantee of that many distinct speakers or an identification of real people.

The current UI offers 14 explicit language codes, including English (India), Hindi and Marathi. Live captioning's existing language support is unchanged. Automatic detection uses Amazon Transcribe's supported dominant-language mode; this is not multilingual code-switch transcription. Verify current regional/language feature support before enabling it.

After entering the trusted-host cloud access code and confirming recording permission:

1. FastAPI validates the metadata and issues a short-lived S3 POST URL plus signed form fields. The S3 policy fixes the random object key, exact file size, content type and SSE-S3 encryption.
2. The browser sends the file directly to S3. No file bytes go through FastAPI. The application code is never sent to S3.
3. FastAPI validates the resulting object's size, metadata, encryption and owner. An owner-checked S3 server-side copy seals a unique input path using the uploaded object's ETag. Reusing the upload permission cannot overwrite an in-flight job's sealed input.
4. Amazon Transcribe runs in the background with ShowSpeakerLabels=true and MaxSpeakerLabels set to the selected value.
5. The page polls status. Completed results become lines such as Speaker 1 [00:03 - 00:09]: text, plus local TXT, SRT and normalized JSON downloads. SRT uses millisecond timestamps.

The code contains a BatchProvider protocol and an AmazonTranscribeProvider adapter. A future Speechmatics batch adapter must implement start/status/result and normalize its own results. It is not implemented here; the existing Speechmatics live-caption provider is unchanged.

## Architecture

```mermaid
flowchart TD
    U["Upload page"] -->|"Metadata, ticket and status"| A["FastAPI"]
    U -->|"Signed POST: file bytes"| I["Private S3 audio"]
    A -->|"Seal input and start"| T["Amazon Transcribe batch"]
    I --> T
    T --> O["Private S3 result JSON"]
    O --> A
    A -->|"Speaker lines and downloads"| U
```

## 1. Verify the AWS plan before creating anything

In AWS Billing and Cost Management home / AWS Settings, privately verify Free versus Paid plan, available credit balance, expiration and eligibility for S3 and standard Amazon Transcribe in Mumbai. Credits are not permanently free service, and AWS credits do not cover Speechmatics, Gemini or an external Redis provider. Do not assume the full $200 was earned.

Keep the flags false until the plan and current offers are verified. Review the free email-only zero-spend alert instructions in [security-and-free-usage.md](security-and-free-usage.md). Those alerts are not a spending stop; no account budget or recipient was created here.

Sources: [AWS plans](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html), [Transcribe pricing](https://aws.amazon.com/transcribe/pricing/).

## 2. Reuse a dedicated private Mumbai S3 bucket

Follow [the S3 guide](aws-s3-session-setup.md) for a dotless, lowercase general-purpose bucket in Asia Pacific (Mumbai), ap-south-1. Keep all four public-access blocks on, ACLs disabled / Bucket owner enforced, SSE-S3 encryption and versioning never enabled. Use a dedicated experiment bucket, not one containing unrelated data.

The batch runtime verifies those controls and these exact enabled prefix-only expiration rules:

| Prefix | Content | Eligible for deletion after |
| --- | --- | --- |
| sessions/ | Optional Phase 3 session snapshots | 7 days |
| uploads/ | Original browser uploads | 3 days |
| audio/ | Unique protected processing copies | 3 days |
| transcriptions/ | Result JSON | 7 days |

Exact configuration: [s3-batch-lifecycle.json](../infra/s3-batch-lifecycle.json).

Console: S3 → your bucket → Management → Lifecycle rules → Create lifecycle rule. For each prefix, use the indicated name/prefix with no tag/size filter, enable expiration of current versions after the stated days, and save. The example also expires noncurrent versions and aborts incomplete multipart uploads; the app itself rejects enabled or suspended versioning.

These rules can delete already-eligible objects. Review existing rules before changing them; the SDK put operation replaces the whole configuration. The batch example includes the Phase 3 sessions/ rule because the common bucket guard still checks it even when USE_S3=false. S3 deletion is asynchronous, not an exact three/seven-day deadline.

The optional [defensive bucket policy](../iam/transcribe-bucket-policy.example.json) denies non-HTTPS access and requires explicit AES256 headers on app-written sessions/uploads/audio. It grants no public access. Do not apply that encryption-header condition to the Transcribe result prefix: Transcribe uses the bucket's default SSE-S3 encryption. Result reads verify AES256 again.

Only the bucket-owner/setup identity edits these controls. [transcribe-bucket-setup.example.json](../iam/transcribe-bucket-setup.example.json) scopes lifecycle/CORS management to this bucket. Replace its example name. Do not attach setup permissions to the application runtime.

Sources: [S3 lifecycle](https://docs.aws.amazon.com/AmazonS3/latest/userguide/how-to-set-lifecycle-configuration-intro.html), [expiration timing](https://docs.aws.amazon.com/AmazonS3/latest/userguide/lifecycle-expire-general-considerations.html).

## 3. Add exact-origin CORS for direct uploads

Open S3 → bucket → Permissions → Cross-origin resource sharing (CORS) → Edit. Customize and paste the JSON array in [s3-batch-cors.example.json](../infra/s3-batch-cors.example.json), then save.

Replace YOUR-EXACT-PREVIEW-DOMAIN with your actual preview origin. An origin includes scheme and hostname, with no path or trailing slash. Keep localhost / 127.0.0.1 only if you develop there. Do not use a wildcard origin to avoid configuring your own URL.

The example permits POST and the content-type header, exposes ETag, and caches preflight checks for 300 seconds. Signed encryption/metadata values are form fields, not browser request headers. The browser lets FormData set its own multipart boundary and appends the file field last.

CORS permits the browser to send/read this cross-origin request; it does not grant S3 access or make a private bucket public. The signed POST policy authorizes only its bound upload. The application access code goes only to FastAPI. TXT/SRT/JSON exports are generated from the API response in browser memory, so they need no public S3 GET permission or download CORS rule.

The app uses the regional S3 endpoint to avoid cross-region redirects breaking browser uploads. A missing origin/expired signature shows a clear upload error rather than automatically requesting a new paid job.

Source: [S3 CORS elements](https://docs.aws.amazon.com/AmazonS3/latest/userguide/ManageCorsUsing.html), [presigned POST constraints](https://docs.aws.amazon.com/boto3/latest/reference/services/s3/client/generate_presigned_post.html).

## 4. Create the service data role and scoped runtime policy

Use an already authorized setup/admin identity. No keys, roles or policies are created automatically.

1. Replace the example account ID, bucket name and region in the policy files. Keep preview separate from production.
2. IAM → Policies → Create policy → JSON: paste [transcribe-data-access.example.json](../iam/transcribe-data-access.example.json). Name it VaniTranscribeDataAccess.
3. IAM → Roles → Create role → Custom trust policy: paste [transcribe-service-trust.example.json](../iam/transcribe-service-trust.example.json). It trusts only transcribe.amazonaws.com, with your SourceAccount and regional SourceArn conditions.
4. Attach VaniTranscribeDataAccess. Name the role VaniTranscribeData. Copy its ARN into TRANSCRIBE_DATA_ACCESS_ROLE_ARN.
5. IAM → Policies → Create policy → JSON: paste [transcribe-runtime.example.json](../iam/transcribe-runtime.example.json). Name it VaniBatchRuntime.
6. Attach VaniBatchRuntime to the dedicated application's existing role/user or temporary-credential identity. Never use the root user or attach broad S3/Transcribe administrator policies.
7. Validate the customized policies. Do not upgrade the account if these controls are unavailable under its current Free plan.

The data role reads only protected audio and writes only result JSON. The runtime can issue encrypted upload permissions, validate/copy input and read results. It cannot administer the bucket, delete objects, list all jobs or pass arbitrary roles. PassRole is limited to VaniTranscribeData and transcribe.amazonaws.com. SDK calls use AllowDeferredExecution=false, so this feature does not enable a deferred job queue.

AWS does not support job-resource scoping for StartTranscriptionJob (or TagResource). Its statement therefore requires Resource="*" but restricts requested region, output bucket, output path and the vani-project=Vani.ai request tag. GetTranscriptionJob is restricted to tagged vani-preview-* job ARNs. Changing TRANSCRIBE_JOB_PREFIX requires updating that read policy; IAM does not enforce the start name prefix through an unsupported resource ARN.

The result-write permission omits an explicit encryption-header condition because the service writes with default SSE-S3. The runtime verifies the bucket's default encryption and the returned object's encryption.

Prefer temporary workload-role credentials. The [credential guidance](security-and-free-usage.md#aws-credentials-on-vercel) explains the existing boto3 chain and why the Vercel Node OIDC helper does not automatically configure Python. No Python OIDC adapter or key rotation was performed here.

Sources: [Transcribe role permissions](https://docs.aws.amazon.com/transcribe/latest/dg/security_iam_id-based-policy-examples.html), [action/resource support](https://docs.aws.amazon.com/service-authorization/latest/reference/list_transcribe.html), [job execution settings](https://docs.aws.amazon.com/transcribe/latest/APIReference/API_JobExecutionSettings.html).

## 5. Server environment variables

Use .env locally or server-only Preview environment settings on the host. .env remains ignored. Leave USE_TRANSCRIBE=false until eligibility, IAM and bucket setup are verified.

Reused: S3_BUCKET, S3_REGION, S3_EXPECTED_BUCKET_OWNER, SESSION_STORAGE_API_KEY, AWS credentials/profile, and the shared Redis limiter configuration. USE_S3 may remain false; the batch feature has its own flag while sharing private-bucket settings.

| Variable | Default / purpose |
| --- | --- |
| USE_TRANSCRIBE | false; explicit batch feature switch |
| TRANSCRIBE_REGION | ap-south-1; must match S3 region |
| TRANSCRIBE_DATA_ACCESS_ROLE_ARN | Empty; required dedicated service role |
| TRANSCRIBE_JOB_PREFIX | vani-preview; stable prefix per deployment |
| TRANSCRIBE_UPLOAD_SIGNING_KEY | Empty; required distinct server-only secret, at least 32 bytes |
| TRANSCRIBE_MAX_FILE_MB | 25; allowed 1–100 MB |
| TRANSCRIBE_UPLOAD_TTL_S | 300; allowed 60–900 seconds |
| TRANSCRIBE_REQUEST_TIMEOUT_S | 15; SDK-worker wait, allowed 1–30 seconds |
| TRANSCRIBE_JOB_TIMEOUT_S | 1800; waiting deadline, allowed 60–7200 seconds |
| TRANSCRIBE_UPLOADS_PER_HOUR | 5 signed-upload requests per IP |
| TRANSCRIBE_STARTS_PER_HOUR | 3 start requests per IP |
| TRANSCRIBE_STARTS_PER_DAY | 10 start requests globally; upload issuance cap is twice this |
| TRANSCRIBE_POLLS_PER_MINUTE | 60 status requests per IP |

Generate a new signing key in your own terminal:

```powershell
.\\.venv\\Scripts\\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
```

Store the output only in TRANSCRIBE_UPLOAD_SIGNING_KEY. Never send it in chat or enter it into the browser. It must differ from the shared presenter access code. Rotating it invalidates pending upload tickets, not jobs already running.

Vercel requires shared Redis for these authenticated routes, just as for the public AI routes. Reuse an already available free allowance; do not purchase Redis for this task. Missing/broken counters fail closed. The rate limits count requests, including retries, rather than dollars or audio minutes. Fixed windows permit boundary bursts.

## 6. Endpoint contract and failure behavior

| Route | Authorization | Behavior |
| --- | --- | --- |
| GET /transcribe/config | None | Disabled flag, or non-secret upload capabilities; no AWS client |
| POST /transcribe/upload | Bearer host code + limits | filename, size_bytes, language, speakers → job_id, signed upload form, opaque upload_ticket |
| POST /transcribe/start | Bearer host code + limits | upload_ticket only → 202 with job_id and status |
| GET /transcribe/{UUID4} | Bearer host code + limits | QUEUED, IN_PROGRESS, COMPLETED, FAILED or TIMED_OUT; normalized result on completion |

No endpoint accepts an arbitrary S3 URI, key, job name or caller-chosen upload ID. The upload ticket binds format, size, language, speakers and expiry using a separate server-only key. All access-code holders remain one trusted group, not separate user accounts.

Completed results contain text, segments (speaker/start/end/text), srt and language. Speakers are numbered from 1. Punctuation attaches to the preceding word; numeric timestamps preserve subtitle milliseconds. Long turns are split into readable cues. The raw AWS JSON read is limited to 10 MB, and the normalized API result to 3 MB to stay within host response limits. Larger results require owner-side retrieval from the private bucket.

Bad input returns 422 or safe 400; wrong codes return 401; limits return 429/Retry-After; missing jobs return 404 where AWS reports not-found; expired missing results can return 410. Missing objects may instead produce AccessDenied without broad ListBucket permission, so the API returns a safe unavailable error rather than guessing. Unusable speaker/timestamp results return 502. Request timeouts return 504 and warn that a job may have started.

Retries use the same job ID. Native duplicate-job conflicts reuse the existing job. Each copy attempt uses a unique protected path, so a racing upload/retry cannot change another job's input. A failed/uncertain start can leave private orphan audio copies; lifecycle expiry covers them. A genuinely new upload creates a new ID and can incur another transcription charge.

Stop waiting and a local timeout do not cancel the AWS job or cap its billing. The page offers Check last job to resume without another start. A reload loses its in-memory code/job reference; retain the displayed ID privately if you need later API/owner-side recovery.

## Cost, privacy and cleanup

No paid service was invoked during implementation. When explicitly enabled, charges can include Transcribe audio processing; S3 storage, POST/COPY/HEAD/GET/control requests and downloads; and external Redis/hosting usage. Sealing temporarily stores a second audio copy. File size is not an enforceable audio-duration limit: a highly compressed file may be long. Job count and timeouts are not dollar limits.

For planning, ten files at the 25 MB limit can temporarily use about 500 MB for originals plus processing copies, excluding results and any retries. Duration, the current Mumbai rate and verified credit eligibility determine transcription cost; use the current [Transcribe pricing](https://aws.amazon.com/transcribe/pricing/) and [S3 pricing](https://aws.amazon.com/s3/pricing/) pages. Do not rely on a historical promotional allowance or minimum-billing rule without checking current account terms.

Live audio, uploaded audio and stored text have different handling; see /legal.html. S3 lifecycle does not erase downloaded copies, provider-side retention or Transcribe job metadata. Review AWS's service data-use policies before sensitive recordings.

To stop new work: set USE_TRANSCRIBE=false and restart/redeploy. Already submitted jobs may continue. Using the owner/setup identity, inspect and delete only this experiment's uploads/, audio/ and transcriptions/ objects if appropriate; otherwise wait for lifecycle expiry. Delete finished test jobs in the Transcribe console when appropriate; removing a job record does not delete your S3 copies. Detach unneeded runtime/service policies and remove unused roles/secrets only after all relevant deployments/jobs are finished. Never delete a shared bucket or unrelated lifecycle rules.

Resources created automatically: none. A future verified setup reuses one private bucket, adds CORS/lifecycle/bucket-policy configuration, one Transcribe service role and scoped policies; each submitted file creates a Transcribe job and private S3 objects. Phase 5 quality/final documentation remains separately approved work.
