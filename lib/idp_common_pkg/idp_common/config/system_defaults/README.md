# System Defaults

This directory contains the default configuration files for the IDP Accelerator. These defaults are used as the base for all deployments, with pattern-specific and user-specific overrides applied on top.

## Modular Architecture

The defaults are organized into individual section files for maximum flexibility:

```
system_defaults/
   base.yaml                   # Composite (includes all modules)
   base-notes.yaml             # Configuration notes/description
   base-classes.yaml           # Document class definitions
   base-ocr.yaml               # Textract OCR configuration
   base-classification.yaml    # LLM classification settings
   base-extraction.yaml        # LLM extraction settings
   base-confidence.yaml        # Per-field confidence assessment + the Review Routing switch and thresholds (hitl)
   base-routing.yaml           # Review routing table (built-in routing rules, with their actions and reasons)
   base-geometry.yaml          # Field bounding-box geometry mode
   base-summarization.yaml     # Document summarization
   base-chat.yaml              # Chat-with-Document (interactive Q&A)
   base-evaluation.yaml        # Evaluation/testing
   base-rule-validation.yaml   # Policy rule validation settings
   base-agents.yaml            # Error analyzer, chat companion
   base-discovery.yaml         # Schema discovery
   base-rule-discovery.yaml    # Rule discovery from policy documents
   pattern-1.yaml              # Blueprint mode root (selective inheritance)
   pattern-2.yaml              # Pipeline mode root (full inheritance)
   prompts/classification/     # One file per default classification prompt
   README.md
```

`pattern-1.yaml` and `pattern-2.yaml` are the two inheritance roots, one per
processing mode: `pattern-1.yaml` is **Blueprint mode** (`use_aws_blueprints: true`) and
`pattern-2.yaml` is **pipeline mode** (`use_aws_blueprints: false`). Those filenames, the
`pattern=` keyword on `load_system_defaults()` / `merge_config_with_defaults()` /
`validate_config()`, the `VALID_PATTERNS` list in `merge_utils.py`, and the SDK's
`PATTERN_1` / `PATTERN_2` constants are all historical names for the two modes and
are the identifiers the code uses today. The stack picks the root from `use_aws_blueprints`.

## Inheritance System

Pattern files use `_inherits` directive to declare which modules to include:

### Full inheritance — `pattern-2.yaml` (pipeline mode)
```yaml
# Pipeline mode needs everything
_inherits: base.yaml
```
Which is equivalent to:
```yaml
_inherits:
  - base-notes.yaml
  - base-classes.yaml
  - base-ocr.yaml
  - base-classification.yaml
  - base-extraction.yaml
  - base-confidence.yaml
  - base-routing.yaml
  - base-geometry.yaml
  - base-summarization.yaml
  - base-chat.yaml
  - base-evaluation.yaml
  - base-rule-validation.yaml
  - base-agents.yaml
  - base-discovery.yaml
  - base-rule-discovery.yaml
```

### Selective inheritance — `pattern-1.yaml` (Blueprint mode)
```yaml
# Blueprint mode - excludes OCR, classification, extraction
_inherits:
  - base-notes.yaml
  - base-classes.yaml
  - base-confidence.yaml
  - base-routing.yaml
  - base-geometry.yaml
  - base-summarization.yaml
  - base-evaluation.yaml
  - base-agents.yaml
  - base-discovery.yaml
```

BDA handles OCR, classification, and extraction internally, so it doesn't inherit those modules.

`base-confidence.yaml` and `base-geometry.yaml` are inherited even though `extraction`
is not: from v0.6 onward, per-field confidence lives at `extraction.confidence`,
bounding-box geometry at `extraction.geometry` and the review thresholds at top-level
`hitl`, so those two modules contribute only those sub-sections and none of the LLM
extraction settings BDA does not use. Keeping both is what gives Blueprint mode the same
confidence, geometry and HITL defaults as pipeline mode.

