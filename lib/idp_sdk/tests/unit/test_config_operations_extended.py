# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""`operations/config.py` exercised against a real (moto) stack, end to end.

`ConfigOperation` is the whole programmatic surface for Configuration Profiles:
generate a template, validate a file, upload it, list what a stack holds,
activate one, download it back (head or an exact revision), delete it, and sync
BDA blueprints from it. Every one of those methods resolves the stack's
`ConfigurationTable` and `ConfigurationBucket` out of CloudFormation, exports
them into the environment, and then hands the work to `idp_common`'s
`ConfigurationManager`.

**What shaped this file: the mocks were hiding the part that matters.** The
pre-existing tests replace `ConfigurationManager` with a `MagicMock`, which
accepts any call, records it, and stores nothing. A `MagicMock` cannot tell you
that a profile was written under the wrong key, that `Managed` landed as the
string `"False"`, that activation stored `IsActive` on the wrong item, or that an
aborted BDA sync activated the profile anyway — and those are the failures that
produce no error message.

So the bulk of this file builds a **real** CloudFormation stack in `moto` whose
template declares a real DynamoDB table with the production key schema
(`Configuration` as the hash key) and a real S3 bucket, runs the operation, and
then reads the item back with `get_item` and asserts the stored attributes **and
their types**. The revision bodies really are gzipped into S3 by
`ConfigRevisionStore`, so `download(config_revision=...)` really does round-trip
through it.

Narrow patching is used in two places where a real fake cannot reach: the BDA
blueprint service, which talks to Bedrock Data Automation, and a handful of
single `ConfigurationManager` methods forced to raise so the operation's error
handling is exercised with a specific exception type. In both cases the
assertions are on the arguments passed and on the state left in DynamoDB
afterwards, not on the fact that a mock was called.

Coverage that is deliberately not repeated here: `upload()`'s revision reporting
and the download-by-revision path (`test_config_revisions_api.py`), the
"every construction site passes a region" invariant
(`test_config_operations_region.py`), and the managed-config rejection
(`test_config_operations.py`).
"""

from __future__ import annotations

import contextlib
import json
import os
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import boto3
import pytest
import yaml
from botocore.exceptions import ClientError
from moto import mock_aws

from idp_sdk import IDPClient
from idp_sdk.exceptions import IDPResourceNotFoundError, IDPValidationError
from idp_sdk.models import (
    ConfigCreateResult,
    ConfigDownloadResult,
    ConfigMigrateResult,
    ConfigSyncBdaResult,
    ConfigValidationResult,
)
from idp_sdk.operations.config import ConfigOperation

# The two logical IDs `_configure_config_env` looks for, with the production key
# schema. `Configuration` as a single hash key is what `ConfigurationManager`
# writes against, so a wrong schema here fails loudly instead of silently
# accepting whatever shape the code sends.
STACK_TEMPLATE = {
    "AWSTemplateFormatVersion": "2010-09-09",
    "Resources": {
        "ConfigurationTable": {
            "Type": "AWS::DynamoDB::Table",
            "Properties": {
                "KeySchema": [{"AttributeName": "Configuration", "KeyType": "HASH"}],
                "AttributeDefinitions": [
                    {"AttributeName": "Configuration", "AttributeType": "S"}
                ],
                "BillingMode": "PAY_PER_REQUEST",
            },
        },
        "ConfigurationBucket": {"Type": "AWS::S3::Bucket"},
    },
}

# A stack whose configuration table exists but whose Configuration bucket does
# not: an older deployment, where revision history is unavailable.
STACK_TEMPLATE_NO_BUCKET = {
    "AWSTemplateFormatVersion": "2010-09-09",
    "Resources": {
        "ConfigurationTable": STACK_TEMPLATE["Resources"]["ConfigurationTable"]
    },
}

# A stack with neither: nothing for the config layer to attach to.
STACK_TEMPLATE_EMPTY = {
    "AWSTemplateFormatVersion": "2010-09-09",
    "Resources": {"Unrelated": {"Type": "AWS::SQS::Queue"}},
}

STACK = "idp-cfg"


@pytest.fixture
def config_env(monkeypatch):
    """Start each test with none of the variables a stack's values could live in.

    The operations bind the stack's table, bucket and Region per call
    (`idp_common.deployment_env`) and write none of them to `os.environ`; the
    tests that call `_configure_config_env` directly run it through `_bound`, so
    nothing is left bound in the test's context either. Clearing the variables
    here means a test cannot pass by reading a value another test or the shell
    left behind.
    """
    for name in ("CONFIGURATION_TABLE_NAME", "CONFIGURATION_BUCKET", "STACK_NAME"):
        monkeypatch.delenv(name, raising=False)


def _bound(operation, stack: str = STACK):
    """Run `_configure_config_env` in a copied context and return what it bound.

    Returns `(table, values)`, where `values` is what `idp_common.deployment_env`
    answers for each scoped variable inside that context. The copy is discarded,
    so the test's own context is left as it was.
    """
    import contextvars

    from idp_common import deployment_env

    def run():
        table = operation._configure_config_env(stack)
        return table, {
            name: deployment_env.getenv(name)
            for name in deployment_env.SCOPED_VARIABLES
        }

    return contextvars.copy_context().run(run)


def _physical_id(region: str, stack: str, logical_id: str) -> str:
    """A stack resource's physical id, for tests with more than one stack."""
    return boto3.client("cloudformation", region_name=region).describe_stack_resource(
        StackName=stack, LogicalResourceId=logical_id
    )["StackResourceDetail"]["PhysicalResourceId"]


def _create_stack(region: str, template: dict = STACK_TEMPLATE, name: str = STACK):
    boto3.client("cloudformation", region_name=region).create_stack(
        StackName=name, TemplateBody=json.dumps(template)
    )


def _table(region: str):
    """The one DynamoDB table CloudFormation created, as a boto3 resource."""
    names = boto3.client("dynamodb", region_name=region).list_tables()["TableNames"]
    assert len(names) == 1, f"expected exactly one table, got {names}"
    return boto3.resource("dynamodb", region_name=region).Table(names[0])


def _item(region: str, key: str):
    return _table(region).get_item(Key={"Configuration": key}).get("Item")


def _write_config(path: Path, **body) -> str:
    path.write_text(yaml.dump(body or {"classes": []}), encoding="utf-8")
    return str(path)


def _client(region: str) -> IDPClient:
    return IDPClient(stack_name=STACK, region=region)


@contextlib.contextmanager
def _modules_absent(*names: str):
    """Make importing `names`, and anything under them, fail as a real absence does.

    A module that is not there is refused by the import machinery, so the import
    machinery is what this replaces: a ``sys.meta_path`` finder raising
    ``ModuleNotFoundError: No module named '<name>'`` — the same type, message and
    ``name`` attribute an absent module produces on an ``import``. Whatever is
    already in ``sys.modules`` under those names is evicted for the duration, or the
    refusal is never reached, and restored afterwards so the rest of the session is
    unaffected. It is the *import* route this reproduces: a real top-level absence
    makes ``importlib.util.find_spec`` return None where this raises, which nothing
    on the path under test does.

    ``patch.dict(sys.modules, {name: None})`` is the shorter spelling and is a
    *different* fixture, which is why one test below uses it deliberately: it raises
    "import of <name> halted; None in sys.modules" rather than "No module named", and
    it leaves the parent package loaded, so it cannot produce the shape a cold process
    sees — where ``idp_common.config`` is itself unimportable because its ``__init__``
    imports the missing submodule. The guard under test has to be about ImportError
    rather than about either message, so both spellings are asserted.
    """

    def _matches(key: str) -> bool:
        return any(key == name or key.startswith(name + ".") for name in names)

    class _Refuse:
        def find_spec(self, fullname, path=None, target=None):
            if _matches(fullname):
                raise ModuleNotFoundError(
                    f"No module named '{fullname}'", name=fullname
                )
            return None

    evicted = {key: module for key, module in sys.modules.items() if _matches(key)}
    finder = _Refuse()
    for key in evicted:
        del sys.modules[key]
    sys.meta_path.insert(0, finder)
    try:
        yield
    finally:
        sys.meta_path.remove(finder)
        for key in [key for key in sys.modules if _matches(key)]:
            del sys.modules[key]
        sys.modules.update(evicted)


# --------------------------------------------------------------------------
# create() and validate() — no stack, no AWS
# --------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.config
class TestCreate:
    def test_a_comma_separated_section_list_is_split(self):
        """`features="classification,summarization"` is two section names.

        The split is what turns the CLI's `--features a,b` into the list
        `generate_config_template` expects, and it is load-bearing rather than
        cosmetic: handed the unsplit string the generator refuses it outright,
        which is asserted here directly so the reason the split exists is visible.
        """
        from idp_common.config.merge_utils import generate_config_template

        several = IDPClient().config.create(features="classification,summarization")

        assert isinstance(several, ConfigCreateResult)
        loaded = yaml.safe_load(several.yaml_content)
        assert "classification" in loaded and "summarization" in loaded
        assert "extraction" not in loaded

        with pytest.raises(ValueError, match="Invalid feature set"):
            generate_config_template(
                features="classification,summarization",
                pattern="pattern-2",
                include_prompts=False,
                include_comments=True,
            )

    def test_whitespace_around_a_feature_name_is_tolerated(self):
        """`--features "classification, summarization"` is what a shell user types."""
        padded = IDPClient().config.create(features=" classification , summarization ")
        tight = IDPClient().config.create(features="classification,summarization")

        assert padded.yaml_content == tight.yaml_content
        assert IDPClient().config.create(features=" min ").yaml_content == (
            IDPClient().config.create(features="min").yaml_content
        )

    def test_a_single_section_name_is_read_like_a_one_item_list(self):
        """No comma is needed to name one section (#1709)."""
        single = IDPClient().config.create(features="summarization")
        listed = IDPClient().config.create(features="summarization,")

        assert single.yaml_content == listed.yaml_content
        assert set(yaml.safe_load(single.yaml_content)) == {"notes", "summarization"}

    @pytest.mark.parametrize(
        "features",
        ["classification,extration", "extration", "min,summarization", "everything"],
    )
    def test_an_unknown_name_is_refused_rather_than_dropped(self, features):
        """A one-letter typo used to produce a template missing the section,
        reported as a success; `min,summarization` used to mean summarization
        alone, the preset name dropped without a word (#1709)."""
        from idp_sdk.exceptions import IDPValidationError

        with pytest.raises(IDPValidationError, match="Unknown configuration section"):
            IDPClient().config.create(features=features)

    @pytest.mark.parametrize("features", ["classes", ["classes"], "classes, classes"])
    def test_a_request_for_only_empty_sections_is_refused(self, features):
        """`classes` is empty in the defaults; writing `classes: []` emptied a
        profile's classes on upload, and a notes-only file is nothing (#1720)."""
        from idp_sdk.exceptions import IDPValidationError

        with pytest.raises(IDPValidationError, match="Nothing to generate: classes"):
            IDPClient().config.create(features=features)

    def test_combining_a_preset_with_sections_says_why_it_is_refused(self):
        from idp_sdk.exceptions import IDPValidationError

        with pytest.raises(IDPValidationError, match="cannot be combined"):
            IDPClient().config.create(features="min,summarization")

    @pytest.mark.parametrize("features", ["", ",", " , ,"])
    def test_a_value_naming_no_section_is_refused(self, features):
        from idp_sdk.exceptions import IDPValidationError

        with pytest.raises(IDPValidationError, match="contains no section names"):
            IDPClient().config.create(features=features)

    def test_parse_features_reads_presets_and_lists(self):
        parse = IDPClient().config.parse_features
        assert parse("all") == "all"
        assert parse(" core ") == "core"
        assert parse("min,") == "min", "a trailing comma is harmless for a preset too"
        assert parse("ocr") == ["ocr"]
        assert parse("ocr,,classes,") == ["ocr", "classes"]
        assert parse(["ocr", " classes "]) == ["ocr", "classes"]
        assert parse(("ocr",)) == ["ocr"]

    @pytest.mark.parametrize(
        "features", [["classification", "extraction"], ("extraction",)]
    )
    def test_a_list_of_sections_is_accepted_as_before(self, features):
        """The generator always took a list, and callers passed one through the SDK."""
        as_list = IDPClient().config.create(features=features)
        as_text = IDPClient().config.create(features=",".join(features))

        assert as_list.yaml_content == as_text.yaml_content

    @pytest.mark.parametrize("features", [None, 3, ["ocr", 3]])
    def test_a_value_of_the_wrong_type_is_a_validation_error(self, features):
        from idp_sdk.exceptions import IDPValidationError

        with pytest.raises(IDPValidationError, match="features must be"):
            IDPClient().config.create(features=features)

    def test_an_empty_list_is_a_validation_error(self):
        from idp_sdk.exceptions import IDPValidationError

        with pytest.raises(IDPValidationError, match="No sections requested"):
            IDPClient().config.create(features=[" "])

    def test_an_unknown_pattern_is_a_validation_error(self):
        from idp_sdk.exceptions import IDPValidationError

        with pytest.raises(IDPValidationError, match="Invalid pattern"):
            IDPClient().config.create(features="min", pattern="pattern-9")

    def test_the_generated_template_is_written_and_reparses(self, tmp_path):
        output = tmp_path / "config.yaml"

        result = IDPClient().config.create(features="min", output=str(output))

        assert result.output_path == str(output)
        assert yaml.safe_load(output.read_text(encoding="utf-8")) == yaml.safe_load(
            result.yaml_content
        )

    def test_no_output_path_writes_nothing(self, tmp_path):
        result = IDPClient().config.create(features="min")

        assert result.output_path is None
        assert list(tmp_path.iterdir()) == []


