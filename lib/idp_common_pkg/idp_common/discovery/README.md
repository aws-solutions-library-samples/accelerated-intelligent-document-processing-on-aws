Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Discovery Module

The Discovery module provides automatic document class and schema discovery using LLMs. It analyzes sample documents to generate JSON Schema definitions for new document types, enabling rapid configuration of new document processing workflows.

## Overview

The discovery service uses Amazon Bedrock LLMs to:
- Analyze document content (text + images) to identify document types
- Generate JSON Schema definitions with attribute extraction fields
- Auto-detect document section boundaries in multi-page PDFs
- Optionally compare results against ground truth for validation

## Components

- **`ClassesDiscovery`**: Main service class for document class discovery

## Usage

### Basic Discovery

```python
from idp_common.discovery.classes_discovery import ClassesDiscovery

# Initialize with S3 document location
discovery = ClassesDiscovery(
    input_bucket="my-bucket",
    input_prefix="documents/sample.pdf",
    region="us-east-1"
)

# Discover document classes and generate schema
result = discovery.discovery_classes_with_document(
    input_bucket="my-bucket",
    input_prefix="documents/sample.pdf",
    save_to_config=False  # Don't save to DynamoDB
)

schema = result["schema"]  # JSON Schema dict
```

### Discovery with Local File Bytes

```python
# Use local file bytes (skip S3 read)
with open("sample.pdf", "rb") as f:
    file_bytes = f.read()

result = discovery.discovery_classes_with_document(
    input_bucket="local",
    input_prefix="sample.pdf",
    file_bytes=file_bytes,
    save_to_config=False
)
```

### Discovery with Page Range

```python
# Only analyze specific pages
result = discovery.discovery_classes_with_document(
    input_bucket="my-bucket",
    input_prefix="documents/packet.pdf",
    page_range="3-5",  # Only pages 3-5
    save_to_config=False
)
```

### Discovery with Ground Truth Comparison

```python
result = discovery.discovery_classes_with_document(
    input_bucket="my-bucket",
    input_prefix="documents/sample.pdf",
    ground_truth_attributes={"invoice_number": "INV-001", "date": "2024-01-15"},
    save_to_config=False
)
```

### Auto-Detect Document Sections

For packets, auto-detect section boundaries:

```python
sections = discovery.auto_detect_sections(
    input_bucket="my-bucket",
    input_prefix="documents/packet.pdf"
)
# Returns: [{"start": 1, "end": 3, "type": "W2-Form"}, {"start": 4, "end": 6, "type": "Invoice"}]
```

The model's reply is reduced to a page map by `normalize_detected_sections()`
before it is returned. Each section carries exactly `start`, `end` and `type`:
`start` and `end` are page numbers with `1 <= start <= end`, and `end` lies within
the PDF's page count when pypdfium2 can read it (otherwise within
`MAX_AUTO_DETECT_PAGE`). `type` is reduced to letters, digits, hyphens and
underscores (`sanitize_class_name`) and cut to 64 characters. Any other key is
dropped, and a section with no usable page range or label is dropped whole.
Sections are returned in page order and never overlap: each page goes to the
shortest section that claims it (the earliest of equals), so a finer section wins
over one that encloses it, and the enclosing one keeps the pages no finer section
reaches, one entry per contiguous run. A reply therefore names at most one label
per page, and never more than `MAX_AUTO_DETECTED_SECTIONS` sections. A custom
`auto_split.user_prompt` therefore changes how sections are found, not what shape
the answer takes.

### Class Name Hint

Provide a hint for the expected document class:

```python
result = discovery.discovery_classes_with_document(
    input_bucket="my-bucket",
    input_prefix="documents/w2.pdf",
    class_name_hint="W2 Tax Form",
    save_to_config=False
)
```

## Key Methods

