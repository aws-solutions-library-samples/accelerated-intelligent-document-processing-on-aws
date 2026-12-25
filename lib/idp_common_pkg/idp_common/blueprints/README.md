Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# IDP Blueprints Module

Blueprint mode hands OCR, splitting, classification and extraction to an AWS
managed service that runs a project of blueprints built from a configuration
profile's document classes. Two services can do this, chosen per profile with
`blueprint_service`: Amazon Bedrock Data Automation (the default) and Amazon
Textract Insights. This package serves both.

## Components

| Module | Holds |
|---|---|
| `backend.py` | `BlueprintBackend`, the interface a service implements; the backend identifiers; `backend_for_project_arn`; each service's result layout (`ResultLayout`); `linked_project_for_sync` |
| `bda_backend.py` | `BDABlueprintCreator`, the Bedrock Data Automation backend |
| `textract_insights.py` | `TextractInsightsBlueprintCreator`, the Textract Insights backend, and its blueprint dialect (`to_textract_schema`, `from_textract_schema`) |
| `service.py` | `BlueprintService`: syncs a profile's classes to blueprints on either backend and reads blueprints back into classes |
| `runtime.py` | `BlueprintRuntime`: starts a job on the service the project belongs to |
| `results.py` | `BlueprintJobResults`: reads a finished job's results from S3 |
| `optimizer.py` | `BlueprintOptimizer`: blueprint optimization from ground truth, which uses a Bedrock Data Automation API |
| `profile_delete.py` | `delete_profile`: deletes a configuration profile with the project it owns and that project's blueprints, for the Web UI's resolver and the SDK's `config.delete` alike. It raises `ProfileDeleteRefused` first, deleting nothing, while a prefix or attribute mapping names the profile or when the mappings cannot be read (`refuse_while_mapped`). Pass `stack_name`: without it the blueprint service reads `STACK_NAME` from the environment |
| `blueprint_class.py`, `schema_converter.py` | Class-name escaping and schema helpers shared by both backends |

Bedrock Data Automation used as an OCR backend in Pipeline mode is not Blueprint
mode, and lives in `idp_common/ocr/bda_ocr.py`.

### Compatibility with `idp_common.bda`

`idp_common.bda` was this package's name when Blueprint mode ran only on
Bedrock Data Automation. It remains importable: each old module name
(`idp_common.bda.bda_blueprint_service`, `.bda_service`, `.bda_invocation`,
`.bda_blueprint_creator`, `.blueprint_class`, `.blueprint_optimizer`,
`.schema_converter`, `.bda_ocr`) resolves to the **same
module object** as its new home, so `mock.patch` on an old path still patches
the running code, and the old class names `BdaBlueprintService`, `BdaService`
and `BdaInvocation` are aliases of `BlueprintService`, `BlueprintRuntime` and
`BlueprintJobResults`. Imports through `idp_common.bda` emit a
`DeprecationWarning` naming the new module. The mapping is
`idp_common.bda.MOVED_MODULES`.

The `BlueprintBackend` method names are Bedrock Data Automation's operation names
(`create_data_automation_project`, `bulk_update_data_automation_project`), kept
because the sync service and its tests are written against them; each backend
implements them with its own service's calls.

## Usage

### Basic BDA Job Invocation

```python
from idp_common.blueprints.runtime import BlueprintRuntime

# Initialize the service with output location
bda_service = BlueprintRuntime(
    output_s3_uri="s3://your-bucket/output-path"
)

# Invoke BDA and wait for completion
result = bda_service.invoke_data_automation(
    input_s3_uri="s3://your-bucket/input-path/document.pdf",
    blueprintArn="arn:aws:bedrock:region:account:blueprint/blueprint-id"
)

# Check the result
if result['status'] == 'success':
    output_location = result['output_location']
    print(f"Processing completed. Results at: {output_location}")
else:
    print(f"Processing failed: {result['error_message']}")
```

### Asynchronous Invocation

For more control over the process, you can use the async methods:

```python
# Start the job asynchronously
response = bda_service.invoke_data_automation_async(
    input_s3_uri="s3://your-bucket/input-path/document.pdf",
    blueprintArn="arn:aws:bedrock:region:account:blueprint/blueprint-id"
)

# Get the invocation ARN
invocation_arn = response['invocationArn']

# Later, check the status
bda_service.wait_data_automation_invocation(invocationArn=invocation_arn)
result = bda_service.get_data_automation_invocation(invocationArn=invocation_arn)
```