@pytest.mark.unit
@pytest.mark.config
class TestValidate:
    @pytest.mark.parametrize(
        "flag,expected",
        [(True, "pattern-1"), (False, "pattern-2"), (None, "pattern-2")],
    )
    def test_the_defaults_follow_the_mode_the_file_states(
        self, flag, expected, tmp_path
    ):
        """With no `pattern`, the file is validated against its own mode's defaults.

        `config-validate` and `config-upload` used to check every file against the
        Pipeline defaults, so a Blueprint-mode file was checked as a configuration
        it would not run as (#2905). The defaults `validate_config` is handed are
        what is asserted, because the merged result alone cannot tell the two
        apart for every file.
        """
        body = {"classes": []}
        if flag is not None:
            body["use_aws_blueprints"] = flag
        config = tmp_path / "c.yaml"
        config.write_text(yaml.dump(body), encoding="utf-8")

        from idp_common.config import merge_utils

        seen = []
        real = merge_utils.validate_config

        def _spy(user_config, pattern="pattern-2", **kwargs):
            seen.append(pattern)
            return real(user_config, pattern=pattern, **kwargs)

        with patch.object(merge_utils, "validate_config", side_effect=_spy):
            result = IDPClient().config.validate(str(config))
            explicit = IDPClient().config.validate(str(config), pattern="pattern-2")

        assert result.document_loaded and explicit.document_loaded
        assert seen == [expected, "pattern-2"], "an explicit pattern still wins"

    def test_broken_yaml_is_reported_as_a_syntax_error(self, tmp_path):
        """The message has to name YAML, or the user hunts for a schema problem."""
        bad = tmp_path / "broken.yaml"
        bad.write_text("classes: [unclosed\n  nested: {", encoding="utf-8")

        result = IDPClient().config.validate(str(bad))

        assert isinstance(result, ConfigValidationResult)
        assert result.valid is False
        assert len(result.errors) == 1
        assert result.errors[0].startswith("YAML syntax error:")

    def test_an_unreadable_file_is_reported_without_raising(self, tmp_path):
        """A typo'd path must not surface as a traceback from deep in a loader."""
        result = IDPClient().config.validate(str(tmp_path / "absent.yaml"))

        assert result.valid is False
        assert result.errors[0].startswith("Failed to load file:")

    def test_a_schema_violation_is_reported_as_invalid(self, tmp_path):
        config = tmp_path / "c.yaml"
        config.write_text("ocr: not-a-mapping\n", encoding="utf-8")

        result = IDPClient().config.validate(str(config))

        assert result.valid is False
        assert any("ocr" in error for error in result.errors)

    def test_deprecated_and_unknown_top_level_fields_are_separated(self, tmp_path):
        """The two lists mean different things to a caller.

        A deprecated field is one the pipeline used to honour and now ignores —
        the config is still correct, just carrying dead weight. An unknown field
        is very likely a typo, and the value the user meant to set is not set at
        all. Collapsing them into one list loses that distinction, and `strict`
        mode is documented to let the caller fail on them.
        """
        config = tmp_path / "c.yaml"
        config.write_text(
            yaml.dump({"classes": [], "output_bucket": "b", "clasification": {}}),
            encoding="utf-8",
        )

        result = IDPClient().config.validate(str(config))

        assert result.deprecated_fields == ["output_bucket"]
        assert result.unknown_fields == ["clasification"]
        # The prose comes from `idp_common`'s `_validate_ignored_keys`, the single
        # reporter both this method and `idp_cli`'s `config-validate` now consume.
        # Asserting on it here is what pins that the SDK forwards the warnings
        # rather than re-deriving its own set, which is what it used to do — a raw
        # `set(config) - set(IDPConfig.model_fields)` that named two keys the
        # loader honours.
        assert any(
            "Deprecated configuration key 'output_bucket'" in w for w in result.warnings
        )
        assert any(
            "Unknown configuration key 'clasification'" in w for w in result.warnings
        )
        # The nearest declared field, which only the central reporter knows.
        assert any("Did you mean 'classification'?" in w for w in result.warnings)

    def test_a_clean_config_reports_neither(self, tmp_path):
        config = tmp_path / "c.yaml"
        config.write_text(yaml.dump({"classes": [], "notes": "fine"}), encoding="utf-8")

        result = IDPClient().config.validate(str(config))

        assert result.valid is True
        assert result.deprecated_fields == []
        assert result.unknown_fields == []

    def test_show_merged_controls_whether_the_merged_config_is_returned(self, tmp_path):
        """The merged config is large; it is returned only when asked for."""
        config = tmp_path / "c.yaml"
        config.write_text(yaml.dump({"notes": "mine"}), encoding="utf-8")
        client = IDPClient()

        assert client.config.validate(str(config)).merged_config is None
        merged = client.config.validate(str(config), show_merged=True).merged_config
        assert merged is not None
        assert merged["notes"] == "mine"
        assert "ocr" in merged, "the merge filled in the system defaults"

    # An installation that cannot run the checks gets a verdict, not a traceback.
    #
    # `idp_common` does the checking, and a Lambda package here is a handler tree plus
    # a copy of the library pruned to fit the deployment limit, so part of it being
    # absent is an environment this method meets rather than a hypothesis —
    # `examples/lambda_function.py` calls it from a handler and serialises the result.
    # Its contract is to return a `ConfigValidationResult`, so a missing component has
    # to be answerable *as* a result
    # ([#1252](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1252)).
    #
    # Each frame that can raise is covered, because each is guarded separately and
    # *which* module is missing decides which one fires: anything
    # `idp_common.config.__init__` pulls in fails `validate()`'s own import (`models`
    # included — that `__init__` imports it), while a module only the validation stack
    # imports, and imports lazily, surfaces out of `validate_config`.

    def test_the_package_being_absent_is_answered_rather_than_raised(self, tmp_path):
        config = tmp_path / "c.yaml"
        config.write_text(yaml.dump({"classes": []}), encoding="utf-8")
        # Built before the import is refused, as a real caller's client would be.
        operation = IDPClient().config

        # The same call in an installation that has the component, so the fixture
        # rather than the assertion is what makes the verdict below differ.
        assert operation.validate(str(config)).validation_available is True

        with _modules_absent("idp_common"):
            result = operation.validate(str(config))

        assert isinstance(result, ConfigValidationResult)
        assert result.validation_available is False, (
            "an environment that cannot check must be distinguishable from a "
            "configuration that was checked and found wrong"
        )
        assert result.valid is False, (
            "nothing was established about the configuration, and `upload`'s gate "
            "reads this field"
        )
        assert any("idp_common" in error for error in result.errors), (
            f"the missing component has to be named: {result.errors}"
        )
        assert result.deprecated_fields == []
        assert result.unknown_fields == []
        assert result.merged_config is None

    @pytest.mark.parametrize(
        "absent",
        [
            # Imported lazily by `_validate_ignored_keys`, by the warning checks, and
            # by `IDPConfig.model_validate` for a multi-instance class respectively.
            # Nothing above the validation stack imports any of them, so each is a
            # module a pruned copy of the library can lack while the rest works.
            "idp_common.config.migrations",
            "idp_common.bedrock.prompt_cache",
            "idp_common.config.hook_reachability",
            "idp_common.schema.multi_instance",
            # The submodule the issue named. `idp_common.config.__init__` imports it,
            # so with `merge_utils` already loaded this reaches `validate_config`
            # and otherwise `validate()`'s own import — both are guarded.
            "idp_common.config.models",
        ],
    )
    def test_a_component_only_the_checks_need_is_answered_too(self, tmp_path, absent):
        """Every frame the validation stack imports from, not just the first one.

        `merge_utils` is imported first, which is the state any long-running process
        is in, so `validate()`'s own import succeeds and the refusal is reached
        deeper. `schema.multi_instance` is the one worth singling out: it surfaces
        inside `IDPConfig.model_validate`, whose handler in `idp_common` describes
        whatever it catches as "Pydantic validation failed" — a verdict on a
        configuration nothing examined, and the exact shape this field exists to
        keep apart from a real finding.
        """
        import idp_common.config.merge_utils  # noqa: F401

        config = tmp_path / "c.yaml"
        config.write_text(
            yaml.dump({"classes": [{"name": "w2", "description": "a W-2"}]}),
            encoding="utf-8",
        )
        operation = IDPClient().config

        assert operation.validate(str(config)).validation_available is True

        with _modules_absent(absent):
            result = operation.validate(str(config))

        assert result.validation_available is False
        assert result.valid is False
        assert any(absent in error for error in result.errors), (
            f"the missing component has to be named: {result.errors}"
        )

    def test_the_verdict_does_not_depend_on_having_a_client(self, tmp_path):
        """`validate` needs no instance state, and one caller in this tree relies on it.

        `test_config_validate_unread_keys.py` calls it as
        `ConfigOperation.validate(None, path)`, which is legitimate — the method
        touches no attribute of `self` — and would make a refusal built through
        `self` raise `AttributeError` out of the one path whose contract is not to
        raise.
        """
        config = tmp_path / "c.yaml"
        config.write_text(yaml.dump({"classes": []}), encoding="utf-8")

        with _modules_absent("idp_common"):
            result = ConfigOperation.validate(None, str(config))  # type: ignore[arg-type]

        assert result.validation_available is False
        assert result.valid is False

    def test_the_answer_does_not_depend_on_how_the_import_fails(self, tmp_path):
        """`sys.modules[name] = None` raises a different message for the same cause.

        A guard written against the wording of one absence — or against a list of
        module names — reports the other as a configuration error or lets it escape.
        This is the spelling the issue's own reproduction uses.
        """
        import idp_common.config.merge_utils  # noqa: F401

        config = tmp_path / "c.yaml"
        config.write_text(yaml.dump({"classes": []}), encoding="utf-8")
        operation = IDPClient().config

        assert operation.validate(str(config)).validation_available is True

        with patch.dict(sys.modules, {"idp_common.config.models": None}):
            result = operation.validate(str(config))

        assert result.validation_available is False
        assert result.valid is False
        assert result.errors and "halted" in result.errors[0], (
            "the cause is forwarded verbatim rather than re-worded into one shape"
        )


@pytest.mark.unit
@pytest.mark.config
class TestValidateReportsWhatItRead:
    """The two fields `idp-cli config-validate` reports from instead of reading the
    file itself (#1729)."""

    @pytest.mark.parametrize(
        "text",
        ["classes: [unclosed\n  nested: {", None],
        ids=["not-yaml", "unreadable"],
    )
    def test_a_file_that_did_not_load_says_so(self, tmp_path, text):
        path = tmp_path / "c.yaml"
        if text is not None:
            path.write_text(text, encoding="utf-8")

        result = IDPClient().config.validate(str(path))

        assert result.document_loaded is False
        assert result.class_count is None
        assert result.valid is False

    def test_a_file_that_loaded_says_so_even_when_invalid(self, tmp_path):
        path = tmp_path / "c.yaml"
        path.write_text("ocr: not-a-mapping\n", encoding="utf-8")

        result = IDPClient().config.validate(str(path))

        assert result.valid is False
        assert result.document_loaded is True

    @pytest.mark.parametrize(
        ("text", "count"),
        [
            ("classes:\n  - name: a\n  - name: b\n  - name: c\n", 3),
            ("ocr: {}\n", 0),
            ("", 0),
            ("- first\n- second\n", None),
            # Not a list of classes, so it defines none; len() of it would count
            # characters.
            ("classes: abc\n", 0),
        ],
        ids=["three", "no-classes-key", "empty-file", "top-level-list", "not-a-list"],
    )
    def test_class_count_is_the_files_own_classes(self, tmp_path, text, count):
        path = tmp_path / "c.yaml"
        path.write_text(text, encoding="utf-8")

        result = IDPClient().config.validate(str(path))

        assert result.document_loaded is True
        assert result.class_count == count

    def test_an_import_failure_before_the_file_is_opened_has_not_loaded_it(
        self, tmp_path
    ):
        path = tmp_path / "c.yaml"
        path.write_text(yaml.dump({"classes": []}), encoding="utf-8")
        operation = IDPClient().config

        with _modules_absent("idp_common"):
            result = operation.validate(str(path))

        assert result.validation_available is False
        assert result.document_loaded is False

    def test_an_import_failure_inside_the_checks_has_loaded_it(self, tmp_path):
        import idp_common.config.merge_utils  # noqa: F401

        path = tmp_path / "c.yaml"
        path.write_text(yaml.dump({"classes": []}), encoding="utf-8")
        operation = IDPClient().config

        with _modules_absent("idp_common.config.migrations"):
            result = operation.validate(str(path))

        assert result.validation_available is False
        assert result.document_loaded is True


