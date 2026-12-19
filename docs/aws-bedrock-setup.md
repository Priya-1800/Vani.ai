# Phase 2: Bedrock setup for Vani.ai

Chosen API region: **Asia Pacific (Mumbai), `ap-south-1`**, for the developer based in Pune. Documentation checked on **19 December 2026**. This guide prepares optional Bedrock summaries; it does not create AWS resources or enable AWS in your account automatically.

Keep `USE_BEDROCK=false` until you finish the steps you choose below. The existing Gemini/Speechmatics setup continues to work.

## What the code now does, and why

| Change | Reason |
| --- | --- |
| `SummaryProvider` in `app/summarizer.py` | Both providers accept transcript text and return summary text, so the endpoint is independent of a provider SDK |
| `GeminiProvider` | Reuses the Phase 1 async client, retry/backoff and model-selection logic |
| `BedrockProvider` | Calls boto3's `bedrock-runtime.converse` in worker threads, keeping synchronous AWS work off the caption event loop |
| Explicit `USE_BEDROCK=true` | Prevents AWS client creation, credential discovery and API calls in the default setup |
| Shared deadline and bounded workers | Bedrock gets at most 6 seconds by default and at most half the whole summary budget; there are at most two in-flight Bedrock jobs per server process |
| Provider-safe logging | Logs the answering provider, latency and safe error codes; excludes transcript text, credentials and raw provider errors |
| Neutral summary loading text | The UI works with either provider without saying Gemini generated a Bedrock result |

The fallback order is **Bedrock → Gemini → existing extractive summary** when enabled, and **Gemini → extractive summary** when disabled. Missing AWS settings, invalid credentials, a denied model, a busy pool, empty/truncated output or an AWS timeout lead to Gemini.

The HTTP body keeps `{"summary": "...", "source": "..."}`. Source is `bedrock`, `gemini` or `fallback`. Existing validation responses and safe 503 errors keep their Phase 1 format. Audience Q&A continues using Gemini. Live audio, Speechmatics processing and Whisper fallback logic are unchanged.

## 1. Choose a Mumbai-compatible model and review routing

These are examples of text-capable Converse options documented for requests from Mumbai, not an exhaustive list or proof that your account is entitled to invoke them:

| Model | Model/profile ID from Mumbai | Routing |
| --- | --- | --- |
| Amazon Nova Lite | `apac.amazon.nova-lite-v1:0` | APAC cross-region profile; example used in this guide |
| Amazon Nova Pro | `apac.amazon.nova-pro-v1:0` | APAC cross-region profile; different model and pricing, needs a different scoped policy |
| Amazon Nova 2 Lite | `global.amazon.nova-2-lite-v1:0` | Global cross-region profile; this guide's IAM policy intentionally does not permit it |

