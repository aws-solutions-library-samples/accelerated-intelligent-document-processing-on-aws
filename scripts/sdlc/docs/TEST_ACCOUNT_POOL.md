# Personal test-account pool

`scripts/test_pool/` lets a developer create and manage their own AWS accounts for
this project's live tests. This page describes how the pieces fit together; the
procedure is in [the `test-account-pool` skill](../../../.claude/skills/test-account-pool/SKILL.md).

## Components

| File | Runs where | What it does |
|---|---|---|
| `create_accounts.py` | Wherever the account provider's credentials are | Obtains N accounts through a provider, deploys `baseline.yml` into each, optionally bootstraps them, and writes `~/.idp-test-pool/accounts.json` |
| `providers.py` | (library) | The provider interface, the `organizations` and `existing` providers, and the loader for providers kept outside this repository |
| `baseline.yml` | In each pool account | The CI deploy role, the harness's shared permissions boundary, and a monthly cost budget |
| `bootstrap.py` | With admin access to one account | Quota increases, Bedrock model access, BDA and Textract Insights probes, S3 Block Public Access; idempotent |
| `lease_table.yml` | In the developer's main dev account | The DynamoDB lease table |
| `lease.py` | On the trusted principal (the devbox) | `register`, `acquire`, `renew`, `release`, `list`; writes and removes the `idp-pool-<n>` profiles |
| `sweep.py` | With a lease's profile | Deletes one run's resources by name prefix, writes a JSON report |
| `../sdlc/pool_account_profile.py` | In each driver | Honours `IDP_TEST_ACCOUNT_PROFILE` |

## Account providers

A provider has four methods (`AccountProvider` in `providers.py`):

- `preflight()` raises `ProviderUnavailable` when the provider cannot run on this
  machine or with these credentials. `create_accounts.py` then refuses before any
  account is touched and prints the provider's message.
- `find_existing(spec)` returns the id of an account already created for the spec,
  which is what makes a re-run after a partial failure create only what is missing.
- `create(spec)` returns a `CreatedAccount` once the account can be reached. A
  provider whose creation tool deploys a template itself sets `baseline_deployed`
  and uses `spec.rendered_baseline_path`, a copy of `baseline.yml` whose parameter
  defaults are already filled in, for a tool that cannot pass parameters.
- `admin_session(account_id, region)` returns a boto3 `Session` with administrative
  access, used to deploy the baseline and to bootstrap.

The spec carries the derived identity: email `<local>+<alias>-idp-test-<n>@<domain>`
(refused if the base address is already plus-addressed or the result exceeds the 64
characters AWS accepts), name `<alias>-idp-test-<n>`, a description, and tags.

`--provider`, then `IDP_TEST_POOL_PROVIDER`, then `"provider"` in
`~/.idp-test-pool/config.json` choose the provider; the value is `organizations`,
`existing`, an importable module, or a path to a `.py` file whose module defines
`get_provider(options)`. Options come from `--provider-option key=value`, over the
config file's `"provider_options"`.

## The baseline stack

`test-account-pool-baseline`, created with termination protection, holds:

- **`IDPTestPoolCIDeployRole`**, assumable only by `TrustedPrincipalArn` (one IAM
  role ARN; the parameter's pattern refuses `*`, an account root and session ARNs),
  with `AdministratorAccess` and an explicit deny on changing itself, the shared
  boundary, the baseline stack and the budget. The drivers deploy whole IDP stacks,
  including IAM roles, CodeBuild projects and CloudFront, and a curated permission
  list would be the union of every template in the repository; the account holds
  nothing but disposable test stacks. ⚠️ The deny guards against accidents, not
  intent: an administrator can create another role with `AdministratorAccess` and
  act through it. Its maximum session is one hour, because it is reached by role
  chaining, which AWS caps at one hour; the SDK renews the session from the source
  profile.
- **`idp-cicd-shared-PermissionsBoundary`**, the boundary
  `codebuild_deployment._ensure_boundary_policy` looks up by name for probes and
  transform deploy tests. Its document is the harness's own (`Action: *`,
  `Resource: *`): the service role's condition compares the boundary's ARN, not its
  contents. The primary suite still creates and deletes its own per-stack boundary.
- **A monthly AWS Budgets cost budget** emailing at 80% actual and 100% forecast.

None of these names starts with `idp-`, apart from the boundary, whose name the
harness's reapers never match because it carries no run prefix. S3 Block Public
Access has no CloudFormation resource type, so `bootstrap.py` confirms it instead.

## Leases and profiles

The table has one `ACCOUNT#<id>` item per pool account and, while it is leased, one
`LEASE#<id>` item. `acquire` is a `PutItem` with the condition
`attribute_not_exists(pk) OR expires_at < :now`, so two callers cannot both win an
account and an expired lease is free from the moment it expires; `ttl` mirrors
`expires_at` so DynamoDB eventually removes it. `renew` and `release` are
conditional on the caller's `lease_id`, and `renew` also on the lease being
unexpired, so a holder whose lease lapsed and was taken cannot extend or end the new
holder's. `release` removes the profile only after its conditional delete succeeds,
since the profile name belongs to the account rather than the lease.

The full `acquire` condition is `attribute_not_exists(pk) OR (expires_at < :now AND
attribute_not_exists(dirty))`. A sweep that leaves resources behind sets `dirty` and
removes `ttl` on the lease, so the account stays held past its expiry until its
holder releases it. Nothing renews a lease automatically, and a lapsed lease's
profile still works, so a run longer than its TTL must renew.

