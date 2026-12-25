# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Unit tests for config_library YAML/JSON files.

Validates that all configuration files in the config_library are:
1. Valid YAML/JSON that can be parsed without errors
2. Contain expected top-level keys
3. Have properly quoted string values (no YAML parsing ambiguities)

Run with: pytest config_library/test_config_library.py -v
Or via: make test-config-library
"""

import json
import os
import re
from pathlib import Path

import pytest
import yaml

# Find config_library root relative to this test file
CONFIG_LIBRARY_ROOT = Path(__file__).parent


def discover_config_files():
    """Discover all config.yaml and config.json files in the config_library."""
    config_files = []
    for root, _dirs, files in os.walk(CONFIG_LIBRARY_ROOT):
        for filename in files:
            if filename in ("config.yaml", "config.yml", "config.json"):
                filepath = Path(root) / filename
                # Create a readable test ID from the relative path
                rel_path = filepath.relative_to(CONFIG_LIBRARY_ROOT)
                config_files.append(pytest.param(filepath, id=str(rel_path)))
    return config_files


def discover_yaml_files():
    """Discover all YAML files in the config_library (configs + pricing)."""
    yaml_files = []
    for root, _dirs, files in os.walk(CONFIG_LIBRARY_ROOT):
        for filename in files:
            if filename.endswith((".yaml", ".yml")) and not filename.startswith(
                "test_"
            ):
                filepath = Path(root) / filename
                rel_path = filepath.relative_to(CONFIG_LIBRARY_ROOT)
                yaml_files.append(pytest.param(filepath, id=str(rel_path)))
    return yaml_files


class TestConfigLibraryYamlValidity:
    """Test that all YAML files in config_library are valid YAML."""

    @pytest.mark.parametrize("yaml_file", discover_yaml_files())
    def test_yaml_parses_successfully(self, yaml_file: Path):
        """Each YAML file must parse without errors."""
        content = yaml_file.read_text(encoding="utf-8")
        try:
            result = yaml.safe_load(content)
        except yaml.YAMLError as e:
            pytest.fail(
                f"YAML parse error in {yaml_file.relative_to(CONFIG_LIBRARY_ROOT)}: {e}"
            )

        # Verify it parsed to something (not empty)
        assert result is not None, (
            f"YAML file {yaml_file.name} parsed to None (empty file?)"
        )


class TestConfigFilesStructure:
    """Test that config files have expected structure."""

    @pytest.mark.parametrize("config_file", discover_config_files())
    def test_config_parses_to_dict(self, config_file: Path):
        """Each config file must parse to a dictionary."""
        content = config_file.read_text(encoding="utf-8")

        if config_file.suffix == ".json":
            parsed = json.loads(content)
        else:
            parsed = yaml.safe_load(content)

        assert isinstance(parsed, dict), (
            f"Config file {config_file.relative_to(CONFIG_LIBRARY_ROOT)} "
            f"should parse to a dict, got {type(parsed).__name__}"
        )

    @pytest.mark.parametrize("config_file", discover_config_files())
    def test_notes_field_is_string(self, config_file: Path):
        """If a notes field exists, it must be a plain string (not a dict from unquoted YAML)."""
        content = config_file.read_text(encoding="utf-8")

        if config_file.suffix == ".json":
            parsed = json.loads(content)
        else:
            parsed = yaml.safe_load(content)

        if "notes" in parsed:
            assert isinstance(parsed["notes"], str), (
                f"Config file {config_file.relative_to(CONFIG_LIBRARY_ROOT)}: "
                f"'notes' field should be a string, got {type(parsed['notes']).__name__}. "
                f"This usually means the YAML value contains unquoted colons - wrap it in quotes."
            )

    @pytest.mark.parametrize("config_file", discover_config_files())
    def test_classes_field_is_list(self, config_file: Path):
        """If a classes field exists, it must be a list."""
        content = config_file.read_text(encoding="utf-8")

        if config_file.suffix == ".json":
            parsed = json.loads(content)
        else:
            parsed = yaml.safe_load(content)

        if "classes" in parsed:
            assert isinstance(parsed["classes"], list), (
                f"Config file {config_file.relative_to(CONFIG_LIBRARY_ROOT)}: "
                f"'classes' field should be a list, got {type(parsed['classes']).__name__}"
            )

    @pytest.mark.parametrize("config_file", discover_config_files())
    def test_use_bda_field_is_boolean(self, config_file: Path):
        """The Blueprint mode flag, when present, must be a boolean.

        Checked under ``use_aws_blueprints`` and under ``use_bda``, its name before
        Blueprint mode served two services, which a configuration may still use.
        """
        content = config_file.read_text(encoding="utf-8")

        if config_file.suffix == ".json":
            parsed = json.loads(content)
        else:
            parsed = yaml.safe_load(content)

        for key in ("use_aws_blueprints", "use_bda"):
            if key in parsed:
                assert isinstance(parsed[key], bool), (
                    f"Config file {config_file.relative_to(CONFIG_LIBRARY_ROOT)}: "
                    f"'{key}' field should be a boolean, got "
                    f"{type(parsed[key]).__name__} with value '{parsed[key]}'"
                )


def _names_a_model(key) -> bool:
    """Is `key` a field whose value is a model identifier?

    Matched by SUFFIX, not against the pair ("model", "model_id"). Some
    model-bearing fields in this library are named neither — `escalation_model` and
    `analysis_model_id`, in `unified/lending-package-sample-govcloud/config.yaml` —
    so an exact-pair predicate misses them and a private-account ARN written into
    one passes every check in this file. The suffix reaches them all and, more to the
    point, reaches the next such field without anyone remembering to add it.
    `test_every_model_bearing_key_in_the_tree_is_matched` derives the set.
    """
    return isinstance(key, str) and (key.endswith("model") or key.endswith("model_id"))


def _iter_model_values(node, path=""):
    """Yield every (dotted-path, value) for a key that names a model."""
    if isinstance(node, dict):
        for key, value in node.items():
            here = f"{path}.{key}" if path else str(key)
            if _names_a_model(key) and isinstance(value, str):
                yield here, value
            else:
                yield from _iter_model_values(value, here)
    elif isinstance(node, list):
        for i, item in enumerate(node):
            yield from _iter_model_values(item, f"{path}[{i}]")


# A Bedrock ARN carrying an account id names a resource that exists only in that
# account: a custom-model-deployment, a provisioned model, an imported model, an
# application inference profile. A *foundation* model ARN has an EMPTY account
# segment (`arn:aws:bedrock:us-east-1::foundation-model/...`) and is therefore fine,
# which is why this keys on the account segment being populated rather than on a list
# of resource types that would go stale as Bedrock adds them.
#
# ⚠️ Bedrock only. A private-account **SageMaker** endpoint ARN — the Pattern-3 UDOP
# shape — has a populated account segment too and is not matched here. That is a
# deliberate bound rather than an oversight: `scripts/check_account_ids.py` (PR #1092)
# gates committed account ids generally, whatever service names them, so between the
# two the class is covered. The residual is that this check alone would not catch a
# SageMaker endpoint, and #1092's own coverage of this directory is what its three
# preset exemption entries currently suppress — entries slated for deletion once both
# changes have landed. If #1092 is ever removed, widen the pattern here to any ARN
# with a populated account segment.
ACCOUNT_SCOPED_BEDROCK_ARN = re.compile(r"^arn:[^:]*:bedrock:[^:]*:\d{12}:")

# The presets whose whole purpose is to demonstrate a fine-tuned model, and which
# therefore have to express "substitute your own deployment" without shipping one.
# Named so that the check below cannot silently stop covering them.
FINE_TUNED_PRESETS = (
    "unified/docsplit/docsplit_finedtuned_config.yaml",
    "unified/ocr-benchmark/fine_tuned_config.yaml",
    "unified/ocr-benchmark/ocr_fine_tuned_config.yaml",
)


class TestNoAccountScopedModelArns:
    """A shipped preset must not pin a model to someone else's account.

    `config_library/` is published into every deployment's configuration bucket, so a
    `model` value naming a Bedrock resource in one specific account cannot work for
    any other reader: Bedrock answers `AccessDeniedException` ("the provided resource
    ARN is from a different account") and the stage fails outright rather than
    degrading. Three fine-tuned presets shipped that way (#1093).

    Nothing else catches this. `model` is declared as a bare `str` on every config
    model with no validator, the configuration-load path merges with
    `validate=False`, and `idp-cli config-validate` deliberately downgrades an ARN it
    cannot resolve offline to a *warning* ("unverifiable, not wrong") — so all three
    presets validated clean. This check runs in `make test-config-library` and in
    `make test-packages-cicd`, so it fires in both CIs before a preset ships.
    """

    @pytest.mark.parametrize("yaml_file", discover_yaml_files())
    def test_no_model_names_an_account_scoped_bedrock_resource(self, yaml_file: Path):
        parsed = yaml.safe_load(yaml_file.read_text(encoding="utf-8"))
        offenders = [
            field
            for field, value in _iter_model_values(parsed)
            if ACCOUNT_SCOPED_BEDROCK_ARN.match(value.strip())
        ]
        assert not offenders, (
            f"{yaml_file.relative_to(CONFIG_LIBRARY_ROOT)} pins "
            f"{len(offenders)} model value(s) to an account-scoped Bedrock ARN: "
            f"{offenders}. Such an ARN resolves only in the account that owns the "
            f"resource, so every other deployment fails at inference. Ship the base "
            f"model and document the substitution in a comment — see the fine-tuned "
            f"presets for the pattern. Redacting the account id is not a fix: the "
            f"ARN still would not resolve."
        )

    def test_every_model_bearing_key_in_the_tree_is_matched(self):
        """No model-bearing field may sit outside the predicate's reach.

        Universe closure for the key rule, derived rather than authored. An exact
        ("model", "model_id") predicate missed the model-bearing fields named
        otherwise (`escalation_model`, `analysis_model_id`), and a private-account ARN
        in one of those passed every check in this file. So the universe is computed
        from the tree — every key whose name ends in a model-ish word — and any member
        the predicate rejects fails here, which is what stops the rule narrowing back
        without the loss being visible.
        """
        key_re = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*:")
        found: dict[str, int] = {}
        for param in discover_yaml_files():
            path = param.values[0]
            for line in path.read_text(encoding="utf-8").splitlines():
                m = key_re.match(line)
                if m and re.search(r"model(_id)?$", m.group(1)):
                    found[m.group(1)] = found.get(m.group(1), 0) + 1

        assert found, (
            "no model-bearing keys discovered at all; the census below is vacuous and "
            "the check above may be scanning nothing"
        )
        unmatched = sorted(k for k in found if not _names_a_model(k))
        assert not unmatched, (
            f"{unmatched} name a model but are not matched by _names_a_model, so a "
            f"private-account ARN in one of them would pass. Widen the predicate."
        )
        # Non-vacuity: the two keys that motivated the suffix rule must still be here,
        # or the rule is being kept for nothing and a revert to the exact pair would
        # look harmless.
        for key in ("escalation_model", "analysis_model_id"):
            assert key in found, (
                f"'{key}' is gone from config_library, so it no longer demonstrates "
                f"why the key predicate matches by suffix. Re-derive the census before "
                f"narrowing the predicate — do not narrow it because this list shrank."
            )

    def test_the_check_can_actually_see_the_fine_tuned_presets(self):
        """The three presets this check exists for must be in its universe.

        `discover_yaml_files()` is what makes the check above cover more than
        `config.yaml`, and these three are not named `config.yaml` — they are reachable
        only by an explicit `--custom-config` path, which is exactly why they went
        unexamined. If discovery narrows, this fails rather than the check quietly
        passing over nothing.
        """
        discovered = {
            str(param.values[0].relative_to(CONFIG_LIBRARY_ROOT))
            for param in discover_yaml_files()
        }
        missing = [p for p in FINE_TUNED_PRESETS if p not in discovered]
        assert not missing, (
            f"{missing} are no longer discovered, so the account-scoped-ARN check no "
            f"longer covers them. If a preset was renamed or removed, update "
            f"FINE_TUNED_PRESETS; do not leave the check pointing at nothing."
        )

    @pytest.mark.parametrize("preset", FINE_TUNED_PRESETS)
    def test_each_fine_tuned_preset_says_how_to_substitute_its_own_deployment(
        self, preset: str
    ):
        """Shipping the base model silently would lose the preset's whole point.

        The value that makes these runnable is not the one they are demonstrating, so
        a reader has to be told which line to change. Asserted on the text rather than
        the parsed document because the instruction is necessarily a comment.
        """
        text = (CONFIG_LIBRARY_ROOT / preset).read_text(encoding="utf-8")
        assert "custom-model-deployment/<deployment-id>" in text, (
            f"{preset} no longer tells a reader how to point it at their own "
            f"fine-tuned deployment. Without that, the preset looks like an ordinary "
            f"base-model config and its reason for existing is invisible."
        )


class TestPolicyClassRegexCoverage:
    """Every policy class in a preset must be reachable.

    ``PolicyClassificationService`` requires a document-matching regex once a
    config holds more than one policy class, and it evaluates ONLY the classes
    whose regex matches. A class with no regex among several is therefore dead
    weight: its rules never evaluate, silently, with the job still reporting
    success. The ``rule-validation`` preset shipped with 7 classes but a regex
    on only the first, so its own bundled sample evaluated 2 of 14 rules.

    Only the current key names are accepted here, deliberately: rule validation
    still reads the legacy ``x-aws-idp-page-content-regex`` on a policy class
    (and rule discovery counts it), but a shipped preset should use the current
    spelling, and the failure message names it.
    """

    @pytest.mark.parametrize("config_file", discover_config_files())
    def test_every_policy_class_has_a_matching_regex(self, config_file: Path):
        """With >1 policy class, each one needs a name or page-content regex."""
        content = config_file.read_text(encoding="utf-8")
        parsed = (
            json.loads(content)
            if config_file.suffix == ".json"
            else yaml.safe_load(content)
        )

        policy_classes = (parsed or {}).get("policy_classes") or []
        # A single class matches unconditionally, so a regex is optional there.
        if len(policy_classes) < 2:
            return

        missing = [
            pc.get("x-aws-idp-policy-type", f"index {i}")
            for i, pc in enumerate(policy_classes)
            if not pc.get("x-aws-idp-document-name-regex")
            and not pc.get("x-aws-idp-document-page-content-regex")
        ]
        where = (
            config_file.relative_to(CONFIG_LIBRARY_ROOT)
            if config_file.is_relative_to(CONFIG_LIBRARY_ROOT)
            else config_file
        )
        assert not missing, (
            f"Config file {where}: "
            f"{len(missing)} of {len(policy_classes)} policy classes have no "
            f"x-aws-idp-document-name-regex and no "
            f"x-aws-idp-document-page-content-regex: "
            f"{missing}. With multiple policy classes only regex-matched classes "
            f"are evaluated, so these classes' rules can never fire."
        )

    def test_page_content_regex_counts_as_a_matching_regex(self, tmp_path: Path):
        """#2974: the key rule validation reads is
        x-aws-idp-document-page-content-regex, so a class that sets only it
        is reachable and the gate must accept it."""
        preset = tmp_path / "config.yaml"
        preset.write_text(
            yaml.safe_dump(
                {
                    "policy_classes": [
                        {
                            "x-aws-idp-policy-type": "a",
                            "x-aws-idp-document-page-content-regex": "(?i)alpha",
                        },
                        {
                            "x-aws-idp-policy-type": "b",
                            "x-aws-idp-document-name-regex": "(?i)beta",
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        self.test_every_policy_class_has_a_matching_regex(preset)

    def test_the_legacy_page_content_key_does_not_satisfy_the_gate(
        self, tmp_path: Path
    ):
        """Shipped presets must use the current key, so the gate refuses a
        class that carries only the legacy spelling."""
        preset = tmp_path / "config.yaml"
        preset.write_text(
            yaml.safe_dump(
                {
                    "policy_classes": [
                        {
                            "x-aws-idp-policy-type": "a",
                            "x-aws-idp-page-content-regex": "(?i)alpha",
                        },
                        {
                            "x-aws-idp-policy-type": "b",
                            "x-aws-idp-document-name-regex": "(?i)beta",
                        },
                    ]
                }
            ),
            encoding="utf-8",
        )
        with pytest.raises(AssertionError, match="'a'"):
            self.test_every_policy_class_has_a_matching_regex(preset)

    def test_rule_validation_preset_matches_its_own_sample(self):
        """The rule-validation preset must evaluate ALL its rules on its sample.

        Guards the specific regression: a name pattern that takes one spelling
        of the separator only, or that sits on some of the policy classes and
        not on the others.
        """
        config_file = (
            CONFIG_LIBRARY_ROOT / "unified" / "rule-validation" / "config.yaml"
        )
        parsed = yaml.safe_load(config_file.read_text(encoding="utf-8"))
        policy_classes = parsed["policy_classes"]

        # Filenames the preset is expected to recognize, including the shipped
        # sample and the hyphenated form real intake systems produce.
        for doc_name in (
            "bank-statement-multipage.pdf",
            "Bank_Statement_123789456.pdf",
            "bank statement march.pdf",
            "BankStatement.pdf",
        ):
            matched = [
                pc["x-aws-idp-policy-type"]
                for pc in policy_classes
                if re.search(pc.get("x-aws-idp-document-name-regex", "$^"), doc_name)
            ]
            assert len(matched) == len(policy_classes), (
                f"'{doc_name}' matched only {len(matched)} of "
                f"{len(policy_classes)} policy classes ({matched}); the unmatched "
                f"classes' rules would never be evaluated."
            )

        # The shipped sample is one of those names, and it exists.
        assert (
            CONFIG_LIBRARY_ROOT.parent / "samples" / "bank-statement-multipage.pdf"
        ).is_file()

        # An unrelated document must still match nothing — the regexes narrow
        # the preset to bank statements rather than matching everything.
        assert not [
            pc["x-aws-idp-policy-type"]
            for pc in policy_classes
            if re.search(pc.get("x-aws-idp-document-name-regex", "$^"), "invoice.pdf")
        ], "an unrelated document matched a policy class; the regex is too broad"


REALKIE_FCC_PRESET_DIRS = (
    "unified/realkie-fcc-verified",
    "managed_config/realkie-fcc-verified",
)
REALKIE_FCC_DEPLOY_TIME_PRESET = "unified/realkie-fcc-verified/config.yaml"
REALKIE_FCC_WHOLE_DOCUMENT_CONFIGS = (
    "managed_config/realkie-fcc-verified/config.yaml",
    "unified/realkie-fcc-verified/config-1s-topk-with-ocr-image.yaml",
)


def _realkie_fcc_section_splitting(relative_path: str):
    parsed = yaml.safe_load(
        (CONFIG_LIBRARY_ROOT / relative_path).read_text(encoding="utf-8")
    )
    classification = parsed.get("classification") or {}
    return (classification.get("document_shape") or {}).get("sectionSplitting")


class TestRealkieFccSectionSplitting:
    """Which RealKIE-FCC-Verified configurations treat a file as one section.

    Every file in the test set is one invoice, and its ground truth is one
    ``Invoice`` section spanning every page. Under the ``llm_determined`` default,
    page-level classification sometimes takes a page in the middle of an invoice
    for the start of a new document and splits the invoice into several sections,
    each extracted on its own, and Test Studio lists the file as a classification
    error. The stack-managed ``realkie-fcc-verified`` profile, which Test Studio
    selects for this test set, and the 1S-TopK reference configuration therefore
    declare ``disabled``.

    The deploy-time preset, ``unified/realkie-fcc-verified/config.yaml``, does not
    set ``classification.document_shape.sectionSplitting``. A stack deployed with
    ``ConfigurationPreset=realkie-fcc-verified`` and no ``CustomConfigPath``
    rebuilds its ``default`` profile from that file on every update, ``default`` is
    usually the active profile, and an imported or newly uploaded profile is built
    on it. With the key unset, such a stack keeps the default strategy, so an
    upgrade never changes its ``default``.
    """

    @pytest.mark.parametrize("relative_path", REALKIE_FCC_WHOLE_DOCUMENT_CONFIGS)
    def test_declares_whole_document_sections(self, relative_path: str):
        splitting = _realkie_fcc_section_splitting(relative_path)
        assert splitting == "disabled", (
            f"{relative_path} sets classification.document_shape.sectionSplitting to "
            f"{splitting!r}. Every file in this test set is one invoice, so it needs "
            f"'disabled' (one section over every page). Anything else lets page-level "
            f"classification split an invoice, and an unrecognised value is coerced "
            f"to 'llm_determined' with only a logged warning."
        )

    def test_the_deploy_time_preset_leaves_section_splitting_unset(self):
        splitting = _realkie_fcc_section_splitting(REALKIE_FCC_DEPLOY_TIME_PRESET)
        assert splitting is None, (
            f"{REALKIE_FCC_DEPLOY_TIME_PRESET} sets classification.document_shape.sectionSplitting "
            f"to {splitting!r}. A stack deployed with this preset rebuilds its "
            f"`default` profile from this file on every update, so the value would "
            f"change that stack's `default` on upgrade, and every profile created "
            f"from `default` afterwards would inherit it. Set it in "
            f"{REALKIE_FCC_WHOLE_DOCUMENT_CONFIGS[0]} instead."
        )

    def test_every_configuration_for_the_test_set_has_a_rule(self):
        discovered = {
            str(path.relative_to(CONFIG_LIBRARY_ROOT))
            for directory in REALKIE_FCC_PRESET_DIRS
            for path in (CONFIG_LIBRARY_ROOT / directory).iterdir()
            if path.suffix in (".yaml", ".yml")
        }
        ruled = {REALKIE_FCC_DEPLOY_TIME_PRESET, *REALKIE_FCC_WHOLE_DOCUMENT_CONFIGS}
        assert discovered == ruled, (
            f"Configurations with no section-splitting rule: "
            f"{sorted(discovered - ruled)}; listed but not found: "
            f"{sorted(ruled - discovered)}. Add a new configuration for this test set "
            f"to REALKIE_FCC_WHOLE_DOCUMENT_CONFIGS if it should treat each file as one "
            f"invoice, and keep REALKIE_FCC_DEPLOY_TIME_PRESET naming the file a stack "
            f"deploys as its `default`."
        )
