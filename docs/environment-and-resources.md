# Final environment and AWS resource inventory

Compared with main at commit 1f88dd0, this branch adds **43 active application settings**, reuses four existing settings and removes the unused APP_API_KEY. Phase 5 adds test tooling, not a production feature flag.

Copy only [.env.example](../.env.example) into an ignored .env for local use. Secrets belong in server environment settings. The real .env remains ignored; tests use the committed example and fake credentials.

## Complete application settings

Defaults below are template defaults. All 43 rows marked New are the complete new-variable list.

| Variable | Template default | Status | Purpose |
| --- | --- | --- | --- |
| `SPEECHMATICS_API_KEY` | Empty | Reused | Speechmatics server token for existing live captions. |
| `SPEECHMATICS_URL` | Empty | Reused | Speechmatics realtime WebSocket URL. |
| `GEMINI_API_KEY` | Empty | Reused | Gemini summaries/Q&A key; missing key uses extractive fallback. |
| `GEMINI_MODEL` | Empty | New | Optional available Flash model; blank permits discovery. |
| `SUMMARY_TIMEOUT_S` | `25` | New | Summary reliability (seconds). Invalid/out-of-range values use these defaults. Total budget includes discovery, provider calls and retry delays: 0.1-120. |
| `SUMMARY_ATTEMPT_TIMEOUT_S` | `10` | New | Each attempt: 0.1-60 seconds; still limited by the total budget. |
| `SUMMARY_MAX_ATTEMPTS` | `2` | New | Includes the first attempt; allowed values: 1-3. |
| `SUMMARY_RETRY_BASE_S` | `0.5` | New | Exponential retry delay starts here, capped at 5 seconds; allowed: 0-5. |
| `REDIS_URL` | Empty | Reused | Share rooms across server processes/instances, including Vercel. Leave empty for local development with one uvicorn process. |
| `KV_URL` | Empty | New | Optional legacy alias; ignored when REDIS_URL is set. |
| `USE_BEDROCK` | `false` | New | Optional Bedrock summaries. Keep false until IAM, credentials and model are ready. |
| `AWS_REGION` | `ap-south-1` | New | Mumbai is the chosen API region. Cross-region model profiles can process elsewhere. |
| `BEDROCK_MODEL_ID` | Empty | New | Example after reviewing APAC routing: apac.amazon.nova-lite-v1:0 Leave blank until you explicitly choose a model/profile. |
| `BEDROCK_TIMEOUT_S` | `6` | New | Bedrock gets at most this long AND at most half the overall summary budget. |
| `BEDROCK_MAX_OUTPUT_TOKENS` | `768` | New | Limit generated tokens (64-2048); default keeps summaries short and costs bounded. |
| `AWS_ACCESS_KEY_ID` | Empty | New | Optional standard boto3 server credential ID; prefer temporary credentials. |
| `AWS_SECRET_ACCESS_KEY` | Empty | New | Optional standard boto3 server secret; never expose to browser. |
| `AWS_SESSION_TOKEN` | Empty | New | Session token required with temporary AWS credentials. |
| `USE_S3` | `false` | New | Explicit opt-in for private session snapshots. |
| `S3_REGION` | `ap-south-1` | New | Private bucket region; falls back to AWS_REGION/AWS_DEFAULT_REGION. |
| `S3_BUCKET` | Empty | New | Dedicated lowercase dotless private bucket name. |
| `S3_EXPECTED_BUCKET_OWNER` | Empty | New | Your 12-digit AWS account ID; checked on all server-side bucket/object operations. |
| `SESSION_STORAGE_API_KEY` | Empty | New | A separate app access code, at least 32 bytes. Never use an AWS secret as this code. |
| `S3_PRESIGNED_URL_TTL_S` | `300` | New | Requested URL lifetime: 60-900 seconds; temporary AWS credentials can expire sooner. |
| `S3_TIMEOUT_S` | `10` | New | Cloud request wait: 1-30 seconds; a timed-out write can still finish in the background. |
| `S3_MAX_TRANSCRIPT_CHARS` | `500000` | New | Transcript character limit for cloud snapshots: 1000-2000000. |
| `USE_TRANSCRIBE` | `false` | New | Explicit opt-in for direct upload and batch transcription. |
| `TRANSCRIBE_REGION` | `ap-south-1` | New | Transcribe region; must equal the bucket region. |
| `TRANSCRIBE_DATA_ACCESS_ROLE_ARN` | Empty | New | Dedicated Transcribe service role in the same account; never a user access key. |
| `TRANSCRIBE_JOB_PREFIX` | `vani-preview` | New | Stable job prefix per deployment; align scoped IAM reads. |
| `TRANSCRIBE_UPLOAD_SIGNING_KEY` | Empty | New | A distinct server-only secret, at least 32 bytes. Never share this with presenters. |
| `TRANSCRIBE_MAX_FILE_MB` | `25` | New | Allowed 1-100 MB; byte size is enforced by the signed S3 POST and checked again. |
| `TRANSCRIBE_UPLOAD_TTL_S` | `300` | New | Signed upload validity: 60-900 seconds. |
| `TRANSCRIBE_REQUEST_TIMEOUT_S` | `15` | New | SDK request wait: 1-30 seconds. A timed-out worker/job may continue. |
| `TRANSCRIBE_JOB_TIMEOUT_S` | `1800` | New | UI/provider status deadline: 60-7200 seconds; this does not cancel or cap AWS billing. |
| `TRANSCRIBE_UPLOADS_PER_HOUR` | `5` | New | Signed-upload issuance requests per IP/hour. |
| `TRANSCRIBE_STARTS_PER_HOUR` | `3` | New | Start requests per IP/hour including retries. |
| `TRANSCRIBE_STARTS_PER_DAY` | `10` | New | Combined global start requests/day; upload permissions/day are capped at twice this. |
| `TRANSCRIBE_POLLS_PER_MINUTE` | `60` | New | Authenticated status requests per IP/minute. |
| `RATE_LIMIT_BACKEND` | `auto` | New | Public paid-AI abuse controls. Vercel requires shared Redis and fails closed otherwise. auto: Redis when configured; bounded in-process counters only for local single-worker use. |
| `RATE_LIMIT_REDIS_URL` | Empty | New | Optional dedicated Redis database; defaults to REDIS_URL, then KV_URL. |
| `RATE_LIMIT_NAMESPACE` | `vani-ai` | New | Use the same namespace on every instance of one deployment; separate preview/production. |
| `SUMMARY_RATE_PER_MINUTE` | `5` | New | Public summary requests per IP/minute. |
| `SUMMARY_RATE_PER_DAY` | `30` | New | Public summary requests per IP/day. |
| `ASK_RATE_PER_MINUTE` | `20` | New | Public Q&A requests per IP/minute. |
| `ASK_RATE_PER_DAY` | `100` | New | Public Q&A requests per IP/day. |
| `AI_GLOBAL_RATE_PER_DAY` | `200` | New | Combined allowance for both public AI routes, across all IPs/instances with Redis. |