@pytest.mark.unit
@pytest.mark.config
class TestMigrate:
    """`config.migrate` — what `idp-cli config-validate --emit-migrated` writes."""

    OLD = (
        "classification:\n"
        "  model: us.amazon.nova-lite-v1:0\n"
        "  temperature: 0.2\n"
        "classes:\n"
        "  - name: invoice\n"
    )

    def test_the_result_is_the_loaders_migration_with_a_provenance_header(
        self, tmp_path
    ):
        """The authority is `migrate_config` itself, applied to the same file."""
        from idp_common.config.migrations import migrate_config

        source = tmp_path / "old.yaml"
        source.write_text(self.OLD, encoding="utf-8")

        result = IDPClient().config.migrate(str(source))

        assert isinstance(result, ConfigMigrateResult)
        expected = migrate_config(yaml.safe_load(self.OLD))
        assert expected != yaml.safe_load(self.OLD), (
            "the fixture must be one the migration changes, or this compares "
            "the input with itself"
        )
        assert yaml.safe_load(result.yaml_content) == expected
        version = expected["config_format_version"]
        assert result.config_format_version == str(version)
        assert result.yaml_content.startswith(
            f"# Migrated to config_format_version {version} from: {source}\n"
        )
        assert result.output_path is None

    def test_output_writes_exactly_the_returned_content(self, tmp_path):
        source = tmp_path / "old.yaml"
        source.write_text(self.OLD, encoding="utf-8")
        target = tmp_path / "new.yaml"

        result = IDPClient().config.migrate(str(source), output=str(target))

        assert result.output_path == str(target)
        assert target.read_text(encoding="utf-8") == result.yaml_content

    @pytest.mark.parametrize(
        ("text", "prefix"),
        [
            ("classes: [unclosed\n  nested: {", "YAML syntax error:"),
            (None, "Failed to load file:"),
        ],
        ids=["not-yaml", "unreadable"],
    )
    def test_a_file_that_does_not_load_is_a_validation_error(
        self, tmp_path, text, prefix
    ):
        source = tmp_path / "old.yaml"
        if text is not None:
            source.write_text(text, encoding="utf-8")
        target = tmp_path / "new.yaml"

        with pytest.raises(IDPValidationError) as raised:
            IDPClient().config.migrate(str(source), output=str(target))

        assert str(raised.value).startswith(prefix)
        assert not target.exists()

    @pytest.mark.parametrize("text", ["- first\n- second\n", "just a string\n"])
    def test_a_top_level_that_is_not_a_mapping_is_a_validation_error(
        self, tmp_path, text
    ):
        """Not an AttributeError out of the migration (review of #1729)."""
        source = tmp_path / "old.yaml"
        source.write_text(text, encoding="utf-8")
        target = tmp_path / "new.yaml"

        with pytest.raises(IDPValidationError, match="must be a mapping"):
            IDPClient().config.migrate(str(source), output=str(target))

        assert not target.exists()


# --------------------------------------------------------------------------
# Stack resource resolution
# --------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.config
class TestStackResourceResolution:
    @mock_aws
    def test_the_configuration_table_is_resolved_to_its_physical_name(
        self, aws_credentials, config_env
    ):
        _create_stack(aws_credentials)

        resolved = _client(aws_credentials).config._get_config_table(STACK)

        assert resolved == _table(aws_credentials).name

    @mock_aws
    def test_a_stack_without_a_configuration_table_is_reported_by_name(
        self, aws_credentials, config_env
    ):
        _create_stack(aws_credentials, STACK_TEMPLATE_EMPTY)

        with pytest.raises(IDPResourceNotFoundError, match=f"'{STACK}'"):
            _client(aws_credentials).config._get_config_table(STACK)

    @mock_aws
    def test_only_the_requested_logical_ids_come_back(
        self, aws_credentials, config_env
    ):
        """The lookup is one pass over the stack, filtered to what was asked for.

        Returning the whole stack would work and would be much more expensive on
        a real deployment, which has hundreds of resources across nested stacks.
        """
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config

        found = operation._lookup_stack_resources(STACK, {"ConfigurationBucket"})

        assert set(found) == {"ConfigurationBucket"}

    @mock_aws
    def test_a_missing_configuration_bucket_is_a_warning_not_a_failure(
        self, aws_credentials, config_env, caplog, monkeypatch
    ):
        """History is optional; the table is not.

        An older deployment has no Configuration bucket, and every non-revision
        operation still has to work against it. What must not happen is silence:
        `ConfigRevisionStore` treats an unset `CONFIGURATION_BUCKET` as "history
        disabled" and then does nothing, so the warning is the only signal.
        """
        _create_stack(aws_credentials, STACK_TEMPLATE_NO_BUCKET)
        import os

        # A bucket left in the environment by another stack must not be used.
        monkeypatch.setenv("CONFIGURATION_BUCKET", "another-stacks-bucket")
        with caplog.at_level("WARNING"):
            table, bound = _bound(_client(aws_credentials).config)

        assert table == _table(aws_credentials).name
        assert bound["CONFIGURATION_TABLE_NAME"] == table
        assert bound["CONFIGURATION_BUCKET"] == ""
        assert os.environ["CONFIGURATION_BUCKET"] == "another-stacks-bucket"
        assert "CONFIGURATION_TABLE_NAME" not in os.environ
        assert "revision history is unavailable" in caplog.text

    @mock_aws
    def test_the_table_the_bucket_and_the_region_are_bound_not_exported(
        self, aws_credentials, config_env, monkeypatch
    ):
        _create_stack(aws_credentials)
        import os

        # Unset, so the Region below can only come from the binding.
        monkeypatch.delenv("AWS_DEFAULT_REGION")
        _, bound = _bound(_client(aws_credentials).config)

        assert bound["CONFIGURATION_TABLE_NAME"] == _table(aws_credentials).name
        buckets = boto3.client("s3", region_name=aws_credentials).list_buckets()
        assert bound["CONFIGURATION_BUCKET"] == buckets["Buckets"][0]["Name"]
        assert bound["AWS_DEFAULT_REGION"] == aws_credentials
        assert bound["AWS_REGION"] == aws_credentials
        for name in ("CONFIGURATION_TABLE_NAME", "CONFIGURATION_BUCKET"):
            assert name not in os.environ
        assert "AWS_DEFAULT_REGION" not in os.environ

    @mock_aws
    def test_a_stack_with_no_configuration_table_fails_the_env_setup(
        self, aws_credentials, config_env
    ):
        _create_stack(aws_credentials, STACK_TEMPLATE_EMPTY)

        with pytest.raises(IDPResourceNotFoundError, match="ConfigurationTable"):
            _client(aws_credentials).config._configure_config_env(STACK)


# A Region whose inference profiles differ from the US ones, so a model resolved
# for the wrong Region is visible as a different id.
EU_STACK_REGION = "eu-central-1"


@pytest.mark.unit
@pytest.mark.config
class TestAbsentModelKeysResolveForTheStacksRegion:
    """A model key the configuration leaves out resolves for the stack's Region.

    `RegionalModelDefaults` fills an absent model key with the declared default
    translated for `idp_common.regional_models.stack_region()`, which reads
    `AWS_REGION` before `AWS_DEFAULT_REGION`, and reads the Region the SDK binds
    for the call before either. A shell whose `AWS_REGION` named another Region
    once downloaded `us.` profiles from an EU stack. A BDA-mode configuration carries no chat or
    extraction model, so both are resolved from the declaration.
    """

    @staticmethod
    def _expected() -> dict:
        from idp_common.config.models import ChatConfig, ExtractionConfig
        from idp_common.regional_models import regional_shipped_model

        expected = {}
        for section, model in (("chat", ChatConfig), ("extraction", ExtractionConfig)):
            declared = model.model_fields["model"].default
            regional = regional_shipped_model(declared, EU_STACK_REGION)
            # Non-vacuity: the stack's Region must map this model to another id,
            # or a US answer would pass.
            assert regional != declared, (section, declared)
            expected[section] = regional
        return expected

    def _round_trip(self, client: IDPClient, tmp_path) -> dict:
        _create_stack(EU_STACK_REGION)
        path = _write_config(tmp_path / "bda.yaml", use_aws_blueprints=True, classes=[])
        result = client.config.upload(
            config_file=path, config_profile="bda", pattern="pattern-1"
        )
        assert result.success, result.error
        config = client.config.download(config_profile="bda").config
        return {section: config[section]["model"] for section in ("chat", "extraction")}

    @mock_aws
    def test_with_region_given_and_another_region_in_aws_region(
        self, aws_credentials, config_env, monkeypatch, tmp_path
    ):
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        monkeypatch.delenv("AWS_DEFAULT_REGION")

        client = IDPClient(stack_name=STACK, region=EU_STACK_REGION)

        assert self._round_trip(client, tmp_path) == self._expected()

    @mock_aws
    def test_with_no_region_given_and_boto3_resolving_the_stacks_region(
        self, aws_credentials, config_env, monkeypatch, tmp_path
    ):
        """No `--region`: boto3 finds the stack through `AWS_DEFAULT_REGION`.

        boto3 does not read `AWS_REGION`, so the stack is found in
        `AWS_DEFAULT_REGION`'s Region while `stack_region()` would answer
        `AWS_REGION`'s, unless the binding names the Region the lookup used.
        """
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        monkeypatch.setenv("AWS_DEFAULT_REGION", EU_STACK_REGION)

        client = IDPClient(stack_name=STACK)

        assert self._round_trip(client, tmp_path) == self._expected()

    @mock_aws
    def test_with_no_region_given_the_binding_names_the_lookups_region(
        self, aws_credentials, config_env, monkeypatch
    ):
        """The bound Region is the resolved one, whichever Region that is.

        A stack outside the EU, so that an answer fixed to the Region the other
        tests use cannot pass.
        """
        from idp_common.regional_models import stack_region

        monkeypatch.setenv("AWS_REGION", EU_STACK_REGION)
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-west-2")
        _create_stack("us-west-2")

        _, bound = _bound(IDPClient(stack_name=STACK).config)

        assert bound["AWS_REGION"] == "us-west-2"
        assert os.environ["AWS_REGION"] == EU_STACK_REGION
        assert stack_region() == EU_STACK_REGION

    @mock_aws
    def test_with_only_aws_region_set_the_stack_is_found_there(
        self, aws_credentials, config_env, monkeypatch, tmp_path
    ):
        """boto3 does not read `AWS_REGION`; the SDK hands it to the lookup.

        The stack exists only in the EU Region `AWS_REGION` names, so a lookup
        left to boto3 (which resolves no Region here) cannot find it.
        """
        monkeypatch.setenv("AWS_REGION", EU_STACK_REGION)
        monkeypatch.delenv("AWS_DEFAULT_REGION")
        # `mock_aws` already holds `boto3.DEFAULT_SESSION` at None for the test.
        # A monkeypatch of it here would record moto's None as the original and
        # put it back after moto had restored the real session.
        assert boto3.DEFAULT_SESSION is None

        client = IDPClient(stack_name=STACK)

        assert self._round_trip(client, tmp_path) == self._expected()
        assert "AWS_DEFAULT_REGION" not in os.environ

    @mock_aws
    def test_with_no_region_given_and_the_region_from_the_profile(
        self, aws_credentials, config_env, monkeypatch, tmp_path
    ):
        """No `--region` and no `AWS_DEFAULT_REGION`: the profile names the Region.

        Distinguishes boto3's resolution from reading `AWS_DEFAULT_REGION` alone,
        which here is unset.
        """
        profile = tmp_path / "aws-config"
        profile.write_text(f"[default]\nregion = {EU_STACK_REGION}\n", encoding="utf-8")
        monkeypatch.setenv("AWS_CONFIG_FILE", str(profile))
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        monkeypatch.delenv("AWS_DEFAULT_REGION")

        client = IDPClient(stack_name=STACK)

        assert self._round_trip(client, tmp_path) == self._expected()

    @mock_aws
    def test_with_no_region_given_and_a_default_session_naming_the_stacks_region(
        self, aws_credentials, config_env, monkeypatch, tmp_path
    ):
        """The stack is found through boto3's default session, not a fresh one.

        A caller that ran `boto3.setup_default_session(region_name=...)` has its
        stack looked up in that Region, while a newly built `Session()` would
        still answer `AWS_DEFAULT_REGION`'s.
        """
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        # `mock_aws` already holds `boto3.DEFAULT_SESSION` at None for the test.
        # A monkeypatch of it here would record moto's None as the original and
        # put it back after moto had restored the real session.
        assert boto3.DEFAULT_SESSION is None
        boto3.setup_default_session(region_name=EU_STACK_REGION)

        client = IDPClient(stack_name=STACK)

        assert self._round_trip(client, tmp_path) == self._expected()


