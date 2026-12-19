# Phase 3: private S3 session snapshots in Mumbai

This phase adds an optional cloud archive. **Current project constraint: no paid AWS usage. Keep storage off; do not create resources or run billable tests unless the account's Free-plan/credit eligibility is verified.** No bucket, policy or credential is created automatically. `USE_S3=false` remains the default. Existing live captions, edge fallback, local Save/History and summary responses continue to work.

## What is saved and when

The presenter chooses **Save to cloud**. The app first saves the current session locally, asks for the separate host cloud access code, then uploads a snapshot:

- `sessions/{server-generated UUID}/transcript.json`: transcript text, schema version, save time, local-session ID, room, language, host name and optional session start time.
- `sessions/{same UUID}/summary.json`: summary text and provider source. Before summary generation, text is empty and source is null.
- `sessions/{same UUID}/complete.json`: written last; the app checks it before serving either download.

Each click creates a new snapshot; generating a later summary does not update a previous cloud snapshot. Nothing uploads automatically on Stop or page close. Browser history retains the latest cloud reference for that local session, not signed URLs or access codes. Its cloud-download action asks for the access code again.

```mermaid
flowchart TD
    P["Presenter"] --> L["Local browser history"]
    P -->|"Explicit cloud save + access code"| A["FastAPI storage routes"]
    A -->|"Encrypted JSON writes"| S["Private S3 bucket"]
    A -->|"Short-lived download URLs"| P
    P -->|"Direct JSON download"| S
```