AWS_PROFILE can select an existing local profile/SSO setup; AWS_DEFAULT_REGION is a standard region fallback. VERCEL is host-managed and enables deployed proxy/shared-limit handling. These are not additional project resources.

TEST_RATE_LIMIT_REDIS_URL is test-only; CI uses redis://localhost:6379/15 on a disposable Redis service. Test setup sets PYTHON_DOTENV_DISABLED=1 and AWS_EC2_METADATA_DISABLED=true and replaces credentials with fake values. Never copy test credentials into a deployment.

APP_API_KEY was removed because the original template advertised a header the code did not enforce. Public AI routes now use shared rate limits. Private session/upload routes use SESSION_STORAGE_API_KEY, a trusted-group code rather than per-user accounts. TRANSCRIBE_UPLOAD_SIGNING_KEY is a different server-only secret; users never need it or AWS keys.

## AWS resources created

**None.** No bucket, IAM identity/policy, budget, bucket configuration, model invocation, audio object or Transcribe job was provisioned in the account. USE_BEDROCK, USE_S3 and USE_TRANSCRIBE remain false. Files under iam/ and infra/ are examples, not deployed resources.

| A later eligible setup would require | Scope |
| --- | --- |
| Bedrock model/profile access and invocation policy | [Bedrock setup](aws-bedrock-setup.md); no dedicated model endpoint created by the app |
| Dedicated private bucket and session lifecycle/runtime policy | [S3 setup](aws-s3-session-setup.md); sessions expire after 7 days |
| Exact-origin CORS; upload/processing/result lifecycle; runtime and Transcribe service roles | [Batch setup](aws-transcribe-setup.md); audio after 3 days, results after 7 |
| Optional free email-only budget with verified recipient | [Free-only/security guide](security-and-free-usage.md); not created |
| Each explicit save | transcript.json, summary.json, then complete.json under sessions/{UUID}/ |
| Each audio job | Original upload, protected processing copy attempts, job and result JSON |

S3 expiry is asynchronous; URL expiry does not delete stored/downloaded data. Account plan, credits, live IAM/CORS and provider behavior remain unverified. See [costs and cleanup](costs-and-cleanup.md).