# --------------------------------------------------------------------------
# upload() — what actually lands in DynamoDB
# --------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.config
class TestUploadWritesRealItems:
    @mock_aws
    def test_a_new_profile_is_stored_under_its_own_key_with_typed_attributes(
        self, aws_credentials, config_env, tmp_path
    ):
        """The item, its key and the types of its attributes.

        Every one of these is something a `MagicMock` would have accepted
        silently: the key `Config#<profile>` (not a bare `Config`, which is where
        the stack's own default lives and would be overwritten), `Managed` as a
        DynamoDB boolean rather than the string `"False"`, and the revision
        counters as numbers. `Managed` in particular is load-bearing — a profile
        stored as managed is treated as stack-controlled and overwritten on the
        next stack update, so a user's upload would vanish on deploy.
        """
        from decimal import Decimal

        _create_stack(aws_credentials)
        config = _write_config(tmp_path / "c.yaml", classes=[], notes="first upload")

        result = _client(aws_credentials).config.upload(
            config_file=config, config_profile="tuning", validate=False
        )

        assert result.success is True
        assert result.version == "tuning"
        assert result.version_created is True
        assert result.revision == 1

        item = _item(aws_credentials, "Config#tuning")
        assert item is not None, "nothing was written under Config#tuning"
        assert item["Managed"] is False
        assert isinstance(item["LatestRevision"], Decimal)
        assert item["LatestRevision"] == Decimal(1)
        assert _item(aws_credentials, "Config") is None, (
            "a named profile must not be written to the bare Config key"
        )

    @mock_aws
    @pytest.mark.parametrize("features", ["min", "core", "all"])
    def test_a_generated_template_validates_and_uploads(
        self, aws_credentials, config_env, tmp_path, features
    ):
        """`create` then `upload(validate=True)`: the SDK accepts its own output.

        The template used to carry a placeholder string in every prompt field it
        left out, which `validate` read as the prompt and refused (issue #1673).
        """
        _create_stack(aws_credentials)
        client = _client(aws_credentials)
        out = tmp_path / "generated.yaml"
        client.config.create(features=features, output=str(out))

        validation = client.config.validate(config_file=str(out))
        assert validation.valid, validation.errors

        result = client.config.upload(
            config_file=str(out), config_profile="generated", validate=True
        )
        assert result.success is True, result.error
        assert _item(aws_credentials, "Config#generated") is not None

    @mock_aws
    @pytest.mark.parametrize("features", ["min", "core", "all"])
    def test_a_generated_template_keeps_the_profiles_document_classes(
        self, aws_credentials, config_env, tmp_path, features
    ):
        """Uploading a generated template over a profile leaves its classes alone.

        The upload merges the file over the profile's stored configuration and a
        list is replaced, not merged, so a template carrying ``classes: []``
        removed every document class the profile had (issue #1720).
        """
        from idp_common.config.configuration_manager import ConfigurationManager

        _create_stack(aws_credentials)
        client = _client(aws_credentials)
        w2 = {
            "$id": "W2",
            "type": "object",
            "x-aws-idp-document-type": "W2",
            "properties": {"employer_name": {"type": "string"}},
        }
        client.config.upload(
            config_file=_write_config(tmp_path / "profile.yaml", classes=[w2]),
            config_profile="tuning",
            validate=False,
        )

        def stored_classes():
            config = ConfigurationManager(
                table_name=_table(aws_credentials).name, region=aws_credentials
            ).get_configuration("Config", version="tuning")
            return config.model_dump(mode="python")["classes"]

        before = stored_classes()
        assert [c["$id"] for c in before] == ["W2"]

        out = tmp_path / "generated.yaml"
        client.config.create(features=features, output=str(out))
        result = client.config.upload(
            config_file=str(out), config_profile="tuning", validate=True
        )

        assert result.success is True, result.error
        assert result.version_created is False
        assert stored_classes() == before

    @mock_aws
    def test_the_second_upload_of_a_profile_is_not_a_creation(
        self, aws_credentials, config_env, tmp_path
    ):
        """`version_created` distinguishes "made" from "updated".

        A caller that treats every upload as a creation would, for instance,
        re-announce a profile to its users on every tuning iteration.
        """
        _create_stack(aws_credentials)
        config = tmp_path / "c.yaml"
        operation = _client(aws_credentials).config

        first = operation.upload(
            config_file=_write_config(config, notes="v1"),
            config_profile="tuning",
            validate=False,
        )
        second = operation.upload(
            config_file=_write_config(config, notes="v2"),
            config_profile="tuning",
            validate=False,
        )

        assert (first.version_created, second.version_created) == (True, False)
        assert (first.revision, second.revision) == (1, 2)

    @pytest.mark.parametrize(
        "failure",
        [
            pytest.param(
                lambda: ClientError(
                    {"Error": {"Code": "ThrottlingException", "Message": "slow down"}},
                    "GetItem",
                ),
                id="throttled",
            ),
            pytest.param(
                lambda: ValueError("stored record does not load"), id="unloadable"
            ),
        ],
    )
    @mock_aws
    def test_a_profile_that_cannot_be_read_is_not_rebuilt_from_the_default(
        self, aws_credentials, config_env, tmp_path, failure
    ):
        """Only a read that finds nothing means "new" (#2930).

        A new profile is built from the default profile with the file applied
        over it, so treating a failed read as "new" replaced an existing
        profile's classes with the default's and reported success. The read of
        the target profile fails here; every other read goes through.
        """
        from idp_common.config.configuration_manager import ConfigurationManager

        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        w2 = {
            "$id": "W2",
            "type": "object",
            "x-aws-idp-document-type": "W2",
            "properties": {"employer_name": {"type": "string"}},
        }
        created = operation.upload(
            config_file=_write_config(tmp_path / "a.yaml", classes=[w2], notes="v1"),
            config_profile="tuning",
            validate=False,
        )
        assert created.success is True, created.error

        real_get = ConfigurationManager.get_configuration

        def flaky_get(self, config_type, version=None):
            if version == "tuning":
                raise failure()
            return real_get(self, config_type, version=version)

        with patch.object(ConfigurationManager, "get_configuration", flaky_get):
            result = operation.upload(
                config_file=_write_config(tmp_path / "b.yaml", notes="v2"),
                config_profile="tuning",
                validate=False,
            )

        assert result.success is False
        assert result.version_created is False
        assert "Could not read configuration profile 'tuning'" in (result.error or "")
        assert "nothing was uploaded" in (result.error or "")
        stored = ConfigurationManager(
            table_name=_table(aws_credentials).name, region=aws_credentials
        ).get_configuration("Config", version="tuning")
        dumped = stored.model_dump(mode="python")
        assert [c["$id"] for c in dumped["classes"]] == ["W2"]
        assert dumped["notes"] == "v1"

    @pytest.mark.parametrize(
        ("profile", "remedy"),
        [
            ("default", "the default profile has to be repaired"),
            ("tuning", "upload the file under a different profile name"),
        ],
    )
    @mock_aws
    def test_the_refusal_names_a_remedy_that_works_for_the_profile(
        self, aws_credentials, config_env, tmp_path, profile, remedy
    ):
        """A new profile is built from `default`, so a new name is no way round an
        unreadable `default` (#2930)."""
        from idp_common.config.configuration_manager import ConfigurationManager

        _create_stack(aws_credentials)

        def failing_get(self, config_type, version=None):
            raise RuntimeError("throttled")

        with patch.object(ConfigurationManager, "get_configuration", failing_get):
            result = _client(aws_credentials).config.upload(
                config_file=_write_config(tmp_path / "c.yaml", notes="n"),
                config_profile=profile,
                validate=False,
            )

        assert result.success is False
        assert remedy in (result.error or "")

    @mock_aws
    def test_revision_notes_and_author_are_recorded_on_the_revision(
        self, aws_credentials, config_env, tmp_path
    ):
        """Read back through `revisions()`, not from the call arguments.

        `revision_notes` and `created_by` have to survive the whole path —
        operation, manager, revision store, S3 and the DynamoDB index — before a
        history listing can show them. Asserting the keyword reached
        `handle_update_custom_configuration` would have passed even when the
        store dropped them.
        """
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        config = tmp_path / "c.yaml"

        operation.upload(
            config_file=_write_config(config, notes="v1"),
            config_profile="tuning",
            validate=False,
        )
        operation.upload(
            config_file=_write_config(config, notes="v2"),
            config_profile="tuning",
            validate=False,
            revision_notes="raised topK to 20",
            created_by="nightly-optimizer",
        )

        newest = operation.revisions(config_profile="tuning").revisions[0]
        assert newest.revision == 2
        assert newest.notes == "raised topK to 20"
        assert newest.created_by == "nightly-optimizer"

    @mock_aws
    def test_an_unreadable_config_file_is_reported_and_writes_nothing(
        self, aws_credentials, config_env, tmp_path
    ):
        _create_stack(aws_credentials)
        broken = tmp_path / "c.yaml"
        broken.write_text("classes: [unclosed\n  x: {", encoding="utf-8")

        result = _client(aws_credentials).config.upload(
            config_file=str(broken), config_profile="tuning"
        )

        assert result.success is False
        assert result.error is not None and result.error.startswith(
            "Failed to load config:"
        )
        assert _item(aws_credentials, "Config#tuning") is None

    @mock_aws
    def test_a_config_that_fails_validation_is_not_uploaded(
        self, aws_credentials, config_env, tmp_path
    ):
        """Validation is a gate, not a report: nothing reaches DynamoDB.

        This is the assertion a mock cannot make. With `ConfigurationManager`
        replaced, "was not uploaded" can only mean "a method was not called";
        here it means the table has no such item.
        """
        _create_stack(aws_credentials)
        config = tmp_path / "c.yaml"
        config.write_text("ocr: not-a-mapping\n", encoding="utf-8")

        result = _client(aws_credentials).config.upload(
            config_file=str(config), config_profile="tuning", validate=True
        )

        assert result.success is False
        assert result.error is not None and result.error.startswith(
            "Validation failed:"
        )
        assert _item(aws_credentials, "Config#tuning") is None

    @mock_aws
    def test_an_installation_that_cannot_validate_refuses_and_says_which(
        self, aws_credentials, config_env, tmp_path
    ):
        """The gate holds, and the refusal asks for the right thing.

        `upload`'s gate is `not result.valid`, so an installation that cannot run the
        checks must keep it closed — storing a configuration nothing examined is the
        one outcome worse than refusing. What changes is the sentence: "validation
        failed" sends the operator through a file that may be perfectly good, when
        what is missing is a component.
        """
        _create_stack(aws_credentials)
        config = tmp_path / "c.yaml"
        config.write_text(yaml.dump({"classes": []}), encoding="utf-8")
        operation = _client(aws_credentials).config

        unavailable = ConfigValidationResult(
            valid=False,
            validation_available=False,
            errors=["Configuration validation is unavailable in this installation"],
        )
        with patch.object(operation, "validate", return_value=unavailable):
            result = operation.upload(
                config_file=str(config), config_profile="tuning", validate=True
            )

        assert result.success is False
        assert result.error is not None
        assert result.error.startswith("Validation unavailable:")
        assert _item(aws_credentials, "Config#tuning") is None
        # `idp-cli config-upload` keys its `--no-validate` hint on the word
        # "Validation" in this string, and that hint is worth more here than on a
        # genuine finding: a module only the checks import can be missing while
        # everything the upload itself needs is present, so skipping validation
        # really does let the upload through.
        assert "Validation" in result.error

    @mock_aws
    def test_validate_false_skips_the_gate(self, aws_credentials, config_env, tmp_path):
        """The same file that was refused above is stored when validation is off."""
        _create_stack(aws_credentials)
        config = tmp_path / "c.yaml"
        config.write_text("classes: []\nnotes: not-validated\n", encoding="utf-8")

        result = _client(aws_credentials).config.upload(
            config_file=str(config), config_profile="tuning", validate=False
        )

        assert result.success is True
        assert _item(aws_credentials, "Config#tuning") is not None

    @mock_aws
    def test_a_json_config_file_is_parsed_as_json(
        self, aws_credentials, config_env, tmp_path
    ):
        """The `.json` suffix selects the parser, and the content round-trips."""
        _create_stack(aws_credentials)
        config = tmp_path / "c.json"
        config.write_text(json.dumps({"classes": [], "notes": "from json"}))

        operation = _client(aws_credentials).config
        assert operation.upload(
            config_file=str(config), config_profile="j", validate=False
        ).success
        assert operation.download(config_profile="j").config["notes"] == "from json"

    @mock_aws
    def test_an_unreadable_existence_check_refuses_and_a_retry_creates(
        self, aws_credentials, config_env, tmp_path, monkeypatch
    ):
        """A throttled existence check writes nothing, for a new profile too (#2930).

        `upload` probes for the profile to decide whether the save creates it.
        Answering a failed probe with "new" rebuilt an existing profile from the
        default profile, and answering it with "exists" would store a new
        profile with no version record, so the only safe answer is to refuse.
        The retry, once the read works, creates the profile as usual.
        """
        from idp_common.config.configuration_manager import ConfigurationManager

        _create_stack(aws_credentials)
        original = ConfigurationManager.get_configuration
        calls: list[int] = []

        def throttle_the_first_read(self, *args, **kwargs):
            """Fail once, then behave: the shape of a real throttle."""
            calls.append(1)
            if len(calls) == 1:
                raise RuntimeError("throttled")
            return original(self, *args, **kwargs)

        monkeypatch.setattr(
            ConfigurationManager, "get_configuration", throttle_the_first_read
        )
        config = _write_config(tmp_path / "c.yaml", classes=[], notes="n")
        operation = _client(aws_credentials).config

        refused = operation.upload(
            config_file=config, config_profile="tuning", validate=False
        )

        assert refused.success is False
        assert "throttled" in (refused.error or "")
        assert _item(aws_credentials, "Config#tuning") is None

        retried = operation.upload(
            config_file=config, config_profile="tuning", validate=False
        )

        assert retried.success is True, retried.error
        assert retried.version_created is True
        assert _item(aws_credentials, "Config#tuning") is not None

    @mock_aws
    def test_a_write_failure_is_returned_rather_than_raised(
        self, aws_credentials, config_env, tmp_path
    ):
        """The table named by CloudFormation does not exist any more.

        Produced for real by deleting the DynamoDB table out from under a live
        stack, which is what a half-rolled-back stack update looks like. The
        operation has to answer `success=False` with the underlying error rather
        than raise a `ClientError` at a caller that is handling a result object.
        """
        _create_stack(aws_credentials)
        table_name = _table(aws_credentials).name
        boto3.client("dynamodb", region_name=aws_credentials).delete_table(
            TableName=table_name
        )
        config = _write_config(tmp_path / "c.yaml", classes=[])

        result = _client(aws_credentials).config.upload(
            config_file=config, config_profile="tuning", validate=False
        )

        assert result.success is False
        assert result.error is not None
        assert table_name in result.error or "not found" in result.error.lower()