| Method | Description |
|--------|-------------|
| `discovery_classes_with_document()` | Main discovery method — analyzes a document and generates JSON Schema |
| `auto_detect_sections()` | Detects document type boundaries in multi-page PDFs |
| `parse_page_range()` | Static method to parse page range strings (e.g., `"3-5"`) |
| `extract_pdf_pages()` | Static method to extract a subset of pages from a PDF |

## Saving Discovered Schema (Augment vs. Replace)

When `save_to_config=True`, discovered classes are persisted to a target
configuration profile via `ClassesDiscovery._merge_and_save_class()`. This
method is **always additive**: it reads the profile's existing `classes`, keys
them by `$id` (falling back to `x-aws-idp-document-type`), and inserts each newly
discovered class — overwriting only a class with the same identifier. It never
deletes classes the user curated.

### Discovery saves into one profile run one at a time

Both discovery merges, `ClassesDiscovery._merge_and_save_class()` and
`RulesDiscovery._save_rules_to_config()`, hold the profile's discovery save lease
(`save_lease.discovery_save_lease`) around their read-modify-write. The lease is one
item in the configuration table, `DiscoverySaveLease#<profile>`, created with a
conditional put that succeeds only when no unexpired lease exists and deleted on
exit only by its holder. Class and rules discovery take the same item, so
concurrent discovery jobs saving into one profile, such as one per uploaded
document or one per cluster of a multi-document run, save one at a time instead of
colliding. A save that cannot take the lease within
`DISCOVERY_SAVE_LEASE_WAIT_SECONDS` fails the job rather than writing unguarded,
and a lease whose holder stopped is taken over once it is older than
`DISCOVERY_SAVE_LEASE_SECONDS`. Both merges refuse a save with no profile named
(`MISSING_VERSION_MESSAGE` in each module) rather than fall back to the active
profile. A caller outside the stack's own functions, such as the SDK or the CLI,
needs `dynamodb:PutItem` and `dynamodb:DeleteItem` on the configuration table for
the lease.

