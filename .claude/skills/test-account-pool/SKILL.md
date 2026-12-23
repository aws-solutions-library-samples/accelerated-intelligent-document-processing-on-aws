---
name: test-account-pool
description: "Use when setting up, leasing from, sweeping or tearing down a personal pool of AWS test accounts for this project's live tests (scripts/test_pool/), or when a teammate needs their own pool."
---

# Personal Test-Account Pool

This skill covers `scripts/test_pool/`: tooling a developer runs to create and
manage **their own** small set of AWS accounts for this project's live tests (the
integration harness, the deploy-variant stack tests, the transform deploy tests,
benchmarks and the local suites that need a real account). It drives live AWS
accounts. Creating accounts is something the developer does themselves, from a
machine holding the credentials their account provider needs; an assistant writes
and runs the offline parts and leases accounts, and does not create, close or
modify accounts on its own initiative.

The design and the full command reference are in
[`scripts/sdlc/docs/TEST_ACCOUNT_POOL.md`](../../../scripts/sdlc/docs/TEST_ACCOUNT_POOL.md).
This file says when and how to use it.

## What the pool is for

Live tests share whatever account the developer's default profile points at, and
several of them cannot run side by side there: each IDP stack creates dozens of IAM
roles and a CloudFront response-headers policy, both of which have account-wide
quotas, and the harness's startup sweeps reap what they believe are stale
resources of other runs. A pool gives each concurrent run an account of its own,
handed out by a lease so that two runs never land in one account, and swept by run
prefix afterwards so the next holder starts clean.

The pool is **personal and exclusive**: one developer creates it, the CI role in
every account trusts exactly one principal (that developer's devbox or workstation
role), and nobody else's runs reach it. A teammate who wants the same thing runs
the same tool and gets a pool of their own (see the last section).

## Where accounts come from: providers

`create_accounts.py` obtains accounts through an **account provider** and then
deploys the baseline stack into each. Two providers ship:

- `organizations` creates member accounts with AWS Organizations `CreateAccount`,
  run with credentials for the organization's management account.
- `existing` creates nothing and uses account ids you already have, plus a role in
  each that it can assume.

If your organisation requires accounts to be created or registered through an
internal account system, use a provider for it. A provider is a Python module
outside this repository exposing `get_provider(options)`, named by `--provider`,
by `IDP_TEST_POOL_PROVIDER`, or by `"provider"` in `~/.idp-test-pool/config.json`.
The interface is the `AccountProvider` protocol in
`scripts/test_pool/providers.py`. Follow your organisation's rules about where
accounts may come from: if they require registration in an internal system, an
account created another way is not compliant, and you should check with the team
that owns that system before using `organizations` or `existing`.

Account creation runs wherever the provider's credentials live, which for most
people is their laptop rather than a devbox. Leasing, sweeping and the tests run on
the devbox, because that is the principal the CI roles trust.

## Setting up a pool (once)

1. Deploy the lease table into your main dev account:
   `aws cloudformation deploy --stack-name test-account-pool-leases --template-file scripts/test_pool/lease_table.yml`.
2. Create the accounts, deploy their baseline and bootstrap them in one run:
   `python3 scripts/test_pool/create_accounts.py --count 3 --email <you@example.com> --alias <you> --trusted-principal-arn <your devbox role ARN> --provider organizations --provider-option profile=<management profile> --bootstrap`.
   Give the role's own ARN (`aws iam get-role`), never an assumed-role session ARN;
   the script refuses the latter.
3. Register them: `python3 scripts/test_pool/lease.py register --manifest ~/.idp-test-pool/accounts.json`.
4. Re-run `bootstrap.py` (through a lease, below) until nothing is `requested` or
   `pending`. Quota increases are reviewed by AWS and can take hours to days, and
   some steps (the Bedrock use case without `--use-case-file`) are `manual`: the
   report says what to do in the console.

## Using an account: leases