# --------------------------------------------------------------------------
# list()
# --------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.config
class TestList:
    @mock_aws
    def test_profiles_are_listed_with_their_real_stored_metadata(
        self, aws_credentials, config_env, tmp_path
    ):
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        config = tmp_path / "c.yaml"

        operation.upload(
            config_file=_write_config(config, notes="a"),
            config_profile="alpha",
            validate=False,
            description="first profile",
        )
        operation.upload(
            config_file=_write_config(config, notes="b"),
            config_profile="beta",
            validate=False,
        )
        operation.activate(config_profile="beta")

        result = operation.list()
        by_name = {v.version_name: v for v in result.versions}

        assert result.count == len(result.versions) == 2
        assert by_name["alpha"].is_active is False
        assert by_name["beta"].is_active is True
        assert by_name["alpha"].description == "first profile"
        assert by_name["alpha"].managed is False
        assert by_name["alpha"].latest_revision == 1
        assert by_name["alpha"].created_at is not None

    @mock_aws
    def test_a_stack_with_no_profiles_lists_nothing(self, aws_credentials, config_env):
        _create_stack(aws_credentials)

        result = _client(aws_credentials).config.list()

        assert (result.count, result.versions) == (0, [])

    @mock_aws
    def test_a_deleted_table_is_reported_as_an_empty_stack(
        self, aws_credentials, config_env
    ):
        """DEFECT — `operations/config.py:617-619`, and one frame up.

        "No profiles" and "could not read the table" are different answers and
        this reports them identically. `list_config_versions` catches its own
        `ResourceNotFoundException`, logs it and returns `[]`, so the operation's
        `except` never fires and the caller receives `count=0` — which reads as
        "this stack has no configuration profiles". A caller acting on that goes
        on to create one, against a table that is not there.

        The remedy is upstream (the manager should not swallow a read failure) or
        here (verify the table exists before believing an empty list), so this is
        a pin rather than a fix. The narrow-patch test below covers the raise path
        that a failure escaping the manager *does* take.
        """
        _create_stack(aws_credentials)
        boto3.client("dynamodb", region_name=aws_credentials).delete_table(
            TableName=_table(aws_credentials).name
        )

        result = _client(aws_credentials).config.list()

        assert result.count == 0
        assert result.versions == []

    @mock_aws
    def test_a_failure_that_escapes_the_manager_is_raised_with_its_cause(
        self, aws_credentials, config_env, monkeypatch
    ):
        """Anything the manager does not swallow becomes IDPResourceNotFoundError.

        The original exception is kept as `__cause__` (`raise ... from e`), which
        is what makes a throttle distinguishable from a permissions failure in a
        traceback.
        """
        from idp_common.config.configuration_manager import ConfigurationManager

        _create_stack(aws_credentials)
        monkeypatch.setattr(
            ConfigurationManager,
            "list_config_versions",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("AccessDenied")),
        )

        with pytest.raises(IDPResourceNotFoundError, match="Failed to list") as caught:
            _client(aws_credentials).config.list()

        assert isinstance(caught.value.__cause__, RuntimeError)
        assert "AccessDenied" in str(caught.value.__cause__)


# --------------------------------------------------------------------------
# download()
# --------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.config
class TestDownload:
    @mock_aws
    def test_no_profile_named_resolves_the_active_one(
        self, aws_credentials, config_env, tmp_path
    ):
        """`download()` with no arguments means "whatever the stack is running".

        Two profiles exist and only one is active. Getting this wrong hands back
        a configuration the deployment is not using, under a filename that says
        nothing about which profile it came from.
        """
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        config = tmp_path / "c.yaml"

        operation.upload(
            config_file=_write_config(config, classes=[], notes="idle-profile"),
            config_profile="idle",
            validate=False,
        )
        operation.upload(
            config_file=_write_config(config, classes=[], notes="live-profile"),
            config_profile="live",
            validate=False,
        )
        operation.activate(config_profile="live")

        result = operation.download()

        assert isinstance(result, ConfigDownloadResult)
        assert result.config["notes"] == "live-profile"
        assert result.revision is None

    @mock_aws
    def test_with_no_active_profile_the_default_name_is_used(
        self, aws_credentials, config_env, tmp_path
    ):
        """A stack where nothing has been activated falls back to `default`, and
        `default` not existing is now a refusal rather than a null document (#1230).

        Two guarantees in one test, and they pull in opposite directions. The profile
        that *does* exist must not be substituted — a "pick any" fallback would hand
        back a configuration the stack is not running, under a filename saying nothing
        about which one it is. And the absent `default` must not be reported as an
        empty configuration, which is what used to happen: `config` came back `{}`
        because the model coerces with `config_data or {}`, while `yaml_content` was
        dumped *before* that coercion and was the string `"null\\n...\\n"`, so the
        written file's entire content was `null` from a call that reported no error.

        The file is asserted absent, not just the raise: a refusal that had already
        written would leave the next step reading an empty configuration.
        """
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(tmp_path / "c.yaml", notes="not-active"),
            config_profile="only",
            validate=False,
        )
        output = tmp_path / "downloaded.yaml"

        with pytest.raises(IDPResourceNotFoundError) as raised:
            operation.download(output=str(output))

        assert "default" in str(raised.value), "it names the profile it looked for"
        assert "only" not in str(raised.value), (
            "and it does not offer the profile that happens to exist"
        )
        assert not output.exists(), "no null document is left on disk"

    @mock_aws
    def test_the_written_file_carries_the_stack_and_format_provenance(
        self, aws_credentials, config_env, tmp_path
    ):
        """A downloaded file on disk has to say where it came from."""
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(tmp_path / "c.yaml", notes="n"),
            config_profile="p",
            validate=False,
        )
        output = tmp_path / "downloaded.yaml"

        operation.download(config_profile="p", output=str(output))

        lines = output.read_text(encoding="utf-8").splitlines()
        assert lines[0] == f"# Configuration downloaded from stack: {STACK}"
        assert lines[1] == "# Format: full"
        assert "revision" not in lines[1]
        assert yaml.safe_load(output.read_text(encoding="utf-8"))["notes"] == "n"

    @mock_aws
    def test_minimal_format_returns_only_what_differs_from_the_defaults(
        self, aws_credentials, config_env, tmp_path
    ):
        """The point of `minimal` is a file a human can read and re-upload.

        Asserted against the real `get_diff_dict` over the real pattern-2
        defaults, so the test says "this is the diff" rather than "this is
        smaller".
        """
        from idp_common.config.merge_utils import get_diff_dict, load_system_defaults

        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(
                tmp_path / "c.yaml", classes=[], notes="only-this-changed"
            ),
            config_profile="p",
            validate=False,
        )

        full = operation.download(config_profile="p")
        minimal = operation.download(config_profile="p", format="minimal")

        # The diff, plus the mode flag, which the defaults also hold and which a
        # minimal file always carries so it uploads back to the same mode (#2905).
        assert minimal.config == {
            **get_diff_dict(load_system_defaults("pattern-2"), full.config),
            "use_aws_blueprints": False,
        }
        assert minimal.config["notes"] == "only-this-changed"
        assert len(minimal.config) < len(full.config)

    @mock_aws
    def test_minimal_download_of_a_bda_config_resolves_pattern_1_defaults(
        self, aws_credentials, config_env, tmp_path
    ):
        """The auto-detected BDA branch of `download(format="minimal")`.

        With no `pattern=`, the configuration's `use_aws_blueprints` selects the
        BDA pattern's defaults, which `get_minimal_config` diffs against. (It sniffed
        `classification.classificationMethod == "bda"` until config format 0.8;
        that was a THIRD value the key never legitimately held, and it is
        migrated away on read now, so `use_aws_blueprints` — the flag the pipeline itself
        branches on — is what identifies a BDA config.) It raised
        `FileNotFoundError` for everyone while
        `pattern-1.yaml` inherited a module the v0.6 confidence/geometry split had
        deleted, so `config download --format minimal` was unusable on exactly the
        deployments it auto-detects, and failed with a message about a missing YAML
        file that named no profile and no stack
        ([#1203](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1203)).

        Asserting the diff rather than merely the absence of the raise: the point of
        `minimal` is that it subtracts the pattern's defaults, so a pattern whose
        defaults resolved to something wrong would still return a document here.
        """
        from idp_common.config.merge_utils import get_diff_dict, load_system_defaults

        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(
                tmp_path / "c.yaml",
                classes=[],
                use_aws_blueprints=True,
            ),
            config_profile="bda",
            validate=False,
        )

        minimal = operation.download(config_profile="bda", format="minimal")
        full = operation.download(config_profile="bda").config

        # The diff, plus the keys that select which defaults it is a diff
        # against: the mode flag and service, and `notes`, the one other value
        # the two defaults sets hold differently (#2905).
        assert minimal.config == {
            **get_diff_dict(load_system_defaults("pattern-1"), full),
            "use_aws_blueprints": True,
            "blueprint_service": full["blueprint_service"],
            "notes": full["notes"],
        }

    @mock_aws
    def test_an_explicit_pattern_overrides_the_auto_detection(
        self, aws_credentials, config_env, tmp_path
    ):
        """`pattern=` short-circuits the `classificationMethod` sniff.

        Asked with `pattern-2` against a BDA-flavoured config, which is a
        combination the sniff would never pick — so the assertion below can only
        hold if the explicit argument won.
        """
        from idp_common.config.merge_utils import get_diff_dict, load_system_defaults

        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(
                tmp_path / "c.yaml",
                classes=[],
                use_aws_blueprints=True,
            ),
            config_profile="bda",
            validate=False,
        )

        minimal = operation.download(
            config_profile="bda", format="minimal", pattern="pattern-2"
        )
        full = operation.download(config_profile="bda").config

        # Diffed against the defaults `pattern=` names, while the mode keys are
        # still written from the configuration itself (#2905).
        assert minimal.config == {
            **get_diff_dict(load_system_defaults("pattern-2"), full),
            "use_aws_blueprints": True,
            "blueprint_service": full["blueprint_service"],
            "notes": full["notes"],
        }


# --------------------------------------------------------------------------
# download(format="minimal") -> upload() round trip
# --------------------------------------------------------------------------

# The processing modes and Blueprint-mode services a minimal download has to
# carry through an upload. The legacy `use_bda` name is a source written before
# the flag was renamed; migration stores it as `use_aws_blueprints`.
MINIMAL_ROUND_TRIP_SOURCES = {
    "pipeline": {"use_aws_blueprints": False},
    "blueprint-bedrock-data-automation": {
        "use_aws_blueprints": True,
        "blueprint_service": "bedrock-data-automation",
    },
    "blueprint-textract-insights": {
        "use_aws_blueprints": True,
        "blueprint_service": "textract-insights",
    },
    "blueprint-legacy-use-bda": {"use_bda": True},
}