`get_data_automation_invocation` reads a finished job and reports anything other
than a success as `failed`. To ask what a job is doing now without waiting, use
`get_invocation_status`, which returns the service's own status word, so an
unfinished job reads as unfinished (`IN_PROGRESS` from Textract Insights,
`InProgress` from Bedrock Data Automation), with `error_type` and `error_message`
when the service gives them:

```python
status = bda_service.get_invocation_status(invocationArn=invocation_arn)
# {"status": "FAILED", "error_type": "InternalServerError", "error_message": "..."}
```

`timed_out_job_reason(service, job_arn, status, timeout_seconds)` turns that into
the sentence Blueprint mode fails with when its wait for a job's result ends
(`BlueprintJobTimedOut`, the step error of `DescribeDataAutomationTimeoutStep`),
and `service_name_for_project_arn` names the service from the project ARN.

### Processing BDA Results

The `BlueprintJobResults` class simplifies working with BDA output:

```python
from idp_common.blueprints.results import BlueprintJobResults

# Create from S3 output location
bda_invocation = BlueprintJobResults.from_s3(s3_url=result["output_location"])

# Get the custom output (extracted data)
custom_output = bda_invocation.get_custom_output()

# Access specific fields
if "PatientName" in custom_output:
    patient_name = custom_output["PatientName"]
    print(f"Patient Name: {patient_name}")
```

## Amazon Textract Insights (`textract_insights.py`)

Blueprint mode can run on Amazon Textract Insights instead of Bedrock Data
Automation, chosen per profile with `blueprint_service: textract-insights`. The two services have
the same model (a project of blueprints, an asynchronous job that splits,
classifies and extracts, a `job_metadata.json` with per-segment results, and an
EventBridge completion event whose `detail` has the same shape), so the rest of
this module serves both. `textract_insights.py` holds what differs:

- `backend_for_project_arn(arn)`: the service a project ARN belongs to. The
  per-document path needs nothing else: `BlueprintRuntime` calls
  `StartDocumentInsights` for a `textract` project ARN and BDA for any other.
- `to_textract_schema` / `from_textract_schema`: the blueprint dialect. Textract
  uses `$defs` and `description` where BDA uses `definitions` and `instruction`,
  and rejects `integer`, `format`, inline objects and field descriptions over
  600 characters. The translation is deterministic, so the sync's update check
  (`BlueprintService._check_for_updates`) compares in the service's dialect
  and an unchanged class is not re-versioned.
- `TextractInsightsBlueprintCreator`: the `BDABlueprintCreator` interface over
  the Textract project and blueprint operations. `BlueprintService(backend=...)`
  picks it, or reads the backend from the project ARN it is given. Projects it
  creates are recorded under `TextractInsightsProject#<version>` in the
  configuration table, beside BDA's `BdaProject#<version>`.
- `ResultLayout` and `layout_for_job_metadata`: Textract writes `custom/` and
  `extraction/` where BDA writes `custom_output/` and `standard_output/`, and
  names the segment keys `custom_path`, `custom_status` and `extraction_path`.
  The BDA results function reads the layout from `job_metadata.json`.
- `linked_project_for_sync`: the project a sync should write, which is a new one
  when the profile now selects the other service.

The insights operations need botocore 1.44.8 or later; `textract_client()` raises
a `RuntimeError` naming that version on an older one. See
[Amazon Textract Insights](../../../../docs/textract-insights.md).

## Configuration

### BlueprintRuntime Configuration

The BlueprintRuntime can be configured with:

- `output_s3_uri`: S3 URI where BDA job results will be stored
- `dataAutomationProjectArn`: Optional ARN of a BDA project
- `dataAutomationProfileArn`: Optional ARN of a BDA profile (defaults to standard profile)

The default profile's geo prefix is derived from the stack region, including `us.` / `eu.` / `apac.` for those geos and `na.` for Canada (Central) — AWS names the Canada profile `na.data-automation-v1`, not `ca.`.

```python
bda_service = BlueprintRuntime(
    output_s3_uri="s3://your-bucket/output-path",
    dataAutomationProjectArn="arn:aws:bedrock:region:account:data-automation-project/project-id"
)
```

## CloudFormation Templates