Sources: [Nova Lite](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-nova-lite.html), [Nova Pro](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-nova-pro.html), [Nova 2 Lite](https://docs.aws.amazon.com/bedrock/latest/userguide/model-card-amazon-nova-2-lite.html), [region/model matrix](https://docs.aws.amazon.com/bedrock/latest/userguide/models-region-compatibility.html).

**Mumbai is the API endpoint, not a promise of India-only processing.** The documented Nova Lite APAC profile from Mumbai can route to Tokyo, Seoul, Osaka, Mumbai, Singapore or Sydney. The example IAM policy enumerates those six model-region ARNs. Recheck the profile before use; AWS may change support/destinations. If you require India-only processing, leave this profile disabled and select a model/routing arrangement that explicitly meets that requirement. The app never automatically switches your AWS region or model.

Console steps, using your setup/admin identity:

1. Sign in to [AWS Console](https://console.aws.amazon.com/), choose the region menu at the top right, then **Asia Pacific (Mumbai)**.
2. Open **Amazon Bedrock → Model catalog**, search for **Nova Lite**, and open the Amazon model's details.
3. Review model pricing, lifecycle, regional availability and terms. For the example here, use its **APAC** system-defined inference profile, not a bare in-region model ID.
4. To inspect/test it, open **Chat / Text playground → Select model → Amazon → Nova Lite**. Under **Inference**, choose **Inference profiles**, select **APAC Nova Lite**, then **Apply**. See [AWS's console instructions](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-profiles-use.html).
5. A short playground invocation can verify account access, but **pressing Run incurs model-token usage**. No invocation is necessary merely to read the configuration.

### How model access works now

In commercial Regions such as Mumbai, most models no longer use a separate “Request model access” page. Model catalog/playground is the starting point. Amazon models are not AWS Marketplace products, so the Nova example does not need Marketplace subscription permissions.

For Marketplace-backed third-party models, an authorized setup identity may need to complete one-time subscription requirements. Older Anthropic models can also require first-time-use details. Do that through Model catalog/provider pages following [AWS model-access instructions](https://docs.aws.amazon.com/bedrock/latest/userguide/model-access.html); do not give the Vani.ai runtime broad subscription permissions. Account-specific model access and quotas can still cause access errors.

## 2. Create and attach the invocation-only IAM policy

Use [`iam/bedrock-nova-lite-mumbai.example.json`](../iam/bedrock-nova-lite-mumbai.example.json). Replace **every** occurrence of `111122223333` with your own 12-digit AWS account ID before applying it.

The policy permits `bedrock:InvokeModel` and profile lookup for one Mumbai APAC Nova Lite profile. The destination foundation-model permissions are conditioned on that exact profile. It includes the exact default-project ARN described by the current [Converse API reference](https://docs.aws.amazon.com/bedrock/latest/APIReference/API_runtime_Converse.html); no project is created. It grants no S3, Transcribe, IAM administration, model creation, streaming or Marketplace subscription actions.

Profile lookup and invocation prerequisites: [inference prerequisites](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-prereq.html). Cross-region policies must include associated model destinations: [profile IAM requirements](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-profiles-prereq.html). This is an identity policy, not a role trust policy.

Console steps:

1. With an identity allowed to administer IAM, open **IAM → Policies → Create policy → JSON**.
2. Paste the customized example policy. Check account IDs, source region, profile and six destination models.
3. Resolve IAM validation errors, choose **Next**, name it **VaniBedrockNovaLiteMumbai**, and choose **Create policy**.
4. Attach it to the dedicated identity you will actually run Vani.ai under. Do not attach unrelated broad policies to that identity. IAM setup privileges belong to the administrator, not the running app.
5. If running on AWS with an existing application role: **IAM → Roles → your Vani.ai role → Permissions → Add permissions → Attach policies → VaniBedrockNovaLiteMumbai → Add permissions**.
6. If using an existing IAM Identity Center organization instance locally: create a **custom permission set** named **VaniBedrockDev**, paste this JSON into its **Inline policy**, then assign it to your user and AWS account under **AWS accounts → Assign users or groups**. Use a short session duration for development. See [custom permission-set creation](https://docs.aws.amazon.com/singlesignon/latest/userguide/howtocreatepermissionset.html).

The runtime policy intentionally does not include the broad listing permissions needed to browse every model in the console. Browse models using the setup identity; invoke only the selected profile using the restricted runtime identity.

### If you need a dedicated key for a private learning preview

An AWS role or temporary/SSO credentials are preferable. If those are not available for the current non-AWS host, use a narrowly scoped IAM user:

1. **IAM → Users → Create user**, name it **vani-bedrock-dev**, and leave AWS Management Console access disabled.
2. Under permissions, choose **Attach policies directly** and select only **VaniBedrockNovaLiteMumbai**; finish creating the user.
3. Open that user's **Security credentials → Access keys → Create access key**. Choose the applicable external-application use case, review the recommendations and create the key.
4. Enter the resulting key and secret directly into your private local `.env` or the server host's secret environment settings. Do not put them in GitHub, browser JavaScript, screenshots or chat. Root access keys are not needed.
5. For temporary credentials also set `AWS_SESSION_TOKEN`; update all three values together when they expire. Long-lived IAM-user keys have no session token.

The app's `/generate_summary` endpoint currently has no caller authentication. Keep Bedrock disabled on the public demo; first test in a private/local environment. Hidden server keys do not prevent anonymous callers from triggering charged summary requests.

## 3. Configure local environment and verify one request

Install the updated application requirements using the project's virtual environment:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

If using an existing Identity Center permission set, configure/sign in to a local profile:

```powershell
aws configure sso --profile vani-dev
aws sso login --profile vani-dev
```

Use your actual SSO portal/issuer and its SSO home region in the wizard; that home region can differ from the Bedrock API region. Then uncomment/add `AWS_PROFILE=vani-dev` in `.env`. See [AWS CLI SSO configuration](https://docs.aws.amazon.com/cli/latest/userguide/cli-configure-sso.html). A profile uses the standard boto3 credential chain; the code contains no AWS keys.

Set these non-secret values in the ignored `.env`:

```dotenv
USE_BEDROCK=true
AWS_REGION=ap-south-1
BEDROCK_MODEL_ID=apac.amazon.nova-lite-v1:0
BEDROCK_TIMEOUT_S=6
BEDROCK_MAX_OUTPUT_TOKENS=768
SUMMARY_TIMEOUT_S=25
```

Supply credentials using **one** method: a role, an authenticated profile, or the server environment's `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` (plus session token for temporary credentials). Keep `GEMINI_API_KEY` configured for fallback. Restart after changing settings; the AWS client/settings are cached per process.

Because the runtime policy includes scoped profile lookup, you can confirm the actual profile/model ARNs with:

```powershell
aws bedrock get-inference-profile --region ap-south-1 --inference-profile-identifier apac.amazon.nova-lite-v1:0 --profile vani-dev
```

Omit `--profile vani-dev` if using role/environment credentials. Compare the returned profile ARN and model ARNs with the policy before running inference.

Start the app, then make one short, billable test request:

```powershell
.\.venv\Scripts\python.exe -X utf8 -m uvicorn app.main:app --reload
```

In a second terminal:

```powershell
Invoke-RestMethod -Method Post -Uri http://localhost:8000/generate_summary -ContentType application/json -Body '{"full_text":"We reviewed Vani.ai. Priya will share the notes tomorrow."}'
```

A successful AWS test must show `source: bedrock`. A 200 response with `source: gemini` means the app recovered through Gemini; it does not prove AWS worked. Check server logs for the provider and safe failure reason.

## 4. Optional Vercel preview configuration

This step is manual and has not been applied to your account. Keep production's `USE_BEDROCK=false`.

1. Open the Vercel project for Vani.ai, then **Settings → Environment Variables**.
2. Add the non-secret Bedrock settings above as Config variables for **Preview**, scoped to **aws-integration** when available.
3. Add required AWS credentials and the Gemini fallback key as **Secret** variables, scoped to that preview environment. Do not set public/frontend-prefixed credential variables. A local `AWS_PROFILE` does not transfer your workstation's SSO cache to Vercel.
4. Use an already configured role/OIDC credential source or the restricted external-application credentials described above. This phase does not provision a Vercel-to-AWS OIDC trust relationship.
5. Redeploy the preview from **Deployments** after changing environment values. Existing deployments retain their old values. See [Vercel environment-variable documentation](https://vercel.com/docs/environment-variables).
6. Confirm the deployment is the branch preview before testing a charged summary request.

The existing GitHub workflow deploys draft-PR updates as previews. It does not enable AWS credentials or merge the branch into production.

## Costs and privacy

Charges can occur in the playground and whenever the app actually invokes Bedrock. Billing depends on model, region/routing, tier, input tokens and output tokens. The app uses standard on-demand Converse calls, not Provisioned Throughput or dedicated model endpoints.

Worked learning example, **not a current Mumbai quote**: an [AWS cost-optimization example](https://aws.amazon.com/blogs/machine-learning/effective-cost-optimization-strategies-for-amazon-bedrock/) lists Nova Lite at $0.00006 per 1,000 input tokens and $0.00024 per 1,000 output tokens in US East (Ohio). At those illustrative rates, 4,000 input tokens plus the full 768-token output cap cost about **$0.000424 per summary**, or **$0.424 for 1,000 summaries**, excluding tax and other services. Check the [live Bedrock pricing page](https://aws.amazon.com/bedrock/pricing/) for your actual route/model before enabling it. Character count is not token count.

There is one Bedrock SDK attempt per request; hidden SDK retries are disabled. Gemini may make its configured attempts after a Bedrock failure. Both providers can charge for work already processed, including after a local timeout. The two-worker cap is per process, not an account-wide spending or request limit.

With Bedrock enabled, transcript text can reach AWS and then Google if fallback occurs. The app does not persist transcripts to S3 in this phase. Review the selected providers' retention settings/terms and obtain participants' consent for cloud processing.

## Troubleshooting

| Log/result | Meaning and action |
| --- | --- |
| `missing_aws_region` / `missing_bedrock_model_id` | Fill the explicit settings, then restart/redeploy |
| `NoCredentialsError` / expired-token error | Sign in again or update the selected server credential source |
| `AccessDeniedException` | Verify account/model access, the exact profile ARN, all destination models, profile lookup permission and any organization restrictions |
| `ValidationException` | Check model/profile ID, Converse support and selected region; a bare model may not support in-region invocation |
| `BedrockBusyError` | Two AWS jobs still occupy this process; the app switches to Gemini instead of queuing more |
| `TimeoutError` | Bedrock wait expired; check latency/quotas. Increasing timeout can reduce the time left for Gemini |
| `ProviderResponseError` | The AWS response was empty, filtered or truncated; Gemini was tried |
| `source: fallback` | Neither provider produced a summary within the shared budget; the original local extractive summary was returned |

## Stop AWS usage and remove only resources you created

1. Set `USE_BEDROCK=false` in the active environment and restart/redeploy. Already running AWS calls may finish.
2. If you created the dedicated IAM-user keys, open **IAM → Users → vani-bedrock-dev → Security credentials**, deactivate/delete those keys, remove the user's permissions and delete that dedicated user when no longer needed.
3. If you created only a development permission-set assignment, remove that assignment; do not delete shared roles or the Identity Center instance.
4. Detach and delete **VaniBedrockNovaLiteMumbai** only if it was created for this experiment and is no longer used.
5. Remove the preview's AWS secret variables when no longer needed.

Automatically created AWS resources: **none**. Following this guide can create a scoped IAM policy and whichever dedicated identity/credentials you choose. No bucket, transcription job, model deployment, provisioned capacity or application inference profile is created by the app. S3 and Transcribe remain deferred to later phases.