class TestMinimalDownloadRoundTrip:
    """A minimal download uploads back to the same configuration (#2905).

    `download(format="minimal")` writes only what differs from the system defaults
    of the profile's processing mode, and `upload()` merges a file over the
    stack's default profile. A Blueprint-mode minimal file used to leave out
    `use_aws_blueprints`, because Blueprint mode's defaults already set it to true,
    so uploading the file produced a Pipeline-mode profile with no warning, while
    `blueprint_service` survived for a profile on Textract Insights and made the
    file look like Blueprint mode.

    Each case runs the whole round trip against a stack whose default profile is
    what a deployment seeds, the Pipeline-mode system defaults: create the source
    profile, download it minimal to a file, upload that file as a new profile,
    download both in full and compare the effective configurations. The
    comparison is of what the copy will run with, not of the file, so a mode key
    dropped or written under the wrong name anywhere on the way fails here.
    """

    @pytest.mark.parametrize("source_name", sorted(MINIMAL_ROUND_TRIP_SOURCES))
    @mock_aws
    def test_minimal_download_uploads_back_to_the_same_configuration(
        self, source_name, aws_credentials, config_env, tmp_path
    ):
        from idp_common.config.merge_utils import load_system_defaults

        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(
                tmp_path / "default.yaml", **load_system_defaults("pattern-2")
            ),
            config_profile="default",
            validate=False,
        )
        operation.upload(
            config_file=_write_config(
                tmp_path / "source.yaml",
                notes="source profile",
                summarization={"enabled": False},
                **MINIMAL_ROUND_TRIP_SOURCES[source_name],
            ),
            config_profile="source",
            validate=False,
        )
        source = operation.download(config_profile="source").config

        minimal_file = tmp_path / "minimal.yaml"
        operation.download(
            config_profile="source", format="minimal", output=str(minimal_file)
        )
        minimal = yaml.safe_load(minimal_file.read_text(encoding="utf-8"))
        operation.upload(
            config_file=str(minimal_file), config_profile="copy", validate=False
        )
        copy = operation.download(config_profile="copy").config

        assert copy["use_aws_blueprints"] == source["use_aws_blueprints"], (
            "the copy runs in a different processing mode from its source"
        )
        assert copy["blueprint_service"] == source["blueprint_service"]
        assert copy == source
        # The file states its mode itself, under the current name.
        assert minimal["use_aws_blueprints"] is source["use_aws_blueprints"]
        assert "use_bda" not in minimal

    @mock_aws
    def test_a_pipeline_minimal_file_stays_pipeline_over_a_blueprint_default(
        self, aws_credentials, config_env, tmp_path
    ):
        """The mirror case: the stack's default profile is in Blueprint mode.

        A Pipeline-mode minimal file is a diff against the Pipeline defaults,
        which hold `use_aws_blueprints: false`, so without the flag in the file
        the copy inherited Blueprint mode from the default profile it was merged
        over. Only the mode is asserted: every other value equal to the Pipeline
        defaults is taken from that default profile on upload, which is what a
        minimal file means (a full download is the exact copy).
        """
        from idp_common.config.merge_utils import load_system_defaults

        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(
                tmp_path / "default.yaml", **load_system_defaults("pattern-1")
            ),
            config_profile="default",
            validate=False,
        )
        operation.upload(
            config_file=_write_config(
                tmp_path / "source.yaml", notes="source", use_aws_blueprints=False
            ),
            config_profile="source",
            validate=False,
        )
        minimal_file = tmp_path / "minimal.yaml"
        operation.download(
            config_profile="source", format="minimal", output=str(minimal_file)
        )
        operation.upload(
            config_file=str(minimal_file), config_profile="copy", validate=False
        )

        copy = operation.download(config_profile="copy").config
        assert copy["use_aws_blueprints"] is False

    @mock_aws
    def test_an_upload_that_switches_a_profiles_mode_says_so(
        self, aws_credentials, config_env, tmp_path
    ):
        """A Pipeline-mode minimal file over a Blueprint-mode profile switches it.

        That is what the file states, so the upload is accepted, but the switch is
        reported in the result's warnings. A file that leaves the flag out, or
        states the profile's own mode, produces no such warning.
        """
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(tmp_path / "bp.yaml", use_aws_blueprints=True),
            config_profile="bp",
            validate=False,
        )

        same = operation.upload(
            config_file=_write_config(tmp_path / "same.yaml", use_aws_blueprints=True),
            config_profile="bp",
            validate=False,
        )
        silent = operation.upload(
            config_file=_write_config(tmp_path / "none.yaml", notes="n"),
            config_profile="bp",
            validate=False,
        )
        switched = operation.upload(
            config_file=_write_config(tmp_path / "pl.yaml", use_aws_blueprints=False),
            config_profile="bp",
            validate=False,
        )

        def _mode_warnings(result):
            return [w for w in result.warnings if "switches profile" in w]

        assert switched.success
        assert _mode_warnings(switched) == [
            "This upload switches profile 'bp' from Blueprint mode to Pipeline "
            "mode: the file sets use_aws_blueprints: false. Remove the key from "
            "the file to keep the profile's mode."
        ]
        assert _mode_warnings(same) == [] and _mode_warnings(silent) == []
        assert operation.download(config_profile="bp").config["use_aws_blueprints"] is (
            False
        )

    @mock_aws
    def test_a_blueprint_minimal_file_uploads_with_validation_as_blueprint_mode(
        self, aws_credentials, config_env, tmp_path
    ):
        """The path a user takes: `config-upload` validates before it stores.

        Validation is now done against the defaults the file's own mode selects,
        so the Blueprint-mode file is checked as the configuration it will run
        as, and the upload stores it in Blueprint mode.
        """
        from idp_common.config.merge_utils import load_system_defaults

        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(
                tmp_path / "default.yaml", **load_system_defaults("pattern-2")
            ),
            config_profile="default",
            validate=False,
        )
        operation.upload(
            config_file=_write_config(
                tmp_path / "source.yaml",
                use_aws_blueprints=True,
                blueprint_service="textract-insights",
            ),
            config_profile="source",
            validate=False,
        )
        minimal_file = tmp_path / "minimal.yaml"
        operation.download(
            config_profile="source", format="minimal", output=str(minimal_file)
        )

        from idp_common.config import merge_utils

        validated_with = []
        real_validate = merge_utils.validate_config

        def _spy(user_config, pattern="pattern-2", **kwargs):
            validated_with.append(pattern)
            return real_validate(user_config, pattern=pattern, **kwargs)

        with patch.object(merge_utils, "validate_config", side_effect=_spy):
            uploaded = operation.upload(
                config_file=str(minimal_file), config_profile="copy", validate=True
            )

        assert uploaded.success, uploaded.error
        assert validated_with == ["pattern-1"]
        copy = operation.download(config_profile="copy").config
        assert copy["use_aws_blueprints"] is True
        assert copy["blueprint_service"] == "textract-insights"


# --------------------------------------------------------------------------
# activate()
# --------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.config
class TestActivate:
    @mock_aws
    def test_activation_marks_the_profile_and_clears_the_previous_one(
        self, aws_credentials, config_env, tmp_path
    ):
        """Exactly one profile is active, verified on the stored items.

        The failure worth catching is a second activation that sets the new
        profile without clearing the old, leaving two records claiming
        `IsActive` and the queue-time lookup picking whichever it reaches first.
        """
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        config = tmp_path / "c.yaml"
        for name in ("first", "second"):
            operation.upload(
                config_file=_write_config(config, notes=name),
                config_profile=name,
                validate=False,
            )

        operation.activate(config_profile="first")
        result = operation.activate(config_profile="second")

        assert result.success is True
        assert result.activated_version == "second"
        assert result.bda_synced is False
        assert _item(aws_credentials, "Config#second")["IsActive"] is True
        assert _item(aws_credentials, "Config#first").get("IsActive") is not True

    @mock_aws
    def test_activating_a_profile_that_does_not_exist_changes_nothing(
        self, aws_credentials, config_env, tmp_path
    ):
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(tmp_path / "c.yaml", notes="n"),
            config_profile="real",
            validate=False,
        )

        result = operation.activate(config_profile="imaginary")

        assert result.success is False
        assert result.error is not None and "does not exist" in result.error
        assert _item(aws_credentials, "Config#real").get("IsActive") is not True

    @mock_aws
    def test_activating_does_not_export_the_stack_name(
        self, aws_credentials, config_env, tmp_path
    ):
        """The stack name is passed to the blueprint service, never exported.

        `STACK_NAME` in `os.environ` outlives the call, so a long-lived process
        serving several stacks carried one stack's name into code working for
        another. `TestTheStackNameIsPassedNotExported` covers the blueprint paths.
        """
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(tmp_path / "c.yaml", notes="n"),
            config_profile="p",
            validate=False,
        )

        operation.activate(config_profile="p")

        assert "STACK_NAME" not in os.environ

    @mock_aws
    def test_a_manager_failure_is_returned_rather_than_raised(
        self, aws_credentials, config_env, tmp_path, monkeypatch
    ):
        from idp_common.config.configuration_manager import ConfigurationManager

        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(tmp_path / "c.yaml", notes="n"),
            config_profile="p",
            validate=False,
        )
        monkeypatch.setattr(
            ConfigurationManager,
            "activate_version",
            lambda *a, **k: (_ for _ in ()).throw(RuntimeError("conditional check")),
        )

        result = operation.activate(config_profile="p")

        assert result.success is False
        assert result.error is not None and "conditional check" in result.error

    @mock_aws
    def test_a_resource_not_found_propagates_instead_of_becoming_a_result(
        self, aws_credentials, config_env, monkeypatch
    ):
        """Two failure kinds, deliberately handled differently.

        `IDPResourceNotFoundError` means the caller named something that is not
        there, which is a programming or configuration error and is raised.
        Anything else is an operational failure and is reported in the result, so
        a caller iterating over profiles is not stopped by one bad stack.
        """
        from idp_common.config.configuration_manager import ConfigurationManager

        _create_stack(aws_credentials)
        monkeypatch.setattr(
            ConfigurationManager,
            "get_configuration",
            lambda *a, **k: (_ for _ in ()).throw(
                IDPResourceNotFoundError("profile store is gone")
            ),
        )

        with pytest.raises(IDPResourceNotFoundError, match="profile store is gone"):
            _client(aws_credentials).config.activate(config_profile="p")

    @mock_aws
    def test_a_processing_error_also_propagates(
        self, aws_credentials, config_env, tmp_path, monkeypatch
    ):
        """The second of the two exception types `activate` re-raises.

        `IDPProcessingError` is what the config layer raises when the operation
        cannot be carried out as asked — the revision store being unavailable is
        the live example. Folding it into `success=False` would lose the
        distinction between "the activation was attempted and failed" and "the
        activation could not be attempted", which a retry loop needs.
        """
        from idp_common.config.configuration_manager import ConfigurationManager
        from idp_sdk.exceptions import IDPProcessingError

        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(tmp_path / "c.yaml", notes="n"),
            config_profile="p",
            validate=False,
        )
        monkeypatch.setattr(
            ConfigurationManager,
            "activate_version",
            lambda *a, **k: (_ for _ in ()).throw(
                IDPProcessingError("revision store unavailable")
            ),
        )

        with pytest.raises(IDPProcessingError, match="revision store unavailable"):
            operation.activate(config_profile="p")


# --------------------------------------------------------------------------
# activate() with BDA blueprint sync
# --------------------------------------------------------------------------


def _bda_service(
    sync_result, arn="arn:aws:bedrock:us-east-1:1:data-automation-project/p"
):
    """A stand-in for `BlueprintService`.

    Patched rather than faked because the real one calls Bedrock Data Automation,
    which `moto` does not implement. What the tests assert is the state the
    operation leaves in the real DynamoDB table afterwards, plus the arguments
    the sync was asked for — not that a method was reached.
    """
    service = MagicMock()
    service.get_or_create_project_for_version.return_value = arn
    service.create_blueprints_from_custom_configuration.return_value = sync_result
    return service


def _real_sync_entries(*class_ids: str) -> list[dict]:
    """The per-class status entries the **real** sync emits, for `class_ids`.

    `sync_bda` reads the classes it processed out of these entries, so their keys
    are the contract under test — and a hand-written fixture can only show that
    this file and `operations/config.py` agree with each other. That is the state
    the fixtures here were in: they supplied `class_name`, a key no producer in
    the tree writes, which kept a read that could never succeed looking correct.

    So the entries are read off the producer instead, by driving the real
    `BlueprintService.create_blueprints_from_custom_configuration` over its two
    AWS-touching collaborators doubled — `moto` implements no Bedrock Data
    Automation, which is why this is doubled rather than faked. `idp_to_bda` with
    an empty project is the shortest path through it that produces a `success`
    entry per class, and `max_workers` is pinned to 1 so the entries come back in
    the order the classes were given rather than in thread-completion order.
    """
    from idp_common.blueprints.service import BlueprintService

    module = "idp_common.blueprints.service"
    with (
        patch(f"{module}.BDABlueprintCreator"),
        patch(f"{module}.ConfigurationManager"),
        patch.dict(
            os.environ,
            {"CONFIGURATION_TABLE_NAME": "config-table", "STACK_NAME": "idp"},
        ),
    ):
        service = BlueprintService(
            dataAutomationProjectArn="arn:aws:bedrock:us-east-1:1:data-automation-project/p",
            region="us-east-1",
        )
    service.max_workers = 1

    creator = MagicMock()
    creator.list_blueprints.return_value = {"blueprints": []}
    creator.create_blueprint.side_effect = (
        lambda document_type, blueprint_name, schema: {
            "status": "success",
            "blueprint": {
                "blueprintArn": f"arn:aws:bedrock:::blueprint/{blueprint_name}",
                "blueprintName": blueprint_name,
            },
        }
    )
    creator.create_blueprint_version_without_project_update.return_value = {
        "blueprint": {"blueprintVersion": "1"}
    }
    service.blueprint_creator = creator

    config = MagicMock()
    config.classes = [
        {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "$id": class_id,
            "x-aws-idp-document-type": class_id,
            "description": f"A {class_id}",
            "type": "object",
            "properties": {"total": {"type": "string", "description": "Total"}},
        }
        for class_id in class_ids
    ]
    service.config_manager = MagicMock()
    service.config_manager.get_configuration.return_value = config

    return service.create_blueprints_from_custom_configuration(
        version="derived", sync_direction="idp_to_bda", sync_mode="merge"
    )