The module includes CloudFormation templates for creating BDA resources:

### Creating a BDA Project and Blueprint

Use the provided CloudFormation template in `notebooks/misc/bda/cfn/bda-project.yml`:

```bash
# Deploy the CloudFormation stack
aws cloudformation deploy \
  --template-file bda-project.yml \
  --stack-name my-bda-project \
  --parameter-overrides \
    ProjectName=MyProject \
    ProjectDescription="My BDA Project" \
    BlueprintName=MyBlueprint
```

### Managing BDA Resources

The module includes a Makefile with helpful commands:

```bash
# List all BDA projects
make list-projects

# List all blueprints
make list-blueprints

# Get details of a specific project
make get-project BDA_PROJECT_ARN=arn:aws:bedrock:region:account:data-automation-project/project-id

# Get details of a specific blueprint
make get-blueprint BDA_BLUEPRINT_ARN=arn:aws:bedrock:region:account:blueprint/blueprint-id
```

## Error Handling

The BDA service includes comprehensive error handling:

1. If a BDA job fails, the error details are captured in the result
2. The service optionally automatically polls for job completion.
3. All errors are logged for debugging

## Performance Optimization

For optimal performance with BDA:

1. Use asynchronous invocation for large batches of documents
2. Monitor job status with appropriate polling intervals
3. Consider using BDA projects for consistent processing across multiple documents

## Thread Safety

The BDA service is designed to be thread-safe, supporting concurrent processing of multiple documents in parallel workloads.

## Blueprint Synchronization (`BlueprintService`)

`create_blueprints_from_custom_configuration` aligns a configuration profile's IDP document
classes with the blueprints its BDA project associates. A blueprint *is* the extraction
contract in Blueprint mode — the project's `customOutputConfiguration.blueprints` list decides
which document types are recognised and which fields come back — so the error contracts
below are what stop a sync from quietly changing what the next document extracts.

### Reading the project is allowed to fail; it is not allowed to look empty

`_retrieve_all_blueprints` **raises** when the project cannot be read, and when it is
given no project ARN. It returns an empty list only when the project genuinely
associates no blueprints, because that is what the empty list means to its callers:

- in replace mode, BDA → IDP reads it as "BDA is empty" and **clears every IDP class**;
- in phase 2, it hides every existing blueprint from `_blueprint_lookup`, so the sync
  creates a **second blueprint for every class**.

A project configured for standard output only has no `customOutputConfiguration` at all,
which the API reports by omitting the field. That is an empty list, not a failure.

### A recorded project is replaced only when it is known to be gone

`get_or_create_project_for_version` verifies the ARN recorded for a configuration profile and creates
a replacement **only** for `ResourceNotFoundException`. A throttle, an `AccessDenied` or
a server error on `GetDataAutomationProject` raises: it says nothing about whether the
project still exists, and creating one anyway overwrites the tracking row and orphans
the first project's blueprints while the profile's config names the new, empty one.

### An inline object becomes a definition

BDA accepts an object only as an entry in `definitions` referenced by `$ref`. An object written inline under `properties`, or as an array's `items`, fails `CreateBlueprint` with "Request has invalid blueprint schema" (measured against the control plane; no catalog blueprint uses the inline form). So the transform hoists a top-level inline object, and the inline-object `items` of a top-level array, into `definitions` on both of its paths: `_extract_complex_objects` for a schema without `$defs`, and `_hoist_inline_object_property` for one with `$defs` (issue #1732).

The two paths differ in what they do with nesting. The flat path drops an object that has any nested object or array, as a whole. The `$defs` path processes the hoisted object exactly like a `$defs` entry, so only the nested members are dropped, each recorded, and an object left with no members is dropped and recorded as a whole. On both paths the property keeps its name, so the blueprint's field paths are unchanged. The definition takes the property's name (`<name>Item` for array items), suffixed with a number if a definition of that name already exists. A later BDA → IDP sync reads such a class back with the object under `$defs`.

Shapes this does not convert. They leave an inline object or a malformed field and were not probed:

- a `$defs` entry that is itself an array of inline objects;
- an object property with no `properties`, or with a list-valued `type` such as `["object", "null"]`.

