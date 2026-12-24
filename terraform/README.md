# Terraform module generation

This directory holds the tooling that turns the accelerator's CloudFormation templates
into a Terraform module, and the evidence that the result deploys. It is the developer
tier of the Terraform documentation; the user guide is
[docs/terraform.md](../docs/terraform.md).

| Path | What it is |
|---|---|
| `translator/` | the `idp_tf` package: CloudFormation in, Terraform module tree out |
| `translator/schemas/awscc.json` | the vendored subset of the `hashicorp/awscc` provider schema the translator reads |
| `translator/scripts/refresh_awscc_schema.py` | regenerates that subset |
| `translator/tests/` | unit tests and the offline per-template gate |
| `translator/schemas/create_only.json` | the CloudFormation registry's create-only properties for each type the templates use, read from `cfn-lint` |
| `translator/scripts/refresh_create_only.py` | regenerates that list |
| `translator/examples/s3_bucket_plugin/` | an example [plug-in](#plug-ins-a-deployers-module-for-a-resource-type) that writes every bucket as a call of a minimal local module |
| `translator/renames.yaml` | logical-id and nested-stack renames, from which a release writes `moved` blocks, and `forget_old` renames of custom resources, from which it writes `removed` blocks |
| `bridge/` | the Lambda function that runs CloudFormation custom-resource handlers for Terraform |
| `tools/parity.py` | the release-time property comparison of a Terraform deployment with its CloudFormation twin (`make terraform-parity`), and its explained differences, `tools/parity_baseline.json` |
| `tools/replay_releases.py` | replays the current translator over the templates of past release tags |
| `prototype/` | root-module fixtures used for live validation, and the raw notes of those runs (`RESULTS.md`) |

## How the translator works

### The pipeline

`python -m idp_tf.cli` (run from `terraform/translator`, or with that directory on
`PYTHONPATH`) runs these stages:

1. **Load.** `expand.load_template` reads the template YAML. Two inputs are supported.
   A *published* main template (the `idp-main.yaml` the publisher packaged, whose code
   locations are already `s3://` URIs) is the release path; its nested templates are
   fetched by their S3 `TemplateURL` into `--nested-cache`. With `--offline`, the
   source `template.yaml` of a checkout is read instead: `offline_placeholders`
   replaces local code paths with placeholders and `local_loader` resolves each
   nested stack's `./<dir>/.aws-sam/packaged.yaml` to `<dir>/template.yaml`. The
   offline form needs no build and no AWS access, which is what makes it usable as a
   per-pull-request gate; its output is not deployable.
2. **Expand.** `expand.expand` runs the SAM transform locally with
   `aws-sam-translator`, so the translator only ever sees plain CloudFormation. It
   normalises the details SAM leaves behind (YAML dates read as text, `arn:aws:`
   managed-policy ARNs made partition-safe).
3. **Plan.** `Translator._plan_all` assigns every resource one of four kinds:
   - `custom` for `Custom::*` and `AWS::CloudFormation::CustomResource`, run through
     the bridge;
   - `module` for `AWS::CloudFormation::Stack`, which becomes a child module, itself
     translated recursively;
   - `aws` for every other type in the default mode, `aws`, through its hand mapping
     to `hashicorp/aws`; a type without one fails the translation. In the comparison
     modes, only `aws_mappers.HYBRID_TYPES` (`hybrid`) or nothing (`awscc`) goes to
     `aws`, plus any type `awscc` does not have;
   - `awscc` for everything else in the comparison modes, generated from the `awscc`
     schema.
   Resources whose `DeletionPolicy` is anything but `Delete` are recorded as retained.
   Before planning, `oauth_urls.custom_resource_writes_oauth_urls` rewrites the
   translator's copy of a template holding the `WebUIClientOAuthUrlsG2` custom
   resource, so that one writer owns the Cognito client's OAuth URL lists (see
   `LIFECYCLE_OVERRIDES` below). It fails the translation with `OAuthUrlsShapeError`
   when the template no longer has the shape it expects.
4. **Render.** Each plan is emitted as HCL, and conditions, mappings, parameters and
   outputs become `locals.tf`, `variables.tf` and `outputs.tf`. Intrinsic functions are
   translated to Terraform expressions.