@pytest.mark.unit
@pytest.mark.config
class TestActivateSyncsBdaBlueprints:
    @mock_aws
    def test_a_bda_config_syncs_blueprints_and_records_the_project(
        self, aws_credentials, config_env, tmp_path
    ):
        """Full sync: status `synced` and the project ARN persisted on the profile.

        Both attributes are read back out of DynamoDB. They are what the Web UI
        shows as the profile's BDA state and what the next activation reuses
        instead of creating a second BDA project.
        """
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(
                tmp_path / "c.yaml", classes=[], use_aws_blueprints=True
            ),
            config_profile="bda",
            validate=False,
        )
        service = _bda_service([{"status": "success", "class": "Invoice"}])

        with patch(
            "idp_common.blueprints.service.BlueprintService",
            return_value=service,
        ) as constructor:
            result = operation.activate(config_profile="bda")

        assert result.success is True
        assert (result.bda_synced, result.bda_classes_synced) == (True, 1)
        assert result.bda_classes_failed == 0
        assert constructor.call_args.kwargs["region"] == aws_credentials
        service.create_blueprints_from_custom_configuration.assert_called_once_with(
            sync_direction="idp_to_bda", version="bda", sync_mode="replace"
        )

        item = _item(aws_credentials, "Config#bda")
        assert item["IsActive"] is True
        assert item["BdaSyncStatus"] == "synced"
        assert item["BdaProjectArn"].endswith("/p")

    @mock_aws
    def test_a_partial_sync_activates_anyway_and_says_so(
        self, aws_credentials, config_env, tmp_path
    ):
        """Some classes synced: activation proceeds, status recorded as `partial`.

        Refusing here would block a deployment over one malformed class; hiding
        it would leave the operator believing every class has a blueprint. The
        `partial` marker in DynamoDB is the durable record of the difference.
        """
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(
                tmp_path / "c.yaml", classes=[], use_aws_blueprints=True
            ),
            config_profile="bda",
            validate=False,
        )
        service = _bda_service(
            [
                {"status": "success", "class": "Invoice"},
                {"status": "error", "class": "Weird"},
            ]
        )

        with patch(
            "idp_common.blueprints.service.BlueprintService",
            return_value=service,
        ):
            result = operation.activate(config_profile="bda")

        assert result.success is True
        assert (result.bda_classes_synced, result.bda_classes_failed) == (1, 1)
        item = _item(aws_credentials, "Config#bda")
        assert item["BdaSyncStatus"] == "partial"
        assert item["IsActive"] is True

    @mock_aws
    def test_a_total_sync_failure_aborts_the_activation(
        self, aws_credentials, config_env, tmp_path
    ):
        """Nothing synced: the profile must NOT become active.

        This is the assertion the whole BDA branch exists for. Activating a BDA
        profile whose blueprints do not exist sends every subsequent document to
        a project with nothing to extract with, and the run reports success with
        empty results. `IsActive` staying off, read from the item itself, is the
        only proof that the abort happened.
        """
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(
                tmp_path / "c.yaml", classes=[], use_aws_blueprints=True
            ),
            config_profile="bda",
            validate=False,
        )
        service = _bda_service([{"status": "error", "class": "Invoice"}])

        with patch(
            "idp_common.blueprints.service.BlueprintService",
            return_value=service,
        ):
            result = operation.activate(config_profile="bda")

        assert result.success is False
        assert result.bda_synced is False
        assert result.bda_classes_failed == 1
        assert result.error is not None and "activation aborted" in result.error
        item = _item(aws_credentials, "Config#bda")
        assert item.get("IsActive") is not True, "aborted sync still activated"
        assert "BdaSyncStatus" not in item

    @mock_aws
    def test_an_exception_from_the_sync_aborts_the_activation(
        self, aws_credentials, config_env, tmp_path
    ):
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(
                tmp_path / "c.yaml", classes=[], use_aws_blueprints=True
            ),
            config_profile="bda",
            validate=False,
        )
        service = _bda_service([])
        service.create_blueprints_from_custom_configuration.side_effect = RuntimeError(
            "AccessDeniedException"
        )

        with patch(
            "idp_common.blueprints.service.BlueprintService",
            return_value=service,
        ):
            result = operation.activate(config_profile="bda")

        assert result.success is False
        assert result.error is not None and "BDA sync error" in result.error
        assert _item(aws_credentials, "Config#bda").get("IsActive") is not True

    @mock_aws
    def test_an_existing_project_arn_is_reused_rather_than_recreated(
        self, aws_credentials, config_env, tmp_path
    ):
        """A profile that already has a BDA project keeps it.

        Creating a second project per activation would leak a BDA project on
        every deploy and detach the blueprints the previous one owned.
        """
        from idp_common.config.configuration_manager import ConfigurationManager

        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(
                tmp_path / "c.yaml", classes=[], use_aws_blueprints=True
            ),
            config_profile="bda",
            validate=False,
        )
        existing = "arn:aws:bedrock:us-east-1:1:data-automation-project/already-there"
        ConfigurationManager(
            table_name=_table(aws_credentials).name, region=aws_credentials
        ).set_bda_project_arn("bda", existing, "synced")
        service = _bda_service([{"status": "success", "class": "Invoice"}])

        with patch(
            "idp_common.blueprints.service.BlueprintService",
            return_value=service,
        ) as constructor:
            operation.activate(config_profile="bda")

        assert constructor.call_args.kwargs["dataAutomationProjectArn"] == existing
        service.get_or_create_project_for_version.assert_not_called()
        assert _item(aws_credentials, "Config#bda")["BdaProjectArn"] == existing

    @mock_aws
    def test_a_non_bda_config_does_not_reach_the_blueprint_service(
        self, aws_credentials, config_env, tmp_path
    ):
        """`use_aws_blueprints: false` must not construct the service at all.

        Constructing it would make every activation on a pipeline-mode stack
        depend on Bedrock Data Automation being reachable and permitted.
        """
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(
                tmp_path / "c.yaml", classes=[], use_aws_blueprints=False
            ),
            config_profile="plain",
            validate=False,
        )

        with patch("idp_common.blueprints.service.BlueprintService") as constructor:
            result = operation.activate(config_profile="plain")

        constructor.assert_not_called()
        assert result.success is True
        assert result.bda_synced is False


# --------------------------------------------------------------------------
# delete()
# --------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.config
class TestDelete:
    @pytest.mark.parametrize("spelling", ["config_version", "config_profile"])
    @mock_aws
    def test_deleting_a_profile_removes_its_item(
        self, aws_credentials, config_env, tmp_path, spelling
    ):
        """Both argument spellings reach the same delete.

        `config_profile` is the current name and `config_version` the former one;
        the parametrisation is here because the alias is resolved in a helper and
        a regression would only show up on one of the two.
        """
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(tmp_path / "c.yaml", notes="n"),
            config_profile="doomed",
            validate=False,
        )
        assert _item(aws_credentials, "Config#doomed") is not None

        result = operation.delete(**{spelling: "doomed"})

        assert result.success is True
        assert result.deleted_version == "doomed"
        assert _item(aws_credentials, "Config#doomed") is None

    @mock_aws
    def test_the_active_profile_cannot_be_deleted(
        self, aws_credentials, config_env, tmp_path
    ):
        """Refused by the manager, reported as a result, and the item survives.

        Deleting the running configuration would leave the pipeline pointing at
        nothing, so the item still being there after the call is the assertion
        that matters.
        """
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(tmp_path / "c.yaml", notes="n"),
            config_profile="live",
            validate=False,
        )
        operation.activate(config_profile="live")

        result = operation.delete(config_profile="live")

        assert result.success is False
        assert result.error is not None and "active" in result.error.lower()
        assert _item(aws_credentials, "Config#live") is not None

    @mock_aws
    def test_the_profiles_own_project_and_blueprints_are_deleted_with_it(
        self, aws_credentials, config_env, tmp_path, monkeypatch
    ):
        """#3030: the web UI's delete, shared, not the bare profile delete.

        The profile links a project this deployment created for it, so the project
        and the blueprint this stack named go with the profile, through the same
        `idp_common.blueprints.profile_delete` the configuration resolver runs.
        """
        from idp_common.blueprints import profile_delete

        project = "arn:aws:bedrock:us-east-1:123456789012:data-automation-project/p1"
        blueprint = "arn:aws:bedrock:us-east-1:123456789012:blueprint/b1"
        calls: list = []

        class _Creator:
            def list_blueprints(self, project_arn, stage="LIVE"):
                return {"blueprints": [{"blueprintArn": blueprint}]}

            def list_all_blueprints_with_prefix(self, prefix, strict=False):
                calls.append(("prefix", prefix))
                return [{"blueprintArn": blueprint, "blueprintName": f"{STACK}-W2-1"}]

            def delete_blueprint(self, arn, version=None):
                calls.append(("delete_blueprint", arn))
                return True

        class _Service:
            def __init__(self, arn, region, stack_name=None):
                calls.append(("service", arn, region))
                self.blueprint_creator = _Creator()
                self.blueprint_name_prefix = stack_name

            def delete_project(self, arn):
                calls.append(("delete_project", arn))
                return True

        monkeypatch.setattr(profile_delete, "_service_for", _Service)
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(tmp_path / "c.yaml", notes="n"),
            config_profile="blueprints",
            validate=False,
        )
        _table(aws_credentials).put_item(
            Item={"Configuration": "BdaProject#blueprints", "ProjectArn": project}
        )
        _table(aws_credentials).update_item(
            Key={"Configuration": "Config#blueprints"},
            UpdateExpression="SET BdaProjectArn = :a",
            ExpressionAttributeValues={":a": project},
        )

        result = operation.delete(config_profile="blueprints")

        assert result.success is True, result.error
        assert _item(aws_credentials, "Config#blueprints") is None
        assert result.project_arn == project
        assert result.project_deleted is True
        assert result.blueprints_deleted == [blueprint]
        assert ("delete_project", project) in calls
        assert ("delete_blueprint", blueprint) in calls
        assert ("prefix", f"{STACK}-") in calls
        assert ("service", project, aws_credentials) in calls
        assert result.message == (
            f"Linked BDA project deleted: {project} Deleted 1 of its blueprints."
        )

    @mock_aws
    def test_a_resource_not_found_propagates(
        self, aws_credentials, config_env, monkeypatch
    ):
        """Same split as `activate`: not-found raises, everything else reports."""
        from idp_common.config.configuration_manager import ConfigurationManager

        _create_stack(aws_credentials)
        monkeypatch.setattr(
            ConfigurationManager,
            "delete_configuration",
            lambda *a, **k: (_ for _ in ()).throw(
                IDPResourceNotFoundError("no such profile")
            ),
        )

        with pytest.raises(IDPResourceNotFoundError, match="no such profile"):
            _client(aws_credentials).config.delete(config_profile="ghost")


@pytest.mark.unit
@pytest.mark.config
class TestTheStackNameIsPassedNotExported:
    """Two stacks in one process do not cross.

    `activate`, `sync_bda` and `delete` used to set `STACK_NAME` in `os.environ`
    for the blueprint service to read, and the variable stayed set after the call.
    A process that is itself a stack's (a Lambda, with its own `STACK_NAME`) or
    that serves several stacks then named the last stack the SDK touched in
    everything that read it afterwards: project names, the blueprint-name prefix
    the profile delete and the orphan cleanup use to decide which blueprints
    this stack created. Each test starts with the host's own `STACK_NAME` set
    to another stack and checks that the call used its own stack's name and left
    the host's in place.
    """

    HOST = "host-stack"

    @staticmethod
    def _bda_profile(region, tmp_path, name=STACK):
        _create_stack(region, name=name)
        operation = IDPClient(stack_name=name, region=region).config
        operation.upload(
            config_file=_write_config(
                tmp_path / f"{name}.yaml", classes=[], use_aws_blueprints=True
            ),
            config_profile="bda",
            validate=False,
        )
        return operation

    @mock_aws
    def test_activate(self, aws_credentials, config_env, tmp_path, monkeypatch):
        monkeypatch.setenv("STACK_NAME", self.HOST)
        operation = self._bda_profile(aws_credentials, tmp_path)
        service = _bda_service([{"status": "success", "class": "Invoice"}])

        with patch(
            "idp_common.blueprints.service.BlueprintService", return_value=service
        ) as constructor:
            operation.activate(config_profile="bda")

        assert constructor.call_args.kwargs["stack_name"] == STACK
        assert os.environ["STACK_NAME"] == self.HOST

    @mock_aws
    def test_sync_bda(self, aws_credentials, config_env, tmp_path, monkeypatch):
        monkeypatch.setenv("STACK_NAME", self.HOST)
        operation = self._bda_profile(aws_credentials, tmp_path)
        service = _bda_service(_real_sync_entries("Invoice"))

        with patch(
            "idp_common.blueprints.service.BlueprintService", return_value=service
        ) as constructor:
            operation.sync_bda(config_profile="bda")

        assert constructor.call_args.kwargs["stack_name"] == STACK
        assert os.environ["STACK_NAME"] == self.HOST

    @mock_aws
    def test_delete_on_two_stacks(
        self, aws_credentials, config_env, tmp_path, monkeypatch
    ):
        """One process deletes a profile on each of two stacks: each delete
        recognises its own stack's blueprints, and the host's name survives."""
        from idp_common.blueprints import profile_delete
        from idp_common.blueprints.service import BlueprintService

        monkeypatch.setenv("STACK_NAME", self.HOST)
        prefixes: list = []

        def _service(arn, region, stack_name=None):
            # The real constructor, with the AWS clients it builds doubled, so
            # what is asserted is the prefix BlueprintService itself derives.
            module = "idp_common.blueprints.service"
            with (
                patch(f"{module}.BDABlueprintCreator"),
                patch(f"{module}.ConfigurationManager"),
            ):
                service = BlueprintService(
                    dataAutomationProjectArn=arn,
                    region=region,
                    stack_name=stack_name,
                )
            prefixes.append(service.blueprint_name_prefix)
            service.blueprint_creator.list_blueprints.return_value = {"blueprints": []}
            service.delete_project = lambda project_arn: True
            return service

        monkeypatch.setattr(profile_delete, "_service_for", _service)
        project = "arn:aws:bedrock:us-east-1:123456789012:data-automation-project/p"
        for name in ("stack-one", "stack-two"):
            operation = self._bda_profile(aws_credentials, tmp_path, name=name)
            table = boto3.resource("dynamodb", region_name=aws_credentials).Table(
                _physical_id(aws_credentials, name, "ConfigurationTable")
            )
            table.put_item(
                Item={"Configuration": "BdaProject#bda", "ProjectArn": project}
            )
            table.update_item(
                Key={"Configuration": "Config#bda"},
                UpdateExpression="SET BdaProjectArn = :a",
                ExpressionAttributeValues={":a": project},
            )

            result = operation.delete(config_profile="bda")

            assert result.success is True, result.error
            assert result.project_deleted is True
            assert prefixes[-1] == name
            assert os.environ["STACK_NAME"] == self.HOST

        # The host's own service, built after both calls, still names the host.
        with (
            patch("idp_common.blueprints.service.BDABlueprintCreator"),
            patch("idp_common.blueprints.service.ConfigurationManager"),
        ):
            assert BlueprintService().blueprint_name_prefix == self.HOST


