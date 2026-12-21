# Costs, free-only operation and cleanup

**No AWS resources were created and no billable AWS calls were made by this work.** All AWS flags remain false. This is not an audit of other usage in the account.

## Verify eligibility before activation

Privately check Billing and Cost Management → Free Tier, Credits and account plan: actual eligible balance, earned credits, expiry and service/model eligibility. Do not assume every new account has earned all $200. Do not upgrade to a Paid plan or purchase a service to finish this project. See [AWS plan guidance](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html) and [terms](https://aws.amazon.com/free/terms/).

Gemini, Speechmatics, Redis and hosting have separate quotas/billing; AWS credits do not pay those providers. Browser Whisper uses local CPU/memory and downloads its libraries/models. Extractive summaries make no inference call.

The [security guide](security-and-free-usage.md) gives exact console steps and a scoped policy for an optional free email-only zero-spend budget. It was not created: account access and a verified email recipient are unavailable. Budget alerts are delayed notifications, not a spending stop. Do not add paid reports/actions.

## Potential charges if enabled later

| Service | Usage drivers | Limits and caveats |
| --- | --- | --- |
| Bedrock | Input/output tokens; timed-out inference may still be billed | Token cap, bounded workers and time budget; fallback can charge both providers |
| S3 sessions | Stored JSON, three PUTs/save, control reads and downloads | Private bucket, seven-day expiry, completion marker, short download lifetime |
| Transcribe | Audio duration; each new upload ID can create another job | Shared request limits, stable retry IDs; waiting timeout does not cancel AWS |
| S3 audio/results | Original upload, processing copy attempts, result JSON and transfer | Exact-size signed POST; three-day audio/seven-day result expiry |
| Existing providers/hosting | Inference, audio, Redis operations, function time and transfer | Check each account's separate allowance |

Counts and byte limits do not cap audio duration, tokens or dollars. Fixed-window counters allow boundary bursts. Signed forms are bearer permissions reusable until expiry: limits restrict issuance, not every direct S3 request. Flag changes do not revoke existing signed permissions or stop running SDK calls/jobs.

## Illustrative planning arithmetic

These are **assumed inputs, not live Mumbai prices, a quote, an upper bound or authorization to spend**. Regional offer files could not be retrieved during this session and no Bedrock model was selected. Replace every rate with the current chosen-model/ap-south-1 rate before any eligible experiment.

| Assumed monthly workload | Assumed rate | Estimate |
| --- | --- | --- |
| 10 files × 5 minutes = 50 audio minutes | $0.03/minute | $1.50 |
| 100 summaries × 2,000 input tokens = 0.2M | $0.10/million input tokens | $0.020 |
| 100 summaries × 400 output tokens = 0.04M | $0.40/million output tokens | $0.016 |
| Average 1 GiB stored for a month | $0.03/GiB-month | $0.030 |
| 1,000 write/copy requests | $0.01/1,000 | $0.010 |
| 10,000 read/control requests | $0.001/1,000 | $0.010 |

Arithmetic subtotal: **$1.586 ≈ $1.59**, excluding taxes, transfer, retries, hosting, Redis, Speechmatics and Gemini. These are assumptions, not guaranteed upper bounds. Actual eligible credits may change the amount payable; they have not been verified.

Check official [Transcribe pricing](https://aws.amazon.com/transcribe/pricing/), [Bedrock pricing](https://aws.amazon.com/bedrock/pricing/), [S3 pricing](https://aws.amazon.com/s3/pricing/) and [Pricing Calculator](https://calculator.aws/). Choose standard batch, the actual model/profile and Mumbai; do not substitute US-region or Call Analytics rates.

Ten maximum-size 25 MB uploads and one copy each can temporarily occupy about 500 MB before results/retry copies. Lifecycle makes files eligible for deletion after 3/7 days, with asynchronous removal rather than an exact deadline.

## Stop and remove only this project's resources

Nothing needs account cleanup for this work, because no resources were provisioned. For a later experiment, use the owner/setup identity:

1. Set USE_BEDROCK=false, USE_S3=false and USE_TRANSCRIBE=false; restart/redeploy the affected environment. Running calls/jobs and signed permissions may remain active.
2. In Amazon Transcribe → Mumbai, inspect only the experiment's vani-preview-* jobs. Wait for running work to finish or follow supported service controls. Do not assume deleting a record cancels processing or removes bucket objects.
3. In S3, verify the dedicated account/bucket. Inspect only experiment data under sessions/, uploads/, audio/ and transcriptions/. Delete chosen test objects or allow reviewed lifecycle expiry. Browser downloads are separate copies.
4. If versioning was enabled manually, inspect noncurrent versions/delete markers too. The app rejects enabled/suspended versioning but does not erase account history. Empty/delete a bucket only if dedicated and no deployment/job needs it.
5. Remove experiment CORS/lifecycle/bucket statements only when unused; preserve other projects' settings. A full lifecycle configuration replaces existing rules.
6. In IAM, detach only customized experiment policies. Remove the dedicated Transcribe data role/trust and app identity/key only after jobs/deployments stop using them. Preserve shared identities.
7. Remove unused AWS secrets and app/signing codes from the relevant Preview environment and ignored .env. Follow scoped rotation instructions before invalidating keys used by another deployment.
8. Keep free alerts until Billing shows no residual usage, then remove only the named experiment budget if desired.

Detailed console paths and least-privilege policies: [Bedrock](aws-bedrock-setup.md), [S3](aws-s3-session-setup.md), [Transcribe/CORS/retention](aws-transcribe-setup.md), [credentials and alerts](security-and-free-usage.md).

Live plan/credits, model entitlement, IAM/trust, bucket CORS/retention and audio quality remain unverified. Passing CI or a preview build does not establish AWS access or a billing guarantee.