5. **Write.** `cli.write_module` writes the tree: the root module, `modules/<nested>/`
   per nested stack, `versions.tf`, `bridge.tf` when the template has custom
   resources, `label.tf` when `--label-template` and `--version` are given,
   deterministic zips under `zips/`, a `translation-report.json`, `moved.tf` files
   when the previous release's manifest was given and an address changed (in the
   module that holds both ends of a move; see
   [`moved` blocks and the rename table](#moved-blocks-and-the-rename-table)), and
   at the root `idp-terraform.json`. That last file is the contract with `idp-cli`
   and with the next release's translation. Format version 3 has these keys:

   | Key | Read by | What it is |
   |---|---|---|
   | `parameters` | `idp-cli deploy --terraform --parameters` | `{<CfnName>: {variable, type, required, sensitive}}` |
   | `tagsVariable` | `idp-cli deploy --terraform --tags` | the module's tags variable (`tags`); absent from a module published before it had one, which `idp-cli` then refuses tags for |
   | `retainedAddresses` | `idp-cli delete --terraform`, and the deploy's plan guard | addresses of resources with a `DeletionPolicy` other than `Delete`, removed from state before destroying |
   | `statefulAddresses` | the deploy's plan guard | addresses of every resource of a stateful type |
   | `customOutputEdges` | reviewers | every create-only property fed by a custom resource's output, and whether it is handled |
   | `resources` | the next release's translation | each resource's nested-stack path, logical id, type and every address it became; for an IAM role, also `inlinePolicies`, each inline policy's address and name |
   | `moves` | the next release's translation | every `moved` block written so far |

   Version 1 had only the first two, and version 2 had no `inlinePolicies`;
   `idp-cli` reads any of them.
6. **Check.** `cli.tree_checks` runs the whole-tree checks described under
   [Upgrade safety](#upgrade-safety) and [Completeness](#completeness), and any
   failure fails the run.

There is no best-effort path. A type, property, resource key or intrinsic the
translator does not understand raises `TranslationError` naming the resource and the
property, and the run fails. `--survey` collects every such failure instead of stopping
at the first, which is how to see the whole of what a template change needs.

### Provider mapping

The default mode, `aws`, sends every type to a hand-written `hashicorp/aws`
mapping, so the module needs neither the `awscc` provider nor the Cloud Control API,
whose actions are in the `cloudformation:` IAM namespace and which a service control
policy denying CloudFormation also denies. The mappings are split by service family:
`aws_mappers.py` (IAM roles and policies, Lambda functions, log groups, CodeBuild,
EventBridge, ECR, WAF web ACLs, the Cognito user pool, CloudFront), and
`aws_mappers_storage.py`, `aws_mappers_apigw.py`, `aws_mappers_compute.py`,
`aws_mappers_data.py`, `aws_mappers_identity.py` and `aws_mappers_messaging.py`.
`mapper_registry.py` gathers them and refuses a type mapped twice. `hashicorp/aws` has
no Lambda version resource, so an `AWS::Lambda::Version` makes its function publish
(`publish = true`) and becomes a `terraform_data` carrying the published version.

Releases before the `aws` mode generated `hybrid` modules: the types in
`aws_mappers.HYBRID_TYPES` went to `hashicorp/aws` and every other type the `awscc`
schema has to generated `awscc` resources. Those types were hand-mapped first, for one
of three reasons, each found by a live deploy or re-plan rather than by reading:

- `awscc` has no resource for it (CodeBuild projects, Cognito user pools, the
  CloudFront distribution, the WAF web ACL, SQS queue policies, inline IAM policies);
- Cloud Control fails on or ignores a property (an internal error creating EventBridge
  rules; `EmptyOnDelete` ignored on an ECR repository, because Cloud Control's delete
  receives only the identifier);
- the service normalises what it stores, so `awscc`, which compares literally, shows a
  change on every plan (sorted lists on S3 buckets and DynamoDB tables, re-encoded
  bucket policies, a function name returned as an ARN on event source mappings, an
  account principal returned as the root ARN on Lambda permissions, dashboard bodies,
  Cognito user attributes, and IAM policy documents, where IAM stores a one-element
  array as a scalar). `hashicorp/aws` compares these semantically.

`--mode hybrid` and `--mode awscc` remain for comparison, and `--mode hybrid
--aws-types <type>,...` sends named types to their hand mappings while the rest stay
`awscc`, which is how one family can be checked while the others are not yet mapped.
`--mode awscc` does not produce an empty re-plan or a clean destroy.

### DynamoDB table encryption

A table's `SSESpecification` chooses one of three keys, and the mapper writes each as
the provider's `server_side_encryption` block, which it always emits when the property
is present:

| CloudFormation | Key | `server_side_encryption` |
|---|---|---|
| `SSEEnabled` false or unset | AWS-owned | `enabled = false` |
| `SSEEnabled` true, no `KMSMasterKeyId` | AWS-managed (`aws/dynamodb`) | `enabled = true`, `kms_key_arn` unset |
| `SSEEnabled` true with `KMSMasterKeyId` | customer-managed | `enabled = true`, `kms_key_arn` the key's ARN |

Any of the three properties may be an `Fn::If`, with `AWS::NoValue` branches, which
is how an extension chooses between the AWS-owned or AWS-managed key and a key the
deployer supplies. Each argument then renders as a conditional expression, for
example `enabled = (local.c_has_kms_key ? true : false)` and
`kms_key_arn = (local.c_has_kms_key ? var.kms_key_arn : null)`. An unset
`SSEEnabled` is false, CloudFormation's default. The provider sets `SSEType`
itself, to `KMS` whenever encryption is enabled, so `SSEType` is checked rather than
written. The mapper evaluates every combination of the conditions the three
properties use, treating a condition defined as another's `Fn::Not`, or as the same
expression, as the same choice (so `HasKey` and its complement `NoKey` are never
both true); conditions that differ in any other way are taken as independent. It
refuses the property, naming the combination, when a branch
sets `SSEType` to anything but `KMS` or unset, or names a key while `SSEEnabled`
is not a literal true there (false, unset, or a parameter or `Condition` whose value
cannot be read), because the provider drops the key without a word whenever
encryption is off. It also refuses an `SSESpecification` that is itself an `Fn::If`,
and one whose properties branch on more than eight independent conditions. `enabled = false` is written rather
than leaving the block out because the block is optional and computed: an absent
block would never move a table that holds a KMS key back to the AWS-owned key, and
the provider shows no change for `enabled = false` on a table that already uses it.
⚠️ `kms_key_arn` is computed too, so a condition that changes from a customer key to
the AWS-managed key after the table exists plans no change, and the table keeps the
customer key until the setting is changed outside Terraform. A change to or from the
AWS-owned key is planned.
`translator/tests/test_aws_mappers_storage.py` pins each form, and plans a
translated module under mock providers for both values of the condition.

### Adopting a deployment's awscc resources

A type `hybrid` sent to `awscc` has deployments whose state holds an `awscc_*`
resource for it, and Terraform cannot move a resource between types. So every mapper
of such a type (in the vendored `awscc` schema and not in `HYBRID_TYPES`,
`mapper_registry.needs_adoption`) declares how an upgrade imports the existing
resource, and the translation fails if one does not:

- a `SpecMapper` writing one resource sets `import_id`, a template of the
  `hashicorp/aws` resource's import id with `{attr}` placeholders filled from the old
  `awscc` resource's state attributes (`{id}` is Cloud Control's identifier, `{a.b}`
  a nested one) and literals the mapper knows;
- any other mapper gives `adoptions(tr, plan)`, `(address, template)` for each
  resource it writes that is kept; an empty list forgets the old resource;
- a mapper whose logical ids change between releases (SAM's hashed
  `<Api>Deployment<hash>`) may give `fallback_adoptions(tr, plan)`, `(regex over the
  old <type>.<name>, targets)`, used when the exact old address is not in state and
  exactly one resource of the module matches.

`cli.tree_adoptions` writes the result into `idp-terraform.json` (since format 4) as
`adoptions`: per resource, the old address (`from`, or `fromPattern` with
`fallbackFor`) and each new address with its `importId` and its `instanceKind`
(`count`, `for_each` or `single`, read from the rendered resource block), which decides
the instance key the import names: the earlier module's key is not carried over,
because a resource may have gained or lost `count` since (the stack KMS key and its
alias gained it after 0.6.15). `tests/test_upgrade_safety.py` runs the SDK's adoption
from each published module with `awscc` resources
(`tests/fixtures/<version>-awscc-instance-kinds.json`, written by
`scripts/awscc_kinds_fixture.py`) and validates the import blocks against the module.
Each exact `from` also gets a `removed` block with `destroy = false` in the module that
holds it (`cli.tree_adopted_awscc`, written with the `forget_old` renames by
`moved.removed_tf`; see [`removed` blocks for `forget_old` renames](#removed-blocks-for-forget_old-renames)),
so a root configuration that upgrades without the adoption forgets the old resource
instead of destroying it. A fallback entry (`fromPattern`) gets none, since a `removed`
block cannot name a pattern, and neither does a resource that is not adopted (a
mapper's `not_adopted`, an API Gateway deployment whose logical id changed, a resource
the new release no longer has): those still plan as destroys when the adoption is
skipped, and `idp-cli` destroys or forgets them on purpose when it adopts (forgetting
them in the module would orphan them on that path too). An extension module writes
none (`--extension`): an extension's root configuration has never configured an `awscc` provider, so no extension state holds an `awscc` resource. A
`removed` block names a resource type, not a provider requirement, so a fresh
deployment still installs no `awscc` provider: `tests/test_forget_old.py` measures
that with every pinned binary, on a fixture with nothing but an empty provider mirror
and on the whole main module (`terraform get` and `terraform providers`).
`usesAwscc` says whether the
module still has an `awscc` resource, which decides whether `idp-cli` writes an `awscc`
provider block. The SDK (`idp_sdk/_core/terraform_adopt.py`) reads the deployment's raw
state, writes root `import` blocks, removes the old addresses from state, and refuses a
plan that leaves an import out or replaces an adopted resource; `docs/terraform.md`
describes it from the user's side. An adopted resource must then plan as no change or
an in-place update: a force-new argument whose value an adopted resource cannot match
is kept with `ignore_changes`, and a name the module generates for a type that needs
adoption is kept for the resource's lifetime (`aws_mappers.generated_name_lifecycle`),
because Cloud Control generated the adopted resource's name in another form.
`translator_lifecycle` applies `LIFECYCLE_OVERRIDES` and `STABLE_CUSTOM_OUTPUTS` to a
hand mapping as `emit_awscc` does, keeping the awscc path's key names so an upgrade
keeps the keys.

`awscc` attribute names are the CloudFormation property names in snake_case, because
the provider is generated from the CloudFormation registry. `awscc_schema.py` matches
them on a normalised key, exactly rather than fuzzily, and an ambiguous match is an
error.

CloudFormation does several things implicitly that the translation has to do
explicitly:

- **Plan-time conditions across modules.** A nested stack's condition can read a
  parameter the parent fills with a resource attribute, which is unknown at plan time,
  while `count` must be known. The parent therefore also passes a `<variable>__cond`
  stand-in that is known at plan and never empty, which is exactly what
  CloudFormation's condition sees.
- **Stack tags.** CloudFormation propagates stack tags to every taggable resource;
  `awscc` has no `default_tags`. Every module declares a `tags` variable, passes it to
  its nested modules, and merges it into the tag attribute of each `awscc` resource
  whose type has one. `awscc_schema.tag_attribute` reads that attribute and its shape
  (a list of `{key, value}`, a `map(string)`, or a JSON string) from the vendored
  schema, and fails the translation on a tag attribute in any other shape. The
  template's own keys win, and with `tags` empty each expression evaluates to the
  attribute's value without the merge. A type whose registry schema lists its tags as
  create-only (`schemas/create_only.json`) gets `ignore_changes` on them.
  `tests/test_module_tags.py` checks every generated tree and cross-checks the schema
  derivation against the registry's `tagging` metadata.
- **Dependencies.** A reference to a nested stack waits for the whole module.
- **Pseudo-parameters** are read once at the root and passed down, because a data
  source inside a module with `depends_on` is deferred to apply.
- **`Ref` on composite identifiers.** See `AWSCC_REF_ATTR` below.
- **IAM propagation.** A `time_sleep` after each role and its policies, and one after
  the bridge role before Lambda accepts it as a principal.
- **Network interfaces at destroy.** The root module has one `time_sleep`
  (`lambda_eni_release`, `Translator.eni_release`) that every function with a
  `VpcConfig` depends on, and that depends on those functions' roles, their
  managed-policy attachments and every grant allowing `ec2:DeleteNetworkInterface`.
  Its `destroy_duration` is 25 minutes when a function is in a VPC and `0s`
  otherwise, so a destroy keeps the roles until Lambda has released the shared
  network interfaces, which it does with the role of the function that created
  them. One wait rather than one per role, because a sleeping `time_sleep` holds a
  `-parallelism` slot; none in a nested module, whose roles go before the root's
  functions anyway. A held grant that waits for a function, a custom resource or a
  nested stack would be a dependency cycle, and fails the translation.
- **`cfnresponse`.** CloudFormation makes it importable for inline Python functions;
  a stand-in is packaged with each inline function that imports it.
- **Deterministic zips.** Inline-function and bridge zips are built at translation
  time, because a zip built at plan time inside a module with `depends_on` is unknown
  on every plan.

### The bridge

`bridge/index.py` runs CloudFormation custom-resource handlers. Each custom resource
becomes an `aws_lambda_invocation` with `lifecycle_scope = "CRUD"` against the bridge,
plus an `aws_lambda_permission` on the handler naming the bridge's role (the handler
grants the permission, rather than the bridge's policy listing every handler, so the
bridge does not depend on handlers that themselves depend on custom resources). The
bridge builds the event CloudFormation would have sent, gives the handler a pre-signed
S3 URL as `ResponseURL`, invokes it asynchronously, waits for the response object and
returns it; a `FAILED` response fails the apply with the handler's reason. Because
Terraform passes the previous input but not the previous result on update and delete,
the bridge keeps each resource's physical ID in its bucket between calls.

A delete with no recorded physical ID fails, naming the resource and the missing
record, and does not call the handler. CloudFormation always sends a delete its
physical ID, and several of this solution's handlers delete by it, among them the S3
Vectors knowledge base's, the OpenSearch index's and the MCP gateway interceptor
attachment's. Given an invented ID, such a handler either fails or finds nothing under
that ID and reports success, and either way the real resource stays in the account.
A successful Delete keeps the record, so a Delete that Terraform sends again (because
it never saved the first one's result) still finds it. The record is lost only if the
bridge bucket is emptied before `terraform destroy`, which is why `idp-cli delete
--terraform` leaves the `force_destroy` bridge buckets for destroy to empty.
The bridge that runs during a destroy is the one the deployment last applied, so a
deployment applied from an earlier module keeps the earlier behaviour (an invented ID,
a failure ignored) until it is applied with a module that has this one.

Three behaviours of the bridge exist because a live run needed them. It is granted
`s3:ListBucket` on its bucket, since without it a missing response object reads as
`AccessDenied` rather than `NoSuchKey`. It retries `AccessDenied` for up to 60 seconds
on the first call, while its own role propagates. And it signs the response URL against
the regional S3 endpoint, because the global endpoint answers a new bucket outside
`us-east-1` with a 307, which `urllib` does not follow on `PUT`.

With `DeployInVPC=true` the bridge is in the VPC like every other function. Its
`vpc_config` is the one the module's own functions most often carry, rendered the same
way, so it attaches under the same condition to the same subnets and security group,
and its role is given AWS's managed `AWSLambdaVPCAccessExecutionRole` policy under
that condition, as the template's roles get it (under `DeployInVPC`, or from SAM for a
function with no explicit `Role`). In the pattern stack that
shape also carries the functions' second branch, `LambdaSubnetIds` when
`ApiGatewayVisibility=PRIVATE` without `DeployInVPC`, which the template's rules
refuse at plan, so in practice the bridge is in the VPC exactly when `DeployInVPC` is
true. With `DeployInVPC=false` it has neither the attachment nor the policy. A module
whose own functions have no `VpcConfig` gives its bridge none.

A response that answers `NoEcho` comes back with its `Data` left out. CloudFormation
masks such a response's data; Terraform would keep it in the invocation's `result`,
which `hashicorp/aws` does not mark sensitive and which plan output prints whenever the
invocation is updated, replaced or destroyed. A `GetAtt` of a NoEcho custom resource
is therefore translated as a read from the value's own source, through a data source
whose attribute the provider marks sensitive: `NO_ECHO_CUSTOM_READS` in
`translate.py` names each (type, attribute) and how to read it, such as
`Custom::ResolveSecret`'s `SecretValue`, read with `aws_secretsmanager_secret_version`.
`test_every_custom_resource_that_answers_no_echo_is_read_from_its_source` fails when a
handler that answers NoEcho has no entry there, or an entry names a type whose handler
does not.

Values the module generates are kept out of plan output in the same way. A
`GenerateSecretString` becomes a `random_password` (`hashicorp/random`), whose
`result` is sensitive and whose `id` is `none`, rather than the
`aws_secretsmanager_random_password` data source, whose `id` is the generated value
and is printed by every plan. `test_no_generated_secret_is_an_id_or_a_displayed_attribute`
fails if a generated module holds a type whose `id` is a generated value, or a data
source whose `id` nobody has checked.

The handler runs inside the bridge's synchronous invocation, so the bridge's 15-minute
Lambda limit bounds every custom resource. The slowest one measured, the container
image build, took under two minutes.

### The label stack

`static_files.label_tf` writes `label.tf`: an `aws_cloudformation_stack` named exactly
`stack_name`, so `idp-cli --stack-name` and the deployment's own lookups by stack name
find it, and a suffixed name would break both. Its description is the main template's
description with `(Terraform)` and a read-only notice appended, keeping the tracking
marker first and intact. It holds one `AWS::CloudFormation::WaitConditionHandle`, the
deployment's non-`NoEcho` settings as parameters whose `AllowedValues` is exactly the
current value (so a CloudFormation update cannot change them), and the main template's
outputs plus `TerraformResourceDirectory` and `TerraformResourceDirectoryVersion`. The
template is passed by URL from the bridge bucket, because with its parameters and
outputs it exceeds the 51,200 bytes CloudFormation accepts inline; the key carries a
hash of the content, so a change is a new URL and Terraform updates the stack.
CloudFormation performs no update when only parameter values or outputs change (it
answers "No updates are to be performed", which the provider reports as success), so
the handle's `Metadata.Settings` is an `md5` of the parameters and outputs: any change
to either is a change to the resource, and the stack's parameters keep showing the
values in effect, which `idp-cli deploy --terraform` reads back as the deployment's
kept settings. `enable_cfn_stack_label = false` turns it off. The user-facing description is in
[docs/terraform.md](../docs/terraform.md#the-read-only-label-stack).

### The resource directory

`TerraformResourceDirectory` names `terraform/cfn-resource-directory.json` in the
bridge bucket. It is a CloudFormation-shaped list of every module's resources (logical
ID, type, and physical ID with CloudFormation's `Ref` semantics), with child modules
standing in for nested stacks. The translator writes it in a mode
(`_directory_mode`) that keeps CloudFormation's `Ref` semantics exactly, which can
differ from the Terraform attribute the HCL uses elsewhere.

`lib/idp_sdk/idp_sdk/_core/terraform_stack.py` reads it. Importing `idp_sdk` installs
a hook on every CloudFormation client botocore creates; for a label stack, and for the
synthetic nested stacks the directory describes, it answers `ListStackResources`,
`DescribeStackResource`, `DescribeStackResources` and the nested stacks'
`DescribeStacks` from the directory, and passes everything else through. So no
`idp-cli` or SDK call site needed to change. A caller that does not go through
botocore in a process that imported `idp_sdk` does not see it: a subprocess running the
`aws` CLI, for example, sees only the label. `scripts/rbac_common.py` routes its
lookups through `boto3` for that reason. `StackDeployer._stack_exists` in
`lib/idp_sdk/idp_sdk/_core/stack.py` refuses a CloudFormation deploy or delete of a
label stack.

## Upgrade safety

A Terraform upgrade replaces a resource whenever its address changes or a
property it cannot change in place does, and CloudFormation's semantics do not
protect it: there is no `DeletionPolicy`, and a value CloudFormation reads at
deploy time can be unknown to Terraform at plan time. Three mechanisms keep an
upgrade from losing data, and the plan guard in `idp-cli` backs them up.

### Stateful addresses and the plan guard

`idp_tf/safety.py` declares `STATEFUL_TYPES`, every type whose replacement or
deletion loses something the template cannot recreate, each with what is lost,
and `NOT_STATEFUL`, the types a reader might expect there with the reason each is
not. A resource with a `LIFECYCLE_OVERRIDES` entry is stateful too, because a
second writer owns part of its value. The translator computes
`statefulAddresses` from those lists; nothing is listed by hand.
`idp-cli deploy --terraform` refuses a plan that deletes or replaces any address in
`statefulAddresses` or `retainedAddresses`, of the installed module or the new one
(`protected_deletions` in `lib/idp_sdk/idp_sdk/_core/terraform_deploy.py`), unless
given `--terraform-allow-replace-stateful` (the earlier name,
`--terraform-allow-replace-retained`, still works). A deletion of an old address
whose resource moved without a `moved` block is refused the same way. So is a
deletion of any address in `forgottenAddresses`, whatever its type (see
[`removed` blocks for `forget_old` renames](#removed-blocks-for-forget_old-renames)):
an `aws_lambda_invocation` is in no stateful list, so without this a missing or
bare `removed` block would send the old handler its Delete with nothing refused.

### Create-only properties fed by a custom resource

A custom resource is an `aws_lambda_invocation`. When any of its inputs changes,
its `result` is unknown until apply, so a property that reads it is unknown at plan,
and if that property cannot change in place Terraform plans a replacement.
CloudFormation sees the handler's actual answer and updates nothing. Measured on a
live upgrade: renaming the roles updated the custom resource that creates the S3
Vectors knowledge base, and the knowledge base's data source, whose
`KnowledgeBaseId` is create-only, was replaced.

`safety.custom_output_edges` finds every such edge at translation time. It
propagates "may be unknown" from each custom resource's outputs through
parameters, nested-stack outputs and other resources (a resource whose create-only
property is tainted is replaced, so its identity is tainted too; any attribute of
a resource with a tainted input is treated as tainted), and reports each
create-only property it reaches. Create-only comes from
`schemas/create_only.json`, the registry's `createOnlyProperties` for each type
(the `awscc` provider is generated from the same registry), plus each hand
mapper's `force_new` list where the `hashicorp/aws` provider replaces on more
properties than the registry lists (a DynamoDB key schema, a user pool's name and
alias attributes, a rule's event bus). The edges are printed
(`custom-output edge: ...`) and written to `customOutputEdges`.

An edge into a stateful resource fails the translation unless
`STABLE_CUSTOM_OUTPUTS` in `translate.py` says why the handler returns the same
value on every Update. For each entry the attribute is emitted with
`ignore_changes`, plus `replace_triggered_by` a `terraform_data` holding the same
value with every custom-resource output replaced by that resource's name, so a
change in anything else the value is made of still replaces the resource, as it
would under CloudFormation. `PASS_THROUGH_ATTRS` lets that key read through a
resource that only carries a value on (an SSM parameter's `Value`). Both
behaviours were checked offline with `terraform_data` on Terraform 1.7.5 and
OpenTofu 1.7.10: creating the key resource on the upgrade that introduces it does
not trigger a replacement, and changing its input does.

### `moved` blocks and the rename table

The translator takes `--previous-manifest <path or https URL>`, the previous
release's `idp-terraform.json`, and pairs each of its `resources` with the current
tree (`idp_tf/moved.py`): by identity (nested-stack path and logical id), through
`renames.yaml` for a logical-id or nested-stack rename, or by inference when a
logical id and type left one nested stack and appear in exactly one other. Each
pair whose addresses differ becomes a `moved` block (written where the last
paragraph of this section says), for the main
resource and every companion it became (a bucket's configuration resources, a
role's policies). A renamed nested stack moves as one `module` block. Moves are
kept in `moves` and written again by every later release, so a deployment that
skips releases still follows them. A resource whose Terraform type changed cannot
be moved and is reported. The publish path (`idp-cli publish --terraform`, and
`publish.py`) reads the previous manifest from the module the bucket's
`idp-terraform-latest.json` pointer names before uploading the new one.

A role's inline policies are labelled by policy name, not by position
(`aws_iam_role_policy.<role>_<name>`), because IAM identifies an inline policy by
its role and its name. Labelled by position, a policy inserted ahead of others
renamed every later address's policy, which replaces it, and the replacement of
one address was created before the deposed object of another address holding the
same name was destroyed: the destroy deleted the policy just written. Keyed by
name, a reordered or renumbered list (SAM names policies `<Role>Policy<n>` by
position) updates the same-named policies in place, as CloudFormation does. The
manifest (format 3) records each role's `inlinePolicies` names, and the moves pair
policies by name. Modules before format 3 used `<role>_<n>` labels and record no
names, so the translator reads them from the previous module itself
(`--previous-module <zip or directory>`, which the publish path passes); without
it, a positional address in the previous manifest fails the translation. A
`--previous-module` or `--previous-manifest` that cannot be read (missing, not a
zip or a module directory, not JSON) fails the translation with a `translation
failed:` message naming the option.

A role's managed-policy attachments are keyed by policy, not by position, for the
same reason: IAM identifies an attachment by its role and its policy ARN. The
`for_each` map of `aws_iam_role_policy_attachment.<role>` is keyed by the last
segment of a literal ARN (`AWSLambdaBasicExecutionRole`), the label of a policy
resource, or the name of a variable, read from the expression so the key is known
at plan time; an `Fn::If` element contributes its key under its condition. Modules
up to 0.6.18 keyed them `"0"`, `"1"`, … by position, and inserting an ARN gave
every later one a new key: the upgrade destroyed the old key's attachment and
created the new key's, both naming one policy, and when the detach ran last the
role lost the policy and the re-plan wanted to create it again. Given
`--previous-module`, the translator reads each positional attachment block
(`moved.positional_attachments`) and writes an instance move from each index to
the key that now names the same policy (`["1"]` to
`["AWSLambdaSQSQueueExecutionRole"]`), which the manifest keeps in `moves` so a
deployment that skips releases still follows it. An index that depends on a
condition (an element after a conditional part of a different length) cannot be
moved by a static block and is reported as a warning; no published module has
that shape. A previous attachment block the translator cannot read (an
unrecognised layout or `for_each`, or an ARN expression that yields no policy
key) fails the translation, naming the block, because its instances would get
no move and the upgrade would detach their policies.

A `moved` block is written in the module that holds both of its ends, as
`modules/<name>/moved.tf` with module-relative addresses, and only a move
between modules goes in the root `moved.tf`. A root block naming a resource
inside a module called with `count` (the knowledge-base and feature-platform
stacks) must spell the instance key, `module.<name>[0].…`; without it the block
names an instance that does not exist and Terraform ignores it with no error,
so the plan destroys and creates instead. A block inside the module applies to
every instance, and the root ones that remain carry `[0]` for each
`count`-called module. The source end of a root block is an address in the
previous release's state, so its `[0]` follows the module calls of the previous
module (`--previous-module`) rather than the current ones: a resource moving out
of a stack that release called with `count` is named at the instance a
deployment on that release holds, even when the current release removes or
renames the stack or stops calling it with `count`. Without `--previous-module`,
both ends follow the current calls.

A stack that gains or loses its CloudFormation `Condition` is called with `count`
in one release and without it in the other, so its call moves between
`module.<name>` and `module.<name>[0]`. Terraform infers that move for a resource
but not for a module call: without a block it plans every resource in the stack
as a delete and a create. So, given `--previous-module`, the translator compares
each module call with the previous release's call (found through any rename of it
or of a stack above it) and writes a block for each one whose `count` changed, in
the module that makes the call. A renamed stack is one move of the whole call when
both releases call it alike; when the rename also changes `count`, that move would
keep an instance key the new call does not have, so its two ends are keyed
instead (`module.old[0]` to `module.new`). A stack inside a renamed stack moves
with it and gets no block of its own by its previous address, because Terraform
refuses two overlapping blocks as a cycle; if it was renamed too, its block is
written in the renamed parent from where the parent's move puts it. The tests
plan each of these shapes with Terraform, from the manifests through the blocks
written. Without `--previous-module` a
change of `count` cannot be seen, and no block is written for it.

One limit remains: a move carried from an earlier release, and a change of
`count`, are keyed by the previous release's calls, not by those of the release
whose state it describes, so a deployment that skips releases across a change of
`count` is not covered.

The previous manifest is checked before any move is planned: a `resources` or
`moves` value that is not a list, an entry missing a string `stack`, `logicalId`
or `cfnType`, or an address that is not a Terraform address fails the translation
with a `translation failed:` message naming each value, rather than a traceback.
An address is checked because a `moved` block is written from it.
`tests/test_upgrade_safety.py` checks this against the
published 0.6.16 module's inline policies
(`tests/fixtures/0.6.16-inline-policies.json`, written by
`scripts/inline_policy_fixture.py` from the published zip), and plans a
`count`-called module's moves with Terraform.

To rename a logical id or a nested stack of a resource that exists in released
templates, add an entry to `renames.yaml` in the same pull request:

```yaml
renames:
  - from: PATTERNSTACK/OldBucket
    to: PATTERNSTACK/NewBucket
    since: "0.7.0"
    reason: why it was renamed
```

The translation fails if `to` names nothing, or if `from` still exists. Leave
entries in place after the release that needed them. Every entry needs `since`, as
a string (quote a value such as `"0.10"`, which YAML reads as a number), or the
translation fails: the release replay checks an entry only against the releases
from `since` on (see [Replay over past releases](#replay-over-past-releases)).

### `removed` blocks for `forget_old` renames

A custom resource renamed because its old release's Delete handler is destructive
(the `…G2` renames) must not be moved. Under a `moved` block the new resource
inherits the old state and receives an Update, so its adopt-or-create Create never
runs; without any block Terraform destroys the old resource, which sends the old
handler the Delete. Such an entry carries `forget_old: true`:

```yaml
renames:
  - from: PATTERNSTACK/OldCustomResource
    to: PATTERNSTACK/OldCustomResourceG2
    since: "0.7.0"
    forget_old: true
    reason: the old release's Delete handler is destructive
```

`moved.py` excludes it from every move (`_renamed`), and `plan_forgets` turns it
into one address to forget, the old `aws_lambda_invocation`, derived from the
identity (each nested stack is a `module.<snake id>`), so no previous manifest is
needed. `to` must be a custom resource, and so must the previous release's
`from` when the previous manifest has it; any other type fails the translation,
because only an invocation is forgotten. The old `aws_lambda_permission` companion
is not forgotten and is destroyed. That removes the bridge's permission statement
for the old resource; a Lambda permission belongs to the function, so the bridge
keeps any other statement on the same handler. Each address becomes

```hcl
removed {
  from = aws_lambda_invocation.old_custom_resource

  lifecycle {
    destroy = false
  }
}
```

in the `removed.tf` of the module that holds it after this release's `moved`
blocks, with a module-relative address, or in the root with the full address when
the current tree no longer calls that module. Terraform applies a module call's
move before it matches a `removed` block, so a resource under a nested stack that
was renamed (in the forgetting release or any later one) is forgotten at the
address the move gives it; a block at the old module path would name nothing, and
the resource would be destroyed. The recorded address is the moved one. A `removed` block takes no instance key; one in a module called with
`count`, or naming a counted resource, applies to every instance.

The `lifecycle` sub-block is what makes this safe, and it is not optional. Without
it Terraform 1.7.5 and 1.17.1 read `removed` as `destroy = true` and sent the old
Delete for every renamed resource, with no warning, while OpenTofu read the same
block as a forget. `removed_tf` is the only writer and has no bare form, and the
translator checks the tree it wrote (`tree_removed_errors`) and fails the
translation on any `removed` block without `lifecycle { destroy = false }`,
whoever wrote it. OpenTofu before 1.10.0 refuses the sub-block at `init`
(`Blocks of type "lifecycle" are not expected here`), so the gate's OpenTofu floor
is 1.10 and `idp-cli` refuses an older OpenTofu before `init`
(`OPENTOFU_MIN_VERSION`); `required_version` cannot express that, because
Terraform 1.7 reads the same constraint.

The manifest (format 5) records `forgottenAddresses`, and every later release
writes the blocks again from the previous manifest, as it carries `moves`, so a
deployment that skips the renaming release is still covered. A deployment that
skipped an earlier ordinary move of the same resource still holds it at that
move's source, and the move itself is dropped once its destination is gone, so
every address the previous manifest's `moves` chain to a forgotten one is
forgotten too, with both ends of each recorded move mapped through the module
moves first, so a resource renamed inside a nested stack that is renamed later is
still found. The old address is read from the previous manifest when it records
the resource.

The same `removed.tf` files carry a second source of blocks: the old `awscc` address
of every resource the module adopts (`cli.tree_adopted_awscc`, described under the
awscc adoption above), merged with these addresses without duplicates. Those are
derived from the tree on every release, so they are deliberately not recorded in
`forgottenAddresses`, and the plan guard of `idp-cli` (`protected_addresses` in
`idp_sdk/_core/terraform_deploy.py`) does not list them. It does not need to, because
`idp-cli deploy --terraform` and `adopt-awscc --apply` remove those addresses from
state before planning, which makes the blocks no-ops there.

A move recorded inside a nested stack names the stack's path at that release at
both ends, so when a later release renames or moves the stack, `carry_history`
carries the move where the stack's move puts it (Terraform applies the module
call's move first, then the move inside it). A release that only renames a nested
stack, between a release that renamed a resource inside it and the release that
forgets that resource, therefore keeps the inner move in its manifest, and a
deployment that skips both releases still has the resource's first address
forgotten. A block naming an
address absent from state is a no-op (a fresh install, a second apply, or a
resource whose condition was false). A carried address the tree declares again is
dropped with a warning, because Terraform refuses a `removed` block for a resource
the configuration has, and an address that is, after the module moves, exactly
an end of a `moved` block fails the translation.

`tests/test_forget_old.py` translates a toy tree (a root custom resource, a
conditional one, and one in a conditional nested stack) with the real translator,
builds an appliable configuration from its permission and invocation blocks and
its `removed.tf` files, and applies it with every pinned Terraform and OpenTofu
release against a loopback stand-in for the Lambda Invoke API, offline. On each
binary it asserts that the upgrade plans the old invocations as `forget`, that no
Invoke during the apply, a second apply or the destroy carries an old logical id
(the bridge sends a handler a Delete only for an invocation carrying that
handler's logical id), and that the `…G2` resources receive `create`. It also
covers a release that skips the renaming one, a fresh install and a condition
that was false, a nested stack renamed in the forgetting release or in a later
one, and a deployment that skipped an ordinary rename of the resource before the
release that forgets it. The control applies the same upgrade without the `removed.tf`
files and asserts that the stand-in does see the old Deletes and that the plan
guard refuses that plan. What it does not run is the real bridge and handlers, so
the last step to "no handler Delete" is read from `bridge/index.py`, and it does
not apply the full generated module. It runs in `make terraform-binary-tests`.

## Completeness

`idp_tf/completeness.py` checks that every property value in the template reaches
the HCL emitted for its resource: each non-empty literal appears as HCL would
spell it, each `Ref` to a parameter appears as its variable, each reference to a
resource or nested stack names it, each condition appears as its local, and the
literal text of an `Fn::Sub` appears around its references. Nested-stack
parameters are checked on the `module` block. A value found nowhere fails the
translation: that is how a setting is lost silently, a guardrail wired to an empty
string being the example that prompted the check. It is a presence check; a value
that lands in the wrong attribute passes it.

A value that legitimately does not appear has an entry in `NOT_APPLICABLE`, keyed
by type and property path, saying where it went (a DynamoDB key type is the
attribute name `hash_key`; inline Lambda source is a zip). Measured on 2026-11-07
against the standard template, the check found 53 values, all on DynamoDB tables
and in three classes: the key type of a table's and of a GSI's `KeySchema`, and
`SSESpecification.SSEType`. All three are declared, and the mapper refuses any
`SSEType` but `KMS` or unset (see [DynamoDB table
encryption](#dynamodb-table-encryption)). Writing the check also showed that the table mapper read
`PointInTimeRecoverySpecification`, `StreamSpecification`,
`TimeToLiveSpecification` and a GSI's `Projection` key by key and dropped any other
key without a word; it now refuses one, and maps `RecoveryPeriodInDays`. No
template sets such a key today.

## When the gate fails: adding a hand mapping

`translator/tests/test_offline_templates.py` translates every main template variant in
`cli.TEMPLATE_VARIANTS` offline with `--survey` and fails on any failure, so a
template change that uses a type, property or intrinsic the translator does not handle
fails on the pull request that introduces it. Reproduce a failure with:

```bash
cd terraform/translator
python3 -m idp_tf.cli ../../template.yaml --offline --survey --out /tmp/idp-tf
```

Each failure line names the resource and what is missing. The usual cases:

- **An unmapped property on a hand-mapped type** (`unmapped property 'X'`). Add the
  property to that type's spec in `aws_mappers.py` or `aws_mappers_storage.py`. A
  `SpecMapper` lists every CloudFormation property it understands, as an entry of one
  of these shapes: `("attr", tf_name)`, `("json", tf_name)` for a `jsonencode()`d
  value, `("map", tf_name)`, `("tags", tf_name)` for CloudFormation's
  `[{Key, Value}]`, `("block", tf_name, spec)` or `("blocks", tf_name, spec)` for
  nested blocks, and `("flatten", spec)` to hoist sub-properties into the parent.
  `LOG_GROUP` in `aws_mappers.py` is a short example to copy.
- **An unmapped `GetAtt`** (`unmapped GetAtt X`). Add the attribute to the mapper's
  `attrs`, with the Terraform attribute and, where CloudFormation's value differs in
  shape, a format string (the log group's `Arn` adds CloudFormation's `:*`).
- **A new type with no mapping** (`has no hashicorp/aws mapping`). Add a mapper to the
  family module it belongs to and register it in that module's `MAPPERS`. A type no
  release ever sent to `awscc` needs no import id; one that a `hybrid` release did
  needs one (see [Adopting a deployment's awscc resources](#adopting-a-deployments-awscc-resources)).
- **A provider-required attribute CloudFormation defaults silently**, such as
  `log_format` on a Lambda function. Declare it in the spec under the `DEFAULTS` key.
- **A type whose hand mapping will not re-plan clean** (a service normalising what it
  stores, a provider default CloudFormation does not apply). Fix the mapper; this is
  found only by a live deploy (see [Testing live](#testing-live)).
- **A type missing from `create_only.json`.** Run
  `python3 terraform/translator/scripts/refresh_create_only.py` with the pinned
  `cfn-lint` installed, and commit the file.
- **A stateful custom-output edge** (`a stateful resource takes a custom
  resource's output as a create-only property`). Read the handler. If it returns
  the same value on every Update, add the property to `STABLE_CUSTOM_OUTPUTS`
  with that reason; otherwise the template change replaces the resource on
  upgrade and needs a different design.
- **A value not in the emitted Terraform.** Fix the mapper so the value is
  written. Declare it in `completeness.NOT_APPLICABLE` only when it is represented
  some other way, and say how.
- **A `renames.yaml` entry naming nothing.** The `to` side was renamed or removed
  again; update or remove the entry.

Add a test in `translator/tests/test_translate.py` for the mapping, and run the suites:

```bash
cd terraform/translator && python3 -m pytest -q
cd terraform/bridge && python3 -m pytest -q tests
```

Both suites are registered in `scripts/run_all_tests.py`, so `make test` runs them,
and the `test-packages-cicd` target runs them in both CIs.

## Refreshing the awscc schema

The full `awscc` provider schema is about 17 MB; the translator needs only the types
the templates use. `translator/scripts/refresh_awscc_schema.py` reads a full schema,
finds the types the templates need by translating them offline, and writes only those,
without their documentation fields, to `translator/schemas/awscc.json` together with
the provider version. Run it when the translator reports a type missing from the
vendored subset, or to move to a newer provider:

```bash
# A directory whose versions.tf pins hashicorp/awscc to the version you want.
terraform -chdir=<dir> init
terraform -chdir=<dir> providers schema -json > /tmp/awscc-full.json
python3 terraform/translator/scripts/refresh_awscc_schema.py \
    /tmp/awscc-full.json --version <awscc version>
```

Commit the regenerated file. The version it records is written into every generated
`versions.tf` as the floor of the `awscc` constraint, so a module never runs against a
provider older than the schema it was generated from.
`test_vendored_schema_covers_every_awscc_type_the_templates_use` checks that the subset
is not missing a type the translator would send to `awscc`. A newer provider can change
an attribute's shape, so after a refresh run the offline gate and, before release, a
live deploy.

## Declared overrides

These tables in `translator/idp_tf/translate.py` record the places where a mechanical
translation is wrong or incomplete. Each entry is keyed narrowly and carries its
reason. `STABLE_CUSTOM_OUTPUTS` and `PASS_THROUGH_ATTRS` are described under
[Upgrade safety](#upgrade-safety), and `completeness.NOT_APPLICABLE` under
[Completeness](#completeness).

- **`AWSCC_PROPERTY_FIXUPS`**, keyed by `(type, property)`. For properties where
  `awscc` stores what the service returns and the service returns a different spelling
  of the same value than templates write, it names a rewrite applied before rendering.
  For example, a Glue crawler's `Role` is given as an ARN and returned as a name
  (`role_name`), and Cognito keeps one copy of a callback URL the template lists twice
  (`distinct`). Add an entry when a re-plan after apply shows a change on an `awscc`
  resource that the service caused, and the type is otherwise fine on `awscc`.
- **`AWSCC_REF_ATTR`**, keyed by type. CloudFormation's `Ref` returns one member of a
  composite `primaryIdentifier`, while `awscc`'s `id` joins all of them with `|`; for
  `AWS::ApiGateway::Resource`, `Ref` is only the `ResourceId`. Each entry names the
  `awscc` attribute that equals `Ref`, read from the CloudFormation registry
  (`aws cloudformation describe-type`) per type. A composite-identifier type that is
  not listed keeps `id`, which is right only where `Ref` also returns the joined value.
- **`LIFECYCLE_OVERRIDES`**, keyed by `(type, logical ID)`. CloudFormation never
  notices that a resource has a second writer; Terraform does, and reverts it. Each
  entry gives the attributes for `lifecycle { ignore_changes = [...] }` and the reason.
  `SettingsParameter` is one: the `UpdateSettingsValuesG2` custom resource rewrites its value
  at deploy time. `UserPoolClient` is another: under Terraform the
  `WebUIClientOAuthUrlsG2` custom resource writes its `callback_urls` and
  `logout_urls` in every hosting mode, adding the API Gateway Web UI's URL, which the
  client cannot reference because the API resolvers module waits for the feature
  platform module that uses the client (`idp_tf/oauth_urls.py`). An entry also makes
  its resource a stateful address (`safety.stateful_reason`), so a plan that would
  replace it is refused. An entry naming a resource the standard template
  no longer has is reported, and `tests/test_upgrade_safety.py` fails on it, so an
  override cannot outlive what it described.
- **`UPDATED_BY_REPLACEMENT`**, keyed by type. Cloud Control applies an update's
  patch to the model its read handler returns and validates the result against the
  registry schema, so a type whose read model carries an object without that object's
  required keys can never be updated in place, whatever the module sends. For such a
  type, every property the template sets other than the create-only ones is emitted
  with `ignore_changes` and copied into a `terraform_data` `<name>_settings_key` the
  resource is `replace_triggered_by`, so a change to any of them deletes and recreates
  the resource. The one entry today is `AWS::Lambda::EventInvokeConfig`, which Lambda
  reads back with an empty `OnSuccess` or `OnFailure` destination when the template
  sets only one or neither (#2183). `tests/test_upgrade_safety.py` fails if an entry's
  type no longer reaches the standard module, or if the ignored attributes go beyond
  the type's settable ones.
- **A hand mapper's `ignore_changes`** (`SpecMapper.ignore_changes` in
  `aws_mappers.py`, which the pool user's mapper in `aws_mappers_storage.py` also
  subclasses), for a property the service cannot change after creation, or one the
  template leaves unset that is written at run time and the provider cannot set back.
  `tests/test_upgrade_safety.py` pins the set and scans the generated HCL of the
  standard template, so an `ignore_changes` that no declaration accounts for fails. Today: a Cognito user pool's
  `username_configuration`, which Cognito fixes at creation and CloudFormation never
  updates, and a pool user's attributes, delivery mediums and message action, which are
  create-only. The second differs from CloudFormation in one case: CloudFormation
  replaces a user whose attributes change, Terraform leaves it. Both let an existing
  pool be adopted with an `import {}` block instead of being replaced. The OpenSearch
  Serverless data access policy's `description` is kept for another reason: the
  template sets none, the knowledge base's index custom resource writes one at run
  time, and the provider cannot clear it, so a plan to remove it is an update the
  service refuses, which would fail every apply after the first.
- **`TERRAFORM_DIRECTORY_READERS`**, keyed by function logical ID. These functions walk
  the stack tree at run time through CloudFormation: `DataMartRollupFunction`, and
  `AgentCoreMCPHandlerFunction`, whose MCP batch tools read the stack's resources
  through the IDP SDK. In the root module each gets
  `IDP_TF_RESOURCE_DIRECTORY` (the S3 URL of the resource directory) and an inline
  policy allowing `s3:GetObject` on that one object.
  `idp_common.utils.terraform_stack.install_if_terraform()` installs the lookup hook
  only when that variable is set, so CloudFormation deployments are unaffected. The
  rollup also finds the deployment's functions by tag, and CloudFormation's
  `aws:cloudformation:stack-name` is reserved, so the translator tags every function
  `idp:stack-name` with its module's `stack_name` (`<root>-<LogicalId>` for a nested
  module, the same name the resource directory gives the nested stack). A variant that
  removes a reader skips it, and `tests/test_offline_templates.py` fails if a reader
  is not a function in the standard template.

## Plug-ins: a deployer's module for a resource type

Some organisations allow Terraform only through their own approved modules (an
approved S3 bucket module, for example), not raw `aws_*` resources. A plug-in lets a
deployer generate the module that way on every release instead of rewriting it by
hand. `--plugin <file.py or module name>` loads a Python module; for every
CloudFormation type it claims, the translator writes the `module` block the plug-in
describes in place of the hand mapping's resources, in every module of the tree.
Every type it does not claim is translated exactly as without a plug-in: without
`--plugin`, or with a plug-in claiming none of the template's types, the tree is byte
for byte the same, which `tests/test_plugin.py` checks over the whole standard
template.

⚠️ **Loading a plug-in runs its code**, with the permissions of whoever runs the
translator, in the same process. That is the design, not a side effect: the plug-in
is ordinary Python. Load only a plug-in you would be willing to run as a script.

The interface is in `idp_tf/plugin.py`. A plug-in module defines:

| Name | What it is |
|---|---|
| `CLAIMS` | the CloudFormation types it handles, for example `{"AWS::S3::Bucket"}`. `Custom::*`, `AWS::CloudFormation::CustomResource` and `AWS::CloudFormation::Stack` cannot be claimed: the translator writes those as custom-resource invocations and child modules |
| `emit(resource)` | called once per claimed resource with a `ClaimedResource`; returns a `ModuleCall`. Raising (`PluginError` or anything else) refuses the resource, and the translation fails naming it |
| `module_files()` | optional: `{path: bytes}` written into the generated tree, relative to its root module, for a plug-in that ships its module with it. A path must be inside a subdirectory other than `modules/`, `zips/` and `bridge/` |

`ClaimedResource` carries the logical id, type, the `module` block's label, the
nested-stack path, the CloudFormation `Condition` (for information; the translator
writes the `count`), the properties after the SAM transform, and `root`, the relative
path from the module holding the resource back to the root module (`.`, `../..`, ...)
for a local `source`. `expr(value)` renders any property value, intrinsics included,
as an HCL expression in that module, and a reference it renders makes the `module`
block wait for what it references, as the built-in mapping would. `type_of(id)` gives
another resource's type, for a value whose shape depends on what it references.

`ModuleCall` is what to write and how to read it back:

| Field | Meaning |
|---|---|
| `source`, `version` | the module's source and, for a registry module, its version constraint |
| `inputs` | argument name to HCL expression, written in that order. `source`, `version`, `count`, `for_each`, `depends_on`, `providers` and `lifecycle` are refused: the translator writes the meta-arguments |
| `ref` | the output equal to CloudFormation's `Ref` for the resource |
| `attributes` | `Fn::GetAtt` attribute name to output name |
| `stateful` | addresses inside the module (`aws_s3_bucket.this`) that hold the resource's data, written to `statefulAddresses` as `module.<label>.<address>` |
| `retained` | addresses inside the module that `idp-cli delete --terraform` keeps for a `DeletionPolicy` other than `Delete`; defaults to `stateful` when unset. An empty tuple for a retained resource is refused, because it would keep nothing |

The translator keeps everything around the plug-in's arguments:

- **Conditions.** A resource with a `Condition` gets `count`, and every reference to it
  reads `one(module.<label>[*].<output>)`. Its call is counted as a module call for
  the `moved` blocks a change of `count` needs (see
  [`moved` blocks and the rename table](#moved-blocks-and-the-rename-table)).
- **References.** Every `Ref`, `Fn::GetAtt` and `Fn::Sub` reference to the resource,
  in any other resource's arguments, an IAM policy document, a nested module's
  parameters or an output, resolves through the outputs the plug-in names. A
  reference to an attribute it names no output for fails the translation, naming the
  attribute.
- **Dependencies.** `DependsOn` the resource becomes `depends_on = [module.<label>]`,
  and so does any reference to it, because a reference to one output waits only for
  what feeds that output while CloudFormation's dependant waits for the whole resource
  (a bucket's encryption and public access block included). This is what nested
  stacks already do.
- **The checks.** [Completeness](#completeness) reads the `module` block, so a
  property the plug-in drops fails the translation as a dropped property of a hand
  mapping does. `customOutputEdges` reads the registry's create-only properties for
  the type; what the plug-in's module replaces on is not known to it.

A claim the translator cannot carry over is refused rather than written with a
setting missing: a type that holds data (`safety.STATEFUL_TYPES`) without `stateful`
addresses, a retained resource with neither list or with `retained=()`, because `idp-cli`'s plan guard and
its delete match exact resource addresses and a module address alone would protect
nothing; and any resource with an entry in `LIFECYCLE_OVERRIDES`,
`STABLE_CUSTOM_OUTPUTS` or `UPDATED_BY_REPLACEMENT`, or a function in
`TERRAFORM_DIRECTORY_READERS` or its role, because each of those is a `lifecycle`
block or an added policy on a resource the translator writes, and a `module` block
has no place for them.

Two things a plug-in does not cover. The custom-resource bridge in `bridge.tf` (its
`aws_s3_bucket.cfn_bridge`, role, function and log group) is written by the translator
rather than translated from a template, so it is never offered to a plug-in, and the
CLI says so when a plug-in is given; an organisation whose rule covers every bucket
still has that one per module with custom resources. And switching an **existing**
deployment to a plug-in changes the address of every claimed resource
(`aws_s3_bucket.input_bucket` becomes `module.input_bucket.aws_s3_bucket.this`). The
translator writes no `moved` blocks for that, because it does not know the plug-in
module's internal addresses beyond `stateful`, and with `--previous-manifest` it warns
that each old address will be destroyed; `idp-cli deploy --terraform` then refuses the
plan for every stateful one. Use a plug-in from the first deployment, or write the
`moved` blocks yourself. That refusal is `idp-cli`'s: a `terraform apply` from the
deployer's own root configuration has no such guard, and the plan check to run there
is in [Reviewing a plan before it is applied](../docs/terraform.md#reviewing-a-plan-before-it-is-applied).

Regenerating a plug-in module for a later release follows the same `moved`-block
rules as the published module, with one difference in what to pass:
`--previous-manifest` and `--previous-module` must name the deployer's own last
plug-in-generated module, not the published release's. The published manifest
records the hand-mapped addresses, so against it every claimed resource reads as
removed. The recipe is in
[Generating the module with your own approved modules](../docs/terraform.md#generating-the-module-with-your-own-approved-modules).

`examples/s3_bucket_plugin/` is a working example: `plugin.py` claims
`AWS::S3::Bucket`, and `module/` is a minimal bucket module that takes each bucket
property in CloudFormation's shape and writes the same resources the built-in mapping
does. `module_files` copies the module into the tree as
`plugin-modules/s3-bucket/`, so the tree stays self-contained:

```bash
cd terraform/translator
python3 -m idp_tf.cli ../../template.yaml --offline --out ../build/plugin \
    --plugin examples/s3_bucket_plugin/plugin.py
```

With it, every bucket of the standard template is a `module` block, nothing refers to
an `aws_s3_bucket` of a template bucket, and the tree validates. `tests/test_plugin.py`
checks all three, and under `make terraform-binary-tests` (part of `make
terraform-check`) it also plans the whole tree offline: `terraform test` with
`command = plan` and `mock_provider` blocks for `aws` and `time`
(`tests/fixtures/plugin_plan.tftest.hcl`), which answer every data source and computed
attribute without credentials or a network call. A mock plan evaluates every
expression, reference, `count` and module call, and the provider's schema; it does not
run the real provider's own planning logic. The example has not been deployed.

## Testing live

There is no `make` target for a live Terraform deployment yet. The procedure used for
the validation below is:

1. Publish the templates: `idp-cli publish --source-dir . --region <region>`, which
   packages `.aws-sam/idp-main.yaml` and uploads it with its artifacts. Use a
   development account and a stack name you will tear down.
2. Translate the published template, with its nested templates fetched from S3:

   ```bash
   cd terraform/translator
   python3 -m idp_tf.cli ../../.aws-sam/idp-main.yaml \
       --nested-cache /tmp/idp-tf-nested \
       --label-template ../../.aws-sam/idp-main.yaml --version <version> \
       --out ../build/full
   ```

   `terraform/build/` is gitignored.
3. Deploy with the fixture root module in `prototype/full/`, which calls
   `../../build/full` and sets the Region, `stack_name`, `admin_email`, the
   permissions boundary and malware scanning:
   `terraform -chdir=terraform/prototype/full init`, then `apply`.
4. Run `terraform plan` immediately after. It must report no changes; a change on every
   plan is a mapping defect (see the third reason under
   [Provider mapping](#provider-mapping)).
5. Run the integration steps of `scripts/sdlc/codebuild_deployment.py` against the
   deployment name, with `idp-cli` and the SDK installed from the same checkout so the
   SDK's hook is in place. Call the steps from Python rather than running the script:
   its `main()` first deletes the resources it judges leaked by earlier CI runs, so
   outside CodeBuild it refuses to start unless `IDP_SDLC_ALLOW_LOCAL=1` is given.
6. Compare properties with a CloudFormation twin deployed from the same template with
   the same parameters: `make terraform-parity CFN_STACK=<name> TF_STACK=<name>
   [REGION=<region>]` (`tools/parity.py`). It reads every resource of both, main and
   nested stacks, the Terraform side through the label stack's resource directory,
   through Cloud Control (functions also through the Lambda API, queues' policies
   through SQS), and diffs them after replacing the names that necessarily differ,
   each only where it is a whole token of a value: stack names; nested stack names,
   as `<STACK>-<logical id>` on both sides (CloudFormation's carry a random suffix and
   Terraform's do not) and lowercased as well; every paired physical id and the name
   inside a paired ARN or queue URL; and every generated attribute of a paired
   resource, which is a read-only property in the type's schema (a CloudFront domain
   in the buckets' CORS origins, a function URL, a stream ARN, a REST API's root
   resource id) or a custom resource's attribute where the template reads it with
   `GetAtt` (a Bedrock Data Automation project ARN). Under an `Fn::If` that attribute
   counts only when the branch the deployment took is known, from the condition
   evaluated against the CloudFormation stack's parameters or because the other
   branch is a literal, and a value that is already a paired physical id keeps that
   resource's name; so with no customer key supplied, a bucket's key reads as the
   stack's own key on both sides. A CloudFormation stack ARN ends
   in one placeholder on both sides, whether it carries CloudFormation's stack id or
   the `terraform` the bridge sends. A KMS key ARN is read as its key id before any
   name is replaced, an empty `VpcConfig` as none, a map holding only empty strings
   or nulls as none, and the tags each tool adds itself are dropped. A list of objects with a distinct key (`Id`,
   `PolicyName`, `Name`, `StatusCode`, ...) is compared element by element, so a
   difference inside one EventBridge target or inline policy is reported at that
   element's path (`.Targets[Id=x].RetryPolicy`). Custom resources and wait
   condition handles are not compared. A type whose Cloud Control identifier is compound (`UserPoolId|GroupName`)
   is read with one built from its schema's primary identifier and the template;
   one the template does not give enough to build is listed with the types Cloud
   Control cannot read, and one Cloud Control refuses is listed and fails the
   comparison. An `AWS::SQS::QueuePolicy` or
   `AWS::IAM::Policy`, which Terraform writes once per target, is compared through
   its queues' and roles' policies, and counts as compared only when every target
   its template names was. A difference fails it unless
   `tools/parity_baseline.json` explains it, one entry per type and property path
   with its reason, where `[*]` stands for any one element; so does a resource on one side only and an entry that explained
   nothing. It is a release-validation tier
   (`.claude/skills/release-validation/SKILL.md`).
7. `terraform destroy`, and check for leftovers: CodeBuild creates
   `/aws/codebuild/<project>` log groups itself, on both the Terraform and the
   CloudFormation side.

`prototype/mdd/` is the equivalent fixture for translating one nested stack
(`nested/multi-doc-discovery`) on its own; it creates the buckets, tables and KMS key
the parent stack would otherwise pass in.

## Validation

These are the measured results of the live runs. The raw notes, including the defects
each run found, are in [prototype/RESULTS.md](prototype/RESULTS.md).

### 2026-11-05: `nested/multi-doc-discovery`, prototype

Run in a development account in `us-west-2` against the 0.6.13 templates, with the
generated module and a CloudFormation twin deployed side by side with the same
parameters, in both mappings.

| Question | Hybrid | All-awscc |
|---|---|---|
| Hand edits to the generated Terraform | none | none |
| Plan after apply | empty | not empty: 4 IAM roles show a change on every plan |
| Property differences vs CloudFormation (18 resources, Cloud Control read of both) | 0 unexplained | 0 unexplained |
| Four container Lambdas invoked with the same event | same result as CloudFormation | same |
| `Custom::DockerBuild` through the bridge | Create, Update and Delete worked | same |
| Build time inside the bridge | 1m51s | same |
| `terraform destroy` | clean | failed: ECR repository not emptied |
| OpenTofu 1.13.9 plan against the Terraform-written state | no changes | not run |
| `validate` on Terraform 1.7.5 / 1.13.4 and OpenTofu 1.7.10 / 1.13.9, the releases the gate pinned at the time | passes | passes |

Changing `LogRetentionDays` updated five log groups in place. Changing `BuildHash`
re-ran the image build through the bridge's update path, as CloudFormation's custom
resource did; on both sides the Lambdas kept their previous image digest, because
`ImageUri` is `<repo>:latest` and does not change.

### 2026-11-06: main template and all five nested stacks

Run in the same account against the 0.6.13 templates, with `PermissionsBoundaryArn`
and `MalwareScanning=CREATE_PLAN`, the parameters the integration suite's own deploy
uses. The final run started from an empty state and changed nothing by hand.

| Check | Result |
|---|---|
| Translation of the main template and its five nested stacks | 0 failures, 0 hand edits |
| `terraform validate` | valid; 15 deprecation warnings (`hash_key`/`range_key` on DynamoDB) |
| First-try `terraform apply` from empty state | succeeded: 1,595 resources in 28 min 21 s |
| `terraform plan` immediately after | no changes |
| Integration suite (the 14 steps of `scripts/sdlc/codebuild_deployment.py`, unchanged) | 14/14 |
| `terraform destroy` | succeeded in 20 min 39 s, with one retry because two buckets received new log objects after being emptied |

The generated tree contained 1,369 `hashicorp/aws` resources, 142 `awscc` resources
across 47 types, 142 `time_sleep` resources and 36 custom resources run through the
bridge. Those figures are for that run's templates and move with every template
change; regenerate the module and count again rather than relying on them.

Deploying found one defect in the templates themselves: `UserSyncFunction` had no
`kms:Decrypt` on the customer-managed key that encrypts `UsersTable`, so Lambda refused
to create its DynamoDB stream event source mapping. The statement is now in
`template.yaml`.

### OpenTofu: main template and all five nested stacks

Run in a development account with the same templates and parameters as the Terraform
run above, with OpenTofu instead of Terraform from an empty state.

| Check | Result |
|---|---|
| `tofu apply` from empty state | succeeded: 1,584 resources |
| `tofu plan` immediately after | no changes |
| Delete (`idp-cli delete --terraform --terraform-bin tofu`) | succeeded |

The resource count differs from the Terraform run's because the templates changed
between the two runs.

### Offline, on every pull request

`make terraform-check` translates the standard template and its `headless` and
`govcloud` variants (the translator's `TEMPLATE_VARIANTS`) and runs `init` and
`validate` on each under every Terraform and OpenTofu release it pins
(`TERRAFORM_CHECK_BINARIES` in the `Makefile`: the oldest release `versions.tf` admits
and a recent one, of each). With each Terraform release it then plans every variant
offline with `terraform test`, `command = plan` and mock providers, under the
defaults, under every `"true"`/`"false"` parameter inverted, and under a probe a
template rule must refuse; that evaluates the `count`s, lookups, validations and
rules `validate` leaves unknown. A real `terraform plan` is not possible offline,
because the `aws_caller_identity` data source calls AWS
during plan, and OpenTofu is not planned, because its mocks fill computed attributes
with random strings that the provider's validators reject;
`scripts/terraform_check.py` has the detail. Nothing it runs reaches AWS: the
generated module is never applied. It then runs, in
order, `make terraform-binary-tests` (the tests that need a real Terraform binary,
which fail rather than skip when the cache lacks a pinned binary or provider; they
run `terraform plan` and `terraform apply -auto-approve` offline, on fixtures with local state that hold only `terraform_data` resources and the module's own variables and rules, so nothing reaches AWS),
`make terraform-scan-diff` (below) and `make terraform-replay-releases` (which replays
the translator over each listed release's templates).

### Three ways the translation is checked

No offline check proves a translation equivalent; every defect found so far was
found by a live deploy, a re-plan or a CI run. Three checks look at different
things, and none subsumes another:

| Check | Runs | What it catches | What it cannot see |
|---|---|---|---|
| Translator checks and `terraform validate` (`make test`, `make terraform-check`) | every pull request | unmapped types and properties, values that do not reach the HCL, stateful custom-output edges, malformed HCL | anything AWS decides at apply time |
| Static scan diff (`make terraform-scan-diff`) | every pull request, inside `make terraform-check` | a Terraform resource softer than its CloudFormation source under a rule both scanners share | what no `checkov` rule looks at (an empty guardrail id) |
| Property parity (`make terraform-parity`) | release validation, by hand; and a Terraform schedule carrying `IDP_TERRAFORM_PARITY=true`, against a CloudFormation twin it deploys | any property the two deployments store differently | resources Cloud Control cannot read, and behaviour |

### The static scan diff

`scripts/terraform_scan_diff.py` runs a pinned `checkov` (`CHECKOV_VERSION` in the
`Makefile`, installed into its own venv under the Terraform check cache) over the
source templates, which carry the review's `# checkov:skip` comments, over the same
templates SAM-expanded, and over the module generated offline from the standard
template. Each failed Terraform check is reduced to (resource identity, check id),
the identity coming from the manifest's `resources`.

A Terraform check is compared with its CloudFormation counterpart: the check with
the same id, or else the one CloudFormation check whose policy text is identical.
`checkov` numbers some rules separately per framework, so "IAM policies does not
allow write access without constraints" is `CKV_AWS_111` for CloudFormation and
`CKV_AWS_290` for Terraform, and the data-exfiltration rule is `CKV_AWS_108` and
`CKV_AWS_288`. The counterparts are derived from `checkov --list` on every run, so
a renumbered rule needs no edit here.

Each failed Terraform check then falls into one of these classes, and two files
hold what the gate accepts:

- **Compared.** A finding the CloudFormation side passes (softer), one on a
  resource the translator adds, or one with no CloudFormation result fails the gate
  unless `scripts/terraform_scan_baseline.json` has an entry for that check on that
  resource with its reason. Findings on conditional resources the CloudFormation
  scan skips (it evaluates conditions at the parameter defaults) are counted, and
  the count is pinned as `notEvaluatedCount`. An entry that matches nothing fails.
- **Terraform-only.** A check with no CloudFormation counterpart has nothing to be
  compared with, so its findings are ratcheted instead, in
  `scripts/terraform_scan_tf_only_baseline.json`: one entry per check id with one
  reason, and a pinned count per Terraform resource type. The reason says what is
  accepted and why, which CloudFormation-side setting covers it, or that the finding
  is a known gap and where the fix belongs. A check id with no entry fails the gate,
  and so does a count above its pin. A count below its pin fails as stale, and the
  message gives the number to lower it to.

The module carries some of the templates' suppressions itself. When a resource's
`# checkov:skip` names a CloudFormation check that `SUPPRESSION_EQUIVALENTS` in
`terraform/translator/idp_tf/suppressions.py` maps to a Terraform check, the
translator writes `#checkov:skip=<Terraform check>:<the template's reason>` into
every block of the mapped Terraform types generated for that resource, so the
module's consumers see the review too. An entry is there only when the two checks'
implementations in the pinned `checkov` inspect the same setting and fail in the
same cases; each entry cites both. A rule whose Terraform check also fails where the
CloudFormation one passes goes in `DIFFERING_CHECKS` and is not carried, and
`terraform/translator/tests/test_suppressions.py` fails on a suppressed rule that is
in neither table. Everything not carried, cfn_nag's suppressions included, is
listed per resource in a table in `docs/terraform.md` generated by
`python -m idp_tf.suppressions`, which the same test file holds current. A carried
skip turns a finding this gate would class as equal (the CloudFormation side skips
it) into a skipped one, so it cannot hide a softer finding; it does lower
`notEvaluatedCount` when it lands on a conditional resource. The comments are kept
out of the HCL the completeness check reads, so a reason's text cannot stand in for
a dropped property value.

To update either baseline, run `make terraform-scan-diff`, read each `FAIL` line,
and edit the file by hand; the gate writes neither. A stale entry or count is
lowered or removed. A new compared finding gets an entry with its reason, and a new
Terraform-only check gets an entry with a reason and the counts the failure message
prints. A raised count on an existing Terraform-only check needs its reason checked
against the new resource. Both files record the `checkov` version they were measured
with, and a version bump fails the gate until both are re-measured.

SRT, the repository's security scan, does not scan the generated module. The module
is never committed: this gate writes it to a temporary directory, and
`idp-cli publish --terraform` to the gitignored `.aws-sam/terraform`. In CI, SRT runs
on a fresh checkout with no build stage before it, so neither exists there (a local
`make srt-scan` can read a `.aws-sam` tree left by a build, and warns when one is
present). `checkov` covers the module, through this gate.

Measured on 2026-11-19 with `checkov` 3.4.0 on the standard template, with the
carried suppressions in the module:

| Class of failed Terraform check | Findings |
|---|---|
| the CloudFormation side fails or skips the same check, or its counterpart, on the same resource | 148 |
| softer than CloudFormation (an explained entry, below) | 1 |
| on the custom-resource bridge the translator adds | 20 (5 checks, on each of 4 bridges) |
| no counterpart | 0 |
| on a conditional resource the CloudFormation scan skipped | 20 |
| on a check with no CloudFormation counterpart (ratcheted, 14 checks) | 374 |

The custom-resource bridge's log group and its bucket are encrypted with the key the
template's own log groups use (the bucket SSE-KMS with an S3 bucket key; without a
key it stays SSE-S3), and its bucket sends server access logs to the template's
logging bucket, under `cfn-bridge-logs/<stack_name>/`. S3 uses the key with the
caller's own permissions, so the bridge role, and the one function that reads the
resource directory, may use it through S3; the principal running `terraform apply`
needs `kms:GenerateDataKey` and `kms:Decrypt` on it, because it writes the label
stack's template into the bucket and CloudFormation reads that template with the
same principal's credentials. Nested templates have no logging
bucket of their own, so the root passes both down to every module through two
variables the translator adds (`cfn_bridge_kms_key_arn` and
`cfn_bridge_access_log_bucket`). An extension module (`--extension`) whose
template's buckets log nowhere declares `cfn_bridge_access_log_bucket` at its root
instead, default null, for the host's logging bucket (the host value
`LoggingBucketName`), which the installers pass when the host publishes it; the
bridge's `aws_s3_bucket_logging` then has a `count`, so a null or empty value leaves
the bucket unlogged. At the root the stack's key waits on
`ImageBootstrapPreflight`, a custom resource the bridge runs, which would be a cycle; the
translator leaves that one `DependsOn` out of the key, because the root module's
`stack_name` validation refuses the same names at plan, before anything is created,
and says so in the translation report. A key that waits on any other custom resource
is not used. The bridge's remaining baselined checks are on its Lambda function:
`CKV_AWS_115` (no reserved concurrency), `CKV_AWS_116` (no dead-letter queue, as
Terraform invokes it synchronously), `CKV_AWS_173` (its environment is not encrypted
with a customer key; it holds only its bucket's name), and its bucket's `CKV_AWS_21`
(no versioning, as every object is regenerated or consumed once). The baseline gives each reason in full.

The two softer entries are `CKV_AWS_290` on `PATTERNSTACK/BDAOCRProjectFunctionRole` and
on `PATTERNSTACK/TextractInsightsOCRProjectFunctionRole`. Neither is a translation difference: checkov evaluates the CloudFormation policy's
`!If [DeployInVPC, ...]` at its default and drops the statement, while the Terraform
side holds the same statement in a policy whose `count` checkov does not evaluate.

Each remaining Terraform-only check is accepted rather than a known gap, and its
entry says why per resource: Lambda tracing is left optional on purpose (the
`EnableXRayTracing` parameter governs the functions that opt in), and each IAM
statement with `Resource: "*"` that checkov calls restrictable carries a recorded
reason on the CloudFormation side, which the entry cites.

### Replay over past releases

`tools/replay_releases.py` extracts each release tag's templates with
`git archive`, following the nested `TemplateURL`s, and translates them with the
current translator `--offline --survey`. Each release gets only the entries of
`renames.yaml` whose `since` is that release or an earlier one: the translator
checks every entry it is given against the template, and an older release still
has the `from` side and lacks the `to` side, so the whole table would fail every
release before a rename. The translator refuses an entry with no `since`.
Measured on 2026-11-07, translator at this
branch:

| Release | Types | New AWS types | New properties on hand-mapped types | Unmapped types | Failures |
|---|---|---|---|---|---|
| v0.5.0 | 75 | - | - | 5 | 212 |
| v0.5.3 | 86 | `Cognito::UserPoolResourceServer`, and 7 for ALB hosting (EC2 security group and egress rule, VPC endpoint, four ELBv2 types) | - | 11 | 242 |
| v0.5.6 | 89 | `Cognito::UserPoolIdentityProvider` | `Function.VpcConfig` | 11 | 259 |
| v0.5.9 | 95 | `ApiGateway::{Deployment,RestApi,Stage}`, `EC2::{Instance,LaunchTemplate}`, `IAM::InstanceProfile` | `Project.VpcConfig` | 11 | 263 |
| v0.5.12 | 98 | `EC2::SecurityGroupIngress` (and `SNS::Subscription` in 0.5.10) | - | 12 | 292 |
| v0.5.16 | 98 | `CloudFront::OriginAccessControl` | - | 11 | 335 |
| v0.6.0 | 90 | `ApiGateway::{Account,Authorizer,GatewayResponse,Method,Resource}`, `Lambda::Url` | `Permission.FunctionUrlAuthType` | 0 | 0 |
| v0.6.1 | 91 | - | `UserPoolUser.MessageAction` | 0 | 0 |
| v0.6.2 | 91 | - | `Repository.RepositoryPolicyText` | 0 | 0 |
| v0.6.3 – v0.6.6 | 91 | - | - | 0 | 0 |
| v0.6.7 | 93 | `Lambda::EventInvokeConfig` | `Function.ReservedConcurrentExecutions` | 0 | 0 |
| v0.6.8 | 93 | - | `UserPool.UserAttributeUpdateSettings` | 0 | 0 |
| v0.6.9 – v0.6.11 | 94 | - | - | 0 | 0 |
| v0.6.12 | 95 | `GuardDuty::MalwareProtectionPlan` | - | 0 | 0 |
| v0.6.13, v0.6.14 | 95 | - | - | 0 | 0 |

Rows for 0.5.x releases that added nothing are omitted; their failure counts sit
between the neighbouring rows'. Custom-resource types, which need no mapping, are
not counted as new types. Every 0.5.x template was read; none failed for a reason
other than mapping.

What it shows about per-release cost: across the fifteen 0.6 releases the templates
added two AWS resource types, both translated at the time through the vendored `awscc`
schema with no hand mapping (in the `aws` mode each new type needs a mapper, written
when the template change that adds it fails the translation on its pull request), and
five properties on hand-mapped types, four of them a
spec entry and one (an ECR repository policy) a separate resource; every 0.6
release translates with no failure. The cost concentrates at
architectural changes: every 0.5 release fails on the same twelve types, the
AppSync API and the ALB hosting option that 0.6 removed (each failure line is a
resource of one of those types, or a reference to one). Those types are absent from
the vendored `awscc` subset, so the least they would need is a schema refresh;
whether they would then deploy is not known, because only a live run says that.
Two limits: the translator was written against 0.6.13 and 0.6.14, so a clean 0.6
row shows coverage, not what each release would have cost at the time; and a
translation that passes offline is not a deployment that passes.

### Not yet covered

- No merge gate runs a live Terraform tier. The scheduled Terraform run can run
  `make terraform-parity`'s comparison against a CloudFormation twin
  (`IDP_TERRAFORM_PARITY=true`). Run against two full-stack 0.6.17 deployments, it
  reported differences that were all gaps in the tool rather than in the translator;
  the tool now handles them, verified offline only, so a full-stack run has not yet
  passed. The parity numbers above are from the prototype run on one nested stack.
- An apply of the `--govcloud` module in a GovCloud Region. It has been applied once in
  a commercial Region (see [docs/terraform.md](../docs/terraform.md)), so GovCloud
  service and model availability are untested. The `--headless`
  module is applied, re-planned and destroyed by `make
  stacktest-terraform-no-cloudformation`, which release validation runs against each
  release's headless module. The feature-platform extensions install as their own CloudFormation stacks.
- An apply with a deploying role scoped to a role-name prefix and a required
  permissions boundary, rather than an administrator role.
- Moving DynamoDB tables from `hash_key`/`range_key` to `key_schema`, which needs a
  higher `aws` provider floor.