An object or array that omits `"type"` is converted as the object or array its `properties` or `items` make it, on both paths and inside definitions (`_schema_type`; issue #1742). A declared `type` always wins.

### Text BDA rejects is rewritten before the blueprint is sent

`CreateBlueprint` rejects a whole blueprint with "Request has invalid blueprint schema" when one `instruction` or `description` holds a character outside `_BDA_TEXT_CHARS` (issue #1741: one em dash in the `ds11-passport-application` preset). That set was measured against the control plane with the schema serialised by `json.dumps`, which is how this module sends it. It is ASCII without `^`, `` ` ``, `{`, `}` and `~`, plus the non-ASCII characters the API's own regular expression names for the schema string, less the CJK, kana and hangul ranges, plus four characters the check was measured to accept although the expression does not list them (`’`, `“`, `”` and U+200B). That regular expression is shown only when the schema is sent as raw UTF-8, and the post-parse check still rejects those three ranges. The left single quote `‘` is rejected. The set holds the same for a leaf `instruction` and for the blueprint `description`. `tests/unit/bda/test_blueprint_text_characters.py` records the probes, asserts that the constant equals the probed set, and converts every class of every `config_library/unified` preset.

`_normalize_blueprint_text` runs last in `_transform_json_schema_to_bedrock_blueprint`, over the finished blueprint, so it covers both transform paths and the defaults they fill in. It touches only string values under those two keys, so a property named `description` is still recursed into. Text that is already accepted is returned unchanged, so an already-synced blueprint is not re-versioned. Otherwise the text is NFC-composed, each character outside the set is replaced from `_BDA_TEXT_REPLACEMENTS` or reduced through NFKD, and a character that leaves nothing acceptable behind is removed and recorded as an `unsupported_characters` drop. A text that is blank, or left blank, becomes `"-"`, because a blank instruction is rejected too.

The blueprint's `class` value is not rewritten this way, because a BDA → IDP sync reads it back as the class id; see the next section.

### The class id is carried in `class` reversibly

`class` takes the same characters as blueprint text (`BDA_TEXT_CHARS`), and at most `BDA_CLASS_MAX_LENGTH` (60) of them; blank and whitespace-only values are rejected. All three were measured, and `GetBlueprint` returns the value exactly as sent. Both constants, and the codec, live in `blueprint_class.py`, which imports only `re` so that the BDA results Lambda can use it. `to_blueprint_class` escapes each character outside the set as `_xHHHH_` (its code point, four to six upper-case hex digits), and `from_blueprint_class` reverses it, so the round trip is exact for every string (issue #1755). A class id that BDA already accepts is unchanged, so no blueprint that synced before is re-versioned, with one exception: an id that already contains text of the escape's shape, such as `A_x0041_`, has the `_` that starts it escaped as `_x005F_`. That is what keeps the decode exact, and it changes the `class` of such a blueprint once.

The escape is applied in `_create_base_blueprint_structure` and reversed in `transform_bda_blueprint_to_idp_class_schema`, in `_convert_single_aws_blueprint`'s check for an existing class, and in the BDA results Lambda (`bda_document_class`) before the reported type is matched to a class. The Lambda also writes the class id, not the escaped value, into the `result.json` it stores for each section, because the SDK's result downloads and the test-set summaries read the class from that file; it decodes once, so an id that itself contains escape-shaped text is not decoded twice. That `document_class.type` in BDA's results is the blueprint's `class` was not measured here (no document was processed); the decode is the identity on any value without an escape, so it is harmless if it is not. `_process_single_class` fails a class whose escaped `class` would exceed 60 characters, naming the limit, instead of sending it. BDA classifies with the escaped value, so `Invoice — {EU}` is offered to BDA's classifier as `Invoice _x2014_ _x007B_EU_x007D_`. A blueprint written by an earlier release whose class id already contained the escape's shape decodes to a different id when read back; no catalog class contains `_x`.

### An integer is sent as a number

`CreateBlueprint` rejects `"type": "integer"` wherever it appears: on a leaf, on an array's `items`, and on a member of a definition. It accepts `number` in each of those places (measured; catalog blueprints use only `string`, `number` and `boolean`). Four classes of the shipped `ocr-benchmark` preset were rejected over it (issue #1755). `_convert_integer_types` runs over the finished blueprint and sends each one as `number`, appending `(a whole number)` to a leaf's instruction, or `(whole numbers)` to an array's, so the meaning reaches BDA. It visits only schema positions, so a property named `type` is not rewritten. An array of integers counts as a primitive array inside a definition (`_PRIMITIVE_ARRAY_ITEM_TYPES`), because it is sent as an array of numbers. A BDA → IDP sync reads such a field back as `number`, with the note in its description.

### A nullable type becomes a single type

A class field declared in JSON Schema's nullable form, such as
`"type": ["string", "null"]`, is sent with its one non-null type (`"string"`).
`collapse_nullable_types` does this at the start of
`_transform_json_schema_to_bedrock_blueprint`, before any step that compares a
field's `type` to one name, so `["array", "null"]` is converted as an array. A
blueprint field is always nullable already, because a value that is not on the
page comes back empty. A list with more than one non-null type has no blueprint
equivalent and becomes `"string"`. Bedrock Data Automation rejects a list-valued
`type` as an invalid schema; `to_textract_schema` collapses one the same way, so a
schema that reaches it by another route cannot raise on it.

### A class with nothing to send is skipped, with a warning

`CreateBlueprint` rejects a blueprint with no properties: an empty `properties`, none at all, or only `definitions` (measured). A class with no fields, or whose every field is dropped as unrepresentable, was sent anyway and failed. Three shipped preset classes did (issue #1755). `_skip_if_nothing_to_send` converts the class first, in its own drop recording, and when the blueprint would be empty it creates and updates nothing. The class's result is a `success` whose `warnings` carry the drops that emptied it and a final `empty_blueprint` entry naming the class, so it reaches the caller on the same channel as a dropped property. `classes_not_sent(statuses)` names such classes from a status list (by the `EMPTY_BLUEPRINT_WARNING` type), and every caller counts them apart from synced classes: the sync resolver names them in a `WARNING` sentence in each outcome's message, and the SDK returns them in `ConfigSyncBdaResult.unsent_classes` and `ConfigActivateResult.bda_unsent_classes`, which the CLI prints. Because no blueprint is created or updated for the class, a replace-mode sync removes a blueprint synced for it earlier, as it does for a deleted class; a merge-mode sync leaves it as it was. When the class is not skipped, the trial recording is discarded, so its drops are reported once, by the create or update that follows.

### Property names are sanitized at every object level

`_sanitize_property_names` removes characters outside `[a-zA-Z0-9_-]` from property names before the transform, recursing into nested objects and array items. An object or array that omits `"type"` is recursed into as well: an object is recognised by `properties` (`_is_inline_object`, the same test the transform hoists by) and an array by `items`. Before issue #1742 only a declared `"type": "object"` was recursed into, so an untyped inline object kept names such as `Name & Title` and the blueprint was rejected. A property that declares a scalar `type` is not recursed into, even with `properties` beside it.

The update check, `_check_for_updates`, sanitizes a copy of the class before transforming it, as the create and update paths do. It compares against a blueprint built from the sanitized class, so comparing the unsanitized one reported a change in every renamed property on every sync and re-versioned the blueprint each time (issue #1742).

### Every dropped property is a warning, not just a log line

BDA supports neither objects inside objects nor arrays whose items nest further, so the
transform drops those properties. A `$ref` member inside a definition is dropped as a
`nested_object` for the same reason: it nests one definition in another, and
`CreateBlueprint` was measured to reject it (issue #1742).

An array of a scalar type (`items: {"type": "string"}` and the like) is not dropped from a
definition: `CreateBlueprint` accepts it there, and catalog blueprints such as receipt carry
it. The exception is a definition that a top-level array uses as its `items`, where the same
member nests an array in an array and is rejected. Which use a definition gets is known only
once the blueprint is built, so `_drop_arrays_from_item_definitions` runs over the finished
blueprint and drops, and records, every array member of such a definition. Each drop is recorded in `_skipped_properties`, which
`_process_single_class` returns as per-class `warnings` and the sync resolver surfaces in
its response. The recorded `type` values are `nested_object`, `nested_array`,
`unsupported_characters` (see above), `empty_blueprint` (a whole class not sent; see above) and `invalid_property_schema` (a property whose value is not a JSON Schema object — `null`,
or a bare string — which cannot be described to BDA at all and used to fail the whole
class with a raw `TypeError`).

One known imprecision remains in that report: on the **update** path each dropped
property is recorded **twice**, because `_check_for_updates` runs the transform to diff
against the existing blueprint and the update itself runs it again, and nothing
de-duplicates.

**The class a drop is filed under is ambient, per thread, and per invocation.** The
recorder sits at the bottom of the transform's call tree, several frames below the method
that knows which class is being processed, so the label cannot practically be a
parameter — `_transform_json_schema_to_bedrock_blueprint` and the six helpers below it
are called from dozens of sites outside this module, all but one of them in tests, and a
*defaulted* parameter would reintroduce the silent path the label exists to close.
`_process_single_class` therefore opens a
`_recording_drops_for()` block around its whole body and `_record_skipped_property`
reads the recording in force, from a module-level `contextvars.ContextVar`.

⚠️ The reason it is a `ContextVar` and not an instance attribute is the shape of the
defect it replaced. A label on the instance is shared by every worker
`_process_classes_parallel` starts, and the collection *filtered* a shared list on that
label — so a drop labelled with a sibling's name did not arrive misfiled, it arrived
nowhere, and the class came back `success` with no warnings while a whole group of fields had
left its extraction contract. A new thread starts with an empty context, so a worker
cannot see or overwrite a sibling's label; resetting the token on exit is what stops one
worker's second class inheriting its first class's drops, which is the part a
`threading.local()` list would get wrong, because an executor reuses its threads. Both
properties are pinned in `TestDropsAreAttributedPerWorkerThread`, whose interleaving is
forced with a `threading.Barrier` rather than hoped for — the original defect did not
reproduce under natural scheduling.

`_skipped_properties` is still on the instance and still receives every drop, in order,
as a diagnostic record. Nothing reads it to decide what a class's warnings are. Outside
a recording — `BlueprintOptimizer`, or a direct call to one of the transform helpers —
a drop is logged and recorded there with a `class` of `None`.

### Failing to associate a blueprint fails its class

Creating a blueprint and then failing to write it into the project leaves it existing in
the account but absent from the extraction contract, so that document type is not
recognised. `_process_classes_parallel` and `_convert_aws_standard_blueprints_parallel`
therefore downgrade the affected classes to `status: failed` with the reason, rather
than reporting a clean sync.

The downgrade is **all-or-nothing**, and deliberately so: the association is one bulk
call, and nothing in its failure says which entries did not land. It is conservative in
the right direction but imprecise in one case — `bulk_update_data_automation_project`
*merges* into the project's existing list, so a class whose blueprint was already
associated and unchanged is still recognised, yet is downgraded too, and the message says
the association failed rather than that it could not be confirmed.

### An unchanged blueprint keeps the project's entry

The sync creates a blueprint version only for a class whose schema changed, so an
unchanged class reaches `bulk_update_data_automation_project` with no version. Both
backends merge each supplied entry over the one the project already holds: a field the
caller does not state (`blueprintVersion`, and on Bedrock Data Automation
`blueprintStage`) keeps the project's value, and a supplied version replaces it. A
re-sync therefore leaves the project's pinned versions as they were. The
`bedrock-data-automation` service model does not document what an entry with no
`blueprintVersion` selects, so the code never removes one the project has. A changed
class is therefore sent with its new version and the stage the project already held
(`LIVE` for a project this module created). That is the same combination
`create_blueprint_version` already sends, since `CreateBlueprintVersion` returns both
fields; the model does not say which of the two selects the blueprint when both are
present, and this has not been checked against the live service.

### The project ARN is read through one accessor

`dataAutomationProjectArn` is `Optional[str]`, because the service is also constructed
to create the project (`get_or_create_project_for_version`) and to run the schema
transforms, neither of which needs one. Every method that *does* need it reads
`self._project_arn`, which raises a `RuntimeError` naming the class and the missing ARN
rather than letting a `None` become a botocore `ParamValidationError` several frames
away. Assigning the attribute after construction is supported and is what the callers
that create the project do.

`bda_blueprint_service.py` and `schema_converter.py` carry
`# pyright: reportArgumentType=error`, which is off repo-wide. Both files are at zero
findings under it, so a new site that reads the attribute directly and passes it to an
**annotated** parameter fails `make typecheck`.

⚠️ That qualifier is the whole point of having two halves. Where the callee has no
annotations the type checker sees nothing: reverting one of the
`list_blueprints(self._project_arn, "LIVE")` calls to the raw attribute produces **zero**
diagnostics, because `BDABlueprintCreator.list_blueprints` is unannotated. The accessor
raising at runtime is what catches that case, and the pragma is what catches a site the
runtime tests do not exercise. Neither is sufficient alone, and the tests in
`TestProjectArnIsRequiredWhereItIsUsed` assert both — including that the pragma line is
still present, since deleting it leaves every gate green.

### Deletes are per-blueprint and their failures are returned

`_synchronize_deletes` removes the blueprints to be deleted from the project first —
BDA refuses to delete an associated blueprint — and then deletes them one at a time,
returning the ARNs it could not delete. Those are orphans that the project-scoped
retrieval can no longer see, so the sync records them on the profile's tracking row
(`OrphanedBlueprintArns` on `BdaProject#<version>` or `TextractInsightsProject#<version>`,
only when that row records the project the sync ran against), and
`cleanup_orphaned_blueprints` reads that record to find them. Note that
`BDABlueprintCreator.delete_blueprint` reports failure by returning `False` rather than
raising, so its return value is the signal to read. Only a blueprint named `<stack>-`
is a delete candidate, with the hyphen.

`create_blueprints_from_custom_configuration` puts that list on
`self.orphaned_blueprint_arns`, clearing it at the start of every sync so a caller cannot
read a previous sync's orphans as this one's. Each of its three callers surfaces it: the
`syncBdaIdp` resolver appends it to the response `message` (with the literal `WARNING`,
which is what stops the UI auto-dismissing the message), and the SDK returns it as
`ConfigSyncBdaResult.orphaned_blueprint_arns` and
`ConfigActivateResult.bda_orphaned_blueprint_arns`, which `idp-cli config-sync-blueprints` and
`config-activate` print.

### A profile that does not exist is refused, not read as empty

`get_configuration` answers `None` for a profile that does not exist, and the blueprint
operations used to read that as a profile with no classes. For
`cleanup_orphaned_blueprints` an empty class list means "keep nothing", so a mistyped
profile name deleted every blueprint the stack owns and reported success; a sync created
a project for the name, and `bda_to_idp` in replace mode wrote a profile record under
it. Both methods now read the profile first and refuse a missing one, or a falsy
`version` (which reads the bare `Config` key): the cleanup with a `success: False`
answer that deletes nothing, the sync by raising. `missing_profile_refusal(manager,
version, direction)` is the same check for a caller that has not built a service yet, and
returns the message; the `syncBdaIdp` resolver and `ConfigOperation.sync_bda` call it
before they resolve or create a project, so all three give the same message. A profile
that exists and declares no classes is not refused.

### The orphaned-blueprint cleanup deletes only what the stack owns

`cleanup_orphaned_blueprints(version)` deletes a blueprint only when all of these hold:

- this stack owns it: the profile's project is one a tracking row of this stack's
  configuration table records and that project associates the blueprint in its LIVE
  stage, or a tracking row records it in `OrphanedBlueprintArns`;
- its name starts with `<stack>-` and it is not AWS-managed;
- no class of the profile accounts for it;
- no other project in the account associates it, in either stage
  (`blueprints_associated_by_projects` on the backend, which lists every BDA project
  with `projectStageFilter=ALL`, or every Textract Insights project).

A name prefix alone is not ownership: `IDP1-` also starts every blueprint of a stack
named `IDP1-TF`, and the cleanup used to delete those (#3101). A blueprint named for this
stack that neither an owned project associates nor a row records is therefore left in
place, because nothing that can be read ties it to this stack rather than to one whose
name extends it. Every read the decision needs fails the cleanup closed: nothing is
deleted. When the profile's project is not one the stack recorded (a profile can link
any project in the account), the cleanup refuses with `success: False` and examines none
of its blueprints, and the sync records nothing for it, so its orphans are the user's to
delete. A recorded orphan is cleared from the row once it is deleted, and one whose
delete fails is recorded again.

⚠️ **`cleanup_orphaned_blueprints` is reached by a direction that is not a sync, and it
has two callers now rather than one.** `ConfigOperation.sync_bda` takes
`direction="cleanup_orphaned"` and branches to it *in process*, the same way it reaches
the three sync directions — it does not invoke the `syncBdaIdp` resolver, which has its
own branch to the same method. `idp-cli config-sync-blueprints --direction cleanup-orphaned` is
not a third caller: it goes through the SDK. So a change to this method's return shape
has to be read against both.

⚠️ **The two callers do not validate the profile the same way.** The SDK refuses a
`version` that names no configuration profile before calling this method, because this
method reduces a `get_configuration` answering `None` to an empty expected-prefix set
and then deletes every blueprint the stack owns while returning `success=True`. The resolver has no such check. Do not read the SDK's refusal as a
property of this method. The keys the callers subscript are `success`, `message`,
`deleted_count` and `failed_count`; the SDK reports the last two on
`ConfigSyncBdaResult.cleanup_deleted_count` / `cleanup_failed_count` and deliberately
not on `classes_synced` / `classes_failed`, since the cleanup processes no classes and a
blueprint counted as a synced class is a wrong answer rather than an imprecise one.

The SDK branch sits *after* the project-ARN resolution, matching the resolver's
placement, because the cleanup disassociates before deleting and so needs a project to
disassociate from.

⚠️ **The failure paths are the ones to get right, and they are the ones that are easy to
miss.** The deletes run *before* the last two steps of a sync — the AWS-standard-blueprint
disassociation and the write-back of sanitized classes, both of which can raise — so a
sync that failed, aborted an activation, or threw can all have left a blueprint behind,
and each is more likely to have done so than a clean run. Three consequences, each
pinned by a test:

- every result-building branch reachable after a sync carries the list, including the
  ones that report failure — in `ConfigOperation.activate` that means four returns, and
  the one that legitimately omits it is the pre-sync "version does not exist" answer;
- the three exception handlers read it **off the service** rather than from a local,
  because the local is assigned after the sync call returns and on those paths it never
  was. `activate`'s outermost handler is the one to watch: `manager.activate_version()`
  runs outside the BDA block, so a throttle on that write arrives there, after a sync
  that completed. The locals it names are therefore bound before the `try`, since a
  `NameError` raised inside an exception handler replaces the error the caller needs;
- the resolver's total-failure branch puts the text on `error.message` as well as on
  `message`, because the web UI's failure path renders `error.message` and falls back to
  `message` only when it is absent — text placed only on `message` there is in the
  response and invisible.

⚠️ **Not an entry in the per-class status list**, which is what the "surface it like a
skipped property" instinct suggests. Every consumer of that list *counts* it —
`classes_synced` / `classes_failed` in the SDK, `processedClasses` in the resolver — so an
entry for something that is not a document class would report a class as unsynced when
every class synced. An orphan is outstanding *cleanup*, not a failed class, and saying
otherwise sends the user to re-run a sync that will not remove it.

## Blueprint Optimization

The `BlueprintOptimizer` class uses the BDA `InvokeBlueprintOptimizationAsync` API to improve extraction accuracy by comparing results against ground truth data.

### Usage

```python
from idp_common.blueprints.optimizer import BlueprintOptimizer, OptimizationStatus
from idp_common.blueprints.service import BlueprintService
from idp_common.blueprints.bda_backend import BDABlueprintCreator
from idp_common.config.configuration_manager import ConfigurationManager

optimizer = BlueprintOptimizer(
    blueprint_service=BlueprintService(),
    blueprint_creator=BDABlueprintCreator(),
    config_manager=ConfigurationManager(),
)

result = optimizer.optimize(
    class_schema=class_schema,       # IDP JSON Schema dict
    document_key="path/to/doc.pdf",  # S3 key for sample document
    ground_truth_key="path/to/gt.json",  # S3 key for ground truth
    bucket="my-bucket",
    version="default",
    status_callback=lambda msg: print(msg),  # Optional progress callback
)

if result.status == OptimizationStatus.IMPROVED:
    print(f"Accuracy improved: {result.before_metrics.exact_match:.2f} → {result.after_metrics.exact_match:.2f}")
elif result.status == OptimizationStatus.NO_IMPROVEMENT:
    print("No improvement detected, original schema kept")
elif result.status == OptimizationStatus.FAILED:
    print(f"Optimization failed: {result.error_message}")
```

### Key Behaviors

- **Blueprint Reuse**: Looks up existing blueprints in the BDA project before creating new ones
- **Standard Naming**: New blueprints follow `{StackName}-{ClassName}-{hash}` convention
- **LIVE Stage**: Blueprints are created and referenced in `LIVE` stage
- **S3 Retry**: Results fetched with retry logic (10 attempts, 2s delay) for S3 eventual consistency
- **Polling**: Exponential backoff from 5s to 30s, 15-minute timeout
