---
name: run-stack-tests
description: "Use when running the deploy-variant stack tests (make stacktest-*: ZAP DAST, Jobs API, WAF, API Gateway hosting) manually against a live stack."
---

# Skill: Run stack-tests (`stacktest-*`) manually

Use this when the user wants to run one of the **deploy-variant stack-tests** or
other live-stack integration tests **outside** the CI pipeline — e.g. "run the
ZAP scan against my stack", "test the Jobs API deploys", "check WAF hosting",
"run the private API hosting test", "verify the permissions boundary". These
used to run automatically on every integration pipeline; they were moved to
on-demand `make stacktest-*` targets because standing up ~6 stacks at once in one
pipeline burst the account-wide AWS control planes (CloudWatch Logs
create-consistency, CodeBuild role-trust propagation, IAM CreatePolicy rate
limit) and caused flaky failures unrelated to the code under test. In CI the
deploy-variant probes (ZAP DAST, WAF, API Gateway GLOBAL and PRIVATE, Jobs API,
tenant isolation) run only on the **weekly variant-probe schedule** (a GitLab project setting; they
run only while it is active), never on the nightly;
`stacktest-rbac` is `make api-test`, which every integration run already executes
as a step of the primary suite, and the other `stacktest-*` targets run only by
hand; see
`scripts/sdlc/docs/CI_TEST_COVERAGE.md` (Pipeline stages & triggers).

## The stacktest family

