# Security follow-up validation — 19 December 2026

[GitHub Actions](https://github.com/Priya-1800/Vani.ai/actions/runs/50514627335) passed **60 Python tests and 4 frontend component tests** for commit `53911a2`.

## Evidence

- Python 3.12 from .python-version, fresh dependency installation, standard asyncio on Ubuntu.
- Real temporary Redis 7 container in CI. Two separate limiter instances, using actual async Redis clients and the production Lua script, accepted exactly four of twenty concurrent requests under a shared daily allowance and rejected sixteen with 429.
- Per-IP minute/day caps, independent IPs/routes, combined daily caps, Retry-After, IPv6 normalization and forwarding-header trust.
- Both public AI endpoints stop before their provider handlers on a 429 or limiter outage. Redis failure is fail-closed and logs no raw backend error.
- Contact success/failure logs and stdout contain no submitted name, email or message. The shipped JavaScript asset contains no server access-code value or environment substitution.
- S3 stubs check the new lifecycle/versioning reads, ordered transcript/summary/completion writes and completion-marker gating. Existing privacy checks, timeout/worker bounds, SigV4 URL parameters and summary/caption regressions remain covered.
- The four frontend component checks continue to pass.

The [Vercel preview build](https://github.com/Priya-1800/Vani.ai/actions/runs/50514209963) for the runtime pin succeeded and explicitly logged: `Using Python 3.12 from .python-version`. The later provider/limiter changes also have a successful preview build. Production main was not changed or merged.

Local syntax/whitespace checks passed. The restricted Windows timer-only test harness ran 60 cases successfully with one real-Redis case skipped; CI ran that integration case without the special harness. The CI result is the principal test evidence.

## What remains unverified

No live AWS call, bucket, object, IAM identity, budget, email subscriber or lifecycle rule was provisioned. A credential/configuration preflight found no local AWS credentials, bucket configuration or Bedrock model configuration. AWS keys and plan/credits in Vercel or the AWS account have not been audited.

The new lifecycle file and policies are examples, not evidence of account setup. Budget alerts need a verified recipient and an authorized billing identity. Browser microphone/Whisper inference and full end-to-end provider quality remain untested.

Under the user's **no-out-of-pocket-cost** instruction, AWS flags stay false and no potentially billable smoke test is run. Verify the actual Free plan, credit balance, expiration and service eligibility before any future AWS experiment. A Paid plan with credits is not equivalent to a no-charge guarantee; alerts are not a spending stop.

See [security and free-usage setup](security-and-free-usage.md) for exact console steps, free email-only alerts, scoped policies, retention limitations and credential/OIDC guidance.