The current design uses a shared trusted-host access code, not accounts or per-user ownership. Everyone you give the code to is authorized to access saved sessions whose IDs they have. Do not distribute it to untrusted viewers. S3 remains private; a presigned URL temporarily authorizes its holder. [AWS explains presigned URL access and expiry](https://docs.aws.amazon.com/AmazonS3/latest/userguide/using-presigned-url.html).

## 1. Create a dedicated private bucket

Use your existing AWS setup/admin identity. The application identity will receive only the narrower runtime policy in step 3.

1. Open **Amazon S3 → Buckets → Create bucket**. Choose a **General purpose** bucket and **Asia Pacific (Mumbai), ap-south-1**.
2. Enter a globally unique, lowercase, dotless bucket name such as `vani-sessions-your-unique-suffix`, replacing the suffix with your own value. The application deliberately accepts only letters, numbers and hyphens.
3. Leave **Object Ownership → ACLs disabled / Bucket owner enforced** selected.
4. Leave **Block all public access** selected, with all four individual settings on. Keep account-level protection on as well.
5. For a low-cost learning bucket, leave versioning and Object Lock disabled. This implementation rejects enabled or suspended versioning.
6. Under default encryption, select **Server-side encryption with Amazon S3 managed keys (SSE-S3)**. Do not select SSE-KMS for this implementation.
7. Create the bucket. Do not enable static website hosting.
8. Open the bucket's **Permissions** tab and verify public access is blocked and ownership is Bucket owner enforced. Under **Properties → Default encryption**, verify SSE-S3.
9. From the account menu, copy your 12-digit account ID for `S3_EXPECTED_BUCKET_OWNER`.

Sources: [S3 setup](https://docs.aws.amazon.com/AmazonS3/latest/userguide/GetStartedWithS3.html), [public access blocks](https://docs.aws.amazon.com/AmazonS3/latest/userguide/access-control-block-public-access.html), [disabled ACLs](https://docs.aws.amazon.com/AmazonS3/latest/userguide/ensure-object-ownership.html), [SSE-S3](https://docs.aws.amazon.com/AmazonS3/latest/userguide/specifying-s3-encryption.html).

The backend checks the bucket owner and region before writing, requires the private/encrypted settings above, and explicitly sends `ServerSideEncryption="AES256"`. Privacy-setting checks are cached for at most 60 seconds per process. The runtime cannot change bucket settings itself.

## 2. Apply the defensive bucket policy

Open [`iam/s3-session-bucket-policy.example.json`](../iam/s3-session-bucket-policy.example.json) and replace every example bucket name with the one you created.

In **S3 → your bucket → Permissions → Bucket policy → Edit**, paste the customized policy, validate and save it.

The bucket policy's two statements deny non-HTTPS requests and session PUTs that do not explicitly request SSE-S3. `Principal: "*"` appears only in Deny statements; this policy grants no public access. Keep Block Public Access enabled. The encryption-header condition applies only to writes, so ordinary presigned GET downloads do not need an encryption header. [S3 policy condition examples](https://docs.aws.amazon.com/AmazonS3/latest/userguide/amazon-s3-policy-keys.html).

Use this on the dedicated learning bucket. When editing an existing bucket, preserve its other required statements rather than replacing them blindly.

## 3. Give the application least-privilege permissions

Customize [`iam/s3-session-storage.example.json`](../iam/s3-session-storage.example.json), replacing the bucket name in every resource ARN.

Console path: **IAM → Policies → Create policy → JSON**. Paste the customized runtime policy, resolve validation errors, choose **Next**, name it **VaniSessionStorage**, and create it.

Attach it to the application's dedicated role/user: **IAM → Roles (or Users) → your application identity → Permissions → Add permissions → Attach policies → VaniSessionStorage**. If using the local Identity Center permission set from Phase 2, add the equivalent statements to its custom policy and update the account assignment. Continue using an already configured credential method from [the Bedrock guide](aws-bedrock-setup.md).

The policy permits:

| Permission | Resource / purpose |
| --- | --- |
| GetBucketLocation | This bucket; confirm region |
| GetBucketPublicAccessBlock | This bucket; verify all public access blocks |
| GetBucketOwnershipControls | This bucket; verify disabled ACLs |
| GetEncryptionConfiguration | This bucket; verify SSE-S3 |
| GetBucketVersioning | This bucket; require versioning never enabled |
| GetLifecycleConfiguration | This bucket; require seven-day expiration for sessions/ |
| PutObject | Only `sessions/*`, requiring the AES256 encryption header |
| GetObject | Only `sessions/*`; used by HEAD checks and signed downloads |

It grants no bucket administration, bucket listing, object deletion, KMS, Transcribe or IAM management rights. Bedrock permissions remain a separate policy. [S3 action/resource scope](https://docs.aws.amazon.com/AmazonS3/latest/userguide/access-policy-language-overview.html).

Because listing is deliberately absent, S3 may return AccessDenied rather than NotFound for an unknown object. The API returns a safe storage error in that case instead of guessing whether the file exists.

## Required retention before configuring storage

Follow [the exact lifecycle console steps](security-and-free-usage.md#session-completion-and-seven-day-retention) and apply the reviewed [seven-day rule](../infra/s3-session-lifecycle.json) to the dedicated bucket. The server now requires versioning to have never been enabled and verifies this rule. Runtime IAM includes the two additional read permissions; editing the rule belongs only to the [setup identity](../iam/s3-session-retention-setup.example.json). S3 expiration is asynchronous. Do not paste a lifecycle configuration over unrelated existing rules.

## 4. Configure the server and cloud access code

Copy the non-secret configuration below into the ignored local `.env`, or into the host's server environment settings. Substitute the real bucket name and account ID.

```dotenv
USE_S3=true
S3_REGION=ap-south-1
S3_BUCKET=vani-sessions-your-unique-suffix
S3_EXPECTED_BUCKET_OWNER=111122223333
S3_PRESIGNED_URL_TTL_S=300
S3_TIMEOUT_S=10
S3_MAX_TRANSCRIPT_CHARS=500000
```

Generate a separate application code in your own terminal:

```powershell
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
```

Store it as **`SESSION_STORAGE_API_KEY`** in the server's private `.env`/Secret environment variable. Do not commit it or send it in chat. This is the code entered by a trusted presenter; it is not an AWS access key. The backend requires at least 32 bytes and compares it in constant time.

AWS credentials remain server-only and use boto3's usual role/profile/environment credential chain. Never enter AWS credentials in the cloud-save dialog. Reuse a restricted role/temporary credential source where possible; the Phase 2 guide covers the available methods. Each S3 client has its own SDK Session created in the worker, avoiding shared default-session state with Bedrock workers.

Restart the app after changing configuration. `GET /storage/config` returns only `{"enabled":true}` or false; it creates no AWS client. True means the required process configuration is present, not that AWS permissions have been verified.

For a Vercel preview: **Project → Settings → Environment Variables**. Add configuration and the Secret access code/credentials for **Preview**, scoped to **aws-integration** where supported, then redeploy the preview. A local SSO profile does not transfer its credential cache to Vercel. Keep production disabled until you intentionally approve it.

## 5. Save and download a session

1. Open the presenter page after restart/redeploy. The extra **Save to cloud** button appears only when storage is configured.
2. Capture a transcript. Generate a summary first if you want summary text in this snapshot.
3. Choose **Save to cloud**. Local Save must succeed first; if browser storage is full, free some space in local history.
4. Read the upload notice, paste the application's cloud access code, then choose **Save snapshot**.
5. Use **Download transcript JSON** or **Download summary JSON**. These are direct S3 GET links, not public bucket URLs.
6. In **Saved**, use the cloud-download action to request new links later. The access code is requested again.
7. Using the bucket owner's console identity, check `sessions/{returned session ID}/` contains both JSON documents plus the final `complete.json` marker. Object properties should show SSE-S3 encryption.

New API contract:

| Route | Authentication | Result |
| --- | --- | --- |
| GET /storage/config | None | Enabled flag only; no AWS access |
| POST /sessions | Bearer cloud access code | 201 with `session_id`, `downloads.transcript`, `downloads.summary`, `expires_in` |
| GET /sessions/{UUID}/downloads | Bearer cloud access code | Fresh links after both files are checked |

POST accepts `full_text`, optional `summary`, `summary_source`, `local_session_id`, `room`, `language`, `host` and timezone-aware `started_at`. It does not accept a bucket, object key or caller-chosen cloud session ID. Invalid text or IDs return 422. Wrong/missing codes return 401. Disabled/unconfigured/unavailable storage returns 503. Timeouts return 504 and clearly state that a save may already have completed.

`/generate_summary` and the existing local TXT export keep their existing responses/behavior. This phase stores text JSON; audio uploads remain Phase 4 work.

## Privacy, expiry and failure behavior

- Links last up to the requested 300 seconds by default (allowed range 60–900). Temporary AWS credentials can expire sooner.
- Anyone holding a link can use it until it expires. Do not publish links or include them in logs/screenshots. The app does not persist access codes or signed URLs to localStorage.
- Link expiry does not delete objects or downloaded copies. Disabling storage or rotating the app code stops new app access; it does not revoke already-issued S3 URLs.
- Local-history deletion removes only the browser copy/reference and explicitly says cloud snapshots remain.
- Each click creates a new snapshot; the app does not overwrite previous snapshots and local history tracks the latest reference. Earlier snapshots remain in the bucket.
- Three object PUTs are not a transaction. The final completion marker is required before the app serves downloads. A failed or timed-out save may leave a partial/complete private snapshot even when the UI received no links. Manual retry creates a new ID and can duplicate data; the bucket owner can inspect session metadata to reconcile.
- A running SDK write cannot be stopped by an asyncio timeout. Two in-flight jobs per process cap background work; later requests receive a clear unavailable response while slots are occupied. This is not an account-wide spending cap.
- New storage logs contain safe failure reasons/latency, not transcript text, access codes or signed URLs. Do not enable raw SDK debug logging with sensitive sessions.
- The required lifecycle rule makes all session files, including incomplete saves, eligible for deletion after seven days. Deletion is asynchronous; contact the owner for earlier removal. Audio uploads remain deferred.
- Current cloud references resolve against the configured bucket; keep that bucket/region available if you want old browser references to work.

## Cost and cleanup

S3 costs can include stored bytes, PUT requests, HEAD/GET/control requests and outbound downloads. Each successful snapshot uses three PUTs, including a final completion marker. Link renewal checks three objects; privacy/retention settings add six bucket reads when the per-process 60-second cache expires. Signing itself does not upload/download the JSON. SSE-S3 avoids KMS key/request charges.

For planning, 1,000 snapshots averaging 100 KB for both files total about 100 MB of stored JSON, plus 3,000 PUTs (including the small completion markers). Actual cost depends on Mumbai's current rates, retention and download volume; use the [S3 pricing page](https://aws.amazon.com/s3/pricing/) or AWS calculator. Storage continues to accrue until objects are removed.

To stop usage, set `USE_S3=false` and restart/redeploy; already running writes may finish. Remove the app access code and unused AWS secrets from the preview when no longer needed.

Using the owner/setup identity, delete only your experiment's `sessions/` objects in the S3 console. If versioning was enabled, inspect/delete old versions too. Empty/delete the dedicated bucket only after confirming nothing else uses it. Detach/delete **VaniSessionStorage** when no identity needs it. The runtime intentionally has no delete permission.

Resources created automatically: **none**. Following this guide manually creates one bucket, its defensive bucket policy and one scoped IAM policy. Existing credentials/roles can be reused with that policy; no new KMS key or paid model endpoint is needed. No S3 CORS rule is required for these top-level signed downloads; direct browser audio upload and CORS remain Phase 4.