`base-routing.yaml` is inherited by both roots. The routing table is evaluated in
Blueprint mode as it is in pipeline mode, and its values equal the `RoutingConfig` model
default: the built-in routing rules, `builtin-extraction-failed` first, then
`builtin-confidence-alerts` and `builtin-missing-required`. A profile or a pinned
revision that holds no `routing` section takes the table the `default` profile
holds, as it takes every setting it lacks (#1955): the built-in routing rules
unless an Admin changed `default`'s. Each
routing rule in it is written in full: its conditions, its `actions` (a list; the
one action type, `review_queue`, names a review queue, and `[]` means no review) and
its `reason`, the text the reviewer reads, whose `{input}` placeholders take the
document's values. The reasons are the same texts as
`routing_models.BUILTIN_EXTRACTION_FAILED_REASON`, `BUILTIN_CONFIDENCE_REASON` and
`BUILTIN_MISSING_REQUIRED_REASON`,
and the value-parity test compares the section whole, so change both together.

**The Review Routing switch is off here on purpose.** `hitl.enabled` in
`base-confidence.yaml` is `false`, as the model default is, so an upgraded stack
reads as it did. A profile or a pinned revision that does not hold the key takes
the value the `default` profile has (#1955), which a stack update leaves as it is.
A newly created stack that has review queues
gets it on from the stack-deployment custom resource, not from these files; see
[The Review Routing switch](../README.md#the-review-routing-switch).

## Module Contents

| Module | Section | Description | Used By |
|--------|---------|-------------|---------|
| `base-notes.yaml` | `notes` | Configuration description | Both modes |
| `base-classes.yaml` | `classes` | Document class definitions | Both modes |
| `base-ocr.yaml` | `ocr` | Textract OCR | Pipeline mode |
| `base-classification.yaml` | `classification` | LLM classification | Pipeline mode |
| `base-extraction.yaml` | `extraction` | LLM extraction | Pipeline mode |
| `base-confidence.yaml` | `extraction.confidence`, `hitl` | Per-field confidence scoring; the Review Routing switch (`hitl.enabled`) and review thresholds | Both modes |
| `base-routing.yaml` | `routing` | Review routing table with the built-in routing rules | Both modes |
| `base-geometry.yaml` | `extraction.geometry` | Field bounding-box geometry | Both modes |
| `base-summarization.yaml` | `summarization` | Doc summarization | Both modes |
| `base-chat.yaml` | `chat` | Chat-with-Document | Pipeline mode |
| `base-evaluation.yaml` | `evaluation` | Testing/evaluation | Both modes |
| `base-rule-validation.yaml` | `rule_validation` | Rule validation | Pipeline mode |
| `base-agents.yaml` | `agents` | Error analyzer, chat | Both modes |
| `base-discovery.yaml` | `discovery` | Schema discovery | Both modes |
| `base-rule-discovery.yaml` | `discovery.rules` | Rule discovery from policy documents | Pipeline mode |

## Default prompts in their own files

Each default classification prompt is a file under `prompts/classification/`,
named by its key path under `classification` — for example
`prompts/classification/combined.page.task_prompt.txt` holds
`classification.combined.page.task_prompt`. In `base-classification.yaml` the key
holds a reference instead of the text:

```yaml
task_prompt: {_file: prompts/classification/combined.page.task_prompt.txt}
```

`load_system_defaults()` replaces each `{_file: ...}` mapping with the file's text,
less one trailing newline, as it reads each defaults file and before anything is
inherited or merged. So the merged defaults, a preset merged over them, the stored
Default configuration and anything exported or generated from them carry the prompt
text, exactly as they did when the prompts were inline. To read one file on its own
with its references resolved, use `merge_utils.load_system_defaults_file(name)`;
reading the YAML directly returns the `{_file: ...}` mappings.

The rules the loader enforces:

- A reference is only resolved in the shipped defaults. A user or preset
  configuration is never resolved, so no configuration can make the loader read a
  file.
- The path is relative to this directory, must stay inside `prompts/` (after
  symlinks are followed) and must end in `.txt`. Those are the files the package
  ships: `pyproject.toml` `package-data` and `MANIFEST.in` both include
  `prompts/**/*.txt`, and every Lambda image that uses `idp_common` installs it
  from the wheel the publish builds from the checkout.
- A `{_file: ...}` mapping must hold no other key.

The files are `.txt` rather than `.md` on purpose. GitHub renders a `.md` file as
Markdown, which drops the prompts' `<tags>` and turns `<<CACHEPOINT>>` into `<>`,
so a help-text link to the default prompt would show a different prompt from the
one that is sent. The package data also names only `prompts/**/*.txt` under
`prompts/`, so a `.md` prompt would not be in the wheel the images install.

When you change a default prompt on purpose, update its SHA-256 in
`tests/unit/config/test_default_prompt_files.py`, which pins every prompt's text.
Only classification uses this layout so far; the other `base-*.yaml` files still
hold their prompts inline.

## Merge Priority

Configuration values are merged in this priority order (highest first):

1. **User's custom config** - Values explicitly set by the user
2. **Mode root file** - Values in `pattern-1.yaml` / `pattern-2.yaml`
3. **Inherited modules** - Values from base-*.yaml files
4. **Pydantic defaults** - Code-level fallbacks

## Using with CLI

```bash
# Generate minimal config template
idp-cli config-create --features min --output config.yaml

# Generate config with specific sections (comma-separated, as ONE argument)
idp-cli config-create --features "ocr,classification,extraction" --output config.yaml

# Validate config
idp-cli config-validate --config-file ./config.yaml

# Deploy (automatically merges with defaults)
idp-cli deploy --stack-name my-idp --custom-config ./config.yaml --wait

# Download config from deployed stack
idp-cli config-download --stack-name my-stack --output config.yaml
```

`config-create` exposes no mode selector, so it always generates from the
`pattern-2.yaml` (pipeline mode) defaults. To build a template against the
`pattern-1.yaml` (Blueprint mode) defaults, call `IDPClient().config.create(pattern="pattern-1")`
from the SDK, or `idp_common.config.merge_utils.generate_config_template(pattern="pattern-1")`
directly.

`generate_config_template` takes a feature-set name (`min`, `core`, `all`) or a
**list** of section names; the comma-separated string form is the SDK's
(`config.create` / `config.parse_features`), which the CLI calls. A section is a
top-level key of the pattern's defaults holding a mapping or a list
(`template_sections(pattern)`). A preset skips a section the pattern lacks, but a
list naming one, or naming anything that is not a section, raises `ValueError`
listing the valid sections. `min` writes `enabled: false` for summarization and
evaluation and copies `extraction`, so confidence scoring
(`extraction.confidence.mode`) stays at its default `separate`. A section the defaults
leave empty is not written: `classes` is `[]` in the defaults, and an uploaded
file replaces a list rather than merging it, so writing it would empty the
profile's classes; a request naming only such sections (`["classes"]`) raises
`ValueError`, since the file would hold nothing else. `all` is every section except
`hitl`, `chat`, `rule_validation` and `routing`: an uploaded template is merged over
the deployment's configuration, so every setting it writes is reset to its default
there, and those are left out so the reset cannot also switch Review Routing, chat or
policy rule validation on or off, or replace a profile's routing rules with the
built-in table. The header comment lists the sections the file
copies, switches off and leaves out.

A Blueprint-mode template (`pattern="pattern-1"`) also writes
`use_aws_blueprints: true`. `pattern_for_config(config)` is the one reading of that
flag into a pattern, and the readers that are not given a pattern use it: the SDK's
`config.validate` (so `idp-cli config-validate`) and `config.upload` validation, the
`deploy --custom-config` merge, the stack's
`UpdateConfiguration` custom resource (through its `detect_pattern_from_config`
wrapper), and
`get_minimal_config` below. `validate_config` itself merges over the pattern its
caller passes. The flag also lands in the stored profile, which is what the pipeline
branches on, so without it the template was stored as Pipeline mode. A Pipeline-mode
template leaves the flag out, so uploading it over a Blueprint-mode profile keeps that
profile's mode.

`get_minimal_config(config, pattern=None)` is the reverse direction, what
`idp-cli config-download --format minimal` writes: the values of `config` that differ
from the defaults its mode selects (or `pattern` names). It always keeps the keys that
say which defaults the rest is a diff against: `use_aws_blueprints` as a bool (a
source holding only `use_bda` is written with the current name), `blueprint_service`
in Blueprint mode, and every value the two roots hold differently, derived from the
two files (today `notes` besides the flag). Without them a Blueprint-mode file
uploaded over the stack's Pipeline-mode default profile became a Pipeline-mode
profile ([#2905](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/2905)).
Any other value equal to the defaults takes the value of whatever the file is merged
over, so the full configuration is the exact copy.

## Example: Minimal User Config

Users only need to specify what differs from defaults:

```yaml
# my-config.yaml - minimal pipeline-mode config
notes: "My lending package processor"

classification:
  combined:
    llm:
      model: us.amazon.nova-lite-v1:0

extraction:
  model: us.amazon.nova-lite-v1:0

classes:
  - $id: W2
    type: object
    x-aws-idp-document-type: W2 Tax Form
    properties:
      employer_name:
        type: string
      employee_name:
        type: string
```

Everything else (OCR settings, prompts, confidence config, agents, etc.) comes from system defaults.