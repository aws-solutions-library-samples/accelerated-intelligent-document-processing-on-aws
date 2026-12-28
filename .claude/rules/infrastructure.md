---
paths:
  - "**/template.yaml"
  - "nested/**"
  - "patterns/**"
  - "iam-roles/**"
  - "feature-platform/**/template.yaml"
---

# Infrastructure rules

Covers the CloudFormation and SAM templates, the nested stacks, the Step Functions
definitions and the example IAM roles. Rules specific to feature stacks are in
[feature-platform.md](feature-platform.md).

## Must
- Make every template partition-safe. Write `arn:${AWS::Partition}:` and
  `${AWS::URLSuffix}`. In ASL files, write `arn:${Partition}:` and add
  `Partition: !Ref AWS::Partition` to `DefinitionSubstitutions`.
- Give every IAM role the conditional
  `!If [HasPermissionsBoundary, !Ref PermissionsBoundaryArn, !Ref AWS::NoValue]`.
- Add each resource to the nested stack that owns it:
  - UI API resolvers and the dispatcher go in `nested/api-resolvers/`.
  - Processing goes in `patterns/unified/`.
  - The Feature Platform host goes in `feature-platform/main-stack-extensions/`.
  - The parent must pass every parameter a nested stack requires.
- Configure Lambdas to the house pattern, an arm64 container image:
  - `PackageType: Image` and `Architectures: [arm64]`
  - an `ImageUri` of the stack's repository with the digest token,
    `<IMAGE_DIGEST:<image name>>`, which publishing stamps
  - `Metadata.IdpImage` naming the image's `source` and `recipe`
  - `DependsOn: ImageBootstrap` in the template that declares `ImageBootstrap`, so
    the image is in the repository first; in a nested template, the parent's
    nested-stack resource carries that dependency
  - no `Runtime`, `Handler`, `CodeUri` or `Layers`
  - conditional tracing, and the `LOG_LEVEL`, `METRIC_NAMESPACE` and `STACK_NAME`
    environment variables
- The one Lambda outside that pattern is each image-owning stack's inline
  `ImageBootstrapFunction`, which copies the images and so cannot be one.
- When a custom resource's function is replaced, rename the custom resource with a
  `G2` suffix (CloudFormation refuses a changed `ServiceToken`), and add the rename to
  `terraform/translator/renames.yaml`.
- When a change alters what the `--headless` or `--govcloud` transform removes or
  rewrites, raise `IdpTransformFormat` in `template.yaml` and
  `SUPPORTED_TRANSFORM_FORMAT` in `lib/idp_sdk/idp_sdk/_core/template_transform.py`
  together.
- Give every Lambda a dedicated `AWS::Logs::LogGroup` with `RetentionInDays`,
  conditional KMS and a `Condition` that matches the function's. Point the
  function at it with `LoggingConfig`. Name new groups
  `/${AWS::StackName}/lambda/<LogicalId>`, or leave the name out entirely.
- Give every function that has a declared log group a role that denies
  `logs:CreateLogGroup` on that group, so a log delivery after the group is
  deleted (a stack delete while it runs, or by hand) cannot recreate it with no
  retention or key.
- Only one kind of Lambda may keep Lambda's default log group: one that runs only
  during a stack operation (a custom-resource handler or install hook).
- Every new Lambda task state in a state machine needs:
  - a transient retrier with `MaxAttempts` of at least 3
  - any timeout codes in a separate retrier with `MaxAttempts: 1`
  - `TransientError` listed only if its handler re-raises under that name
- Give every cfn-nag or checkov suppression a specific `reason:`.
- When you add, remove or re-scope an IAM role or AWS service, update
  `docs/aws-services-and-roles.md` and `iam-roles/cloudformation-management/` in
  the same change.
- When you change the `EnableQuickStartWidget` parameter or the
  `VITE_ENABLE_QUICK_START_WIDGET` value it sets, follow
  [quick-start.md](quick-start.md).
- Keep the IAM half of the example service role scoped:
  - no IAM write on `Resource: "*"` without a permissions-boundary condition
  - `iam:PassRole` always carries `iam:PassedToService`
  - the `'Null'` condition key is quoted
- Exempt an ARN that is genuinely single-partition one line at a time in
  `ARN_PARTITION_EXEMPT` (`<path>:<line-pattern>`), with a written justification.

## Must not
- Add a CodeBuild project, a Lambda layer or any other build to a deployed stack.
  Images and the web UI are built when the release is published.
- Put a non-ASCII character anywhere in a template, comments included.
  CloudFormation's `GetTemplate` returns it as `?`.
- Name a log group after its function (`!Sub "/aws/lambda/${MyFunction}"`). That
  reverses the creation order and leaves orphaned groups that never expire.
- "Fix" existing compliant log-group shapes, or flatten nested stacks into the
  parent.
- Hardcode `arn:aws:`, `amazonaws.com`, a region or an account ID, and that
  includes inside folded `Description: >` blocks. Reword those.
- Use a `States.ALL` or `States.TaskFailed` retrier.
- Add `Resource: "*"`, `Principal: "*"`, a public bucket or topic, or an open
  security group without written justification.
- Reintroduce AppSync or the SageMaker UDOP endpoint, or describe processing as
  Pattern 1/2/3. The modes are Blueprint mode and Pipeline mode, selected by
  `use_aws_blueprints`, with `blueprint_service` choosing Bedrock Data Automation
  or Textract Insights for Blueprint mode.

## Verify with
- `make cfn-lint`, `make check-arn-partitions`
- `scripts/tests/test_lambda_log_groups.py`, `scripts/tests/test_log_group_encryption.py`,
  `scripts/tests/test_nested_stack_parameters.py`
- `scripts/tests/test_image_inventory.py`, `scripts/tests/test_custom_resource_renames.py`,
  `scripts/tests/test_template_ascii.py` and
  `lib/idp_sdk/tests/unit/test_template_transform_format.py`
- `scripts/tests/test_state_machine_retry_policies.py` and
  `patterns/unified/tests/test_workflow_transient_retry.py`
- `python3 scripts/sdlc/validate_service_role_permissions.py` and
  `scripts/tests/test_iam_privilege_escalation.py`
- Before you merge a change on the deploy path, start the manual
  `integration_tests` job.

## Sources
- [.claude/skills/infrastructure/SKILL.md](../skills/infrastructure/SKILL.md): the stack
  layout, Lambda resource pattern, log-group invariant, partition gate and
  inventory audit commands
- [.claude/skills/code-review/SKILL.md](../skills/code-review/SKILL.md): the infrastructure
  review checklist
- [docs/configuration.md](../../docs/configuration.md): Step Functions retry
  policy and how to add a task state
- [docs/aws-services-and-roles.md](../../docs/aws-services-and-roles.md): the
  service and role inventory
