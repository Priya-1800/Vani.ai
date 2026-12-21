# Security and no-out-of-pocket-cost setup

The repository changes do not provision AWS resources. Keep `USE_BEDROCK=false`, `USE_S3=false` and `USE_TRANSCRIBE=false`. No live AWS smoke test has been run. These services have usage prices; credits are not a promise of permanently free service.

## Confirm the account plan before AWS use

Open the AWS Billing and Cost Management home and AWS Settings / Credits. Check the account plan, remaining eligible credits and expiry date privately. Do not upgrade to Paid, subscribe to paid-only offers or enable an AWS flag merely to complete this project.

New eligible accounts can receive $100 and earn up to $100 more. The Free plan ends after six months or credit exhaustion, whichever comes first, and prevents out-of-pocket usage charges while it applies. Paid-plan accounts can be charged beyond credits or for services where credits do not apply. We have not verified this account's plan, balance, dates or service eligibility.

Sources: [AWS account plans](https://docs.aws.amazon.com/awsaccountbilling/latest/aboutv2/free-tier-plans.html), [Free Tier terms](https://aws.amazon.com/free/terms/).

Local Whisper and extractive text fallback need no AWS inference calls. Existing Gemini/Speechmatics accounts have separate quotas and billing; their free allowance cannot be inferred from AWS credits. A permanently free public real-time cloud service is not guaranteed by this app.

## Public AI request limits

Both POST /generate_summary and POST /ask are checked before provider invocation. Existing successful JSON shapes are unchanged. Denied requests return 429 with a string detail and Retry-After; unavailable limiter storage returns a safe 503.

| Setting | Default |
| --- | --- |
| SUMMARY_RATE_PER_MINUTE | 5 per IP |
| SUMMARY_RATE_PER_DAY | 30 per IP |
| ASK_RATE_PER_MINUTE | 20 per IP |
| ASK_RATE_PER_DAY | 100 per IP |
| AI_GLOBAL_RATE_PER_DAY | 200 requests across both routes/all IPs |

These are aligned fixed windows. A boundary can allow two windows' worth of traffic close together. The global counter limits distributed-IP abuse, but the count is requests, not tokens or dollars: retries/provider fallback may incur more than one provider call. Anonymous IP limits do not replace authentication, bot protection or a provider billing limit.

Redis executes all counters atomically in one Lua script. IP-derived keys are pseudonymous and expire within about one day; logs do not contain IPs, questions or transcripts. Use separate RATE_LIMIT_NAMESPACE values for preview and production, but the same namespace across instances of each deployment.

For Vercel, configure an already available Redis service using RATE_LIMIT_REDIS_URL (or existing REDIS_URL / KV_URL). Never purchase a plan for this step. Check any existing free allowance first: Redis commands also have provider quotas. If no free shared store is available, keep public cloud-AI use disabled; the endpoints fail closed. In-memory limits are bounded and suitable only for local, single-process development.

In Vercel Project → Settings → Environment Variables, set RATE_LIMIT_BACKEND=redis and a shared URL in Preview only, then redeploy. Missing/broken Redis does not fall back to per-instance memory. The guard trusts x-vercel-forwarded-for only when Vercel sets VERCEL=1; a direct deployment uses its socket peer and ignores those headers. Only deploy that mode behind Vercel ingress. Elsewhere configure proxy trust to known ingress peers, never arbitrary client headers.

Caption WebSocket routes do not use the AI limiter. Raising limits increases potential spend and requires reviewing the account/provider quotas first.

## Free email-only budget alert

A budget is a notification threshold, not money deposited, a charge, or a hard spending stop. [Monitoring and notifications without actions are free](https://aws.amazon.com/aws-cost-management/aws-budgets/pricing/). Do not enable paid Budget Reports, SNS delivery options, paid actions or Cost Explorer API queries for this setup.

An alert has NOT been created: AWS credentials/account access and the recipient email are unavailable. No $5 budget is being configured.

Exact console steps:
1. Open Billing and Cost Management → Budgets → Create budget.
2. Choose Use a template (simplified) → Zero spend budget.
3. Name it vani-zero-spend. Review the template to notify you of spend beyond Free Tier/credits rather than approving a spending allowance.
4. Enter your private alert email in the AWS console, review and create. Complete any recipient verification email. Check that the recipient is verified in the budget's notifications.
5. Enable the free Free Tier usage notifications in Billing preferences / Free Tier alert preferences. Review credit balance/expiry notifications as well.
6. Do not enable an action or paid email report. An alert can arrive after usage; it cannot enforce zero spend. A $0 current bill is not proof of available credits.

If the console needs a small nonzero threshold, use $0.01 as an earliest-spend warning, not a spending authorization. New accounts may not have enough history for useful forecasts. For protection against uncovered charges, stay on the Free plan and leave chargeable features off until eligibility is verified.

[Scoped budget setup policy](../iam/budget-alerts-setup.example.json) permits only budgets:ModifyBudget / ViewBudget on the named budget. Replace the example account ID. Attach it to your setup identity, never the app runtime. Console navigation can need additional billing read rights; use an existing authorized billing identity rather than granting the application broad billing access.

Sources: [budget templates](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-create-templates.html), [update/alert limitations](https://docs.aws.amazon.com/cost-management/latest/userguide/budgets-best-practices.html), [Free Tier tracking](https://docs.aws.amazon.com/in_en/accounts/latest/reference/bcm-lite-free-tier-track.html).

## Session completion and seven-day retention

S3 is still off. Before any future cloud save, the dedicated private bucket must have versioning never enabled and an enabled expiration rule for exactly sessions/ with seven days. The server verifies these alongside ownership, region, SSE-S3 and public-access blocking; checks are cached for 60 seconds.

Using the existing bucket-owner/setup identity:
1. S3 → Buckets → dedicated Vani bucket → Management → Lifecycle rules → Create lifecycle rule.
2. Name it vani-session-retention-7-days. Scope it to prefix sessions/ with no tags or size filter.
3. Select Expire current versions and enter 7 days. For defense if versioning is ever enabled later, set permanently delete noncurrent versions after 7 days too. The app itself rejects enabled/suspended versioning.
4. Optionally clean incomplete multipart uploads after 1 day. The app's small JSON PUTs are not multipart.
5. Review and save. This also affects existing objects under sessions/: old eligible snapshots can be deleted. Do not apply it to unrelated data.
6. Confirm the rule is Enabled. Do not change the retention without updating the app's validation and privacy notice.

The exact SDK/CLI configuration is [s3-session-lifecycle.json](../infra/s3-session-lifecycle.json). Merge it with existing bucket rules; put-bucket-lifecycle-configuration replaces the whole lifecycle configuration. Do not blindly overwrite a shared bucket.

Use [the setup-only policy](../iam/s3-session-retention-setup.example.json) for lifecycle editing. The runtime policy now adds only GetLifecycleConfiguration and GetBucketVersioning reads; it cannot edit retention or delete objects. Customize bucket names in both policies.

The app writes transcript.json, then summary.json, then complete.json last. It returns links only after all three succeed. Link renewal checks the marker before either document. An incomplete pair is never offered by the app; there is no rollback or S3 transaction. Such objects remain private and fall under the same lifecycle rule. Older snapshots without a marker need owner-side review, not an automatic migration.

A save now uses three PUTs; renewal uses three HEADs. Privacy/retention checks use six bucket reads per cache refresh. Expiration scheduling is not an exact deletion deadline: S3 removes eligible objects asynchronously. Browser copies and files already downloaded are unaffected. See the updated /legal.html notice.

Sources: [lifecycle setup](https://docs.aws.amazon.com/AmazonS3/latest/userguide/how-to-set-lifecycle-configuration-intro.html), [expiration behavior](https://docs.aws.amazon.com/AmazonS3/latest/userguide/lifecycle-expire-general-considerations.html).

## AWS credentials on Vercel

No AWS credentials were configured on Vercel by this work, and the Vercel environment has not been audited through an administrative connection. No local AWS key/profile or bucket configuration is available here.

Prefer a workload IAM role with temporary credentials. [Vercel supports AWS OIDC](https://vercel.com/docs/oidc/aws): configure the Vercel team's OIDC issuer in IAM Identity providers, with the documented audience; create a role whose trust policy restricts issuer/audience and the exact project/environment subject. Attach only the existing scoped Bedrock and S3 runtime policies. Avoid wildcard project/environment trust, and do not permit preview branches to assume production roles. The [team-issuer preview trust example](../iam/vercel-preview-oidc-trust.example.json) pins audience and subject with StringEquals; replace all placeholders and confirm your actual issuer/claims. It is not the global-issuer variant.

The documented JavaScript AWS credential helper is not automatically used by Python/boto3. The current app uses boto3's standard credential chain. A host-managed role or a securely refreshed web-identity token file supported by boto3 is compatible; a Vercel Python OIDC adapter must obtain/refresh the current request token and be tested before claiming keyless AWS access. Merely setting AWS_ROLE_ARN or installing the Node helper does not implement that adapter. OIDC is not enabled by this change.

If a dedicated IAM access key is temporarily necessary in an explicitly approved deployment:
1. IAM → Users → Create user → vani-preview-runtime. Do not grant console access, admin or billing permissions.
2. Attach only the customized Bedrock and/or S3 runtime policies actually needed. Do not attach the lifecycle or budget setup policies.
3. Security credentials → Access keys → Create access key; select the external-workload use case. Store the pair only as server secrets for that Preview environment. Never put it in frontend variables, JavaScript or Git.
4. Rotate regularly and on suspected exposure: create the second key, replace the preview secret pair, redeploy and verify with the new key, deactivate the old key, then delete it after confirming no deployment still uses it. Deleting it early can break older deployments. Remove unused credentials and the dedicated user when finished.
5. This account's runtime keys cannot create their own replacements. Rotation is done by the owner/setup identity. Do not create keys just to run mocked tests.

[AWS recommends temporary role credentials and least privilege](https://docs.aws.amazon.com/IAM/latest/UserGuide/best-practices.html).

## Python runtime and verification

.python-version pins 3.12. CI reads that file, and application import rejects versions older than 3.11. Python 3.11+ aliases asyncio.TimeoutError to built-in TimeoutError. Vercel honors .python-version; review the preview build log to confirm the selected interpreter before merging. Production is not redeployed by a branch change.

The access code is entered into a password field, cleared before sending and sent only in Authorization. Static JavaScript has no embedded SESSION_STORAGE_API_KEY value, localStorage copy or template substitution. It is still a shared-host code, not user ownership. Endpoint limits do not make the public AI routes authenticated.

Real AWS verification is intentionally pending under the no-charge constraint. No S3 objects, model calls, IAM identities, budget or lifecycle rule were created in the account. First verify the Free plan, eligible services and credits privately; do not upgrade or run a billable smoke test to satisfy CI. The committed tests include a real temporary Redis service in GitHub Actions, not a hosted AWS Redis resource.