```bash
python3 scripts/test_pool/lease.py acquire --purpose "stacktest-waf" --prefix idp-1222-101500
export IDP_TEST_ACCOUNT_PROFILE=idp-pool-1
python3 scripts/sdlc/run_stacktest.py waf ...
python3 scripts/test_pool/lease.py release --account-id <id> --lease-id <lease id>
```

- `acquire` takes the lease with one conditional write and writes the profile
  `idp-pool-<n>` into your AWS config. The profile holds no keys: it assumes the
  account's CI role from your base profile (`--source-profile`, default
  `$AWS_PROFILE` or `default`) or from the instance's own credentials
  (`--credential-source Ec2InstanceMetadata`). It prints the lease as JSON, which
  holds the `lease_id` you need to release.
- A lease expires after `--ttl-hours` (default 6). An expired lease is free at
  once, so a crashed run cannot hold an account for ever. ⚠️ Nothing renews a lease
  for you, and the profile keeps working after it lapses, so a run that outlives
  its TTL can end up sharing the account with the next holder. Give a long run a
  long enough `--ttl-hours`, or call `lease.py renew` while it runs.
- `IDP_TEST_ACCOUNT_PROFILE` is read only by `codebuild_deployment.py`,
  `run_stacktest.py` and `transform_deploy_test.py`, at the top of `main()`; it
  sets `AWS_PROFILE` and removes ambient static credentials, which would otherwise
  win over any profile. Set it on the command (`IDP_TEST_ACCOUNT_PROFILE=idp-pool-1
  python3 scripts/sdlc/run_stacktest.py ...`) rather than exporting it, because no
  other command reads it and would silently use whatever account the shell already
  points at. For any other command, put `AWS_PROFILE=idp-pool-<n>` in front of it,
  with no `AWS_ACCESS_KEY_ID` in the environment, and confirm the account once with
  `aws sts get-caller-identity --profile idp-pool-<n>`.
- `codebuild_deployment.py` refuses to start outside CodeBuild, because its first
  step deletes the resources it judges leaked by earlier CI runs in whatever account
  the credentials reach. To run it in a leased pool account on purpose, put
  `IDP_SDLC_ALLOW_LOCAL=1` in front of the command beside
  `IDP_TEST_ACCOUNT_PROFILE`. `--help` prints its usage and touches nothing.
- `release` runs the sweep for the recorded `--prefix`, in the regions recorded at
  `acquire` (`--region` on either command), through the profile. Record every
  region the run used: a region left out is not swept and the sweep still reads
  clean. If the sweep leaves anything behind, the lease is marked **dirty**: it
  outlives its TTL, no `acquire` takes the account, `list` shows it, and the
  command exits 1. Read the report, clean up, and release again (`--force` releases
  anyway, `--no-sweep` skips the sweep).

Always pass the run's own prefix (the harness's `idp-MMDD-HHMMSS` stack name) to
`acquire` or `release`. `sweep.py` refuses a prefix shorter than eight characters
or one that could reach the pool's own baseline resources, and `--dry-run` shows
the selection without deleting.

## Cost and cleanup

- Each account carries an AWS Budgets monthly cost budget (`--budget-usd`, default
  300) that emails at 80% of actual and 100% of forecast spend. A budget alerts; it
  does not stop anything.
- What costs money between runs is what a run left: retained KMS keys (scheduled
  for deletion by the sweep with the seven-day minimum), retained DynamoDB tables,
  buckets, log groups and ECR images. VPC resources (the VPC stack tests' NAT
  gateways and Elastic IPs) are not swept; they go with their own stacks, so check
  for a VPC stack that failed to delete. Run `sweep.py --dry-run` with a run's
  prefix when in doubt.
- To retire an account: release it, `lease.py deregister --account-id <id>`, delete
  its baseline stack (termination protection is on, so disable it first,
  deliberately), and close the account through your provider's own process.

## A teammate's own pool

A teammate repeats "Setting up a pool" with their own email, alias, devbox role
ARN and lease table. Nothing is shared: no account trusts another developer's
role, and the lease table, manifest (`~/.idp-test-pool/`) and profiles are per
person.