@pytest.mark.unit
@pytest.mark.config
class TestDeleteRefusesAMappedProfile:
    """`idp-cli config-delete` refuses what the web UI refuses.

    A configuration prefix mapping or an attribute mapping that names the profile
    would resolve to nothing once it is gone, so every document routed by it
    would process under the default configuration. The refusal lives in
    `idp_common.blueprints.profile_delete`, which both run, so the message is the
    web UI's word for word.
    """

    @mock_aws
    def test_a_prefix_mapping_refuses_the_delete(
        self, aws_credentials, config_env, tmp_path
    ):
        from idp_common.config.prefix_mappings import PrefixMappingStore

        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(tmp_path / "c.yaml", notes="n"),
            config_profile="routed",
            validate=False,
        )
        PrefixMappingStore(_table(aws_credentials)).put("acme/", "routed")

        result = operation.delete(config_profile="routed")

        assert result.success is False
        assert result.error == (
            "Cannot delete profile 'routed': it is assigned by 1 configuration "
            "mapping(s) (acme/). Delete or repoint them first on the Prefix "
            "Mappings page, which lists both kinds."
        )
        assert _item(aws_credentials, "Config#routed") is not None

    @mock_aws
    def test_an_attribute_mapping_refuses_the_delete(
        self, aws_credentials, config_env, tmp_path
    ):
        from idp_common.config.attribute_mappings import AttributeMappingStore

        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(tmp_path / "c.yaml", notes="n"),
            config_profile="claims",
            validate=False,
        )
        AttributeMappingStore(_table(aws_credentials)).put(
            "document_type", "bordereau", "claims"
        )

        result = operation.delete(config_profile="claims")

        assert result.success is False
        assert result.error is not None
        assert "attribute 'document_type'" in result.error
        # Named by key only: the mapped value is document data.
        assert "bordereau" not in result.error
        assert _item(aws_credentials, "Config#claims") is not None

    @mock_aws
    def test_unreadable_mappings_refuse_the_delete(
        self, aws_credentials, config_env, tmp_path, monkeypatch
    ):
        from idp_common.config.prefix_mappings import PrefixMappingStore

        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(tmp_path / "c.yaml", notes="n"),
            config_profile="unsure",
            validate=False,
        )

        def _unreadable(self, *, consistent=True):
            raise RuntimeError("throttled")

        monkeypatch.setattr(PrefixMappingStore, "list", _unreadable)

        result = operation.delete(config_profile="unsure")

        assert result.success is False
        assert result.error is not None and "Could not confirm" in result.error
        assert _item(aws_credentials, "Config#unsure") is not None


# --------------------------------------------------------------------------
# revisions()
# --------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.config
class TestRevisions:
    @mock_aws
    def test_an_unreadable_index_raises_rather_than_reporting_no_history(
        self, aws_credentials, config_env, tmp_path
    ):
        """A failed read is not an empty history.

        The module already distinguishes "history disabled" (no Configuration
        bucket) from "no revisions"; this is the third case — the store is
        enabled and the read failed — and it has to be distinguishable too.
        """
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(tmp_path / "c.yaml", notes="n"),
            config_profile="p",
            validate=False,
        )
        boto3.client("dynamodb", region_name=aws_credentials).delete_table(
            TableName=_table(aws_credentials).name
        )

        with pytest.raises(IDPResourceNotFoundError, match="Failed to list revisions"):
            operation.revisions(config_profile="p")


# --------------------------------------------------------------------------
# sync_bda()
# --------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.config
class TestSyncBda:
    def test_the_sync_names_each_class_under_the_key_the_result_reads(self):
        """The key `processed_classes` is built from, read off the producer.

        This is the assertion the rest of this class's fixtures rest on. The two
        keys `sync_bda` used to look for, `class_name` and `name`, are asserted
        absent as well as `class` present: while both were merely *missing*, the
        read fell through to a literal for every class, the counts beside it
        stayed right, and the field reported a list of placeholders that looked
        like a list of answers.
        """
        entries = _real_sync_entries("Invoice", "W2")

        assert [entry["class"] for entry in entries] == ["Invoice", "W2"]
        assert all(
            "class_name" not in entry and "name" not in entry for entry in entries
        )

    @mock_aws
    def test_a_full_sync_reports_every_class_and_records_synced(
        self, aws_credentials, config_env, tmp_path
    ):
        """The classes are reported by name, not just counted.

        Asserting `len(processed_classes) == 2` would pass against a read that
        named neither of them, which is how this went unnoticed; the names are
        what the CLI prints under "Classes synced" and the only part of the result
        that says *which* classes reached BDA.
        """
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(
                tmp_path / "c.yaml", classes=[], use_aws_blueprints=True
            ),
            config_profile="bda",
            validate=False,
        )
        service = _bda_service(_real_sync_entries("Invoice", "W2"))

        with patch(
            "idp_common.blueprints.service.BlueprintService",
            return_value=service,
        ):
            result = operation.sync_bda(config_profile="bda")

        assert isinstance(result, ConfigSyncBdaResult)
        assert result.success is True
        assert (result.direction, result.mode) == ("bidirectional", "replace")
        assert (result.classes_synced, result.classes_failed) == (2, 0)
        assert result.processed_classes == ["Invoice", "W2"]
        assert result.error is None
        assert _item(aws_credentials, "Config#bda")["BdaSyncStatus"] == "synced"

    @mock_aws
    def test_the_direction_and_mode_are_passed_through_verbatim(
        self, aws_credentials, config_env, tmp_path
    ):
        """`merge` versus `replace` decides whether blueprints are deleted.

        Swapping them would delete blueprints a caller asked to keep, so the
        values have to reach the service unchanged rather than being
        re-derived.
        """
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(
                tmp_path / "c.yaml", classes=[], use_aws_blueprints=True
            ),
            config_profile="bda",
            validate=False,
        )
        service = _bda_service([{"status": "success", "class": "Invoice"}])

        with patch(
            "idp_common.blueprints.service.BlueprintService",
            return_value=service,
        ):
            result = operation.sync_bda(
                direction="bda_to_idp", mode="merge", config_profile="bda"
            )

        service.create_blueprints_from_custom_configuration.assert_called_once_with(
            sync_direction="bda_to_idp", version="bda", sync_mode="merge"
        )
        assert (result.direction, result.mode) == ("bda_to_idp", "merge")

    @mock_aws
    def test_no_profile_named_syncs_the_active_one(
        self, aws_credentials, config_env, tmp_path
    ):
        """`sync_bda()` with no profile means the one the stack is running."""
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        config = tmp_path / "c.yaml"
        for name in ("idle", "live"):
            operation.upload(
                config_file=_write_config(
                    config, classes=[], use_aws_blueprints=True, notes=name
                ),
                config_profile=name,
                validate=False,
            )
        service = _bda_service([{"status": "success", "class": "Invoice"}])

        # The activation is inside the patch too: these are BDA configs, so
        # activate() runs its own blueprint sync and would otherwise reach the
        # real service, abort, and leave no profile active at all — which is how
        # this test first failed, with sync_bda() then resolving `version=None`.
        with patch(
            "idp_common.blueprints.service.BlueprintService",
            return_value=service,
        ):
            operation.activate(config_profile="live")
            operation.sync_bda()

        assert (
            service.create_blueprints_from_custom_configuration.call_args.kwargs[
                "version"
            ]
            == "live"
        )

    @mock_aws
    def test_a_partial_sync_is_not_a_success(
        self, aws_credentials, config_env, tmp_path
    ):
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(
                tmp_path / "c.yaml", classes=[], use_aws_blueprints=True
            ),
            config_profile="bda",
            validate=False,
        )
        service = _bda_service(
            [
                {"status": "success", "class": "Invoice"},
                {"status": "error", "class": "Broken"},
            ]
        )

        with patch(
            "idp_common.blueprints.service.BlueprintService",
            return_value=service,
        ):
            result = operation.sync_bda(config_profile="bda")

        assert result.success is False
        assert result.error == "1 class(es) failed to sync"
        assert _item(aws_credentials, "Config#bda")["BdaSyncStatus"] == "partial"

    @mock_aws
    def test_a_total_failure_leaves_no_sync_status_behind(
        self, aws_credentials, config_env, tmp_path
    ):
        """Nothing synced: neither `synced` nor `partial` is recorded.

        Writing `partial` for a run in which zero classes succeeded would
        overstate the state of the BDA project on the profile a UI reads.
        """
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(
                tmp_path / "c.yaml", classes=[], use_aws_blueprints=True
            ),
            config_profile="bda",
            validate=False,
        )
        service = _bda_service([{"status": "error", "class": "Invoice"}])

        with patch(
            "idp_common.blueprints.service.BlueprintService",
            return_value=service,
        ):
            result = operation.sync_bda(config_profile="bda")

        assert result.success is False
        assert (result.classes_synced, result.classes_failed) == (0, 1)
        assert "BdaSyncStatus" not in _item(aws_credentials, "Config#bda")

    @mock_aws
    def test_an_entry_that_names_no_class_fails_the_sync_rather_than_inventing_one(
        self, aws_credentials, config_env, tmp_path
    ):
        """An unreadable entry is reported as such, not filled in.

        Every entry the sync emits carries `class`, so the only way to reach this
        is a rename inside the producer — and the answer to that has to be
        distinguishable from a real class name. A placeholder is not: it is a
        plausible string in a list of plausible strings, which is why the field
        spent its whole life reporting one. The sync's own error path carries the
        failure out, naming the key, and `BdaSyncStatus` is deliberately left
        unwritten: a result nobody could build is not evidence the profile synced.
        """
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(
                tmp_path / "c.yaml", classes=[], use_aws_blueprints=True
            ),
            config_profile="bda",
            validate=False,
        )
        renamed = _real_sync_entries("Invoice")
        renamed[0]["klass"] = renamed[0].pop("class")
        service = _bda_service(renamed)

        with patch(
            "idp_common.blueprints.service.BlueprintService",
            return_value=service,
        ):
            result = operation.sync_bda(config_profile="bda")

        assert result.success is False
        assert result.processed_classes == []
        assert result.error is not None
        assert "'class'" in result.error
        # `error` is printed verbatim by the CLI, and `str()` of a KeyError is the
        # message wrapped in quotes — so the sentence has to start the string, not
        # sit inside a quoted repr of itself.
        assert result.error.startswith("A BDA sync status entry carries no")
        assert "BdaSyncStatus" not in _item(aws_credentials, "Config#bda")

    @mock_aws
    def test_a_sync_exception_is_returned_with_the_direction_preserved(
        self, aws_credentials, config_env, tmp_path
    ):
        """A failed sync still reports what was attempted.

        `direction` and `mode` in the failure result are how a caller retrying or
        logging knows which sync failed; losing them on the error path would make
        the result unactionable.
        """
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(
                tmp_path / "c.yaml", classes=[], use_aws_blueprints=True
            ),
            config_profile="bda",
            validate=False,
        )
        service = _bda_service([])
        service.create_blueprints_from_custom_configuration.side_effect = RuntimeError(
            "ValidationException: blueprint limit"
        )

        with patch(
            "idp_common.blueprints.service.BlueprintService",
            return_value=service,
        ):
            result = operation.sync_bda(direction="idp_to_bda", config_profile="bda")

        assert result.success is False
        assert result.direction == "idp_to_bda"
        assert result.error is not None and "blueprint limit" in result.error
        assert result.classes_synced == 0


# --------------------------------------------------------------------------
# Defects pinned at their current behaviour
# --------------------------------------------------------------------------


@pytest.mark.unit
@pytest.mark.config
class TestConfigDefectsPinnedAtCurrentBehaviour:
    @mock_aws
    def test_download_leaks_the_dynamodb_partition_key_into_the_config(
        self, aws_credentials, config_env, tmp_path
    ):
        """DEFECT — `operations/config.py:337-348`.

        The revision branch immediately above strips `_config_format` and
        `config_type`, with a comment saying why: "neither is part of the
        configuration a caller edits or re-uploads". The head branch strips
        nothing, so the same profile read two ways differs by `config_type` *and*
        by `Configuration` — the DynamoDB partition key, which is not a
        configuration field under any reading and is written into the downloaded
        YAML.

        Two observable consequences, both asserted here. A caller diffing "what is
        live" against "what an earlier run used" sees changes in two keys nobody
        edited. And re-uploading the file the tool just produced — the documented
        edit-and-upload loop — reports `Unknown field 'Configuration'`, a warning
        about a key the user never wrote.
        """
        _create_stack(aws_credentials)
        operation = _client(aws_credentials).config
        operation.upload(
            config_file=_write_config(tmp_path / "c.yaml", classes=[], notes="n"),
            config_profile="p",
            validate=False,
        )

        head = operation.download(config_profile="p")
        revision = operation.download(config_profile="p", config_revision=1)

        assert "Configuration" in head.config, "storage key leaks into the head form"
        assert "Configuration" not in revision.config, "the revision form strips it"
        assert set(head.config) - set(revision.config) == {
            "Configuration",
            "config_type",
        }

        output = tmp_path / "round-trip.yaml"
        operation.download(config_profile="p", output=str(output))
        assert "Configuration" in operation.validate(str(output)).unknown_fields, (
            "the tool's own output fails its own validation as an unknown field"
        )