`acquire` writes, between `# BEGIN idp-test-pool idp-pool-<n>` and
`# END idp-test-pool idp-pool-<n>` markers in `~/.aws/config` (or
`$AWS_CONFIG_FILE`):

```ini
[profile idp-pool-1]
role_arn = arn:aws:iam::<pool account>:role/IDPTestPoolCIDeployRole
source_profile = default
role_session_name = idp-pool-<lease id prefix>
region = us-east-1
```

It refuses to replace an `[profile idp-pool-<n>]` it did not write. The profile is
role chaining only, with no keys in the file; the SDK and CLI refresh the session
for as long as the base credentials last. `release` removes the block.

## Consuming an account in a driver

`run_stacktest.py` and `transform_deploy_test.py` call
`apply_pool_account_profile()` first in `main()`, and `codebuild_deployment.py` calls
it after its local-run guard and the suite transcript. That script deletes the resources it judges
leaked by earlier CI runs as its first step, so outside CodeBuild it refuses to
start unless `IDP_SDLC_ALLOW_LOCAL=1` is on the command. With `IDP_TEST_ACCOUNT_PROFILE`
set, it sets `AWS_PROFILE` and `AWS_DEFAULT_PROFILE` and removes
`AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN` and
`AWS_SECURITY_TOKEN`, because the SDK reads static credentials before any profile.
Subprocesses (`aws`, `sam`, `idp-cli`) inherit that environment. With the variable
unset nothing changes.

No other script reads the variable. `integration_test_deployment.py` is not wired,
because it starts the CI account's pipeline, which runs in that account. For any
other command, `AWS_PROFILE=idp-pool-<n>` in front of it is the one-line equivalent,
provided no static credentials are set. The hook does not call STS to confirm the
account; `aws sts get-caller-identity --profile idp-pool-<n>` does.

From Python, `lease.leased_account(store, holder=..., purpose=..., source_profile=...)`
is a context manager yielding the `Lease`, whose `.profile` is the name to pass.

## Sweep

`sweep.py --prefix <run prefix> --region <r> [--dry-run]` selects two groups of
resources. Account-wide, whatever regions are given: S3 buckets (each deleted in its
own region), IAM roles and customer-managed policies, and CloudFront
response-headers policies. In each region given, and only those: root
CloudFormation stacks, log groups whose name carries the prefix after a leading
service path such as `/aws/lambda/` (`LOG_GROUP_LEADS`), KMS keys, DynamoDB tables,
BDA projects and blueprints, Textract Insights projects and blueprints, ECR
repositories and SSM parameters under `/idp/<prefix>`. A KMS key
is deleted by id, so it is selected only when every alias on it carries the prefix,
or when its description is the one the IDP template gives a retained key and no
alias on it names anything else; the aliases are read again just before deletion. A
DynamoDB table with deletion protection on is reported, not unprotected. VPC
resources are not swept; they belong to the VPC stacks. Nothing warns about a region
the run used but the sweep was not told of, so its regional resources are left and
the sweep still reads clean.
Only the default baseline names are reserved, so a custom `--ci-role-name` is
protected by the prefix rule alone. A name matches only when the prefix is followed by
the end of the name or `-`, `_`, `.` or `/`. Stacks are deleted through
`teardown_sweeps` (`record_stack`, `stop_crawlers`, `wait_for_stack_delete`,
`sweep_after_delete`), with `-iam` pre-stacks after the stacks that use their role.
Buckets are emptied of every version and delete marker first, and KMS keys are
scheduled for deletion with the seven-day minimum.

It refuses a prefix shorter than eight characters, `idp` and `idp-`, and any prefix
that would reach a baseline name, and it never selects a baseline name. A listing
that fails is reported, not read as empty, and makes the result not clean.

## Bootstrap

`bootstrap.py` reports each item as `ok`, `requested`, `pending` or `manual`:

- Quota increases, found by quota name rather than a hardcoded code: IAM roles per
  account (4000), CloudFront response-headers policies (100), Lambda concurrent
  executions, EC2-VPC Elastic IPs and VPCs per Region, and BDA blueprints. An open
  request for at least the wanted value counts as `pending` and is not filed again.
  The BDA blueprint quota's name is matched by pattern and has not been checked
  against a live account, so `manual` there means the pattern needs adjusting.
- Bedrock: the model-access use case (`--use-case-file` submits it with
  `PutUseCaseForModelAccess`), then `GetFoundationModelAvailability` per model and
  `CreateFoundationModelAgreement` for any without an agreement. The models are
  those the shipped defaults in `lib/idp_common_pkg/idp_common/config/system_defaults/`
  call (`--list-models` prints them); `--all-priced` adds every Bedrock model in
  `config_library/pricing.yaml`.
- BDA and Textract Insights are probed with a read call; no opt-in API for either
  is known to this tool, so a refusal is `manual`.
- S3 Block Public Access is confirmed, and set with `--enable-s3-bpa`.
- A note on Cognito's built-in email limit, which no quota request raises.

## Tests

`scripts/tests/test_test_pool.py` runs offline: lease contention, expiry, renewal
and release against moto's DynamoDB with an injected clock; profile writing and
removal; the driver hook; provider refusal, loading and the `existing` mapping;
email derivation; template rendering; and sweep scoping over a fake session holding
a prefixed resource of every kind beside near-miss and baseline names.
