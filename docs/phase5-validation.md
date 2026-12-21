# Phase 5 validation

## Verified test-code revision

Commit [3a92deb](https://github.com/Priya-1800/Vani.ai/commit/3a92deb0060dd93c38a8527d5834a16f11ab19bb):

- [GitHub Actions test run 50727050218](https://github.com/Priya-1800/Vani.ai/actions/runs/50727050218): **111 Python tests passed**, no skipped cases; **11 frontend component tests passed**.
- [Vercel preview workflow 50727050221](https://github.com/Priya-1800/Vani.ai/actions/runs/50727050221): succeeded.
- Fresh CI installation used Python 3.12.16, pytest 9.2.0, pytest-socket 0.8.1 and python-dotenv 1.2.4.

The final handover commit also adds pip check, makes dotenv-disable support explicit in development dependencies and excludes tests/setup references from the deploy bundle. Its fresh workflow results are visible in [PR #9 checks](https://github.com/Priya-1800/Vani.ai/pull/9/checks); the two run links above identify the tested code revision rather than claiming that later check results were known in advance.

## What changed and why

- Kept 93 existing unittest cases and added 18 native parameterized pytest cases. Pytest 9 is the canonical runner and collects the original regressions.
- Real botocore Stubber cases exercise Bedrock service failures and Gemini/extractive fallback without contacting AWS.
- Additional parser cases cover long cues, reordered speaker spans, invalid labels, reversed intervals, speaker 10 and punctuation-only input.
- Tests load only the committed environment example, replace credentials with fake values, disable dotenv/metadata discovery and reject remote test Redis URLs.
- pytest-socket permits only localhost/Unix sockets. A negative test confirms a non-local connection is blocked before reaching a service.
- CI runs real disposable Redis 7 to exercise atomic shared limits; no managed Redis instance is provisioned.
- Flat-module import verification checks the Vercel-style layout with AWS flags off and without importing boto3.
- Frontend tests use mocked DOM/fetch for cloud storage/upload behavior. They do not run a real microphone/browser/CORS flow.
- Production application code, requirements.txt and successful API response contracts were not changed by Phase 5.
- README now links final architecture, console setup, scoped IAM examples, complete environment inventory, cost/cleanup and interview notes.

## Boundaries

The final verification uses fresh GitHub Actions and preview builds because the local execution environment became unavailable during the documentation pass. No claim is made that a local checkout is synchronized with the final remote branch.

No real AWS inference, audio upload, job, bucket, IAM identity/policy, budget or lifecycle configuration was created. No live AWS test was run. Account plan/credits, model entitlement, IAM trust/evaluation, CORS, retention enforcement, live audio quality and full visual browser behavior remain unverified.

All AWS flags remain false. No real .env is published; the committed template contains no actual credentials. Shared host codes are entered by users and are not embedded in shipped JavaScript. Main remains unmerged, so the existing production deployment is not updated by these integration commits.

See [environment/resources](environment-and-resources.md), [costs/cleanup](costs-and-cleanup.md) and [resume notes](resume-and-interview.md). A passing build does not guarantee free service usage.