| Target | What it does | Needs |
|---|---|---|
| `make stacktest-list` | List the deploy-variant stack-tests | — |
| `make stacktest-rbac STACK_NAME=…` | Full RBAC/authorization matrix (alias of `api-test`) | live stack |
| `make stacktest-zap` | OWASP ZAP DAST scan of the UI API | stack or self-deploy |
| `make stacktest-inbox STACK_NAME=…` | Inbox end to end: posts through `idp_common.notifications` (direct, group fan-out, idempotency, dedupe) and reads back through the REST API (list, unread count, mark read, cross-user 404). Creates and removes a temporary Cognito group `inbox-live-check-<rand>`, two temporary users and their Inbox items, and restores the app client's auth flows. Exit 0 = PASS, 1 = FAIL, 2 = errored or skipped | live stack deployed **with the Inbox** (`NotificationsTableName` output; an older stack reports SKIP) |
| `make stacktest-review-queues STACK_NAME=…` | Review queues end to end on the Annotator path: uploads a sample under a temporary profile with HITL on (`hitl.confidence_threshold: 0.99`), creates a temporary Annotator and a temporary Admin, checks the Annotator sees no queue while unlisted, has the Admin add the Annotator to the Default queue's Eligible Annotators through `updateReviewQueue` (sending back the settings an update would otherwise reset, and leaving out `enabled` and the skip reasons, which an update keeps), waits for `review/status.json` = `in_review`, then lists, claims, saves a draft and completes through the REST API as the Annotator, and waits for `complete`, tracking `COMPLETED`, an unchanged machine manifest and a final manifest. Cleanup takes only that Annotator off the Default queue's list, from a fresh read, and removes the profile, both users, the document and its queue and tracking rows, and restores the app client's auth flows. A disabled Default queue is reported as could-not-run rather than switched on. `CHECK_EVENTS=1` also expects the two status-object EventBridge events via a temporary rule and SQS queue. Costs one document's processing. Exit 0 = PASS, 1 = FAIL, 2 = errored or skipped | live stack deployed **with review queues** (`HITLTableName` output; an older or headless stack reports SKIP) and its Default queue enabled (the seeded state). ⚠️ While it runs, the Default queue lists one extra Annotator, and a cleanup that cannot remove it is reported as a FAIL naming the user. `updateReviewQueue` writes the whole definition unconditionally from a read the resolver may have cached for up to 30 seconds, so an Admin edit to the Default queue's name, description, priority, checklist, reject reasons, time limit or Eligible Annotators within about 30 seconds of either of the check's two writes can be lost, and two concurrent runs can drop each other's Annotator. Run it when nobody is editing that queue |
| `make stacktest-load STACK_NAME=…` | Load probe: one new `loadprobe-<run id>-<arm>` profile per arm (split-then-classify, holistic packet classification, agentic extraction, and decision-model confidence when `--decision-model-endpoint` is passed), a few dozen sample packets submitted at once, a deadline; fails on any document failed for a transient or unreadable cause and on any section with values but no confidence, and reports step retries as a trend. `DRY_RUN=1` validates the plan and configurations offline and touches nothing; driver options go in `LOAD_PROBE_ARGS="…"` (`--docs-per-arm`, `--max-documents`, `--max-cost-usd`, `--deadline-minutes`, `--cleanup never\|on-pass\|always`). Report in `scratch/load-probe/<run id>/report.json`. In CI only on its own weekly schedule (`IDP_RUN_LOAD_PROBE=true`); see `scripts/sdlc/docs/CI_TEST_COVERAGE.md` ("Weekly load probe") | live stack; spends Bedrock and Textract money under an estimated-cost cap |
| `make stacktest-decision-window STACK_NAME=…` | Decision-model window check (#2051): reads the endpoint from the host's `<host>-feature-decision-model-decider` stack (`DeciderEndpoint`), or takes `ENDPOINT=…`; `INSTALL=1` installs that extension from this checkout first (`BUCKET_BASENAME=…` for its artifacts) and refuses a host that already has it; `UNINSTALL=1`, which needs `INSTALL=1`, deletes the extension stack this run created afterwards, pass or fail, and a failed uninstall makes a passing run exit 2. Only `1`, `true` or `yes` turn either on. Sends digit-only calibration probes (the decider's prompt overhead, a request just under and just over `CONTEXT_WINDOW_TOKENS`, a square and a portrait page image), then the largest request each caller builds with its own code; fails on a size refusal, a measured count above the estimate plus `PROMPT_RESERVE_TOKENS`, or a window, prompt or image cost that no longer matches the constants. Requests go one at a time, and the first to a new execution environment loads the model. Report in `scratch/window-check/<timestamp>/report.json`. In neither CI | a host stack (the extension is installed on it), or a deployed decider |
| `make stacktest-pii-tokenize STACK_NAME=…` | PII Anonymization tokenize-and-restore against real Textract and Comprehend (`scripts/pii_tokenize_live_check.py`): renders a page of synthetic values, uploads it under a temporary `pii-tokenize-live-<rand>` profile with `detect_on_parsed_text` and `detect_on_confidence_text` on, and fails on any value left in an Output-bucket text artifact, a field holding no token or a token of the wrong address component, or a wrong restored field. Refuses an installed extension whose `InstalledVersion` is not the checkout's `feature.yaml` version; `INSTALL=1` installs or updates it from the checkout (`BUCKET_BASENAME=…` for its artifacts), and `UNINSTALL=1` deletes an extension this run installed and empties and deletes its two retained buckets. The profile, the document and its restored results are always removed. Also the weekly probe `piitok`, on a throwaway host | live stack; `INSTALL=1` changes the extension on it |
| `make stacktest-hosting-global` | APIGateway GLOBAL hosting variant | stack or self-deploy |
| `make stacktest-waf` | WAF IP-allow-list WebACL association | stack or self-deploy |
| `make stacktest-hosting-private` | PRIVATE (VPC) API hosting | **VPC** + stack/self-deploy |
| `make stacktest-jobsapi` | Jobs REST API (`EnableJobsApi`): checks the `ApiGatewayEndpoint` output and its REST API, then calls the private API from inside the VPC. `scripts/sdlc/jobs_api_probe.py` creates a throwaway Lambda `idp-jobsprobe-<hex>` and its role in the stack's private subnets with the stack's Lambda security group, mints a client-credentials token for `ApiAppClient`, and asserts six answers: `POST /jobs` for a `.zip` (200, a presigned upload keyed `jobs/<job id>/…`), `GET` of that job (200, `PENDING_UPLOAD`), `GET` of an unknown job (404, `Job <id> not found`), a non-zip file name (400, the handler's own message), a create whose job record is over DynamoDB's item limit so `PutItem` fails (500, exactly `Internal server error (request id: <uuid>)`), and a call with no token (401). No error body may carry an ARN, the account id or the underlying error's text. Nothing is uploaded and no document is processed; the one job record expires through the table's TTL. The Lambda, its role and any detached network interface it left are deleted afterwards, and a leftover fails the run | **VPC** + stack/self-deploy; credentials that can create an `idp-*` IAM role and Lambda function |
| `make stacktest-tenancy` | Tenant isolation: deploys `TenantIsolationMode=Strict` and runs the `verify-tenant-isolation` harness (cross-tenant read and upload refusals, strict-mode ingest refusals, generated access points). Processes a real document per tenant | Strict stack or self-deploy; credentials that can create IAM roles and a CloudFormation stack |
| `make stacktest-seller` | Seller Entitlement Service e2e (deploys + tears down its own stack) | seller-account creds; **no** listing needed |
| `make stacktest-sandbox-network` | Network reach of the analytics agent's Python interpreter (`aws.codeinterpreter.v1`, the AWS-managed Bedrock AgentCore Code Interpreter): runs a fixed probe program in a session and reports DNS (`example.com`, the regional S3 endpoint), HTTPS to `example.com`, a PUT to a presigned URL for a throwaway bucket `ab-sandbox-probe-<random>` and whether the object arrived, raw TCP to `1.1.1.1:443`, TCP to S3 in another region, HTTPS to regional STS, whether the instance metadata service answers, and whether any AWS credential source (environment, `~/.aws` files, metadata role, container endpoint) is present, by presence only. Each is compared with `EXPECTED_POSTURE` in `scripts/sdlc/sandbox_network_probe.py`. Exit 0 = matches, 1 = the posture changed (in either direction), 2 = could not run. When it changes, re-measure, update `EXPECTED_POSTURE` and the network statement in `docs/agent-analysis.md` together. Manual only: it needs credentials that can start an interpreter session and create a bucket, and the GitLab CI job role (`scripts/sdlc/cfn/credential-vendor.yml`) grants neither, so it is not on the weekly schedule. Default `REGION=us-west-2`, the only region measured | credentials for the account; **no** stack |
| `make stacktest-continuum MAX_TASK_HOURS=… TEMPLATE_URL=… ADMIN_EMAIL=…` | AWS Continuum (`aws securityagent`) penetration test, once per release. `scripts/sdlc/continuum_pentest.py` deploys a CloudFront proxy (`scripts/sdlc/cfn/continuum-proxy.yml`, the host whose ownership the service verifies, since an API Gateway host cannot serve the verification file) and a stack with `WebUIHosting=APIGateway` and `CustomDomainUrl=https://<proxy host>` (or reuses `STACK_NAME`, updating that parameter), creates an agent space, an HTTP_ROUTE target domain, Admin, Author and Viewer test users (`example.com`, credentials in Secrets Manager), a service role, a private context bucket (a `git archive` of this checkout, `scripts/sdlc/continuum/test-instructions.md`, `docs/rbac.md`, `docs/threat-model.md`) and the pentest (`codeRemediationStrategy` DISABLED, one ALLOW rule per URL because rules take no wildcards). Without `CONFIRM=1` it stops there and leaves the resources. With `CONFIRM=1` it starts a FULL job, polls it, writes `jobstate.json`, `findings-list.json` and `findings-detail.json` to `scratch/continuum/<run id>/` (or `REPORT_DIR`) with access keys, session tokens, JWTs and the test users' passwords masked, then tears down: stacks, secrets, role, context bucket and the S3 buckets the template retains (every object version deleted, at most 1000 per call). The agent space, its target domain and its findings are kept unless `KEEP_AGENT_SPACE=0`, and a run that never created a pentest has its space and target domain deleted either way; a reused `STACK_NAME` is never deleted. `DRY_RUN=1` prints the plan and makes no call; `ACTION=teardown RUN_ID=…` removes what an interrupted run recorded in `state.json`; `NO_TEARDOWN=1` skips teardown. **Costs up to about 50 USD per task-hour:** `MAX_TASK_HOURS` (required, at least 20) caps it, so state the cap to the user and get an explicit go-ahead before `CONFIRM=1`. Exit 0 = the job completed and was exported, 1 = teardown left something behind, 2 = could not run or the job did not complete. Findings are not a verdict: triage each one against `docs/rbac.md`. Maintainers fix confirmed ones directly, with neutral commit, PR and `CHANGELOG.md` text; the export is exploit detail, so it stays under `scratch/`, and `SECURITY.md` remains the route for outside reporters. Write `dispositions.json` next to the export once the fixes merge and run `make security-results CONTINUUM_DIR=<export dir>` to publish the counts and dispositions (see `curate-security-results`). Manual only; no CI schedule runs it | credentials that can create CloudFormation stacks, IAM roles, Secrets Manager secrets, S3 buckets and Cognito users, and call `securityagent`; `TEMPLATE_URL` and `ADMIN_EMAIL` (or `STACK_NAME`); default `REGION=us-west-2`, the only region measured |
| `make stacktest-benchmark` | Release-vs-release benchmark audit (alias) | see run-benchmarks |
| `make stacktest-upgrade` | In-place upgrade test pointer | see test-upgrade |

## Two modes

1. **Validate an existing stack (fast, preferred):**
   `make stacktest-zap STACK_NAME=<already-deployed-stack>` — runs only the
   validator against a stack the user already has. No deploy, no teardown.
2. **Self-deploy a throwaway stack:** omit `STACK_NAME` and pass
   `TEMPLATE_URL=<idp-main.yaml from publish.py>`. Deploys its own stack,
   validates, and tears it down. Slower (~30 min deploy).

Always use `AWS_PROFILE=default` (or `idp-ci`) — see AGENTS.md.

**Region:** the validators read `AWS_DEFAULT_REGION` (default `us-east-1`), NOT
the active profile's configured region. If your stack is elsewhere, pass
`REGION=` — e.g. `make stacktest-zap STACK_NAME=IDP1 REGION=us-west-2`. Omitting
it when the stack isn't in us-east-1 fails with "stack does not exist".

## Reading the ZAP report

`make stacktest-zap` prints a self-contained report block covering EVERY rule
outcome, not just the findings:

```
🔎 ZAP DAST scan report
  Target:      https://<id>.execute-api.<region>.amazonaws.com/api
  Operations:  96 seeded (POST /op/<field>)
  Mode:        passive baseline        # or "active scan" (IDP_ZAP_ACTIVE=true)
  Rules:       114 PASS · 3 WARN · 0 FAIL · 1 IGNORE
  Alerts:      High=0 Medium=1 Low=3 Info=2
  Findings (most severe first):
    • [Medium] Cross-Domain Misconfiguration — 5 instance(s)
        https://.../op/abortWorkflow
        ↳ fix: <ZAP remediation hint>
  Report:      /path/to/zap-report.html   (+ .json)
```

- **`Rules:`** is the full tally from `zap-api-scan` — `PASS` shows how much was
  actually exercised (a big PASS count is the "nothing found" signal), `FAIL`/`WARN`
  are the actionable ones, `IGNORE` are rules muted in `scripts/sdlc/zap-rules.conf`.
- **`Findings`** lists every alert (all severities) with sample affected URLs and
  ZAP's remediation hint — actionable without opening the HTML report.
- **`Report:`** is the full HTML/JSON/MD report on disk. `make stacktest-zap`
  writes it to **`./scratch/zap-reports/`** by default (scratch is gitignored, so
  a run never litters the tree); override with `REPORT_DIR=./somewhere`. Open
  `scratch/zap-reports/zap-report.html` in a browser for the full findings view.
  (The RBAC test similarly defaults to `./scratch/api-test-results/`.) In CI
  (SOURCE_BUCKET set) the report is also uploaded to S3 and shown as `Report (S3):`.
- The probe is **WARN-only**: it PASSES even with findings (0 High/FAIL is the
  expected clean state). To gate on findings, promote a rule WARN→FAIL in
  `zap-rules.conf` and flip the `# TODO promote` gate in `validate_zap_dast`.
- To tune what's reported: edit `scripts/sdlc/zap-rules.conf` (IGNORE known-noise
  plugin ids, or WARN/FAIL to change severity).

## Tenant isolation (`tenancy`)

`make stacktest-tenancy` runs `scripts/security/live_checks/verify_tenant_isolation.py`
— the same harness as `make verify-tenant-isolation` — through the probe runner, so
its verdict is the weekly probe's verdict.

- **Against an existing stack** (`STACK_NAME=…`), that stack must already be deployed
  with `TenantIsolationMode=Strict`; the harness refuses any other mode with exit 2
  and creates nothing. Prefer `make verify-tenant-isolation STACK_NAME=…` there
  if you want its confirmation prompt; the probe form passes `--yes`.
- **Self-deploy** (`TEMPLATE_URL=…`) deploys a fresh Strict stack, runs the harness
  and tears the stack down, exactly as the weekly run does.
- Either way it creates and removes two throwaway Configuration Profiles, two tenants
  over `tenancy-verify/a/` and `tenancy-verify/b/`, throwaway Cognito users, two IAM
  roles `idp-tiv-uploader-<tenant>-<hex>` (no permissions boundary) and an access point
  stack `<stack>-tiv-ap-<hex>`, all in a `finally`. A run killed before that
  `finally` can leave the two roles behind: no CI reaper removes them, so list
  `idp-tiv-uploader-*` roles after an interrupted run.
- It passes only when the harness exits 0, prints a complete `<passed>/<total> PASS`
  tally, and reports at least one `verify:` row (the cross-tenant read refusals).
  The tally is printed as `tenancy_checks` on success; on failure the first failing
  rows are in the error.
- Pass `REGION=` when the stack is not in `us-east-1`; the runner reads
  `AWS_DEFAULT_REGION`, while `make verify-tenant-isolation` defaults to `us-west-2`.

## VPC tests (`hosting-private`, `jobsapi`) — auto-discover a VPC, then CONFIRM

These need VPC wiring. Prefer discovering a suitable existing VPC in the account
over creating one. Procedure:

1. Look for a usable VPC/subnets/SG/endpoint in the target account:
   ```bash
   AWS_PROFILE=default aws ec2 describe-vpcs \
     --query 'Vpcs[].{Id:VpcId,Cidr:CidrBlock,Default:IsDefault,Tags:Tags}' --output json
   AWS_PROFILE=default aws ec2 describe-subnets --filters Name=vpc-id,Values=<vpc> \
     --query 'Subnets[].{Id:SubnetId,AZ:AvailabilityZone,Public:MapPublicIpOnLaunch}' --output json
   AWS_PROFILE=default aws ec2 describe-security-groups --filters Name=vpc-id,Values=<vpc> \
     --query 'SecurityGroups[].{Id:GroupId,Name:GroupName}' --output json
   AWS_PROFILE=default aws ec2 describe-vpc-endpoints --filters Name=vpc-id,Values=<vpc> \
     --query 'VpcEndpoints[?ServiceName==`com.amazonaws.<region>.execute-api`].VpcEndpointId' --output json
   ```
   Prefer a VPC that already has private subnets and an `execute-api` interface
   endpoint (the private API hosting test needs one). Check the pipeline's
   persistent test VPC first — it is purpose-built for this.
2. **Show the user what you found and CONFIRM before running** — never auto-pick
   and deploy into a VPC silently. Present the VPC id, subnets, SG, and endpoint
   you intend to use and ask them to approve.
3. On approval, run with make params (NOT env vars):
   ```bash
   AWS_PROFILE=default make stacktest-jobsapi \
     STACK_NAME=<stack> \
     VPC_ID=<vpc> SUBNET_IDS=<subnet-a,subnet-b> \
     LAMBDA_SG_ID=<sg> APIGW_VPCE_ID=<vpce>
   ```
4. If no suitable VPC exists, tell the user — offer to self-create one only if
   they ask (it is slow and adds VPC-quota pressure); do not create one by
   default.

## Notes

- These reuse the SAME deploy/validate/cleanup code as CI: the runner
  (`scripts/sdlc/run_stacktest.py`) imports `codebuild_deployment.py` and drives
  its internal deploy-variant table, so results match what CI would have produced
  — no drift.
- To run all the deploy-variant tests inside a pipeline, press **Run** on the
  weekly variant-probe schedule (a GitLab project setting under **Build › Pipeline
  schedules**, carrying `IDP_RUN_PROBES=true`; the button exists only once the schedule does). `IDP_RUN_PROBES=true` is honoured only on a
  scheduled pipeline, so setting it on a manual or merge-request run does nothing;
  on the build side it is off unless the buildspec sets it.
- Permissions boundary is now verified only by the primary suite (Step 13,
  `test_step13_permission_boundaries`); the deploy-variant tests deploy without
  one.
