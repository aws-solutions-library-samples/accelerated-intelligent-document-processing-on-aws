Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Configuration Module

`idp_common.config` manages the IDP configuration: loading it from the DynamoDB
Configuration Table, merging user-provided overrides with system defaults,
validating it against typed Pydantic models, and exposing it to services either
as a plain dict or as a typed `IDPConfig` model.

For the user-facing configuration guide (Web UI editing, custom config paths,
inheritance), see [docs/configuration.md](../../../../docs/configuration.md).

## Public API

```python
from idp_common.config import (
    get_config,            # Load merged config (dict or IDPConfig model)
    ConfigurationReader,   # Read configuration records from DynamoDB
    ConfigurationManager,  # Lower-level CRUD on the Configuration Table
)
from idp_common.config.models import IDPConfig
from idp_common.config.merge_utils import merge_config_with_defaults, validate_config
```

### Loading configuration

```python
from idp_common.config import get_config

# As a plain dict (default)
config = get_config(as_model=False)

# As a typed Pydantic model (validated; attribute access)
idp_config = get_config(as_model=True)
model_id = idp_config.extraction.model
```

### Validating configuration

`validate_config()` powers `idp-cli config-validate`. It merges with system
defaults, runs Pydantic validation, and applies enhanced checks (valid model
IDs, max-token limits, required prompt placeholders, schema-field warnings, a
warning when `classification.fallback_class` is neither `unclassified` nor a
configured class, a warning when `extraction.agentic.enabled: true` is overridden
by a simple `extraction.mode` (`_validate_agentic_flag_against_mode`, which reads the
flag with the migration's `_coerce_bool`), and
model/feature-compatibility guards). The model-ID check, `_validate_model_ids`,
covers every model field `_CATALOG_MODEL_FIELDS` lists, each classification call
the active strategy makes, the per-class model overrides, and the `model` a field
evaluated with `LLM` names in its method-config. The two embedding fields are left
out because they also take Titan Multimodal Embeddings, which the embeddings
client supports and `pricing.yaml` does not price (it prices only the Cohere
Embed v4 profiles), so checking them would refuse a supported configuration, and
`tests/unit/config/test_model_id_catalog_coverage.py` fails on a model field in
`IDPConfig` that is not checked by one of those routes and not one of the two. IDs are compared as written, because the
Bedrock client routes and sends them unchanged. Like the rest of the check, it does
nothing when `pricing.yaml` is not on disk, as in a Lambda.
Given `region=`, `validate_config`
also errors on an ID the submitted file names whose cross-Region inference-profile
prefix that Region cannot call (`_validate_model_regions`, over
`model_region_findings`, which reads the same fields through `_model_id_targets`
plus the two embedding fields, and judges a field only when the submission sets it);
the prefix rule is `idp_common.regional_models.CALLABLE_GEOGRAPHIES`, which the
deploy-time picklist filter applies too. The save path
(`ConfigurationManager.handle_update_custom_configuration`) reports the same finding
as a warning for IDs the save names, using `regional_models.stack_region()`. Neither the Region check nor that warning needs `pricing.yaml`. Two guards, with
deliberately different
scopes — both hard errors at config time rather than an obscure mid-processing
failure:

| Guard | Rejects | Why |
|---|---|---|
| `_validate_agentic_openai` | OpenAI GPT-5.x when extraction is agentic — `extraction.mode: advanced`, or `agentic.enabled` with no `mode` — as resolved by the validated `IDPConfig`, which is what the runtime reads | Served via the `bedrock-mantle` Responses API, incompatible with the Converse-based Strands loop |
| `_validate_discovery_openai` | OpenAI GPT-5.x **and xAI Grok** as a discovery model | Discovery ingests whole PDFs as Converse `document` blocks; both models take text + image only, so the document would be silently dropped |

Grok is therefore rejected for **discovery** but not for agentic extraction. The
authoritative per-model answer is
`idp_common.bedrock.client.document_blocks_unsupported_reason()` — call it rather
than duplicating the model list.

```python
from idp_common.config.merge_utils import validate_config

result = validate_config(user_config, pattern="pattern-2")
if not result["valid"]:
    for err in result["errors"]:
        print("ERROR:", err)
```

### A key no field matches is reported, at every depth

⚠️ **Of the models reachable from `IDPConfig`, three take `extra="allow"`, none
takes `extra="forbid"`, and every other one takes Pydantic's default
`extra="ignore"`.** So a key no field matches is **dropped during validation**, and
the setting the author believes they changed simply is not set — which is
indistinguishable from a working configuration, because the shipped default is in
force and the run completes.

That scope is exactly `IDPConfig`'s tree, and **`extra="forbid"` on a record root
buys nothing below it.** This module holds three other root models. `PricingConfig`
and `ModelConfigLimitsConfig` forbid extras at depth 0, so a stray key *there*
raises — but `PricingEntry`, `PricingUnit` and `ModelLimitEntry`, the element types
of their one list field each, take the permissive default, so a mistyped key inside
a row was dropped in silence
([#1211](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1211)).
`SchemaConfig` takes `extra="allow"` and its fields name no model, so it drops
nothing and has nothing to report.

⚠️ **`ModelConfigLimitsConfig` is not reachable from `IDPConfig` at any depth** —
there is no `model_limits` field on it — which is why the walk written for #1134
never saw a limit row. `PricingEntry` *is* reachable, via `IDPConfig.pricing`, so a
misspelled key in a pricing row was already reported when a whole configuration
document was validated and not when the `DefaultPricing`/`CustomPricing` record was
validated on its own. The walk takes any root model, so what was missing in both
cases was the call.

Each record root now makes that call from its own `mode="before"` validator, through
the shared `log_ignored_config_keys`, which is also what `IDPConfig`'s validator uses
— one wording, one `deprecated`/`unknown` split, one bound on the line, and the
message names the root it came from.

⚠️ **Attach a new root's report to its validator, not to a save path**, and the reason
is not that the save path is bypassed. `save_custom_pricing` and
`save_custom_model_config_limits` both call `save_configuration`, and the UI resolver
calls them — so `save_configuration` *is* reached for an operator's edit. What it is
not reached with is a dict: the resolver validates `ModelConfigLimitsConfig(**payload)`
itself and hands the helper a model, so `save_configuration`'s
`if isinstance(config, dict)` branch — the only place a report there could live — never
sees the operator's keys. By the time the record arrives, the keys have already been
dropped. Three modules construct these roots from a dict
(`ConfigurationManager`, the configuration resolver behind the Pricing and Model Limits
panels, and `update_configuration` at deploy time), and the validator is the one place
that covers all three.

`include_top_level` stays off for all of them, and on the two that forbid extras that
is not a matter of taste: Pydantic raises for a depth-0 key, so a line saying it was
ignored would be false. Note that a root's declared fields are not only its one list —
both carry a `config_type` discriminator, which `save_custom_model_config_limits` sets
deliberately — so "anything but the list raises" is not the rule; "anything no field
matches" is.

⚠️ **One shape joins neither the walk nor the report**, inherited from #1134 and
unguarded for these three roots: a field whose annotation names *more than one* model
resolves to no model, so its subtree is never entered and a key dropped inside it is
reported by nothing. No field of that shape exists in any of the four root trees today.
`test_no_field_in_the_tree_holds_a_model_the_walk_declines_to_enter` guards it for the
`IDPConfig` tree only.

`tests/unit/config/test_record_root_unknown_keys.py` derives the root set from the
annotation on `ConfigurationManager.save_configuration` — the enumeration production
code already keeps — and the models under each root from the annotations, so a fifth
record type is covered by those tests without being named in them. It also checks
`config_library/pricing.yaml` and `config_library/model_config_limits.yaml` against
their own roots. `scripts/tests/test_preset_keys_are_read.py` deliberately excludes
those two files from its scan, correctly, because they are not `IDPConfig` documents;
the effect was that no gate read them against any model.

`IDPConfig.log_deprecated_fields` reports those keys. It walks the whole model
tree, so a key at any depth is named with its **dotted path**:

```
IDPConfig: Ignoring unknown nested fields (not defined in model, so the shipped
default stays in force): extraction.validation.enabld (did you mean
extraction.validation.enabled?), ocr.dpi (did you mean ocr.image.dpi?)
```

`validate_config()` puts the same findings in `result["warnings"]`, which is where
`idp-cli config-validate` shows them — the moment a typo is cheap to fix — and in
`result["ignored_keys"]` as `{path, kind, suggestion}` for a caller that needs to act
rather than print. `idp-cli` and `idp_sdk` both consume those, so **this is the only
reporter at any depth**. Each used to compute its own top-level extras as
`set(config) - set(IDPConfig.model_fields)`, which said two keys the loader honours
would be ignored — `description`, which `update_configuration` pops and stores, and
`rule_classes`, which is renamed to `policy_classes` — and, once the library began
reporting too, said everything else twice.

`config-validate --strict` keeps its contract of failing on a **top-level** extra
only. Extending it downwards would fail configurations that pass today, in the one
flag built for a pipeline; the nested finding is reported either way.

**It reports; it does not reject.** `extra` is unchanged on every model, so a
stored configuration that loads today still loads. Rejecting would refuse
configurations that work, and would need a migration story for every key a later
version removes.

The walk is `models.collect_ignored_config_keys(data, model)`, and it is public
because the gates that ask the same question of shipped files call it rather than
reimplementing the resolution, so none of them can drift from what a load actually
drops: `scripts/tests/test_preset_keys_are_read.py` over `config_library/`,
`tests/unit/config/test_unknown_nested_keys.py` over the merged defaults, and
`tests/unit/config/test_record_root_unknown_keys.py` over the pricing and model-limit
records.

Three things to know before using it:

- **Migrate first.** A legacy key is *relocated* on load, not dropped —
  `extraction.agentic.validation` becomes `extraction.validation` — so against a
  pre-migration dict the walk reports a key that works. The model validator runs
  after `migrations.migrate_config` for that reason; `validate_config` migrates a
  copy before asking.
- **Two things are deliberately not unknown**, and both are read off the models
  rather than listed. A field whose annotation names no model is a free-form
  document whose keys are the author's (`classes`, `policy_classes`, a hook's
  `args`), so the walk does not enter it. A model with `extra="allow"` *keeps* an
  undeclared key, so nothing is dropped and there is nothing to report.
- ⚠️ **One thing is a gap rather than a decision:** a field whose annotation names
  *more than one* model — a discriminated union — is not entered, because nothing
  in the annotation says which member a value is, and keys in there **are** dropped.
  No field in the tree is shaped that way today, and
  `test_no_field_in_the_tree_holds_a_model_the_walk_declines_to_enter` fails when one
  appears, because otherwise the guarantee narrows silently: the models the walk
  reaches would stop including that subtree and every derived parametrisation would
  shrink with it.
- **One path is suppressed**, `discovery.output_format`, a dead knob this repository
  ships in its own system defaults. The reasoning, the ratchets and why it is not in
  `scripts/tests/gate_exemptions.json` are written at
  `SUPPRESSED_IGNORED_KEY_PATHS`.
- **The mis-nested case is the sharp one.** `dpi` is a real field of
  `ImageConfig`; written as `ocr.dpi` it is dropped, and `ImageConfig`'s
  validator never runs — so `ocr.dpi: "abc"` is accepted in silence while
  `ocr.image.dpi: "abc"` raises. When you probe this config tree, assert the
  value **arrived** (`cfg.ocr.image.dpi == expected`), never that construction
  succeeded.
- **A suggestion is offered only when it is the only answer.** First the wrong-depth
  question, read outwards from where the key was written — the written prefix, then
  its parent, stopping at the first level with any candidate — which answers both
  directions: `ocr.dpi` → `ocr.image.dpi` and `ocr.image.backend` → `ocr.backend`.
  Within that level the shallowest candidate wins if it is alone there, and a tie
  declines: `enabled` is declared at eight places one level under `extraction`, so
  `extraction.enabled` gets no hint, and `hitl.model` reaches the root to find eleven
  and declines rather than answering with `summarization.model`. Failing that, a
  close name among the **siblings** (`enabld` → `enabled`). A wrong path is worse
  than none: it sends the author to edit something correct. A list step is spelled
  `ocr.postHook[].arn` — notation, since the dotted form is not a path — and a
  mapping subtree gets findings but no suggestions, because a suggestion there would
  have to invent a key name.

### `system_defaults/` and the models must describe the same settings

The project rule is that `system_defaults/` is the canonical list of settings, so
the YAML is where an operator, the configuration editor and an agent reading the
bundled source all discover what can be set. That makes two kinds of divergence
possible, and for classification both had shipped:

- **A field with no entry in the YAML** is a live setting nobody can find. Two were
  live on all three classification calls and absent from
  `base-classification.yaml`, so the only way to learn they existed was to read
  `models.py`.
- **A key in the YAML the models do not define** is dropped during validation (see
  above), so editing it does nothing — and the same is true of a key the *service*
  cannot read at that path, which is how the section-classification call came to
  ship a kilobyte of per-segment confidence prompt it never consults.

A third divergence is quieter than either: **a value in the YAML that differs from
the model's field default**. The YAML wins on a normal load, so nothing shows until
a field is *cleared* — and then that one call falls back to the code's opinion
instead of the value the rest of the profile is running. A cleared model field used
to move a call from `nova-2-lite` to `nova-pro`, with the warning naming a model the
profile did not use. The substituted model is `DEFAULT_CLASSIFICATION_MODEL`
translated for the stack's Region (`AWS_REGION`, then `AWS_DEFAULT_REGION`) by
`idp_common.regional_models`, so an EU stack gets `eu.amazon.nova-2-lite-v1:0`, as
the deploy-time swap gives the call's stored siblings.

A model key **absent** from the data, rather than cleared, resolves the same way,
and not for classification only. Every configuration model whose field declares a
`us.` profile (extraction, summarization, chat, the three classification calls, the
agents, rule validation's fact extraction, orchestrator and Z3 blocks, evaluation's
LLM judge, and discovery) inherits `RegionalModelDefaults`, a `mode="before"`
validator that fills each such absent key with `regional_field_default(<declared
id>)`. That reaches a stack whenever the stored configuration does not carry the
key: Blueprint mode's system defaults ship no chat, classification or extraction model,
and the Z3 blocks ship none at all. Three properties to rely on:

- A key the input carries is never translated, an explicit `us.` id included, so
  a stored value the deploy-time swap already rewrote, or one a user chose, is
  kept as written.
- `model_fields[...].default` stays the US id, so the parity tests above still
  compare the declaration with the YAML.
- A Region with no row in `idp_common.regional_models.REGIONAL_DEFAULT_MODELS`
  gets the US id unchanged: GovCloud (`us-gov-*`), Asia Pacific and every other
  Region the deploy-time swap also leaves alone. The swap has no mapping for
  those, so there is no regional profile to choose.

`tests/unit/config/test_regional_field_defaults.py` finds every such field by
reading the declarations, asserts its class inherits the mixin and its default is
in `FALLBACK_MODEL_IDS`, and checks the resolved id per field across US, EU,
Canada, GovCloud and Asia Pacific Regions against the regional table. The
evaluation comparator's own fallback for a missing `model` goes through
`regional_field_default` too.

`tests/unit/config/test_classification_defaults_parity.py` asserts all three for
classification, with its exemptions registered in
`scripts/tests/gate_exemptions.json`.

The third property is also held for **every** section, in both patterns, by
`tests/unit/config/test_system_defaults_value_parity.py`. It compares each value the
merged system defaults ship with the owning model's default (read from a default
instance, so a derived value is read as a caller sees it) and with the value a
default `IDPConfig()` holds at the same path, which is where a parent
`default_factory` passing its own value would show. A cleared numeric field
falls back to the field default (`_default_if_none`), so this is the property that
keeps clearing a field from changing what it does. Two shapes are excused by
computation, and each is pinned: a top-level setting the two patterns ship
differently (`PATTERN_DEPENDENT_PATHS`, today `notes` and `use_aws_blueprints`), and a prompt
whose code default is empty or `None` — the prompts that carry a code copy are
listed in `PROMPTS_WITH_A_CODE_COPY` and never take it. Lists of models, such as
`ocr.features`, are compared whole. Anything else that differs is listed one path
at a time in `DEFAULT_PARITY_EXEMPT`, each with its reason, and an entry that no
longer differs fails. The key-set directions are still
asserted for classification only, and a field the YAML does not ship has no value
to compare, so this gate says nothing about it.

## Files

| File | Purpose |
|------|---------|
| `models.py` | Typed `IDPConfig` Pydantic models (per-service config: OCR, classification, extraction, assessment, summarization, evaluation, chat, discovery, …). The source of truth for config field defaults and validation. |
| `merge_utils.py` | Merge user config with system defaults, diff/strip helpers, and `validate_config()` with its enhanced validators. |
| `configuration_manager.py` | `ConfigurationManager` — CRUD against the DynamoDB Configuration Table (Default + Custom records), compression, versioning. Takes an optional `region`; see [Region for the underlying clients](#region-for-the-underlying-clients). Also `bda_routing(manager, version, raise_errors, config_revision)`: whether a document under a profile goes down the BDA branch — `use_aws_blueprints` is set **and** a BDA project is linked to the profile, an unpinned document taking the active profile. `use_aws_blueprints` is read from the revision the document is pinned to, or from the profile head when it has none; an unreadable pinned revision falls back to the head, as the queue processor's routing does, unless `raise_errors` is set, when it raises. The queue processor's routing rule, stated once for the `processChanges` resolver, which refuses a section or page change to a Blueprint-mode document. `bda_project_owned_by(version, arn)`: whether this deployment created the BDA project `arn` for `version` (its `BdaProject#<version>` row names it) and no other profile's head links it. A profile's `BdaProjectArn` alone can name any project in the account, so deleting a profile deletes its linked project only when this is True; a failed read raises. `profiles_for_bda_project(arn)`: every profile the deployment associates with the project, one whose head links it or one it was created for (its `BdaProject#` or `TextractInsightsProject#` row names it), sorted; `syncBdaIdp` holds a caller who is not an Admin to it when they name a project, and a failed read raises. |
| `migration.py` | Migration of legacy configuration formats to the current JSON-Schema-based format. |
| `migrations/` | The `config_format_version` hop chain, applied by `migrate_config()` on every read. See [Config format migrations](#config-format-migrations). |
| `prefix_mappings.py` | Config prefix mappings — which profile a document processes under, decided by its Input-bucket prefix. See [Config prefix mappings](#config-prefix-mappings--prefix_mappingspy). |
| `tenants.py` | Tenant declarations — the prefix subtrees and profile pattern of each tenant, and the boundary checks over mappings, scopes and ingest. See [Tenant declarations](#tenant-declarations--tenantspy). |
| `revisions.py` | `ConfigRevisionStore` — immutable numbered snapshots of a Configuration Profile's configuration. See [Configuration Profiles and revisions](#configuration-profiles-and-revisions). |
| `routing_models.py` | The `routing` section: `RoutingConfig`, `RoutingTable`, `RoutingRule`, `RoutingCondition`, `RoutingAction`, `RoutingDefaultOutcome`, `builtin_rules()`, and the two helpers every reader of an outcome uses, `review_queue_of()` and `queue_actions()`. See [Review routing](#review-routing--the-routing-section). |
| `routing_validation.py` | `validate_routing()` and the input catalogue (`ROUTING_INPUTS`): what a routing table may read and what is checked when one is saved. `check_routing_condition()` runs the same checks on one condition. Also `routing_warnings()` (what an accepted save will not do) and `refuse_single_outcome_shape()`. |
| `run_overrides.py` | The settings a routing rule can override: for the run a `run_from` action asks for, or for the steps still to run after an `override` action. `OVERRIDE_KEYS` (the allowlist, with the step a key belongs to), `override_problem()` (the save and run-time checks), `hook_only_problem()` (whether they would make a hook-only profile call a model without its hook), `apply_overrides()` (what `get_config` applies), `merged()`, `skips_summarization()` and `schema_model_choices()`. See [Run overrides](#run-overrides--run_overridespy). |
| `routing_reason.py` | The reason of a routing rule: `parse_reason()` (its placeholders, checked at save) and `render_reason()` (the text a reviewer reads), `format_value()`, `cut_bytes()`. Standard library only. |
| `feature_flags.py` | Whether an optional step does its work for a configuration, one answer per step for every caller: `policy_rule_validation_enabled()`, `review_routing_enabled()` (`hitl.enabled`), `confidence_enabled()`, and `step_enabled()`, which gives all of them by step id. |
| `routing_references.py` | `find_queue_references()`: which profiles' routing rules send documents to a review queue, in the published configuration and in a newer revision. |
| `lambda_hook_coverage.py` | The LambdaHook coverage inventory: `HOOKABLE_SETTINGS` (each model setting that reaches a hook when set to `LambdaHook`, with the `model_lambda_hook_arn` field its call reads and the configuration that takes it off the hook route), `UNCOVERED_MODEL_SETTINGS` and `UNCOVERED_MODEL_FEATURES` (each model call that cannot reach a hook, with its reason and the issue that will change it), and `MODEL_CLIENT_SITES` (every place that builds a model client, and what it serves). `profile_uses_lambda_hook()` says whether a profile sends any call to a hook. `multi_doc_analysis_hook_refusal()` returns `MULTI_DOC_ANALYSIS_HOOK_MESSAGE` when a configuration, or the delta a save submits, sets `discovery.multi_document.analysis_model_id` to `LambdaHook`, which the cluster analysis agent cannot use; `validate_config` reports it, a `ConfigurationManager` write that submits it raises `ConfigurationValidationError` (including a Save as or Save as default that sends a stored value), and `startMultiDocDiscovery` refuses a job whose profile has it. `coverage_as_dict()` returns the whole inventory as JSON-serialisable data. Plain data with no imports, so hook-only profiles can drive the UI and save-time validation from it. `scripts/tests/test_lambda_hook_coverage.py` fails when the inventory, `IDPConfig`, the code that builds model clients or the [hook guide](../../../../docs/lambda-hook-inference.md#supported-steps) disagree. A setting that becomes hookable moves from the uncovered list to `HOOKABLE_SETTINGS` in the change that makes it so. |
| `hook_only.py` | Hook-only profiles (`model_routing.require_lambda_hook`), with every rule derived from `lambda_hook_coverage.py`. `hook_only_violations(config)` lists what a hook-only profile may not select (a hookable setting the profile can call that is not `LambdaHook`, `LambdaHook` with no hook ARN, a class-schema model override that is not `LambdaHook`, an option in `REJECTED_OPTIONS`, the overrides of a routing rule's `run_from` or `override` action that would add one of these to a run under the same profile, which `override_violations(config, overrides)` finds), each naming its setting; `ConfigurationManager` refuses such a save with `ConfigurationValidationError` (reset to default and restoring a revision excepted) and `validate_config` reports each as an error. `USED_ONLY_WHEN` and `NOT_CHECKED` say when a hookable setting's call cannot be made. `REFUSED_FEATURES` are the features with no hook path; `refuse_if_active_profile_is_hook_only(key)` raises `HookOnlyFeatureRefused` (a `ValueError`) while the active profile is hook-only, read with `GetItem` only (the active-profile pointer, then that profile; `ConfigurationManager.active_version_from_pointer`) and cached for 15 s, refusing too while the pointer is absent, which `ensure_active_pointer` at every deployment makes unreachable, and `refuse_direct_agent_if_active_profile_is_hook_only()` is the backstop in `create_strands_bedrock_model`. `refuse_if_job_profile_is_hook_only(key, version)` is the check a pipeline step makes for the profile its job runs under (`job_profile_hook_only_state`), then for the active profile; the embed, cluster analysis and save steps of multi-document discovery call it before their model calls, so a profile made hook-only while a job runs stops at the next of them. A read that fails (a throttle, a network error) answers with the last state read for that profile in the process, however old (`profile_hook_only_state` keeps one per table and profile, and the 15 s cache entry is kept past its window for this), and with `POLICY_UNCONFIRMED` when none was, which is never cached and raises `HookOnlyPolicyUnconfirmed`: a `HookOnlyFeatureRefused` subclass whose message says to retry, whose `retry_later` is True (so `is_transient_error` reports it as transient), and whose class name the REST dispatcher maps to HTTP 503. `HOOK_ONLY_TREATMENT` gives every uncovered inventory entry exactly one treatment, and a test fails when one has none. Each profile head carries `RequireLambdaHook`, reported by `list_config_versions` as `requireLambdaHook` for the web UI. `scripts/generate_hook_only_policy.py` writes `hook_only_policy_as_dict()` to `src/ui/src/constants/hook-only-policy.json`, which the Configuration page reads; `tests/unit/config/test_hook_only.py` fails when that file is stale or the [hook guide](../../../../docs/lambda-hook-inference.md#hook-only-profiles) disagrees. |
| `flags.py` | `flag_is_true(value)`: the one tolerant reading of a boolean configuration flag, which accepts a bool or the strings Pydantic accepts (`"true"`, `"false"`, `"yes"`, ...) and reads an unrecognised string as the default, where plain truthiness reads `"false"` as true. `blueprint_mode_value(config)`: the raw processing mode flag of a configuration dict or model: for a dict `use_aws_blueprints`, or the former `use_bda` when only that is present; for a model the `use_aws_blueprints` attribute (on `IDPConfig`, `use_bda` is a property over it). A reader of a raw mode flag (a dict, an event payload, a stored row) uses `flag_is_true(blueprint_mode_value(...))`; a reader of a validated `IDPConfig` may read the attribute, which is already a bool; the pipeline hooks dispatcher and the feature-hook registration function read the state machine's own copy with their own tolerant coercion, and the review routing handler compares it with `is True`, which rejects a string on purpose because the state machine's own `BooleanEquals` choice routes a string to Pipeline mode, and the PII anonymizer's tokenize check reads the stored row and the document wrapper with its own string comparison. `scripts/tests/test_blueprint_mode_flag_reads.py` fails on `bool(...)` around the flag and on a raw read of it used directly as a condition, in the shipped trees; a raw read assigned to a name and tested later is not caught. |
| `admin_settings.py` | The settings only an Admin may change from the web UI. `ADMIN_ONLY_SECTIONS` are compared whole (`routing`, `hitl`, `malware_scanning`, `model_routing`, `preprocessing`, `postprocessing`, `value_protection`); beside them, every declared field at any depth that names something a step invokes (`names_an_invoked_target`: `arn`, `endpoint`, a name ending in `_arn`, and every `postHook` list). `admin_only_settings(config)` returns them as `{path: value}` and `admin_only_setting_changes(before, after)` names the paths that differ, `None` standing for the built-in defaults. Only declared model fields are read, so a class schema's property names are never taken for settings. The configuration resolver's write guard refuses a non-Admin save that changes any of them. `admin_only_field_paths()` lists the same settings as paths through the declared models (a list's items share the list's path), and `mark_admin_only_schema(schema)` returns a copy of the editor's schema with `adminOnly: true` on each of them, ghost groups flattened as the editor flattens them; `getConfigVersion` serves the schema through it, so the editor shows exactly these settings read-only to a non-Admin. |
| `hook_function_names.py` | The save-time form of the `GENAIIDP-` function-name rule. `hook_function_name_problems(before, after)` names every `model_lambda_hook_arn`, and every `endpoint` of a decision model whose backend is `lambda`, that `after` sets or changes to a function without the prefix, reusing `bedrock.client.validate_lambda_hook_arn` and `decision_model.invoker.function_name`; a value unchanged from `before` is not checked, so a profile stored before the rule stays editable. `check_hook_function_names` raises `HookFunctionNameError`, a `ConfigurationValidationError`, which the configuration resolver's write guard raises for every caller on every save mode except a revision restore and Reset to default; Save as Default compares with the stored `default`, so a value carried into it is checked there. A save that creates a profile is checked in full instead: `new_profile_hook_function_name_problems(after)` names every such function whether or not the save changed it, and `check_new_profile_hook_function_names(profile, after, sources)` raises, naming the profile (`default`, the `copyOf` source) a refused value was copied from unchanged. `ConfigurationManager.handle_update_custom_configuration` calls it for every caller (web UI, SDK, CLI) when a save creates the profile, except a Reset to default; a revision restore never creates one. A value copied unchanged with Save as Profile's `copyOf`, or inherited from `default`, therefore cannot spread through those saves; a Reset to default onto a new name still copies `default` as it is, deliberately. The class-only writers that go through `save_raw_configuration` (Quick Start, class discovery, the blueprint optimizer) store a profile holding only its classes, which names no function, so they are not checked. |
| `retired_models.py` | `RETIRED_MODELS` / `is_retired()` — the single registry of Bedrock models past their end-of-life date. See [Retired models](#retired-models). |
| `constants.py` | Configuration constants, including the reserved profile names and the active-profile pointer key. |
| `class_names.py` | Canonical rules for document class ids — `is_valid_class_name()` / `sanitize_class_name()`, and `MAX_DISCOVERED_CLASS_NAME_CHARS`, the length of the type name multi-document discovery reports for a cluster. See [Class ids](#class-ids). |
| `class_settings.py` | `carry_forward_authored_settings()` — preserve a class's hand-authored class-level `x-aws-idp-*` keys when a generator (Discovery, BDA blueprint optimization) regenerates that class. See [Regenerating a class](#regenerating-a-class). |
| `schema_constants.py` | JSON Schema extension keys (e.g. `x-aws-idp-document-type`, `x-aws-idp-extraction-model`, `x-aws-idp-extraction-system-prompt`, `x-aws-idp-extraction-task-prompt`, `x-aws-idp-specificity-reviewed`). |
| `rule_specificity.py` | `find_document_specific_rules()`, `rule_triggers()`, `is_reviewed()`: the deterministic check for policy rules that hold values from one document (amounts with cents, dates, account and long numbers, references, personal titles; the limits and cut-off dates a policy states are exempt). Standard library only, plus `schema_constants`. Policy Discovery warns on its findings and `getConfigVersion` returns them as `policyRuleFindings`. A rule property's `x-aws-idp-specificity-reviewed` (`{name, description}`) marks a finding reviewed while both still match. See the [discovery README](../discovery/README.md). |
| `stored_patterns.py` | The document name and page-content patterns a profile stores (`x-aws-idp-document-name-regex`, `x-aws-idp-document-page-content-regex`, the same key on `x-aws-idp-page-types` entries, and the legacy spellings). `compile_stored_pattern()` compiles one, or logs an error and returns `None`, catching every error in `COMPILE_ERRORS` (`re.error`, `OverflowError`, `RecursionError` and others); `DocumentType`, `PolicyClass` and the page-type resolver compile through it, and the model-limit lookups catch the same set. `pattern_refusals()` names each pattern in a write that is longer than `MAX_PATTERN_LENGTH` or does not compile, except one `stored_pattern_values()` finds on the same entry (the top-level list and every entry name down to it) and key; `ConfigurationManager` refuses such a write with `ConfigurationValidationError` and `validate_config` reports it. `drop_invalid_patterns()` removes them in place instead, for classes discovery, whose classes a model writes. Imports only the standard library. |
| `schema_utils.py` | `deref_schema()` — resolve a local `#/$defs/<name>` `$ref` against a class schema. See [Dereferencing `$ref` subschemas](#dereferencing-ref-subschemas). |
| `system_defaults/` | Packaged default configuration YAML used as the merge base. |

## Dereferencing `$ref` subschemas

The Web UI's schema editor emits every group and list-item shape into the
class's `$defs` and references it, so a group property looks like
`{"$ref": "#/$defs/Signatures"}` — carrying **no** `type` and **no**
`description` of its own. Any consumer that reads those keys straight off the
property therefore sees an untyped, undescribed leaf and silently treats a
whole group as a scalar.

`deref_schema(node, root)` is the single shared fix. It returns the referenced
subschema with sibling keys on the referencing node layered on top (a local
`description` overrides the definition's) and follows `$ref` chains. An
unresolvable `$ref` — remote, dangling, or cyclic — leaves the node returned
as-is, so callers degrade to the un-dereferenced reading rather than raising. A
non-dict node yields `{}` instead, so callers can `.get()` the result
unconditionally.

```python
from idp_common.config.schema_utils import deref_schema

prop = deref_schema(class_schema["properties"]["Signatures"], class_schema)
prop["type"]  # "object", not None
```

Callers: the confidence prompt's attribute-description formatter and the
confidence enhancer's attribute-type read (`assessment/service.py`), the
classification attribute-name walk (`classification/service.py`), and the
assessment escalation-skip reason plus the integrated/BDA threshold enrichment
(`assessment/batching.py`). The Web UI carries a deliberate port, `derefSchema`
in `configuration-layout/PromptPreview.tsx`, so the prompt preview shows the
same attribute list the backend builds — keep the two in step.

Dereference for the **type/description** read specifically; do not hoist it over
a property wholesale. `_assess_core` reads a property's own
`x-aws-idp-confidence-threshold` right beside its `type`, and honoring one
declared on the `$defs` definition rather than the property is a change to
threshold *inheritance* — the carve-out below, not a bug to fix in passing.

> **Note:** `assessment/threshold_resolver.py` keeps its own `_deref`. Its
> dangling-ref and definition-wins-over-sibling semantics are load-bearing for
> threshold inheritance in `resolve_threshold_for_path()`, so it is
> deliberately not routed through this helper.

Anything that walks a class schema after dereferencing must guard against
**recursive** `$defs` (a definition whose member references the definition):
dereferencing makes those reachable where reading the raw property did not.
`deref_schema` itself is cycle-safe, but a recursive *walk* over the result is
not — track the `$ref` targets already entered on the current branch, as
`_get_attribute_names_for_class()` does.

## Class ids

A document class id (`$id` / `x-aws-idp-document-type`) is composed into
downstream resource names, so it is constrained by its strictest consumer:
Bedrock Data Automation requires a blueprint name matching `[a-zA-Z0-9-_]+`, and
blueprint names are built as `{stack}-{class_id}-{suffix}`. `class_names.py` is
the single definition of that rule, so write paths and name-composing paths
cannot drift:

```python
from idp_common.config.class_names import is_valid_class_name, sanitize_class_name

is_valid_class_name("Bank_Statement")   # True
is_valid_class_name("Task cards")       # False
sanitize_class_name("Task cards")       # "Task-cards"
sanitize_class_name("Bank_Statement")   # "Bank_Statement"  (unchanged)
sanitize_class_name("???")              # ""  -> caller decides
```

Two properties matter when calling it:

- **Valid ids are returned byte-identically**, underscores included. Do not
  substitute `BlueprintService._sanitize_project_name`, which maps `_` to `-`
  — renaming a working class would orphan the BDA blueprint created under the
  old name (lookup misses it, and orphan cleanup then deletes it as unexpected).
- **The empty string means "nothing usable"**, not "use a default". Callers
  raise or skip; inventing a name would silently mislabel the class.

Callers: `discovery/classes_discovery.py` (normalizes a discovered id at its
single write path, matches a stale un-normalized entry for the *same* class so
re-discovery replaces it rather than duplicating it, and sanitizes the
`class_name_hint` before injecting it into the prompt),
`bda/bda_blueprint_service.py` (blueprint create, lookup, and orphan-cleanup
prefixes — all three must agree), `bda/blueprint_optimizer.py`,
`discovery/discovery_agent.py` (`discovered_class_name`, the type name reported
for a multi-document cluster; `save_to_config` reports the saved `$id` instead, and
nothing for a schema with no id). The length of a saved class id is not bounded here.
The Web UI's `SchemaBuilder.tsx` enforces the same pattern for hand-authored
classes.

## Regenerating a class

Three write paths regenerate an existing document class from a model's output —
Discovery (`discovery/classes_discovery.py::_merge_and_save_class`), BDA
blueprint optimization (`bda/blueprint_optimizer.py::_apply_optimized_schema`)
and schema bootstrap (`synthesis/bootstrap.py::merge_class_into_version`).
All three used to assign the generated dict over the existing class, which erased
every class-level `x-aws-idp-*` key an author had set. The write reported
success, the class looked right, and the loss only appeared in the *next*
document processed — as a different extraction model, a missing escalation, a
re-included class or dropped records.

```python
from idp_common.config.class_settings import carry_forward_authored_settings

carried = carry_forward_authored_settings(existing_class, new_class, synthesized)
# new_class is mutated in place; `carried` lists the keys taken from existing_class
```

- **The rule is "preserve anything the generator did not emit"**, not a list of
  keys to keep — a deny-list silently stops covering extension keys added later.
  It has exactly two carve-outs, both for keys that describe the `properties` map
  the generator just replaced rather than the class itself:
  `_PROPERTY_COUPLED_KEYS` (`required`, `$defs`, `dependentRequired`,
  `propertyNames`) are never carried — a stale `required` is validated against
  every extracted object, so it reports a missing property on every document
  forever — and `x-aws-idp-instance-array` is carried only while the property it
  names survives, because `IDPConfig.validate_instance_array` **raises** otherwise
  and the save path constructs `IDPConfig`, so a dangling pointer aborts the whole
  write instead of losing one setting. Both drops are logged.
- **`synthesized`** names keys the caller derived itself rather than receiving
  from the model, so they lose to an authored value. Discovery passes
  `{"description"}` when `_normalize_class_id()` filled a description in from a
  class id it had to rename.
- **Falsy authored values are settings**, not absences:
  `x-aws-idp-exclude-from-processing: false` and a `0` threshold are carried.
- **Scope is class-level.** Keys inside `properties` (per-attribute
  `x-aws-idp-evaluation-method` / `-evaluation-threshold`) are replaced along with
  the property, because a regenerated attribute can legitimately change type and
  carrying a stale evaluation method onto it can be worse than dropping it.
- **Carried values are deep-copied**, so a carried list/dict is not shared with
  the existing class dict — `_apply_optimized_schema` hands its result back to a
  caller that may still hold that dict.
- A setting the generator *does* replace is logged as a `WARNING` naming the key,
  including `description`. `$id` / `x-aws-idp-document-type` are excluded: those
  are rewritten by the caller's id normalization, which logs its own rename.

## Prompt comments

A prompt template can carry `{# ... #}` comments (#1653). The rules and the
stripping functions are in the standard-library-only leaf module
`idp_common/prompt_comments.py` (`strip_prompt_comments`,
`strip_prompt_comments_in_config`, `is_prompt_key`, `has_prompt_comments`), so the
Bedrock client can use it without importing this package.

**Where comments are removed, and why there.** Services check, splice and split a
template *before* they substitute values: classification infers modality from
whether `{DOCUMENT_IMAGE}` is in the template, the confidence and bounding-box
blocks are spliced in next to `<<CACHEPOINT>>`, and templates are split on
`{DOCUMENT_IMAGE}` / `{FEW_SHOT_EXAMPLES}`. A placeholder inside a comment must be
gone before any of that, so:

- `ConfigurationReader.get_merged_configuration` (behind `get_config`, the runtime
  loader every processing Lambda uses) returns the configuration with comments
  removed from every prompt key. A configuration with no comment is returned as the
  same object; otherwise a new `IDPConfig` is built from a stripped dump and the
  manager's object is left unchanged.
- `ConfigurationManager` (the configuration editor's read and save path) is not
  touched, so stored and exported configurations keep their comments.
- `validate_config` runs the placeholder and cache-prefix checks on a stripped copy,
  so a placeholder that appears only in a comment is reported missing.
- For a configuration handed to a service directly, the services that split or
  splice a template strip it themselves: `ExtractionService` and
  `AssessmentService` strip their whole configuration once in `__init__`
  (`without_prompt_comments`, the reader's helper; a configuration without comments
  is kept as the same object), and the classification service strips in
  `_stage_prompt`, in its shipped-default fallback and on the class-confidence
  block. Few-shot example prompts are stripped where they are built, and
  `BedrockClient.format_prompt` strips a template it is given.
- Never strip after substitution (for example in `invoke_model`): document text
  would already be in the prompt, and a document containing `{#` would be altered.
- A configuration built in code and passed straight to any other service
  (summarization, rule validation, evaluation, discovery, chat) has its task
  prompts stripped by `format_prompt`, but not its system prompts. Load it with
  `get_config`, or call `strip_prompt_comments_in_config` on it first.
- The comment pattern is "tempered": a comment always ends at its own first `#}`.
  The whole-line pattern (`_COMMENT_LINE`) needs that: with a plain lazy `.*?`
  body under DOTALL, a line such as `{# a #}Keep{# b #}` would fail the required
  line terminator after the first `#}`, and the engine would extend the comment to
  the next `#}`, removing `Keep` with it.
  `test_a_comment_never_extends_past_its_own_close` pins that.

`tests/unit/test_prompt_comments.py` asserts that no comment text reaches a
classification request with the commented shipped defaults, through the reader and
with the configuration handed over directly.

## Configuration records

Configuration is stored in DynamoDB with two record types:
- **Default** — built-in pattern configurations (from `config_library/` at deploy time).
- **Custom** — user-provided overrides, merged over the defaults.

The same Default/Custom pattern is used for auxiliary records:
- **`DefaultPricing` / `CustomPricing`** (`PricingConfig`) — service pricing for
  cost estimation, read through `get_merged_pricing`. Custom is laid over
  Default **per model and per unit** (`merge_utils.overlay_pricing_rows`): a
  Custom unit replaces the Default unit of the same name on the entry of the same
  name, a unit or entry Default lacks is added, and a Default entry or unit Custom
  does not mention is kept. A name repeated in Custom is applied in order, so the
  last occurrence wins for each unit it names. The cost readers
  (`reporting.pricing.build_pricing_map`, the control-plane rollup and the web
  UI's `toPricingLookup`) read a name the merged table repeats the same way:
  the entries' units are combined and the last row wins for a unit more than
  one of them lists. The Pricing page saves
  the full table, so a stack that has saved it gets prices for models a later
  release adds, keeps its saved rate for every unit the table held (including ones
  it never edited), and cannot delete a Default row: Custom records no deletions.
  Only the reader merges; the stored records keep their shape, so an earlier
  release reading the same Custom record replaces Default's list with it as it
  always did. `delete_custom_pricing` (the page's **Restore default (All)**)
  returns to Default. `tests/unit/config/test_pricing_row_merge.py` pins this
  against the shipped `config_library/pricing.yaml`.
- **`DefaultModelConfigLimits` / `CustomModelConfigLimits`**
  (`ModelConfigLimitsConfig`) — the ordered, first-match-wins list of per-model
  token limits, seeded from `config_library/model_config_limits.yaml`. Because
  entry **order is semantic**, Custom stores a **full replacement list** rather
  than a delta: `get_merged_model_config_limits()` returns Custom if present,
  else Default. Consumed at runtime by
  `bedrock.model_utils.get_model_max_output_tokens()` (60s cache; falls back to
  the on-disk `config_library/` YAML when no table is configured).

## Configuration Profiles and revisions

A **Configuration Profile** is the named entity users manage (`default`,
`Production`, `lending`) — the RBAC object, the document-visibility partition, and
the activation target. A **revision** is an immutable numbered snapshot of one
profile's configuration, cut by `save_configuration()` on every save. The user-facing
guide is [docs/configuration-profiles.md](../../../../docs/configuration-profiles.md).

The invariant: **revisions are content, profiles are access-control objects.** Scope
(`allowedConfigVersions`) is checked at the profile; nothing checks a revision.

| Item | Key | Holds |
|---|---|---|
| Profile head | `Config#<profile>` | The working configuration (gzip Binary), plus `LatestRevision` / `PublishedRevision` |
| Revision index | `ConfigRevIndex#<profile>` | One small entry per retained revision (number, timestamps, author, label, notes, size, class fingerprint, pinned) |
| Revision body | `s3://<ConfigurationBucket>/config_revisions/<profile>/<nnnnnn>.json.gz` | The full configuration that revision recorded |
| Active pointer | `Config#__active` | The active profile name (`__active` is a reserved profile name) |

Four decisions worth knowing before changing this code:

- **Bodies are in S3, not DynamoDB.** `ConfigurationTable` is HASH-only, so listing
  profiles requires a `Scan`, and DynamoDB bills a scan on **full item size
  regardless of `ProjectionExpression`**. Storing revision bodies in the table would
  make the profile list — which the UI loads constantly — more expensive with every
  save.
- **Metadata is one index item per profile.** Listing history is a single `get_item`,
  not a scan. Appends use DynamoDB's native `list_append` (which cannot lose a
  concurrent append); the rare read-modify-write paths (label, delete, prune) are
  guarded by an `IndexSeq` counter with one retry. `update_entry` takes an optional
  `guard` that sees the entry as stored inside that guarded write and may raise to
  refuse it: `label_revision(..., may_replace_label=False)` uses it so a caller who
  is not an Admin may label an unlabelled revision but not clear or replace an
  existing label (`label_change_refusal`), since a labelled revision is exempt from
  pruning and deleting a revision is Admin-only. It raises `PermissionError`.
- **`ConfigRevIndex#` deliberately does not match `begins_with(Configuration,
  "Config#")`.** That filter lists profiles and feeds the scope-filtered dropdowns; a
  revision leaking into it would look like a profile with no configuration.
  `list_config_versions()` additionally skips reserved names.
- **Recording the revision is part of the save for a profile that has history.**
  New documents are pinned to `PublishedRevision`, so a save that records no
  revision would change what the configuration editor shows and not what
  processing runs. For a profile that already has a published revision,
  `save_configuration` therefore raises `RevisionNotRecordedError` (from
  `idp_common.config.revisions`) instead: before writing anything when the process
  has no `CONFIGURATION_BUCKET`, and after putting the previous head back when the
  revision could not be written or published. The restore keeps the head's current
  counters, so a revision number a failed attempt allocated is not handed out
  twice. History stays append-only. A revision whose entry the failed save
  wrote keeps it, with notes beginning `Save failed; not published` that say
  whether the profile was restored to its published revision or could not be.
  The store attaches the allocated number to the exception (`allocated_revision`)
  so this also works for a failure inside the cut. A body whose index entry could
  not be written is deleted only when the index confirms the entry is absent: a
  timeout can arrive after the append landed, and an unreadable index leaves the
  body in place. For a profile with no history yet, documents run the head, and history
  stays best-effort there: a save succeeds without a revision and logs a WARNING.
  `ConfigRevisionStore.enabled` is False when no `CONFIGURATION_BUCKET` is
  configured, so older deployments and unit tests keep working.
- **Every deployed Lambda that saves a profile has the bucket.** That means
  `CONFIGURATION_BUCKET` plus `s3:GetObject`/`PutObject`/`DeleteObject` on
  `config_revisions/*` and `s3:ListBucket` limited to that prefix. The set is
  derived from source and enforced by
  `scripts/tests/test_config_profile_writer_wiring.py`, so a new writer is held to
  it without being listed. That gate reads deployed Lambdas only: a local process
  (the CLI, the SDK, a notebook) is outside it. The SDK and CLI resolve both the
  table and the bucket from the stack (`ConfigOperation._configure_config_env`);
  code that builds a `ConfigurationManager` itself must set
  `CONFIGURATION_BUCKET` as well as `CONFIGURATION_TABLE_NAME`, or a save to a
  profile with history raises `RevisionNotRecordedError`.
- **Resolving against `default` is recorded as a revision, by the deployment.**
  `get_merged_configuration` resolves every profile against `default`, the head
  and a pinned revision alike (`_resolve_against_default`, #1955). A revision's
  stored body does not carry the values that fills in, so for a profile with
  revision history the body Revision History shows differs from what documents
  run whenever `default` fills something in (#1782). For such a profile a read
  applies the resolution in memory and writes nothing, because whether its
  process may write revisions depends on IAM grants the code cannot see.
  `record_resolution_against_default(profile)` saves the resolution as a revision
  (`created_by="system"`, notes `RESOLVED_AGAINST_DEFAULT_NOTES`) and publishes
  it, and its one caller is the stack-deployment custom resource
  (`update_configuration`'s `resolve_user_profiles_against_default`), which runs
  it for every custom profile with history after saving `default`. A profile with
  no history is still written back on read, without a revision.
- **`head_matches_published(profile)`** says whether the head is the revision new
  documents run: True, False when the head was changed without a revision (with
  the same proof a pinned read uses, `_head_is_revision`), or None when there is
  nothing to compare. `listConfigProfileRevisions` returns it as
  `profileMatchesPublished`, and the web UI warns on False in the editor, the
  revision history and the revision picker.

`_record_revisions()` skips the cut entirely when the saved configuration equals
the published revision's. Every deployment re-saves `default` and each managed
profile, so without that check a few no-op upgrades would evict a user's real
history from the retention window.

The baseline is the published revision's stored body validated on its own
(`_published_configuration()`), not the head the save replaces, and
`save_configuration()` uses the same comparison to decide whether a save must
record a revision or raise `RevisionNotRecordedError`. The head is the baseline
only when that body cannot be read: history is disabled, the body has expired (the
head then stands in for it only if it is that revision anyway), or the read failed.
The two can differ because a release can change what a stored head reads as. The
head leaves out an empty value while empty is its default
(`_omit_rollback_hostile_defaults`) and a revision body holds it as `null`, so after
a release makes the default a value the head reads that value and the revision
documents run reads empty. Compared with the head, the deployment's re-save of such
a profile would change nothing, rewrite the head, record no revision and leave
`head_matches_published()` False; `record_resolution_against_default()` for a custom
profile would do the same, and every later deployment would then decline to record
it. Compared with the revision, each records one. A setting a release adds reads as
its default on both sides, so it records nothing. Nor does a number in a class that
the head stores and reads back as a string, which with the head as the baseline
would make some shipped presets record an identical revision on every deployment.

Retention keeps the last `CONFIG_REVISION_CAP` (default 20) revisions per profile,
plus the published revision and anything labeled or pinned by a test run. A
count-based cap cannot be expressed as an S3 lifecycle rule, which is why pruning
runs in `ConfigRevisionStore.prune()` on write.

Those exemptions are from pruning only. The Configuration bucket's one lifecycle
rule, `DeleteAfterNDays` in `template.yaml`, has no filter, so it expires every
revision body `DataRetentionInDays` after it was written, labeled and pinned ones
included, and only the published revision can still be read after that, through
the rebuild below. Every other revision stays subject to that expiry by design: a
lifecycle filter can select a prefix but cannot exclude one, and the bucket also
holds `config_library/` and `samples/` under the same rule, so sparing
`config_revisions/` would mean replacing that rule with one per prefix that should
still expire.

`restore_revision()` is forward-only: it saves the chosen revision as a *new*
revision rather than rewinding the counter, so history is never rewritten. It
returns the number of the revision it cut, or the published one when the restored
configuration is what the profile already runs.

`delete_revision()` refuses the published revision and any revision a
configuration prefix mapping pins (`ValueError`, naming the prefixes), and reads
the mapping list fail-closed: a mapping left pinning a deleted revision would fail
every document arriving under its prefix.

### Profile writes are conditional on what was read

Every profile save is a read-modify-write of the whole head item, so every head
write is conditional (`_head_put_condition`) on the attributes it copies from the
head it replaces: `UpdatedAt`, `IsActive`, the revision counters and the BDA link.
A put whose copy has gone stale fails and is retried with the newer values, so a
concurrent revision cut's `LatestRevision` increment is never rolled back (which
would hand the same revision number out twice), and an activation or a BDA link
made meanwhile is kept.

On top of that, `save_configuration(..., expected_head=token)` refuses the write
with `ConfigurationConflictError` when the profile changed after the caller's
`read_profile_token(profile)`. Read the token *before* the configuration the write
is computed from. `handle_update_custom_configuration()` and `restore_revision()`
do this themselves and, on a conflict, run again against the newer configuration,
so the change is re-applied to it and the `write_guard` judges the configuration
actually replaced; after a bounded number of attempts the error propagates. The
discovery merges (`ClassesDiscovery._merge_and_save_class`,
`RulesDiscovery._save_rules_to_config`) and the discovery Replace clear do the
same. The two discovery merges also hold the profile's discovery save lease
(`idp_common.discovery.save_lease`), so concurrent discovery jobs save one at a
time; the conditional write remains for the writers that do not take the lease.
On a conflict they wait `sleep_before_conflict_retry(attempt)` between attempts (full-jitter
exponential backoff, capped per wait) and give up after `DISCOVERY_SAVE_ATTEMPTS`,
failing the job with the conflict. `save_raw_configuration()` accepts `expected_head` and `created_by` for such
callers. A writer that passes no token keeps last-writer-wins on the body, though
not on the copied attributes.

`profile_write_refusal(profile, creator_scope=NO_CREATE)` answers why a caller who
is not an Admin may not write a profile, or `None`, and `profile_write_check()`
returns the same decision with whether the profile existed (a `ProfileWriteCheck`).
`default` and a stack-managed profile are Admin-only. A profile with no head is
created by the write, and `creator_scope` is the caller's resolved
`allowedConfigVersions` on a route that may create one: `None` or empty
(unrestricted) may create any new name, a list only a name one of its **pattern**
entries matches, and the default `NO_CREATE` nothing. `default` and
`STACK_MANAGED_PROFILE_NAMES` (`config.constants`, one name per directory of
`config_library/managed_config`, pinned to it by a test) are Admin-only to create
whatever the scope. `profile_create_refusal(profile, creator_scope)` is that half on
its own. The UI API resolvers call these on every route that writes a profile; the
manager itself does not, because IAM callers (the CLI, the SDK, the stack's custom
resource) are not role-checked. The rule itself is
`admin_only_write_reason(profile, exists=..., managed=..., creator_scope=...)`, and
`list_config_versions()` reports it for each listed profile as `adminOnlyWrite`,
which the web UI's Discovery profile pickers read to offer a non-Admin only the
profiles they may write.

`config.profile_writer` carries that rule to work that writes a profile after the
request has returned. `writer_decision(admin=..., scope=...)` builds the `writer` a
Test Set Generator job carries (`{"admin": bool, "scope": list | None}`, the scope as
resolved, the strict-isolation sentinel included), `parse_writer()` reads it back and
raises `ProfileWriteRefused` for one of any other shape, `write_refusal(profile,
writer, config_manager=...)` applies both halves for a non-Admin (`profile_write_check`,
then `config_scope.scope_allows` for a profile that exists), and `read_refusal(profile,
writer)` the scope half for a profile a class is read from. A `writer` of `None` (a job
from before the attribute existed) and an Admin are not checked.

`revision_run_refusal(profile, revision)` applies the same rule to choosing which
revision a document runs: `None` when no revision is named, when it is the profile's
published revision, or when `profile_write_refusal(profile)` is `None` (the caller
could restore that revision anyway), and otherwise a refusal, so another revision of
`default` or a stack-managed profile is Admin-only. The upload and reprocess
resolvers call it for a caller who is not an Admin.

`handle_update_custom_configuration()` holds a write to the state the check found:
`must_exist=True` refuses a save to a profile with no head, and `must_be_new=True` a
save to one that has a head, so a profile created or deleted between the check and
the write is not overwritten or recreated. For a Save as with `copyOf`, the write
guard compares the copy with the source profile rather than with `default`, so a
copy keeps the source's routing rules; the caller must have checked that the source
is within the caller's scope, since the manager reads it unchecked.

### Whether a profile is stack-managed

`IDPConfig.managed` is stored as the profile head's `Managed` attribute, not in the
compressed body. The profile listing (`list_config_versions()`) reads the attribute
and parses it as the validated read does; for a head without the attribute it reads
the head in full, so its `managed` agrees with `profile_write_refusal()`.
`get_raw_configuration()` drops every head attribute, so a caller that
reads a profile raw and saves it back passes a body with no `managed` at all. The
rules that keep that from changing the flag:

- **`save_configuration()` never clears it.** When the profile it replaces is stored
  as managed, the saved configuration is managed, whatever the body says, `managed:
  false` included and from the stack's own saves too. "Stored as managed" is what
  the validated read says (`ConfigurationRecord.from_dynamodb_item`): the attribute,
  else a body key an older writer left, so such a head gains the attribute on its
  next save. The revision that save cuts records the profile as managed as well.
- **A save can set it.** The stack's managed presets carry `managed: true`, which is
  how a profile becomes managed, including one that already existed under that name.
  So does `restore_revision()` of a revision cut while the profile was managed, since
  the revision body records the flag. A new profile name has no stored head, so it
  takes the body's value.
- **`handle_update_custom_configuration()` drops `managed` from its input.** It is the
  editor, SDK and CLI write path, and none of them decides whether a profile is
  managed; honoured, a Save as carrying `managed: true` would make the copy
  stack-managed and undeletable in the web UI.
- **The configuration custom resource's direct writer**
  (`save_configuration_bypass_manager()`, used on the update that migrates a legacy
  table) stores the flag the same way: on the attribute, and kept when already set,
  with a string-valued stored flag read as the validated read reads it.

So the only ways a profile stops being managed are deleting it (`idp-cli
config-delete` allows that; the web UI does not) or writing its head directly.

### Reading a pinned revision

`get_config(version=…, revision=…)` (→ `ConfigurationManager.get_merged_configuration`)
loads a specific revision's stored body instead of the profile head. Every pipeline
Lambda passes `document.config_revision`, which the queue processor pins at queue
time, so a save made mid-flight cannot change the configuration under an in-flight
document. `get_config(..., overrides=…)` then applies a run's overrides to what
loaded (see [Run overrides](#run-overrides--run_overridespy)).

Three deliberate choices:

- **A pinned revision is resolved against `default` exactly as the head is.**
  `_load_revision_config()` and the head path both call
  `_resolve_against_default()`: start from the current `default` profile and let
  every key the stored configuration holds override it. A key it holds wins even
  when empty, so a revision that stored `max_tokens: null` (one saved before the
  10000-token defaults that left the cap empty) keeps requesting the model's maximum, on the
  pinned read and on the head alike; a key it lacks, typically one a later release
  added, takes `default`'s value — including the stack Region's model id that the
  deployment stored in `default` for an absent model key — rather than the
  model's own default. The same guards apply: `default` unreadable, or a merge
  that fails a cross-field validator, returns the revision validated on its own.
  Nothing is written, and `get_revision()` still returns the body as stored.
  `restore_revision()` saves the resolved form, so the restored head runs what a
  document pinned to that revision runs. A setting a revision lacks therefore
  follows later changes to `default`; one it holds never does.
- **A missing pinned revision raises.** It does *not* fall back to the head: a run
  that silently used the wrong configuration looks successful, and its numbers then
  enter a comparison. The one exception is below.
- **A revision is returned in the current config format.** A revision cut before a
  format change was stored in the shape of the release that cut it, so
  `_read_revision_body()` converts it on the way out, through the same
  `migrate_config()` chain every other read of a stored configuration uses. Both of
  its sources are converted — the stored body and, below, the rebuild from the head
  — so one revision number does not change shape when its stored body expires. The
  conversion is **in memory only; the stored body is never rewritten**, because a
  revision is an immutable record of the configuration that actually ran. Callers
  that construct an `IDPConfig` from the result (`_load_revision_config()`,
  `restore_revision()`) convert again before resolving it against `default`, which
  is a no-op: the chain is idempotent. What depends on this is shape agreement between the surfaces
  that serve one revision — `get_revision()` behind `idp-cli config-download
  --config-revision`, the Revision History and Compare views, and a pinned run.
- **No "published revision" branch on the unpinned path.** The head always holds
  the published revision's content, and reading the head is one `get_item` against
  an S3 GET, so an unpinned read stays on the head.

**The published revision survives its body expiring.** Revision bodies live in the
Configuration bucket, whose lifecycle rule expires every object after
`DataRetentionInDays`, while every new document is pinned to the profile's
`PublishedRevision`. `_read_revision_body()` (behind `get_revision()`,
`restore_revision()` and every pinned read) therefore rebuilds a missing body from
the head. It does so only when all of these hold:

- the requested revision equals both `PublishedRevision` and `LatestRevision`;
- its index entry still exists;
- the head is proven to hold it, by either:
  - its `storedHash` matching the head now. Every revision a save publishes
    records one: a hash of its configuration as the head stores it, excluding
    metadata. Metadata includes the `Managed` attribute, which is read back into
    the configuration as `managed`, so a head that differs from the revision only
    in whether it is stack-managed still passes, and the configuration served
    carries the head's flag: the flag says who maintains the profile, not how it
    processes documents. For a revision cut from what the save wrote, that is the hash
    `_write_record()` returns; for the pre-history backfill an unchanged first
    save publishes, it is derived from the backfill's own body (below); or
  - for revisions cut before `storedHash` existed, the head's `UpdatedAt` being no
    later than the revision's `createdAt`.

Every other missing body still raises.

`storedHash` is read with `ConfigRevisionStore.get_entry()`, which returns an index
entry as stored. `list()`, which is what the revision-list API returns, leaves it
out.

The fingerprints are not used as the proof. They cover only `classes` and the
confidence settings, and they cannot match a head at all when its classes carry
numbers, because `_stringify_values` stores those numbers as strings and they come
back as strings.

An unchanged save cuts no revision but rewrites the head. Stack deployments do this
to `default` and managed profiles, so an unchanged save refreshes the published
entry's `storedHash` (`_refresh_published_stored_hash()`). The exception is the
update that migrates a stack from the legacy configuration format: the
configuration custom resource then writes those heads directly
(`save_configuration_bypass_manager()`), so that update cuts no revision and
refreshes no hash. The refresh is computed
from the revision's **own body**. Once that body has expired, it is computed from
the configuration of the head the save **replaced**, which `save_configuration()`
keeps from the read it already makes, and only when that head passes the proof
above: published and latest, and `_head_is_revision()`. It is never computed from
the head the save wrote. A head changed by a writer that cut no revision is
therefore never recorded as the published revision; for example, a Lambda without
`CONFIGURATION_BUCKET`, where history is disabled. Nor is the head an unchanged
save wrote when it stores something the replaced head did not: `True == 1`, so
replacing a `true` with `1` wherever the configuration model leaves a value
untyped, as it does inside a class, counts as unchanged, yet the head then stores
`"1"` where the revision held `true`. The reverse is a change, because a stored
number reads back as a string and `"1" != True`.

The first save after upgrading into revision history follows the same rule. It
cuts the configuration it replaces as a pre-history backfill, and when it changes
nothing it publishes that backfill instead of cutting a second revision. The
backfill's `storedHash` is derived from the backfill's own body
(`_stored_hash_of_body()`), not taken from the head the save wrote. Where that save
stored the configuration differently, a pinned read of the backfill therefore
raises once its body expires, instead of being served from the head.

So once a body has expired, an unchanged save keeps the revision servable when the
head it replaces was proven and the head it writes is exactly how the current code
stores that head's configuration. An upgrade to a release that stores the same
configuration differently meets that condition; a save that swaps `True` for `1` as
above does not. Where the replaced head was not proven, the save proves nothing. A
revision cut before `storedHash` existed is the case to know. Until a save records
its hash, the legacy rule is its only proof, and that proof is gone the first time
anything rewrites the head. Earlier releases rewrote the head on every unchanged
save and recorded nothing, so once the body of a revision whose head they rewrote
has expired, nothing can prove it unless a refresh recorded its hash while the body
still existed. A pinned read of it raises, as does a pinned read of a revision
whose head a writer changed without cutting one.

The profile then recovers only when a save that changes the configuration cuts a
new revision. The error a pinned read raises ends with `EXPIRED_REVISION_REMEDY`,
which says so and covers `default` and stack-managed profiles too, since the editor
cannot save either: `default` can still be changed with Save as default or
`idp-cli config-upload`, and a stack-managed profile gets a new revision from a
stack update that changes it, with an editable copy to process its documents under
until then. The test runner's refusal at submit carries the same remedy, followed
by an instruction to resubmit the run pinned to the new revision once one exists.

The legacy rule can also accept a head it should not, for one kind of revision. It
accepts the head the revision's own save wrote, and a pre-history backfill that an
earlier release published on an unchanged save is the one revision whose own save
can have written a different configuration, as with the `True` and `1` above. Any
save while the backfill's body still exists closes this: one that changes the
configuration cuts a new revision, and an unchanged one records the backfill's own
hash, so that head is refused once the body expires. Once the body has expired with
neither, nothing can tell the head from the backfill, and a pinned read of the
backfill is served from the head.

The rebuild writes nothing back. Pipeline roles can only read `config_revisions/`,
so each pinned read of an expired published body is rebuilt again and logged at
WARNING.

`resolve_published_revision(profile)` returns the revision a new document should be
pinned to, or None when the profile has no history (an older deployment, or one
untouched since the upgrade) — in which case consumers fall back to the head, which
is the pre-revision behavior.

`confidence_fingerprint()` hashes only the configuration that determines what a
confidence number *means* (extraction model/sampling, assessment). It is recorded on
every revision, and Test Studio's confidence curves are keyed by it (#698): the test
runner recomputes it from the configuration body it captures for a run and stamps
it on the run item, so the curve key never depends on the value stored in the
revision index.

Both fingerprints normalize numerics (`_canonical_numbers`) before hashing, because
a configuration arrives here by two routes that disagree about numeric type: from a
save it is JSON (`float`), read back from DynamoDB it is `Decimal`, and `json.dumps`
falls back to `default=str` for `Decimal`. Without normalization `temperature: 0.0`
hashed three different ways — as `0.0`, as `"0.0"`, and as `"0"` when DynamoDB
returned an unscaled zero — giving one configuration several fingerprints, which is
precisely what a fingerprint exists to rule out. `bool` is special-cased because it
is an `int` subclass and `enabled: true` must not collapse into `enabled: 1`.

Fingerprints recorded by revisions cut before this normalization landed may differ
from the value the same configuration hashes to now. The curve keys are unaffected
(they are recomputed from the captured body, never read from the index), but
anything that compares *stored* index fingerprints must treat a mismatch on a
pre-normalization revision as "unknown" rather than "changed".

## Value protection — the `value_protection` section

`ValueProtectionConfig` (`models.py`) names the provider that restores protected values
for review. A profile whose documents hold tokens in place of values (the PII
Anonymization extension's tokenize-and-restore mode) sets it:

```yaml
value_protection:
  enabled: true
  arn: <provider Lambda ARN, tagged idp:feature-id>
  featureId: pii-anonymizer
```

`enabled: true` without an `arn` is refused. The section is declared on `IDPConfig` for
the same reason as the flat hook sections: `IDPConfig` ignores undeclared keys, so an
undeclared block would be dropped on every save. Nothing in the pipeline reads it; the
value-protection resolver (`nested/api-resolvers/src/lambda/value_protection_resolver/`)
reads it from the document's profile before invoking the provider for the review
screen's real-values view, after checking the caller's role, the `PiiRevealer` group and
the document's scope.

## Review routing — the `routing` section

`IDPConfig.routing` (`routing_models.RoutingConfig`) holds a profile's routing
tables, up to `MAX_TABLES` (20) with unique ids. The table at the Review Routing step
(`stage: after_policy_rule_validation`) holds the routing rules that step evaluates
after policy rule validation to decide whether a document is held in a review queue
or runs again under another profile. A table at a hook stage (`HOOK_STAGES`:
`post_ocr`, `post_classification`, `post_extraction`, `post_rule_validation`) runs
earlier, and runs the document again or does nothing; `HOOK_POINT_OF_STAGE` names
the hook point of a hook stage. `tables_at(routing, stage)` lists the enabled tables of a
stage in the section's order. The user-facing
description is
[docs/review-routing.md](../../../../docs/review-routing.md); the evaluation is in
[`review_queues`](../review_queues/README.md#routing-both-processing-modes) and
[`decision_tables`](../decision_tables/README.md).

**The shape.** A `RoutingTable` has an `id`, a `label`, `enabled` (default true),
a `stage`, an `order` (default `DEFAULT_TABLE_ORDER`, 100: its place among the
Lambda hooks of its point) and ordered `RoutingRule`s and a
`RoutingDefaultOutcome`. A dump leaves out `label`, `enabled` and `order` at their
defaults, so a table that does not use them is stored as before. A routing rule has `id`, `label`, `enabled`, `conditions`
(`RoutingCondition`: `input`, `path`, `aggregate`, `test`), `actions` and `reason`.
The default outcome has `actions` and `reason`.

- `actions` is a list of `RoutingAction` (`type`, `queue`, `start_at`, `profile`,
  `overrides`). `ACTION_REVIEW_QUEUE` (`"review_queue"`) sends the document to the
  review queue that `queue` names. `ACTION_RUN_FROM` (`"run_from"`) ends the run and
  runs the document again from `start_at` (one of `RUN_FROM_STARTS`:
  `classification`, `extraction`, `assessment`, `policy_rule_validation`), under the
  profile `profile`, with `overrides` (settings changed for that run, by dotted
  key; see [Run overrides](#run-overrides--run_overridespy)), or both.
  `ACTION_OVERRIDE` (`"override"`), at a hook stage only, changes settings of the
  steps still to run in this run, by the same dotted keys in `overrides`. An empty
  list means the document is not reviewed. A dump
  leaves out the fields an action's type does not use, so a `review_queue` action
  is stored as `{type, queue}`.
- `run_from_of(actions)` is the first `run_from` action, and `override_of(actions)`
  the first `override` action; `None` when there is none.
- `review_queue_of(actions)` is the one reader of "which queue": the queue of the
  first `review_queue` action, `""` when there is none. `queue_actions(queue)` is
  its inverse, `[RoutingAction(queue=queue)]` for a queue id and `[]` for `""`. The
  DMN mapping (and through it the routing step) and `routing_references` use them,
  so nothing else reads the list itself.
- `reason` is what the reviewer reads. See
  [The reason](#the-reason--routing_reasonpy).

**The models carry no validation of their own beyond types.** `RoutingConfig` has
one validator, which reads `max_consecutive_placements` as a whole number and clamps
it to 1–10. `stage`, `hit_policy`, `engine`, `aggregate` and the action `type` are
plain strings, not `Literal` types, so a revision written by newer code still loads.
Everything else (limits, input names, tests, paths, actions, reasons, queues) is
checked at the write boundary, not in the model, for the reason the gating-hook
check gives: a revision a document is pinned to must always load, even when a queue
it names has since been deleted or a field has left a class schema.

**Defaults.** A configuration with no `routing` section gets one table,
`review-routing`, holding the built-in routing rules (`builtin_rules()`), in this
order: `builtin-extraction-failed`, `builtin-confidence-alerts` and
`builtin-missing-required`. Each has the Default queue as its one action and a
reason (`BUILTIN_EXTRACTION_FAILED_REASON`, `BUILTIN_CONFIDENCE_REASON`,
`BUILTIN_MISSING_REQUIRED_REASON`), and the default outcome has no action and no
reason. The failed extraction comes first: such a section has no fields, so its
required fields are missing too, and the first routing rule that matches gives the
reviewer the reason. The same values, the reasons included, are in
`system_defaults/base-routing.yaml`; the gate described under
[`system_defaults/` and the models must describe the same settings](#system_defaults-and-the-models-must-describe-the-same-settings)
compares the section whole. At run time a configuration with no table at the Review
Routing step is evaluated with the built-in one (`routing_step.routing_table`), and
one whose tables there are off is not evaluated.

**Validation at the write boundary.** `ConfigurationManager._validate_routing` runs
from every save path of `handle_update_custom_configuration`, and only when the
write itself carries `routing`. A save that does not mention the section is not
refused over a stored table that went stale, so an Author can still save the rest of
a profile after a queue was deleted. Reset-to-default and `restore_revision` do not
run it: both copy something that was valid when it was saved. It does two things,
in this order:

1. `refuse_single_outcome_shape(delta["routing"])`, on the section **as the write
   carries it**. A routing rule that holds an `outcome` key, and a `default_outcome`
   that holds `kind` or `queue`, are refused with the form to write instead. The
   check has to read the raw section: the models drop a key they do not define, so
   by the time the configuration is an `IDPConfig` such a routing rule has no
   action and would be saved as "not reviewed" without a word.
2. `routing_validation.validate_routing(config, queue_lookup=…)`, on the
   configuration about to be saved. It checks, in order:
   1. the limits (up to 20 tables with unique ids; routing rules per table;
      conditions per routing rule; the id pattern; the byte sizes of the table
      label, rule label, path, test and the serialised section);
   2. `stage` (one of `STAGES`), that the profile's processing mode reaches it
      (`hook_point_reachability`: Blueprint mode reaches `post_rule_validation`
      and the Review Routing step), `hit_policy` (`FIRST`) and that `engine` is
      registered in `decision_tables.ENGINES`; and that at most one enabled table
      is at the Review Routing step;
   3. the actions of the default outcome and of every routing rule: each action's
      `type` is `review_queue`, `run_from` or `override`, and an outcome holds at
      most one action. A `review_queue` action names a queue whose id has the queue-id form
      and no `run_from` field. A `run_from` action names no queue; a profile,
      overrides or both; a `profile` in the configuration API's name form that is
      not the profile being saved (`profile=`); a `start_at` in `RUN_FROM_STARTS`
      that is not the beginning in this profile's mode (Blueprint mode starts again
      at `policy_rule_validation` only); and overrides that
      `run_overrides.override_problem` accepts for that start, with the
      `model_choices` lookup when one is given. Its `start_at` must have its inputs
      by the table's stage (`run_from_starts(stage)`: `classification` after OCR,
      `extraction` too after classification). At a hook stage no action is
      `review_queue`, and at the Review Routing step none is `override`. An
      `override` action names no queue, start step or profile, and at least one
      setting, which `run_overrides.override_problem` accepts from
      `override_start(stage)`, the first step still to run after the stage
      (`classification` after OCR, `extraction` after classification,
      `policy_rule_validation` after the section map, `summarization` after
      policy rule validation), with `stage=` so a setting of a step that has run
      is refused as one;
   4. the reason of the default outcome and of every routing rule (below);
   5. each condition: the input is in the catalogue, its table's stage is one of
      the input's `stages` (the message names the input and the stage), it has a
      path exactly where the catalogue needs one, the aggregate fits the input, and
      the test parses (`decision_tables.sfeel`) with literals that fit the input's
      type;
   6. a `field_value` path exists in the class schema it names (or in at least one
      class when it names none), a policy rule id or policy type exists in the
      Policy Schema, and a `class_present` class is a class of the profile, compared
      without regard to case;
   7. with a `queue_lookup`, every queue an action names exists and is a production
      queue. A disabled queue is accepted; the routing step falls back to the
      Default queue. The configuration resolver passes a lookup, and so does an SDK
      or CLI upload to a stack that has a review table. Without one, queue ids are
      checked for their form only;
   8. with a `profile_lookup` (`ProfileLookup`, returning a `ProfileInfo`), the
      profile a `run_from` action names is one the saving caller can use, runs in
      the same processing mode as this profile when that can be read, and runs no
      preprocessing hook. Both modes are decided as a run decides them
      (`run_plan.mode.runs_in_blueprint_mode`): `use_aws_blueprints` with a
      blueprint project linked is Blueprint mode, and without a project it is
      Pipeline mode. `ProfileInfo.project_linked` says whether a project is linked,
      and this profile's own mode is read from it too, so the start step is
      checked in the mode its documents run in.
      `ConfigurationManager.routing_profile_lookup(allowed)`
      builds it from the profile head, inside the caller's configuration scope:
      `handle_update_custom_configuration` passes it, with the
      `routing_allowed_profiles` the configuration resolver gives (the caller's
      `allowedConfigVersions`), so a scoped caller cannot name a profile outside
      the scope for a run that has no caller. Each profile is looked up once per
      save;
   9. with `model_choices` (`ModelChoices`), an override's model is one the stack
      offers for that setting. `ConfigurationManager.routing_model_choices()`
      reads the `enum` of the setting from the stack's `Schema` record, once per
      save and only when an override names a model. Without it, or for a setting
      the schema lists no models for, the model id is checked for its form and
      refused when it reached end of life.

It raises `ConfigurationValidationError` naming the table, the routing rule, and the
input, the action or the reason placeholder. A refusal of a condition's test also sets
`exc.column`, the 1-based position in the test where parsing stopped (`None` when the
problem has no position).

**Checking one condition.** `check_routing_condition(config, condition, *, table_id,
rule_id, stage=after_policy_rule_validation)` runs the checks `validate_routing` runs on each condition (the path and
test sizes, then the input, path, aggregate, test and literal checks) and raises the same error with the same message;
`validate_routing` calls it for every condition, so the two cannot drift. It reads
only `config.classes` and `config.policy_classes`, so a caller may pass unsaved
ones. The configuration resolver's `validateRoutingCondition` (Admin) answers the
routing editor's **Validate** with it, as `{valid, message, column}`.

The web UI's Routing Rules tab reads
the same limits and input catalogue from a generated file
(`scripts/generate_run_step_catalog.py` writes `routing-inputs.json`), so the form
and the server agree.

**The input catalogue.** `ROUTING_INPUTS` is a tuple of `RoutingInput` (`name`,
`label`, `type`, `needs_path`, `is_list`, `path_kind`, `path_optional`, `choices`,
`stages`). `stages` are the stages the input has a value at: the classes from
`post_classification` on (`FROM_CLASSIFICATION`), the section inputs and `reviewed`
from `post_extraction` on (`FROM_EXTRACTION`), the policy verdicts from
`post_rule_validation` on, `review_result` and `review_reason` at the Review Routing
step only, and `page_count`, `processing_mode` and `route_missing_required_fields`
at any stage. The stage names are written out as literals, which the catalogue
generator reads, and a test holds them equal to `routing_models.STAGES`.
`inputs_at(stage)` lists the inputs of a stage. `HOOK_ROUTING_INPUTS` holds
`hook_result` (`TYPE_SCALAR`, `PATH_HOOK_RESULT`, hook stages only): a value an
earlier hook returned, read by the path `<featureId>.<key>`
(`HOOK_RESULT_PATH_PATTERN`), with text over `MAX_HOOK_RESULT_BYTES` reading as no
value. It is kept out of the generated catalogue until the rule editor offers it.
`path_kind` says what a path names: a field (`PATH_FIELD`), a policy rule id
(`PATH_POLICY_RULE`), a policy type (`PATH_POLICY_TYPE`) or a class (`PATH_CLASS`).
`choices` are the values a guided control offers for an input with a fixed set of
them: `VERDICT_CHOICES` for `policy_rule_verdict` (the verdicts of
`rule_validation.orchestrator.VERDICTS`, restated because importing
`rule_validation` loads the solver), `MODE_CHOICES` for `processing_mode`, and
`REVIEW_RESULT_CHOICES` (`accepted`, `rerouted`) for `review_result`, kept equal
to those `review_queues.statuses.ReviewResult` values by a test. `review_result`
and `review_reason` (a free string: a reason key from the queue's lists) have a
value only on the finalize run of a review whose latest result is accepted or
rerouted; a rejected or skipped review returns before the table is read.
`policy_input(name)` is true for an input that reads a result of policy rule
validation. `class_present` (`PATH_CLASS`, boolean) is true when a processed
section has the class its path names; it is the condition for a package that lacks
a document it should contain.

### Run overrides — `run_overrides.py`

A `run_from` action's `overrides` change settings for the run it asks for, and for
no other run. An `override` action's change them for the steps still to run in
this run: the routing step merges them over the document's `config_overrides`.
`OVERRIDE_KEYS` is the allowlist, in pipeline order, as
`OverrideKey(key, step, kind)` entries:

| Keys | Step | Kind |
|---|---|---|
| `classification.combined.llm.{model,temperature,top_p,top_k,max_tokens}` | `classification` | model, number, count |
| `extraction.{model,temperature,top_p,top_k}` | `extraction` | model, number |
| `extraction.confidence.{model,temperature,top_p,top_k}` | `assessment` | model, number |
| `summarization.{model,temperature,top_p,top_k,max_tokens}` | `summarization` | model, number, count |
| `summarization.enabled` | `summarization` | flag |

The keys are the field paths of `models.py`, and a test walks them through the
models. Extraction has no `max_tokens` field, as it asks for the model's maximum.
Assessment has no `enabled` field: `extraction.confidence.mode` switches it off.

- `override_problem(overrides, start_at, *, model_choices=None, stage=None)` is why
  the overrides cannot apply to a run from `start_at`, or `""`. With `stage`, for
  an `override` action, `start_at` is the first step still to run there, and a key
  of an earlier step is refused as a step that has run by `stage`. In order: a mapping of
  at most `MAX_OVERRIDES` (20) keys; keys on the allowlist; a key's step at or
  after `start_at`; a value of the kind's JSON type (text for a model, a number,
  a whole number above 0, a boolean) that passes the configuration model's own
  field (`model_validate({field: value})` on the model that holds it, so its
  range and validators apply); a model id of at most 256 bytes that has not
  reached end of life; and, with `model_choices`, a model the stack offers. The
  save (`routing_validation`), the routing step and the workflow tracker's sender
  ask it.
- `apply_overrides(config, overrides)` is the configuration with the overrides at
  their dotted keys, validated again as a whole `IDPConfig`. It checks the keys and
  values first, raises `ConfigurationValidationError` naming the keys and not the
  values, and returns `config` itself when there are none.
- `get_config(..., overrides=...)` and `ConfigurationReader.get_merged_configuration`
  apply them after the pinned profile and revision load, before prompt comments
  are stripped, and log `event=config_overrides_applied` with the keys. The
  classification, extraction, assessment and summarization Lambdas pass
  `document.config_overrides`, which the queue processor sets from the run plan
  (see [The run a routing rule asks for](../run_plan/README.md#the-run-a-routing-rule-asks-for)).
- `merged(earlier, later)` is `later` over `earlier`, key by key: how an
  `override` action's settings join the run's.
- `skips_summarization(overrides)` is whether they set `summarization.enabled` to
  `false`. The routing step then answers `skip_summarization`, and the state
  machine skips summarization as it does for a run plan's `skipSummarization`.
- `schema_model_choices(schema, key)` is the `enum` the configuration schema lists
  for a model setting, or `None`.

### The reason — `routing_reason.py`

A reason is text with placeholders in braces. `parse_reason(text)` returns its
`Placeholder`s in the order written (`text` as written, `kind`, and `input` and
`path` or `index`), and raises `ReasonSyntaxError` with the problem and the
character it is at. `render_reason(text, resolve)` replaces each placeholder with
`format_value(resolve(placeholder))`.

| Written | Kind | Stands for |
|---|---|---|
| `{input}` or `{input:path}` | `input` | A routing input, as a condition names it. The path is everything after the first `:`, so `{field_value:Invoice:Total}` reads `field_value` with the path `Invoice:Total` |
| `{condition_N.value}` (N from 1 to 99) | `condition_value` | What the routing rule's N-th condition compares with |
| `{confidence_threshold}` | `confidence_threshold` | The profile's confidence threshold |
| `{{`, `}}` | — | A literal `{`, `}` |

A `{` or `}` that is none of these is a syntax error, and so are an empty
placeholder and an empty input or path beside the colon. Spaces around a token and
its parts are ignored.

Rendering is one pass over the text, so what a value holds is never read as a
placeholder or an escape. `format_value` writes `None`, an empty string and an empty
list as `ABSENT` (`(no value)`), a boolean as `yes` or `no`, a whole number without
a fraction (an `int`, a `float` or a `Decimal`), a list as its first
`MAX_LIST_ITEMS` items and how many more there are, and anything else as compact
JSON. Each value is cut to `MAX_VALUE_BYTES` and the whole text to
`MAX_RENDERED_REASON_BYTES` (`cut_bytes` cuts between two characters and ends the
text with `ELLIPSIS`).

`format_prompt` (`idp_common.bedrock`) is not used for this: it leaves an unknown
token in the text, has no marker for an absent value and no escape for a brace, and
lives in a package that builds a client when it is imported. This module imports the
standard library only, because the save validation and the routing Lambda both load
it.

At save, `validate_routing` refuses a reason that is longer than `MAX_REASON_BYTES`,
that belongs to an outcome with no `review_queue` action (nobody would read it),
that does not parse, or that holds more than `MAX_REASON_PLACEHOLDERS` placeholders.
Each placeholder is then checked as a condition would be: the input exists, it has a
path exactly where the catalogue needs one, and the field, policy rule id, policy
type or class the path names exists. `{condition_N.value}` is refused in the default
outcome's reason, and when the routing rule has fewer than N conditions.

### Warnings — `routing_warnings`

A `hook_result` condition whose `featureId` names no enabled hook that runs before
its table (`hooks_before(config, table)`: the hooks of the earlier points, and those
of the table's own point with a lower or the same `order`) gives a warning, not a
refusal, so a hook a table reads can still be removed.

An outcome that overrides a setting the profile doesn't use gives a warning too, with
the keys and the reason: `classification.combined.llm` under `split_then_classify`,
`extraction.confidence` with confidence off or scored by a decision model, and
`summarization` settings when nothing turns summarization on. It covers `override`
outcomes and `run_from` outcomes that keep the profile.

`routing_validation.routing_warnings(config)` returns what a configuration's
`routing` section will not do although a save of it is accepted. It answers only
when policy rule validation does not run for the configuration
(`feature_flags.policy_rule_validation_enabled` is false: the step is off, or the
profile has no policies): one warning for each **enabled** routing rule whose
conditions test a policy rule result, one for each whose reason only shows one, and
one for a default outcome's reason that does. It is pure and never raises.

`handle_update_custom_configuration(..., warnings=[...])` adds them to the list the
caller passes, on the save-as-default path, both save-as-version paths and the
ordinary update; reset-to-default adds none. Its return value stays the success
flag. It collects on **every** save, not only one that carries `routing`, because
turning policy rule validation off is what makes a stored routing rule stop
matching. The configuration resolver returns the list as `warnings` of
`updateConfiguration`, the SDK as `ConfigUploadResult.warnings`, after the
validation warnings, and `idp-cli config-upload` prints the whole list once, in its
`Warnings:` block on standard output. A warning names the table and
`rule '<id>'` in the form a refusal does.

### The Review Routing switch

`hitl.enabled` is the switch, and `feature_flags.review_routing_enabled(config)` is
its one reader: the routing step, `review_queues.routing` and `step_enabled` all call
it. It is false for `None` and for a configuration that does not set the key, which
is the model default and the value in `system_defaults/base-confidence.yaml`. Both
stay off, so a revision a document is pinned to, and a stack that is upgraded, read
as they did.

A new stack gets the switch on from the stack-deployment custom resource
(`src/lambda/update_configuration`, `seed_review_routing`), which decides it for
each profile it is about to save. The first of these that applies decides:

1. The supplied configuration (the preset or the custom configuration, read before
   it is merged with the system defaults) sets the switch: it is left.
2. The profile is stored already: its value is written, so an update carries what
   the profile has.
3. This is the stack's first deployment (a Create with no stored `default`) and the
   stack has a review table (the `HITLTableName` property, empty on a headless
   stack): on.
4. The stored `default` profile has a value: it is written, so a profile a
   deployment adds starts as `default` is.
5. Otherwise it is left at the system default, off.

A profile created later starts from `default` (`saveAsVersion`), so it takes
`default`'s value unless the save sets the key. The test deployments that process
documents unattended upload `scripts/sdlc/config/review-routing-off.yaml` to the
`default` profile after the stack is deployed.

### Who may change it, pinned reads and queue references

**Who may change it.** `handle_update_custom_configuration` and `restore_revision`
take a `write_guard` (`WriteGuard = Callable[[Optional[IDPConfig], IDPConfig, str],
None]`), called before every save with the configuration before the write, the
configuration about to be saved and the profile. The configuration resolver passes a
guard that raises `PermissionError` when an Admin-only setting differs and the caller
is not an Admin: the `routing` section and the others `admin_settings.py` lists (see
[Files](#files)). The library has no notion of roles: a caller that passes no guard
(the CLI and SDK, which are authorised by IAM) is not role-checked, and the
validation above runs either way.

**Pinned reads.** The routing step and the apply-review step read the configuration
at the revision the document is pinned to (see
[Reading a pinned revision](#reading-a-pinned-revision)), so a routing rule saved
while a document is in flight, or in review, does not change how that document is
routed. `testRoutingTable` with no table of its own reads the same pinned
configuration. A pinned revision is resolved against `default` as the head is
(#1955), so a revision that holds no `routing` section, such as one saved before
routing tables existed, routes with the table `default` holds: the built-in one
unless an Admin changed `default`'s.

**Queue references.** `routing_references.find_queue_references(queue_id, …)` reads a
page of profiles and returns the routing rules (and default outcomes) that send
documents to the queue, from each profile's published revision and, when it differs,
from its newest revision. It is what `getReviewQueueReferences` returns.

## Config prefix mappings — `prefix_mappings.py`

An S3 prefix in the Input bucket to a Configuration Profile, so the *destination*
decides the configuration rather than every producer having to stamp
`x-amz-meta-config-version`. User-facing guide:
[docs/configuration-profiles.md](../../../../docs/configuration-profiles.md).

Two halves, deliberately separate, and the split is what makes the rule testable:

| Half | What it is |
|---|---|
| `PrefixMappingStore` | The DynamoDB side. One aggregate item, `ConfigPrefixMap#__index`, holding `Mappings` (the entry list) plus `IndexSeq` for optimistic-concurrency rewrites, and an append-only change log beside it (below) |
| `resolve_config_assignment()` | The decision. **No boto3, no environment** — its only seams are three injected callables (`active_profile`, `published_revision`, `profile_exists`), all lazy because each costs a DynamoDB read on a per-document path |

Lives here rather than in a Lambda for the reason `config_scope` does: the rule runs
in four separate deploy artifacts (`queue_sender`, the reprocess resolver, the upload
resolver, the configuration resolver's dry run), and a resolution rule that drifts
between call sites is the defect that module's docstring was written about.

### Four properties to preserve

**One `GetItem`, strongly consistent, no cache.** The mapping set is read for *every
document queued*. A filtered `Scan` on that path is how issue #599 silently processed
documents under the wrong configuration — see the comment in
`src/lambda/queue_sender/index.py`. `ConsistentRead=True` is what makes "an admin
change takes effect immediately" true rather than aspirational; a TTL cache saves
almost nothing against one small item and buys the worst admin experience available
(a mapping that looks saved and does not apply, for an interval nothing explains).

**`MAX_MAPPINGS` (200) is enforced at write time**, and so is a length bound on every
per-entry field. All of them are in **UTF-8 bytes**, which is the unit the item-size
arithmetic beside the constants is in: counting characters would let a 500-character CJK
description occupy 2000 bytes, so each bound would read as satisfied while the aggregate
item went over. The three fields an admin types — `prefix`, `configProfile`,
`description` — are **refused** with a message naming the field and its limit
(`description_rejection_reason`); the two actor strings are **truncated**
(`_truncate_bytes` in `normalize_entry`), because they are claims from the caller's token
rather than typed input and refusing a write over the length of an identity the caller
did not choose would be unactionable. `normalize_entry` also runs on *read*, so the
truncation covers entries written before the refusal existed or by a direct table write.
`revisions.py` needs no such guard because
`DEFAULT_REVISION_CAP` bounds its list. Nothing bounds this one, and the aggregate item
is on the ingest path, so overflowing DynamoDB's 400 KB item limit would be an ingest
outage rather than a failed admin write — a `ValidationException` at entry 201 would
land on every queued document, not on the admin who caused it.

⚠️ **`profile_exists` is the only existence check, and a pinned revision gets none.**
`unresolvable` is set in that branch alone; `_resolve_revision` returns a pinned
revision as given, with no lookup. So a mapping whose profile does not exist **refuses
the document** (`rejected` and `unresolvable` both set, whatever the metadata says),
while a mapping whose pinned *revision* has been deleted or has
expired resolves cleanly at ingest and raises in
`ConfigurationManager._load_revision_config` downstream. That is the intended trade —
the per-document cost of a second lookup against a failure that surfaces loudly anyway —
but it means `PrefixMappingUnresolvable` cannot be read as "the mapping still resolves".

⚠️ **`_read_item` re-raises a `ClientError`, and must keep doing so.** This is the one
place the store must *not* copy `ConfigRevisionStore._read_index_item`, which logs and
returns `{}`. That is harmless there because every mutation it feeds returns `None`
when its target revision is absent, so nothing is written. Here a `put` appends
unconditionally — so swallowing a throttle would turn one admin's write into "the
mapping list is now exactly this one entry", silently deleting every other mapping,
and report success. Read failures are handled by the **caller**, which knows whether
it is on the ingest path (fall open, emit a metric) or the admin path (refuse).

### The change log

Every `put` and `delete` appends one record, in the **same `TransactWriteItems`** as the
aggregate update, so a change and its record land together or not at all. Each record
is its own item, `ConfigPrefixMapHistory#<12-digit seq>`, holding `Seq`, `Timestamp`,
`Actor` (byte-bounded like the entry's actor strings) and `Changes` — one element per
changed prefix with `action` and the normalized entry `before` and `after`, derived by
`describe_changes` from the two entry lists rather than told by the caller. The
sequence lives on its own head item, `ConfigPrefixMapHistory#__head`, advanced under a
condition in the same transaction, so recreating the aggregate by hand cannot make a
later record collide with an earlier one; each record is `Put` with
`attribute_not_exists`, which is what makes the log append-only in code. Neither key
matches `begins_with(Configuration, "Config#")`.

The count is **uncapped**, deliberately: the log is not on the aggregate, so it does not
grow the item ingest reads or approach the 400 KB bound, and each record is bounded by
two entries' worth of fields. `history(prefix=None, limit, before)` reads it newest first
by `BatchGetItem` over descending sequence numbers — no `Scan` — and examines at most
`MAX_HISTORY_EXAMINED` records per call, so a filtered read of a long log returns a
short page and a `nextBefore` cursor rather than reading everything. A cancelled
transaction is retried only when every cancellation reason is a lost condition; any
other reason is raised as itself. A direct write to the table records nothing.

⚠️ **A revision carried across a profile change reads a configuration nobody asked
for.** Revision numbers are per profile, so when the resolved profile differs from the
one the metadata named, the revision must come from the mapping or be cleared — never
inherited. `queue_processor` will not correct it either, because its backfill only
fires when the revision is absent.

### Where it fails open, and why that is a deliberate departure

If the mapping index cannot be read, resolution falls through to previous behaviour and
the caller emits `PrefixMappingLookupFailed`. `config_scope` argues that "cannot
evaluate" must never read as "allow" on a visibility boundary, and that argument does
apply — failing open means a transient DynamoDB error bypasses every `reject` mapping
in the deployment. It is still the right call, because the alternative is halting
document ingest for the whole deployment when a *routing* table is unreadable, and
every one of those objects processed under the active profile before this feature
existed. The metric is alarmed so the window is visible rather than silent, and
`queue_sender` records a warning `ProcessingIssue` (`config_prefix_mapping_lookup_failed`,
stage `ingest`) on each document processed in the window. It is a **document-level**
issue — `Document.processing_issues`, persisted as the tracking row's top-level
`ProcessingIssues` by `serialize_issue_list` — because the row is created before any
section exists. Its `root_cause` is the error's type and AWS error code, never the
message, which can carry a role ARN.

### Only named internal producers are exempt

Rule 1 applies only when `submission_source` is in `INTERNAL_SUBMISSION_SOURCES`
(`test-studio`, `pii-anonymizer`), compared exactly by `is_internal_producer`. Any other
value is an ordinary upload: it is mapped and adjudicated like one, and
`tenants.ingest_rejection_reason` treats it as external too. The set is the exact values
the two writers in this repository stamp (`src/lambda/test_file_copier` and the PII
anonymizer hook), so a new producer must be added there deliberately. A browser cannot
set the key at all, because the upload resolver's presigned-POST policy names every
field it accepts; a principal with direct `s3:PutObject` on the Input bucket can, and is
trusted because it already chooses the key.

Note the asymmetry in `upload_resolver`: the **routing** read fails open, the **scope**
read fails closed. They answer different questions — an unreadable mapping means a
destination is unmapped, an unresolvable scope means the caller cannot be placed.

### Scope

`resolve_config_assignment` takes `allowed_profiles` and reports `scope_denied`; it
does not refuse, because what a refusal should look like differs between a presigned
POST and a reprocess. Pass `None` from `queue_sender`, which handles an S3 event and
has no caller to scope.

The check is on the **resolved** profile, and that is the only form that works: there
are two routes to choosing a profile — naming one in upload metadata, and choosing a
prefix a mapping governs — and checking the request covers one of them.

⚠️ **The subject is every profile the answer could *disclose*, not the one it
selected.** Two outcomes name a profile while `assignment.profile` is something else
entirely: a **rejection** resolves to no profile at all, yet its `reason` names the
mapped profile and its pinned revision; and **metadata precedence** resolves to the
caller's own profile, in scope by construction, while its `reason` explains that it beat
the mapping's — naming it. A guard predicated on `assignment.profile` skips both, and
each hands a scoped caller the name of a profile outside their scope one key at a time,
through an operation Author and Viewer can both call. So `scope_denied` is decided over
the union of the resolved profile and the *matched* mapping's profile.

**On denial, nothing that could describe a profile survives — including
`mapping_prefix`.** Not the profile, not the revision (a pinned number is an attribute
of a profile the caller cannot see), not `reason`, and not the prefix. The prefix is the
one that looks like the caller's own input and is not: the caller supplied a **key**, and
the prefix is the mapping that governs it, so answering `a/b/c/d/x.pdf` with `a/b/`
discloses where the boundary sits — a refinement of the input, and one probe at a time it
walks out the routing policy `listConfigPrefixMappings` is Admin-only to protect. What
survives is the actionable part: the destination is not theirs.

### The revision travels with the profile it belongs to

A caller-supplied `revision` means nothing against a profile the caller did not name, so
a mapping supplies **both or neither** — the reprocess resolver honours a `revision`
argument only where the *profile* came from the caller (`SOURCE_EXPLICIT_REQUEST`) or
from the document's own pin (`SOURCE_DOCUMENT_PIN`), and never carries one onto a
mapping-supplied profile. That is the same hazard `resolve_config_assignment` guards
internally when it clears the metadata's revision on a profile change, and passing one
through at the call site would reintroduce it there.

## Config attribute mappings — `attribute_mappings.py`

A caller-supplied document attribute (`idp_common.document_attributes`) and value to a
Configuration Profile (#1851). User-facing guide:
[docs/configuration-profiles.md](../../../../docs/configuration-profiles.md#attribute-mappings-assigning-a-profile-by-a-document-attribute).

**Weighed as upload metadata, never above it.** `resolve_config_assignment(...,
attributes=, attribute_mappings=)` takes the document's attributes and the mapping
list. When `metadata_profile` names nothing, the matching enabled mappings
(`find_matches`, typed and list-aware through `attribute_lookup.document_matches`)
become the claim in the metadata slot, and every later rule (prefix-mapping
precedence, scope) applies to it unchanged. Matches naming different
`(profile, revision)` pairs refuse the document (`rejected`, `conflict`); a match naming
a missing profile refuses it (`unresolvable`). Internal producers are exempt. A claim
that wins records `source = "attribute-mapping"` and `mapping_attribute = <key>`. With
no attributes or no mappings the result is identical to a call without them, and the
existing prefix-mapping suite passes unchanged.

**The scope block covers the claim.** As the requested `metadata_profile` is checked
even where a mapping overrides it, so is every profile a matching attribute mapping
would claim. `scripts/tests/test_prefix_mapping_call_sites.py` requires every call
site to pass `attributes` and `attribute_mappings`, so the upload resolver, the dry
run, the MCP `process` tool and the reprocess service all scope-check the claim; the
ingest path and the upload resolver read the mappings only for a document that has
attributes.

**Storage.** `AttributeMappingStore` is `PrefixMappingStore` with a different entry
type, through the class attributes `INDEX_KEY`, `ENTRIES_ATTRIBUTE`, `HISTORY_HEAD`,
`HISTORY_PREFIX`, `MAX_ENTRIES` and the `_normalize`/`_sort`/`_identity` hooks: one item,
`ConfigAttrMap#__index`, its own change log under `ConfigAttrMapHistory#`, the same
optimistic concurrency and transactional history, at most 200 entries. An entry's
identity is `attribute_lookup.lookup_key(key, value)`, so values are typed and
NFC-normalised. An attribute mapping does not pin a revision: `normalize_entry` keeps
only the declared fields, so a `configRevision` on a stored entry is dropped and the
claim reaches `resolve_config_assignment` unpinned, like upload metadata naming only a
profile. The profile-delete guard
in the configuration resolver refuses while an attribute mapping names the profile.

## Tenant declarations — `tenants.py`

A tenant declaration names a set of Input-bucket prefix subtrees and one profile name
pattern, and ties prefix mappings and configuration scope together into a tenant
boundary. The user-facing description, including strict mode, is in
[Multi-Tenant Isolation](../../../../docs/multi-tenancy.md).

| Name | Role |
|---|---|
| `TenantStore` | One aggregate item, `TenantIndex#__index`, in the ConfigurationTable, rewritten under the same `IndexSeq` optimistic-concurrency guard as `PrefixMappingStore`. The key does not match `begins_with(Configuration, "Config#")`, so it never lists as a profile. Read failures propagate |
| `tenant_rejection_reason` | A declaration is well formed and disjoint from the others: folder prefixes (trailing `/`) that neither equal, contain nor sit inside another tenant's, and a pattern of the form `<stem><separator>*` whose stem neither begins nor is begun by another tenant's |
| `tenant_for_key` / `tenant_for_profile` | Which tenant owns an object key (canonicalized with `prefix_mappings.canonical_key` first) or a profile name. Disjointness makes each a function: at most one answer |
| `mapping_rejection_reason` / `mappings_rejection_reason` | A prefix mapping inside tenant T must name one of T's profiles, and one outside every tenant must not name a tenant's profile. The plural form checks every existing mapping against a proposed tenant set, which is how saving a tenant over a crossing mapping is refused |
| `scope_rejection_reason` | An `allowedConfigVersions` value stays inside one tenant. A glob counts as inside tenant T only when its literal head carries T's whole stem; a head that is a prefix of some stem (`a*`, `acme*`, `*`) is refused because it can reach into that tenant |
| `stored_scopes` / `stored_scopes_rejection_reason` | Every non-Admin user scope stored in the UsersTable (a paginated `Scan` projecting four attributes, user rows only), and whether a proposed tenant set would leave one of them crossing a boundary. A scope is checked only when written, so saving a tenant — through the API, `idp-cli tenancy put` or `apply` — re-checks the stored ones; the refusal names one user and counts the rest |
| `resolve_grants` | Which tenant a user's claim or entitlement values give them, against each tenant's `grantedBy` values: `GRANT_TENANT` for exactly one, `GRANT_NONE` for none, `GRANT_REFUSED` (with a reason naming the tenants) for two or more — a user is confined to one tenant. Values that grant nothing are ignored. `grantedBy` itself is validated in `tenant_rejection_reason`: at most `MAX_GRANTS_PER_TENANT` values, no surrounding whitespace, no duplicates, and no value granting two tenants |
| `ingest_rejection_reason` | Strict mode only: the key's tenant and the resolved profile's tenant must be equal, both a tenant or both none. Both-none is accepted only for an internal producer. The one accepted mismatch is a Test Studio run whose stored test-run record names the same profile |

Everything except `TenantStore` is pure — no boto3 and no environment — so each rule
is tested as a table in `tests/unit/config/test_tenants.py`.

**Strict mode lives in `config_scope`, not here.** `is_strict_isolation()` reads
`TENANT_ISOLATION_MODE` (the `TenantIsolationMode` stack parameter) per call, and
`resolve_allowed_config_versions` turns an unscoped caller into
`[STRICT_UNSCOPED_DENY]` when it is `Strict` — a sentinel no profile name can equal,
so every consumer of the lookup denies without an edit of its own. It is defined in
`config_scope` because that file is vendored verbatim into resolvers that carry no
`idp_common`; `tenants` re-exports it. The sentinel is applied after the
per-container cache, so a cached answer is re-judged against the current mode: the
cache holds the row's raw scope and whether that row records a different Cognito
`sub` than the caller's, never a mode-resolved answer.
`scripts/tests/test_tenant_isolation_wiring.py` fails if any function that resolves
scope is deployed without the variable, because an unwired function would silently
run as `Off`.

**Grant sources live in `config_scope` and `user_scope`.** `TENANT_GRANT_SOURCE` (the
`TenantGrantSource` parameter) is read per call; under `IdpClaim` or `Api`,
`unscoped_is_denied()` is true and the lookup denies an unscoped caller exactly as
strict mode does, and the wiring gate requires the variable on the same consumers.

The lookup binds a row to the caller's Cognito `sub`. The `SUB#` pointer is read
first; failing that, every `EmailIndex` row for the address is read (Cognito does not
make `email` unique, and each account sharing an address can have a row) and one is
chosen in the writer's order: the row recording the caller's `sub`, then a row
recording none, then any other. A row recording a different `sub` than the caller's,
reached by either leg, denies the caller wherever `unscoped_is_denied()` is true; under
`Manual` with isolation off its scope is applied, because there it can only narrow
access.
The writer side is [`idp_common/user_scope.py`](../user_scope.py):
`apply_tenant_grant` writes a `resolve_grants` answer onto a user's row — exactly the
tenant's `profilePattern`, or `NO_TENANT_GRANTED` (`!no-tenant-granted`, matching no
profile), never an empty scope — records `scopeSource` and `scopeTenant`, keeps the
`SUB#` pointer, leaves Admins alone, and creates a missing row marked
`source: "cognito"` so the user-sync stream does not create a second account. Given a
`sub`, it finds the row through `find_user_row`, which never returns a row recording a
different `sub`, and writes the grant and the row's `cognitoSub` in one `UpdateItem`
conditioned on the row recording no `sub` or this one, so a row never carries a grant
without the account it belongs to; an account with no row of its own is given one.
Without a `sub` (an email-only push) an address held by more than one row is refused. The
pre-token trigger, `user_management`'s `setUserTenant` and the SDK's
`set_user_tenant` all write through it. The row and pointer invariants it shares with
`user_management` (`record_cognito_sub`, `is_scoped`) are defined there too.

## Rollback-safe DynamoDB serialization

A CloudFormation stack rollback reverts the config custom-resource Lambda to the
**prior release's** code but leaves the current-shape config records in
DynamoDB; the reverted code then re-reads them. If the current shape carries a
value an older Pydantic model rejects, the custom resource fails *on the
rollback path* and wedges the stack in `UPDATE_ROLLBACK_FAILED`. Two known
breaking value classes: `None` on a field an older model coerces with a bare
`int()` (→ `int(None)` `TypeError`), and `0` on a field an older model
constrains with `gt=0` (→ `ValidationError`).

To keep updates rollback-safe, `ConfigurationRecord.to_dynamodb_item`
(`models.py`) calls `_omit_rollback_hostile_defaults`, which **omits any scalar
field whose value equals its declared default AND is `None` or integer `0`**.
Because absent == default for the current model, this is behavior-neutral on
read here, while sparing a reverted older model from values it cannot parse.
Booleans, float `0.0` (e.g. `temperature`), positive defaults, and any non-default
`0` are preserved. As a second layer, the `update_configuration` custom resource
detects a rollback (a stored `config_format_version` newer than the running
code's) and returns SUCCESS rather than FAILED on a parse error, so the rollback
completes instead of wedging — a genuine forward bad-config still fails loudly.

## Config format migrations

`migrations.migrate_config()` brings a stored configuration to
`CONFIG_FORMAT_VERSION` (`models.py`) by applying one hop per format version in
order. It runs on every read — the `IDPConfig` validator, a profile head, a pinned
revision, a sparse delta before it is merged — and only in memory: a stored profile
is rewritten on its next save, and a revision body never. Each hop is idempotent,
returns its input unchanged once the configuration is stamped at its target or
later, and never lowers a newer stamp, so a rollback leaves a newer record alone.

The hops up to `v08_to_v09` move keys, and trigger on the presence of a legacy key
as well as on the stamp, because a sparse delta merged onto current defaults can
carry the current stamp and a legacy key at once. `v09_to_v010` changes a value
rather than a shape, so it has no legacy key to detect and triggers on the stamp
alone: in a configuration stamped older than `0.10`, or not stamped at all, it reads
the error analyzer's `parameters.max_log_events: 5` (in `agents.error_analyzer` and
`agents.chat_companion`) as `10`. That was the setting's default while the tools
ignored it and applied 10, and its default is now 10, so the hop keeps the effective
limit of every configuration saved before the change. A stored `5` that someone
chose looks exactly like the untouched default, so it is read as `10` too; the
user-facing note is under
[Advanced parameters](../../../../docs/error-analyzer.md#advanced-parameters-config-file-only).

⚠️ **A configuration being saved is not stored data.** An editor delta never carries
a stamp, so read as stored data a `5` typed today would be saved as `10`.
`handle_update_custom_configuration` (the editor, `idp-cli config-upload` and the
SDK) therefore calls `migrate_config(..., unstamped_is_current=True)`. With it, an
input that has no `config_format_version` key and carries no key an earlier hop
relocates is taken to be current, so the value hop is skipped; any stamp, or any
legacy key, sends the input through the whole chain as before. The legacy-key
condition is what keeps a full download from v0.5, which predates the stamp and
carries an `assessment` block, from keeping its old-default 5. Readers leave the
flag off: an unstamped stored configuration was saved by v0.5 and holds the old
default. `merge_config_with_defaults`, and so the stack's `CustomConfigPath` file
and `idp-cli config-validate`, also leave it off, so an unstamped file is read
there as older than 0.10. A new value hop needs the same consideration at every
call site that migrates input rather than stored data.

Changing a field's default is a format change whenever saved configurations store
the old value and its meaning changes with the default. Profiles and revisions store
a full snapshot, so they all hold the old default, and a hop is the only way to
reach them.

## Region for the underlying clients

`ConfigurationManager(table_name=…, region=…)`,
`ConfigurationReader(table_name=…, region=…)` and the `get_config(…, region=…)`
convenience wrapper take an optional `region`, which is passed to the DynamoDB
resource they build and, through `ConfigRevisionStore`, to the S3 client used for
revision history.

`region=None` means "let boto3 resolve it" — `AWS_DEFAULT_REGION`, then the
profile (boto3 does not read `AWS_REGION`, and does not take the Region from
instance metadata). That is the right value inside a Lambda, where the runtime
sets both `AWS_REGION` and `AWS_DEFAULT_REGION`, and it is why these classes
worked for years without the parameter.

**An out-of-region caller must pass it.** A DynamoDB table name is not
region-qualified, so a caller that resolved `ConfigurationTable`'s physical id
from CloudFormation in one region and then builds a manager without that region
reads and writes *the same name* in whatever region the ambient credentials
resolve to. On a multi-region account that is a successful write to a different
stack's configuration table, and the caller is told it succeeded. Every
`idp-cli config-*` command, `idp-cli bootstrap`, `idp-cli discover`,
`idp-cli config-sync-blueprints` and `scripts/migrate_multi_instance_baselines.py` are
out-of-region callers in this sense. Two service classes build their own clients
and take a `region` for the same reason — `BlueprintService`, which writes
BDA-derived document classes, and both discovery classes, which write the
discovered schema and rules.

`scripts/tests/test_config_region_threading.py` enforces this across the whole
tree: it parses every tracked `.py` and requires each construction of these
classes to pass a `region` unless it lives in a Lambda-deployed directory, where
the runtime always sets `AWS_REGION`. That exemption is decided by **directory**
rather than by a list, so a new handler is covered automatically; the two
library-internal exceptions are named there with a premise the file asserts.

The precedence, stated once: an explicit `--region` (or `region=`) wins; then
the Region a `deployment_env` scope binds (below); otherwise boto3's own chain
applies. No hardcoded region is substituted at any point in this layer.

### Several stacks in one process: `idp_common.deployment_env`

A Lambda serves one stack and reads `CONFIGURATION_TABLE_NAME`,
`CONFIGURATION_BUCKET` and `AWS_REGION` from its environment. The SDK, the CLI, a
notebook or the MCP server can serve several stacks or Regions from one process,
at once on different threads, where a process-wide variable carries one call's
value into another call. So the readers of those variables in this library
(`ConfigurationManager`, `ConfigRevisionStore`, `regional_models.stack_region`,
`bedrock.model_utils`' model-limits read and its cache key, `BlueprintService`,
`active_profile`, `hook_only`, the few-shot example builder, and the discovery
classes' Region fallback in `ClassesDiscovery`, `RulesDiscovery` and
`MultiDocumentDiscovery`, and `BedrockClient`'s) read them through
`deployment_env.getenv`, which answers with the value a
`deployment_env.deployment_scope(configuration_table=…, configuration_bucket=…,
region=…)` binds for the current thread or task, and with the environment outside
one. A bound empty bucket means "this stack has none" and does not fall through to
the environment. The SDK's configuration operations bind a scope per call and do
not write `os.environ`. Nor does the SDK's agent chat
(`idp_sdk/_core/chat_processor.py`): it binds its stack's values, the
configuration ones and the agents' own (`deployment_env.AGENT_VARIABLES`: the
stack name, tracking and memory tables, lookup function, settings parameter,
Athena database and output location, the Bedrock Region and the data retention
period), with `deployment_env.agent_scope` around the building of each session
and around each step of a turn's stream, and the agents' tools read them through
`deployment_env.getenv`. A tool Strands runs on a worker thread inherits the
binding, because Strands copies the invoking context. Readers that cache per
process key the cache by the binding (the CloudWatch log-group settings cache,
the Analytics agent's section-table listing, and the Step Functions and
CloudWatch metrics client caches, and the External MCP agents, read per stack
secret), or by Region only (the Bedrock session, which
holds the most recent Region's and is rebuilt when it changes).
The publish passes its Region, its mirror settings, `BUILDKIT_IMAGE` and `PYTHON`
to the tools it runs in a copy of the environment rather than setting them in
the process. A scope does not reach boto3's own
Region resolution, so a client built with no Region inside one uses the
environment's; the agents' clients pass `region_name=deployment_env.bound_region()`. The reachable ones pass the Region explicitly:
`ConfigurationManager`, `BlueprintService` and the bootstrap's test-set upload in
`synthesis.packet_io` use `deployment_env.bound_region()` (the binding, or boto3's
own resolution outside a scope), and `BedrockClient` and the discovery classes
read `AWS_REGION` through `deployment_env.getenv` (the binding, or the process
environment outside a scope).

`ConfigurationManager(table_name=…, region=…, bucket=…)` and
`BlueprintService(…, configuration_table_name=…, configuration_bucket=…)` take
the values explicitly too. Both capture them at construction, which matters
because a thread does not inherit its starter's scope: `BlueprintService` syncs
classes on worker threads, and they use what the instance captured.

## Retired models

`retired_models.py` holds every Bedrock model past its AWS **end-of-life** date —
inaccessible in every region, every call returning
`ResourceNotFoundException: This model version has reached the end of its life`.
That is distinct from `LEGACY`, where existing users can still invoke the model and
it correctly stays selectable; only the first class is listed.

It lives in shipped code because three consumers need the same answer:
`validate_config` (so `idp-cli config-validate` and `config-upload --validate`
reject a configuration that pins a dead model before a document fails two stages
in), `scripts/tests/test_model_surface_consistency.py`, and the #708 gate
`scripts/sdlc/tests/test_retired_models_not_offered.py`.

**Why one registry and not two.** There were two, and they encoded contradictory
policies. The #708 gate required a retired model to be *absent* from
`pricing.yaml`, because `validate_config` derived its valid-model set from that
file and the absence is what made validation fail. But a pricing entry is read
retrospectively — a cost report over documents processed while the model was still
selectable resolves its rate by model id, so deleting the row re-prices historical
runs at zero. Both goals are legitimate and neither can be met by the presence or
absence of a pricing row. So validation now rejects a model because it is *known to
be retired*, the pricing row stays, and the fragile coupling to an unrelated file
is gone.

`is_retired()` matches any region or geo variant: end of life is a property of the
**foundation model**, so when `amazon.nova-premier-v1:0` was withdrawn the `us.`,
`eu.` and `global.` profiles routing to it died with it, and the bare form is the
one GovCloud uses.

`was_offered` decides one thing only — whether a `pricing.yaml` row must be
retained. A model this solution never made selectable cannot appear in anyone's
cost report, so it needs no rate, and inventing one would breach the "never invent
model facts" rule in `.claude/skills/add-model/SKILL.md`.

## Adding or changing a model

Model defaults and inference fields live in `models.py`, and model/feature
compatibility is enforced in `merge_utils.py`. Adding a selectable Bedrock model
touches many other files too (template enums, pricing, UI, the bedrock client,
docs) — follow the checklist in
[.claude/skills/documentation/SKILL.md](../../../../.claude/skills/documentation/SKILL.md).

Removing one that has reached **end of life** is the reverse walk of that
checklist, with one exception: the model keeps its `pricing.yaml` entry, its
`model_config_limits.yaml` pattern and its quota-code entries, because all three
are consulted for whatever model a *deployed* stack's stored configuration names,
which is a superset of what is newly selectable. What must go is every surface a
customer can newly choose from — the template enums, the UI dropdown, the config
presets and any `default=` in `models.py`.
`scripts/tests/test_model_surface_consistency.py` enforces both halves.