The lease coordinates discovery jobs only. A person saving the profile, the CLI and
the upload resolver's Replace clear do not take it, so each save under the lease is
still conditional on the profile it read, and is redone after a jittered backoff
when another save landed first (see the configuration README's
[Profile writes are conditional on what was read](../config/README.md#profile-writes-are-conditional-on-what-was-read)).

### Discovered text is kept to plain text

`discovered_text` cleans what a model wrote before it is saved or shown:
`clean_schema_text` (every string in a schema, at any depth, except the syntax keys
`SYNTAX_KEYS` and `-regex` keys; property names are never changed),
`clean_rule_classes` (rule-class and rule text) and `clean_report` (the reflection
report, line breaks kept). Text is normalised first (HTML entities decoded, NFKC,
format characters such as zero-width spaces removed); then URLs, markdown images and
HTML (including an unclosed tag) are removed, a markdown link keeps its text, and
lengths are capped (`MAX_DESCRIPTION_CHARS`, `MAX_PROMPT_CHARS`, `MAX_EXAMPLE_CHARS`,
`MAX_EXAMPLES`, `MAX_REPORT_CHARS`). It is called on `_merge_and_save_class` (both
class discovery flows), on `DiscoveryAgent.analyze_cluster` and `reflect`, and on the
rules path (`discovery_rules_from_document` and `to_policy_class`). Existing, authored
classes in the target profile are not cleaned.

A multi-document cluster's `classification` label is a class name, not free text:
`DiscoveredClass` passes it through `discovery_agent.discovered_class_name`, which
cleans it, reduces it to the class-id character set with
`config.class_names.sanitize_class_name` and caps it at
`MAX_DISCOVERED_CLASS_NAME_CHARS`, falling back to `Cluster_<id>`. Its `error` text is
cleaned too. Because the constructor applies both, the save step's rebuilt objects,
the job record and the reflection prompt all carry the same value.

### Multi-document results separate noise from failed embeddings

`MultiDocDiscoveryResult` reports two disjoint sets of documents that no
discovered class covers. `failed_embedding_keys` (count `num_failed_embeddings`)
holds the documents whose embedding failed, which never reach clustering.
`noise_document_keys` (count `num_noise_documents`) holds the documents that were
embedded and clustered but labelled `-1`, because `ClusteringService` relabels a
cluster smaller than `min_cluster_size` as noise. `noise_document_keys()` derives
the second from `ClusterResult.cluster_labels`, which is indexed like
`EmbeddingResult.valid_keys`, and refuses a label count that does not match. Both
new fields default to an empty list, so a result constructed without them, and a
reader of the older `to_dict()` keys, are unaffected. The SDK maps them to
`noise_documents`/`noise_document_keys` and
`failed_embeddings`/`failed_embedding_keys`.

### The multi-document agent's tools are bounded

`DiscoveryAgent.analyze_cluster` binds `ClusterAnalysisTool` to the cluster under
analysis and `DocumentVisualTool` to that cluster's members and to
`max_sample_size` distinct documents (viewing one again is free). A request outside
either bound returns a tool error the agent can read, rather than an image.

### Every request the multi-document agent sends is held to the request size

A repeated view is free against `max_sample_size` but not against the request: the
agent's conversation is never trimmed (`NullConversationManager`), so every
`get_document_image` call adds an image that every later request re-sends.
`DiscoveryAgent._create_agent` therefore installs
`idp_common.utils.agent_request_size.install_agent_request_size_guard`, the guard
agentic extraction uses, on the agent's Bedrock client: each request over
`image.BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES` is sent as a re-encoded copy, and
`agent.messages` keeps its own bytes (see
[the extraction README](../extraction/README.md#every-agent-model-call-is-held-to-the-request-size--idp_commonutilsagent_request_size)
for the ladder and its costs). A request the last rung cannot fit raises
`RequestImagePayloadTooLarge` before it is sent; `analyze_cluster` finds it on the
cause chain (Strands wraps it in `EventLoopException`) and records the cluster as
failed with a message naming the image count, the bytes, the budget and the
configured `max_sample_size` (which bounds distinct documents, not repeated views,
and the message says so), rather than the refusal's own text, whose remedy names
the extraction stage's image settings. `DocumentVisualTool` compresses each document
once and returns the same bytes object on every view, so the guard's ladder, which
encodes each distinct object once per rung, re-encodes a repeatedly viewed document
once rather than once per view
([#2601](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2601)).

Tests: `tests/unit/discovery/test_discovery_request_size.py`, which runs the real
agent with only `converse_stream` scripted.

### Rules discovery saves only into a named profile

`RulesDiscovery` with a configuration manager (that is, without `config=`) requires
`version=`. With none it raises `ValueError` before the model runs; there is no
fallback to the active profile.

### Rules discovery writes general rules and flags document-specific ones

The rule-discovery prompts (`discovery.rules` in `base-rule-discovery.yaml`, the
fallback `_prompt_rules_discovery`, and the agentic task prompt, which is the same
text) ask for rules that state a general requirement any document of the type can
be checked against, keep the limits, thresholds and codes a policy states, and never
copy the values of one document. They also ask the model to set `input_kind` on the
rule-class object: `policy` when the document states rules, `sample` when it is one
example of the documents to check (it then infers the rules for that type).

`discovery_rules_from_document`, after `clean_rule_classes`:

- reads `input_kind` (`_input_kind_of`: `sample` when any class says so, otherwise
  `policy`, a non-string value included) and pops it from every class, so it is
  never saved; the local path pops it too;
- runs `idp_common.config.rule_specificity.find_document_specific_rules` over the
  classes in the shape they are saved in. It is a deterministic, regex-only,
  standard-library check of each rule's name and description for amounts with
  cents, dates, account, card and long numbers, references and personal titles,
  with exemptions for the limits and cut-off dates a policy states;
- builds `DiscoveryWarning`s (`code`, `rule`, `text`, `message`): `SAMPLE_INPUT`
  first for a sample, then one `DOCUMENT_SPECIFIC_RULE` per finding not marked as
  reviewed, at most `MAX_RULE_WARNINGS`, then one "…and N more" warning;
- logs `event=rules_discovery_specificity input_kind=<v> flagged=<n>`, with no
  rule text;
- saves as before, and returns `discoveryWarnings` (dumped without empty fields)
  and `inputKind`. An already-saved job returns `discoveryWarnings: []`.

The discovery processor writes the warnings to the job's `warnings` attribute as a
JSON string, only when there are any; `statusMessage` keeps its text. Nothing is
refused or rewritten.

A rule property carrying `x-aws-idp-specificity-reviewed`
(`X_AWS_IDP_SPECIFICITY_REVIEWED`), set by **Mark as reviewed** in the Policy Schema
tab to `{"name": <rule key>, "description": <text>}`, is reported as reviewed while
both still match the rule; an edit to either brings the flag back. The
configuration resolver runs the same check on `getConfigVersion` and returns
`policyRuleFindings` (not to Annotators), so the Policy Schema tab never
reimplements it.

### Rules discovery can accumulate uploads into a policy group (#608)

`discovery_rules_from_document(..., policy_group=...)` names an optional group,
validated by `normalize_policy_group` (the same function the upload resolver
calls). `_save_rules_to_config` then puts every rule from every returned rule class
into the one policy class whose `x-aws-idp-policy-group` matches by
`policy_group_key` (case and spacing ignored), creating it on the first upload under
`policy_group_class_name(group)` (`_2`-suffixed on a name collision). A later upload
**appends**: only `rule_properties` gains entries, a rule name already present is
added as `<name>_2` and reported in the save warnings, and nothing is superseded.
Two classes carrying one group raise `ValueError` before anything is written. With
no group the save is unchanged. Every rules-discovery save holds the profile's
discovery save lease around its read-modify-write (see
[Discovery saves into one profile run one at a time](#discovery-saves-into-one-profile-run-one-at-a-time)).
The upload resolver refuses a group with `saveMode: replace`, which
would clear the group's class before the job runs, and with `pageRanges`.

### A grouped upload can replace or supersede the group's rules (#608)

`discovery_rules_from_document(..., policy_group_mode=..., superseded_rules=...,
upload_id=...)` says what a grouped upload does to its group. `append` (the
default) is the behaviour above. `replace` empties the class's `rule_properties`
before adding the upload's rules; `supersede` removes exactly the rule names in
`superseded_rules`, so an incoming rule with one of those names takes it and the
rest append (with the `_2` rename). The class keeps every other key. Rule identity
is never inferred. `normalize_policy_group_change` validates the shape (mode, a
group for the non-append modes, rule names only for `supersede`) and
`check_policy_group_change` the target (the group's class exists; every superseded
name is one of its rules, exactly). The upload resolver calls both before minting a
URL; `discovery_rules_from_document` calls the target check again before the model
runs and `_save_rules_to_config` once more under the save lease, so a target that
vanished in between fails the job without writing. A non-append upload that
extracted no rules also fails without writing. Every such refusal is a
`PolicyGroupChangeRefused` (a `ValueError`), propagated unwrapped so the discovery
Lambda can tell it from a failure: it marks the job FAILED and keeps the message out
of `batchItemFailures`, because an SQS retry would repeat the extraction and could
apply the change after the group changed. The resolver re-raises it as a plain
`ValueError`, because the dispatcher maps an error to a 400 by its class name.
A save whose `upload_id` the profile's record already holds (`find_recorded_upload`)
writes nothing, both before the model runs and under the lease, so a redelivered job
cannot add its rules twice; the result's `alreadySaved` is then true (false otherwise), and the
discovery Lambda's status message says the earlier delivery saved them. Superseded rules
are deleted from the active ruleset; the revision the save cuts keeps the previous
ruleset, subject to revision retention.

Every save appends an entry to the class's `x-aws-idp-policy-uploads` list:
`uploadId` (the discovery job id), `document` (file name), `savedAt`, `mode`,
`rules` (names as saved) and `superseded` (`{rule, uploadId, document}` of the
upload that had supplied each, from `policy_rule_sources`, which replays the list).
Ungrouped uploads record themselves on their own class too. Rule validation reads
none of it. Rules are identified by name, so a rule deleted and re-added by hand
under the same name keeps its earlier attribution, and the list is never trimmed. The result's `groupChange` (`{mode, rules, superseded}`) is what the
discovery Lambda puts in the job's status message.

### Multi-record samples produce a suggestion, not a setting (#765)

Both single-document flows append `_INSTANCE_COUNT_INSTRUCTION` to the prompt: the
model adds a top-level `IDPDocumentInstanceCount` integer (same field name and
question as the extraction probe in `idp_common.extraction.instance_probe`) that
`pop_instance_count()` removes from the reply — and from `properties`, should the
model put it there — before validation, so it can never become a class field. The
result dict gains `multi_instance_hint`: `None` for one record, otherwise
`build_multi_instance_hint()` → `{"instance_count", "class_name",
"already_multi_instance", "message"}`. `already_multi_instance` reflects the class
*after* the merge, so a re-run on a class the author flagged (kept by the
carry-forward below) reports the flag as on. Discovery never writes
`x-aws-idp-multi-instance` itself; the Web UI job details page offers the one-click
apply and the processor carries the hint on the job as `multiInstanceHint` (JSON).

### Re-discovering an existing class preserves its authored settings

Overwriting a class with the same identifier is a **merge**, not an assignment.
`_merge_and_save_class()` calls
`idp_common.config.class_settings.carry_forward_authored_settings()`, which copies
onto the discovered class every class-level key the discovery response did not
itself contain — the discovery LLM only ever emits `$id`,
`x-aws-idp-document-type` and `properties`, so this is what keeps class-level
model pins, prompt overrides, confidence thresholds, classification regexes,
page-type routing, few-shot `x-aws-idp-examples` and
`x-aws-idp-multi-instance` / `-instance-array` alive across a re-run.

- The rule is *preserve anything the generator did not emit*, deliberately not a
  list of keys to keep: a deny-list stops covering extension keys added after it
  was written. Two carve-outs, both for keys that describe the `properties` map
  the generator just replaced: `required` / `$defs` / `dependentRequired` /
  `propertyNames` are never carried, and `x-aws-idp-instance-array` is carried
  only while the property it names still exists (keeping a dangling one fails
  `IDPConfig.validate_instance_array`, aborting the whole save).
- Keys the caller synthesized rather than received from the model are passed in
  `synthesized` and lose to an authored value. `_normalize_class_id()` returns
  that set — it derives `description` from an id it had to rename, which must not
  overwrite a description the author wrote.
- The stale-id path carries settings across a rename before deleting the old
  entry, so normalizing `Task cards` → `Task-cards` does not double as a reset.
- Scope is class-level. Keys inside `properties` (per-attribute
  `x-aws-idp-evaluation-method` / `-evaluation-threshold`) are replaced with the
  property, because a re-derived attribute can change type and a stale evaluation
  method on it can be worse than none.
- A setting discovery *does* replace is logged as a `WARNING` naming the key, so
  the change is visible at write time rather than in the next inference. That
  includes `description`, which discovery's prompt asks the model for and which
  feeds the classification prompt's class table. The class id is excluded: it is
  rewritten by `_normalize_class_id`, which logs its own rename.

`bda/blueprint_optimizer.py::_apply_optimized_schema` and
`synthesis/bootstrap.py::merge_class_into_version` use the same helper, for the
same reason: neither the BDA→IDP transform nor the bootstrap schema author emits
`x-aws-idp-*` authoring keys, so saving their output straight over an existing
class erased them. **Not** covered: `bda_blueprint_service`'s `bda_to_idp` sync
with `sync_mode: replace`, which replaces surviving classes from the same
transform output by design — there the BDA project is the declared source of
truth.

The UI's **Save mode** selector controls whether the target profile's schema is
cleared *before* discovery runs:

| Save mode | Behavior |
|-----------|----------|
| `augment` (default) | Existing classes are kept; discovered classes are merged in (dedup by `$id`). |
| `replace` | The target profile's schema list is cleared **once, up front** in the discovery upload resolver, then discovery merges the new classes into the now-empty list. |

Replace is implemented in the resolver
(`nested/api-resolvers/src/lambda/discovery_upload_resolver/index.py`,
`_clear_version_schema()`), **not** inside `_merge_and_save_class()`. Clearing
once before enqueuing jobs is what makes Replace correct for multi-section and
multi-document discovery, where a single submission produces *N* jobs that each
merge one class into the same profile — clearing per-job would leave only the
last class. Class discovery clears `classes`; Policy Discovery clears
`policy_classes`. All other config sections are preserved.

## Configuration

Discovery uses configuration from DynamoDB (loaded via `get_config()`).
`DiscoveryConfig` declares **only sub-sections** — there are no model settings at
the top of `discovery`, so a `discovery.model` or `discovery.task_prompt` written
there is dropped on load and the shipped default stays in force. Each sub-section
carries its own model settings:

```yaml
discovery:
  # Class discovery from a sample document, no ground truth supplied
  without_ground_truth:
    model_id: us.amazon.nova-pro-v1:0
    temperature: "0.0"
    top_p: "0.1"
    max_tokens: ""        # empty = use the model's maximum output limit
    system_prompt: "..."
    user_prompt: "..."

  # Same, with a ground-truth file to align the discovered schema to
  with_ground_truth:
    model_id: us.amazon.nova-pro-v1:0
    system_prompt: "..."
    user_prompt: "..."

  # Section-boundary auto-detection for multi-page packages
  auto_split:
    model_id: us.anthropic.claude-opus-4-6-v1:1m
    system_prompt: "..."
    user_prompt: "..."

  # Batch discovery over a document collection (embedding clustering)
  multi_document:
    # Rewritten at deploy time by update_configuration: eu.cohere.embed-v4:0
    # in EU Regions, global.cohere.embed-v4:0 in Canada.
    embedding_model_id: us.cohere.embed-v4:0
    analysis_model_id: us.anthropic.claude-sonnet-4-6

  # Rule discovery from policy documents
  rules:
    model: global.anthropic.claude-sonnet-4-6
    temperature: "0.0"
    top_p: "0.0"
    top_k: "5"
    max_tokens: ""
    system_prompt: "..."
    task_prompt: "..."
```

⚠️ **The key spelling differs between the sub-sections, and the wrong spelling is
silently dropped rather than reported.** `without_ground_truth`,
`with_ground_truth` and `auto_split` are `DiscoveryModelConfig`, which spells them
`model_id` and `user_prompt`. `rules` is `RuleDiscoveryConfig`, which spells them
`model` and `task_prompt`. `discovery.rules.model_id` and
`discovery.without_ground_truth.model` are both unread keys.

### Sending discovery calls to a LambdaHook

`without_ground_truth`, `with_ground_truth`, `auto_split` and `rules` take
`model_id` (`model` for `rules`) `LambdaHook` with a `model_lambda_hook_arn` beside
it, and their calls then go to that Lambda function instead of Bedrock (see
[Lambda Hook Inference](../../../../docs/lambda-hook-inference.md)). The sample
document is a Converse `document` block, which `BedrockClient` uploads under
`temp/lambdahook/` and sends as `document.source.s3Location`; the discovery
functions have no `WORKING_BUCKET`, so `discovery_lambda_hook_staging_bucket()`
falls back to `DISCOVERY_BUCKET` (the discovery processor may write its `temp/lambdahook/` prefix). Run through `idp-cli discover` or
the SDK against a stack, `DiscoveryOperation._hook_staging_bucket` looks up the
stack's `DiscoveryBucket` for each operation and passes it to `ClassesDiscovery`
(`lambda_hook_staging_bucket=`), unless the caller set either variable. It is
not written to the process environment, so a process working with two stacks
stages each one's documents in its own bucket. A headless stack has none, and a
hook call that has to stage a document then fails naming both variables. Rule discovery's agentic path
(`rules.agentic.enabled`) sends every agent turn to `rules.model_lambda_hook_arn`
when `rules.model` is `LambdaHook`, by passing that ARN to `structured_output` as
`extraction.model_lambda_hook_arn`.

`multi_document.model_lambda_hook_arn` is read by two steps. With
`embedding_model_id: LambdaHook`, `EmbeddingService` sends each document image to
it as a protocol version 2 `embed` request (context `discovery/embedding`), staged
in the discovery bucket by the embed function; and the reflection report, the one
single-call analysis step, uses it when `analysis_model_id` is `LambdaHook`. One
function serving both reads the request's `operation`. The per-cluster analysis
agent reads the same
`analysis_model_id` and has no hook route yet, so `analysis_model_id: LambdaHook`
is refused: `merge_utils.validate_config` reports it as an error, a
`ConfigurationManager` save that sets it raises `ConfigurationValidationError`,
and `startMultiDocDiscovery` refuses a job whose profile has it, all with
`lambda_hook_coverage.MULTI_DOC_ANALYSIS_HOOK_MESSAGE`. The save step's hook
branch for the reflection is therefore reached only by a profile stored without
those checks; otherwise it keeps the built-in analysis model, as before.

Under a hook-only profile the whole pipeline is refused before a job starts, and
each step that calls a model (the embed step, every cluster analysis and the save
step, before its reflection call) checks
the job's profile again with `hook_only.refuse_if_job_profile_is_hook_only`, so a
profile made hook-only while the job runs stops it at the next such step. That
check raises the retryable `HookOnlyPolicyUnconfirmed` when the state cannot be
read and none is known, and the state machine retries it on each of those steps.

### Models written in code follow the Region

A model written in code is not rewritten at deploy time, so a code fallback names
its US model and passes it through `idp_common.regional_models.regional_default`,
which returns what the deploy-time swap would have written for the Region:
`DiscoveryAgent` built with no `analysis_model_id` (as the save step's reflection
report is) uses `eu.anthropic.claude-sonnet-4-6` in an EU Region, and the SDK's
local discovery falls back to `eu.amazon.nova-pro-v1:0` in an EU Region and
`us.amazon.nova-2-lite-v1:0` in Canada when the system defaults name no model.
The models `base-discovery.yaml` names for the SDK's local path (schema discovery
with and without ground truth, and section detection under `auto_split`) are
translated the same way through `regional_models.regional_shipped_model`, because
that path never runs the deploy-time swap. A model passed by the caller is sent
as given. `tests/unit/test_regional_shipped_models.py` fails if the YAML names a
model for one of those sections that `regional_models` does not know.
Every id passed to it must be in `regional_models.FALLBACK_MODEL_IDS`, and
`src/lambda/update_configuration/test_eu_region.py` checks each against the swap
tables. `tests/unit/test_geographic_fallbacks.py` reads every code fallback in the
tree and fails on one naming a geographic profile directly.

## Integration with IDP SDK

The discovery module is also accessible through the IDP SDK:

```python
from idp_sdk import IDPClient

client = IDPClient(stack_name="my-stack")
result = client.discovery.run(
    file="sample.pdf",
    class_name_hint="Invoice"
)
```

## Related Documentation

- [Discovery Documentation](../../../../docs/discovery.md) — Full discovery workflow guide
- [Configuration Guide](../../../../docs/configuration.md) — Configuration management
