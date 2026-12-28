"""The DynamoDB table's ``SSESpecification`` as ``server_side_encryption``.

CloudFormation picks one of three keys from ``SSESpecification``, and any of its
three properties may be an ``Fn::If`` with ``AWS::NoValue`` branches:

* AWS-owned key: ``SSEEnabled`` false or unset -> ``enabled = false``;
* AWS-managed key: ``SSEEnabled`` true, no ``KMSMasterKeyId`` -> ``enabled =
  true`` with no ``kms_key_arn``;
* customer-managed key: ``SSEEnabled`` true with a key -> ``enabled = true``
  with the key's ARN.

The unit tests pin the rendered block for each form. Every bool or lowercase
string form that translated before a conditional ``SSEType`` was accepted is
pinned byte for byte as it was rendered then; a mixed-case string such as
``"True"`` now renders as a bool, because the quoted form did not validate. The
last test plans a translated module with a real Terraform binary under mock
providers, for both values of the condition, and so belongs to ``make
terraform-binary-tests``.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import NoReturn

import pytest
from idp_tf.awscc_schema import AwsccSchema
from idp_tf.cli import VENDORED_SCHEMA, main
from idp_tf.translate import TranslationError, Translator

REQUIRE_TERRAFORM_CACHE = os.environ.get("IDP_REQUIRE_TERRAFORM_CACHE") == "1"
REPO = Path(__file__).resolve().parents[3]
NO_VALUE = {"Ref": "AWS::NoValue"}
KEY_ARN = "arn:aws:kms:us-east-1:123456789012:key/11111111-2222-3333-4444-555555555555"  # arn-partition-ok: test fixture value, never deployed


def _no_terraform(reason: str) -> NoReturn:
    """Skip for want of the binary cache, or fail where it is required."""
    if REQUIRE_TERRAFORM_CACHE:
        pytest.fail(f"IDP_REQUIRE_TERRAFORM_CACHE=1, but {reason}")
    pytest.skip(reason)


@pytest.fixture(scope="module")
def schema() -> AwsccSchema:
    return AwsccSchema(VENDORED_SCHEMA)


def _template(sse: object, extra_resources: dict | None = None) -> dict:
    props: dict = {
        "BillingMode": "PAY_PER_REQUEST",
        "KeySchema": [{"AttributeName": "pk", "KeyType": "HASH"}],
        "AttributeDefinitions": [{"AttributeName": "pk", "AttributeType": "S"}],
    }
    if sse is not None:
        props["SSESpecification"] = sse
    return {
        "Parameters": {
            "KmsKeyArn": {"Type": "String", "Default": ""},
            "Other": {"Type": "String", "Default": ""},
        },
        "Conditions": {
            "HasKmsKey": {"Fn::Not": [{"Fn::Equals": [{"Ref": "KmsKeyArn"}, ""]}]},
            "HasOther": {"Fn::Not": [{"Fn::Equals": [{"Ref": "Other"}, ""]}]},
        },
        "Resources": {
            "Table": {"Type": "AWS::DynamoDB::Table", "Properties": props},
            **(extra_resources or {}),
        },
    }


def sse_block(sse: object, schema: AwsccSchema, **kw) -> str:
    """The table's ``server_side_encryption`` block, whitespace squashed."""
    main_tf = Translator(_template(sse, **kw), schema).render()["main.tf"]
    found = re.search(r"server_side_encryption \{[^}]*\}", main_tf)
    assert found, main_tf
    return re.sub(r"\s+", " ", found.group(0))


def refused(sse: object, schema: AwsccSchema) -> str:
    with pytest.raises(TranslationError) as info:
        Translator(_template(sse), schema).render()
    return str(info.value)


def _if(cond: str, a: object, b: object) -> dict:
    return {"Fn::If": [cond, a, b]}


# ---------------------------------------------------------------- literal forms
# Each expected string is what the translator rendered for this form before
# conditional forms were accepted; they must not move.


def test_customer_key_literal(schema):
    sse = {"SSEEnabled": True, "SSEType": "KMS", "KMSMasterKeyId": {"Ref": "KmsKeyArn"}}
    assert sse_block(sse, schema) == (
        "server_side_encryption { enabled = true kms_key_arn = var.kms_key_arn }"
    )


def test_customer_key_literal_without_sse_type(schema):
    sse = {"SSEEnabled": True, "KMSMasterKeyId": KEY_ARN}
    assert sse_block(sse, schema) == (
        f'server_side_encryption {{ enabled = true kms_key_arn = "{KEY_ARN}" }}'
    )


def test_aws_managed_key_literal(schema):
    for sse in ({"SSEEnabled": True}, {"SSEEnabled": True, "SSEType": "KMS"}):
        assert sse_block(sse, schema) == "server_side_encryption { enabled = true }"


def test_aws_owned_key_literal(schema):
    for sse in ({"SSEEnabled": False}, {}):
        assert sse_block(sse, schema) == "server_side_encryption { enabled = false }"


def test_no_sse_specification_writes_no_block(schema):
    main_tf = Translator(_template(None), schema).render()["main.tf"]
    assert "server_side_encryption" not in main_tf


def test_optional_key_with_sse_enabled_true_is_unchanged(schema):
    """The form this repository's own templates use: managed or customer key."""
    sse = {
        "SSEEnabled": True,
        "SSEType": "KMS",
        "KMSMasterKeyId": _if("HasKmsKey", {"Ref": "KmsKeyArn"}, NO_VALUE),
    }
    assert sse_block(sse, schema) == (
        "server_side_encryption { enabled = true "
        "kms_key_arn = (local.c_has_kms_key ? var.kms_key_arn : null) }"
    )


def test_a_template_key_resource_still_renders_as_its_arn(schema):
    key = {"Key": {"Type": "AWS::KMS::Key", "Properties": {"KeyPolicy": {}}}}
    sse = {
        "SSEEnabled": True,
        "KMSMasterKeyId": _if("HasKmsKey", {"Ref": "KmsKeyArn"}, {"Ref": "Key"}),
    }
    block = sse_block(sse, schema, extra_resources=key)
    assert "kms_key_arn = (local.c_has_kms_key ? var.kms_key_arn : " in block
    assert block.endswith(".arn) }"), block


# ----------------------------------------------------------- conditional forms


def test_conditional_sse_type_chooses_managed_or_customer_key(schema):
    """``SSEEnabled`` true with a conditional type and key: AWS-managed key
    when the condition is false, the customer key when it is true."""
    sse = {
        "SSEEnabled": True,
        "SSEType": _if("HasKmsKey", "KMS", NO_VALUE),
        "KMSMasterKeyId": _if("HasKmsKey", {"Ref": "KmsKeyArn"}, NO_VALUE),
    }
    assert sse_block(sse, schema) == (
        "server_side_encryption { enabled = true "
        "kms_key_arn = (local.c_has_kms_key ? var.kms_key_arn : null) }"
    )


def test_conditional_sse_enabled_chooses_owned_or_customer_key(schema):
    """All three conditional: the AWS-owned key when the condition is false."""
    sse = {
        "SSEEnabled": _if("HasKmsKey", True, False),
        "KMSMasterKeyId": _if("HasKmsKey", {"Ref": "KmsKeyArn"}, NO_VALUE),
        "SSEType": _if("HasKmsKey", "KMS", NO_VALUE),
    }
    assert sse_block(sse, schema) == (
        "server_side_encryption { enabled = (local.c_has_kms_key ? true : false) "
        "kms_key_arn = (local.c_has_kms_key ? var.kms_key_arn : null) }"
    )


def test_conditional_sse_enabled_chooses_owned_or_managed_key(schema):
    sse = {"SSEEnabled": _if("HasKmsKey", True, False), "SSEType": "KMS"}
    assert sse_block(sse, schema) == (
        "server_side_encryption { enabled = (local.c_has_kms_key ? true : false) }"
    )


def test_unset_sse_enabled_branch_is_false(schema):
    """``AWS::NoValue`` for ``SSEEnabled`` is CloudFormation's default, false;
    the provider requires the argument, so it is written."""
    sse = {"SSEEnabled": _if("HasKmsKey", True, NO_VALUE)}
    assert sse_block(sse, schema) == (
        "server_side_encryption { enabled = (local.c_has_kms_key ? true : false) }"
    )
    assert sse_block({"SSEEnabled": NO_VALUE}, schema) == (
        "server_side_encryption { enabled = false }"
    )


def test_nested_conditions_are_rendered_per_branch(schema):
    sse = {
        "SSEEnabled": _if("HasKmsKey", True, _if("HasOther", True, False)),
        "KMSMasterKeyId": _if("HasKmsKey", {"Ref": "KmsKeyArn"}, NO_VALUE),
    }
    assert sse_block(sse, schema) == (
        "server_side_encryption { enabled = (local.c_has_kms_key ? true : "
        "(local.c_has_other ? true : false)) "
        "kms_key_arn = (local.c_has_kms_key ? var.kms_key_arn : null) }"
    )


# -------------------------------------------------------------------- refusals


@pytest.mark.parametrize(
    "sse_type",
    ["AES256", _if("HasKmsKey", "KMS", "AES256"), {"Ref": "Other"}],
    ids=["literal", "one-branch", "parameter"],
)
def test_an_sse_type_other_than_kms_is_refused(schema, sse_type):
    message = refused({"SSEEnabled": True, "SSEType": sse_type}, schema)
    assert "SSEType" in message and "only KMS or unset" in message


def test_the_refusal_names_the_branch(schema):
    sse = {"SSEEnabled": True, "SSEType": _if("HasKmsKey", "KMS", "AES256")}
    assert "HasKmsKey=False" in refused(sse, schema)


@pytest.mark.parametrize(
    "sse",
    [
        {"SSEEnabled": False, "KMSMasterKeyId": KEY_ARN},
        {"KMSMasterKeyId": KEY_ARN},
        {"SSEEnabled": "false", "KMSMasterKeyId": KEY_ARN},
        {
            # The key follows one condition and SSEEnabled another, so one
            # combination names a key with encryption off.
            "SSEEnabled": _if("HasOther", True, False),
            "KMSMasterKeyId": _if("HasKmsKey", {"Ref": "KmsKeyArn"}, NO_VALUE),
        },
        {
            # Inverted: the key is set exactly when encryption is off.
            "SSEEnabled": _if("HasKmsKey", False, True),
            "KMSMasterKeyId": _if("HasKmsKey", {"Ref": "KmsKeyArn"}, NO_VALUE),
        },
    ],
    ids=["literal-false", "unset", "string-false", "independent", "inverted"],
)
def test_a_key_with_encryption_off_is_refused(schema, sse):
    assert "KMSMasterKeyId is set while SSEEnabled is off" in refused(sse, schema)


def test_a_conditional_sse_specification_is_refused(schema):
    sse = _if("HasKmsKey", {"SSEEnabled": True}, NO_VALUE)
    assert "must be a literal object" in refused(sse, schema)


def test_an_unmapped_property_is_refused(schema):
    assert "unmapped property ['Bogus']" in refused(
        {"SSEEnabled": True, "Bogus": 1}, schema
    )


def test_an_uppercase_false_with_a_key_is_refused(schema):
    sse = {"SSEEnabled": "FALSE", "KMSMasterKeyId": KEY_ARN}
    assert "KMSMasterKeyId is set while SSEEnabled is off" in refused(sse, schema)


def test_a_mixed_case_string_bool_renders_as_a_bool(schema):
    """Terraform converts only lowercase "true"/"false" strings to a bool."""
    sse = {"SSEEnabled": "True", "KMSMasterKeyId": KEY_ARN}
    assert sse_block(sse, schema) == (
        f'server_side_encryption {{ enabled = true kms_key_arn = "{KEY_ARN}" }}'
    )
    assert sse_block({"SSEEnabled": "FALSE"}, schema) == (
        "server_side_encryption { enabled = false }"
    )
    sse = {"SSEEnabled": _if("HasKmsKey", "TRUE", "False")}
    assert sse_block(sse, schema) == (
        "server_side_encryption { enabled = (local.c_has_kms_key ? true : false) }"
    )


def test_a_lowercase_string_bool_is_unchanged(schema):
    assert sse_block({"SSEEnabled": "true"}, schema) == (
        'server_side_encryption { enabled = "true" }'
    )


@pytest.mark.parametrize(
    "enabled",
    [{"Ref": "Other"}, {"Condition": "HasOther"}, 1],
    ids=["parameter", "condition", "number"],
)
def test_a_key_with_a_non_literal_sse_enabled_is_refused(schema, enabled):
    """Whether encryption is on cannot be read, so the key may be dropped."""
    sse = {
        "SSEEnabled": enabled,
        "KMSMasterKeyId": _if("HasKmsKey", {"Ref": "KmsKeyArn"}, NO_VALUE),
    }
    assert "must be literal true in that branch" in refused(sse, schema)


def test_a_non_literal_sse_enabled_without_a_key_is_rendered(schema):
    assert sse_block({"SSEEnabled": {"Ref": "Other"}}, schema) == (
        "server_side_encryption { enabled = var.other }"
    )


def test_an_unknown_condition_is_refused(schema):
    sse = {"SSEEnabled": _if("Missing", True, False)}
    assert "unknown condition Missing" in refused(sse, schema)


def test_an_unknown_condition_only_in_sse_type_is_refused(schema):
    """SSEType is checked, not rendered, so nothing else would reach the name."""
    sse = {"SSEEnabled": True, "SSEType": _if("Missing", "KMS", NO_VALUE)}
    assert "unknown condition Missing" in refused(sse, schema)


def test_too_many_conditions_are_refused(schema):
    conditions = {f"C{i}": {"Fn::Equals": [{"Ref": "Other"}, str(i)]} for i in range(9)}
    enabled: object = True
    for name in conditions:
        enabled = _if(name, enabled, True)
    template = _template({"SSEEnabled": enabled})
    template["Conditions"].update(conditions)
    with pytest.raises(TranslationError, match="branches on 9 independent conditions"):
        Translator(template, schema).render()


def _with_conditions(sse: object, schema: AwsccSchema, extra: dict) -> str:
    template = _template(sse)
    template["Conditions"].update(extra)
    main_tf = Translator(template, schema).render()["main.tf"]
    found = re.search(r"server_side_encryption \{[^}]*\}", main_tf)
    assert found, main_tf
    return re.sub(r"\s+", " ", found.group(0))


@pytest.mark.parametrize(
    "no_key",
    [
        {"Fn::Equals": [{"Ref": "KmsKeyArn"}, ""]},
        {"Fn::Not": [{"Condition": "HasKmsKey"}]},
    ],
    ids=["complement-expression", "not-condition"],
)
def test_a_complementary_condition_is_the_same_choice(schema, no_key):
    """``NoKey`` is ``HasKmsKey`` negated, so ``HasKmsKey=True, NoKey=True``
    cannot happen and is not refused."""
    sse = {
        "SSEEnabled": _if("NoKey", False, True),
        "KMSMasterKeyId": _if("HasKmsKey", {"Ref": "KmsKeyArn"}, NO_VALUE),
    }
    assert _with_conditions(sse, schema, {"NoKey": no_key}) == (
        "server_side_encryption { enabled = (local.c_no_key ? false : true) "
        "kms_key_arn = (local.c_has_kms_key ? var.kms_key_arn : null) }"
    )


def test_a_duplicate_condition_is_the_same_choice(schema):
    sse = {
        "SSEEnabled": _if("KeyGiven", True, False),
        "KMSMasterKeyId": _if("HasKmsKey", {"Ref": "KmsKeyArn"}, NO_VALUE),
    }
    same = {"KeyGiven": {"Condition": "HasKmsKey"}}
    assert "kms_key_arn" in _with_conditions(sse, schema, same)


def test_a_complementary_condition_still_refuses_a_real_mismatch(schema):
    """With the complement, encryption is off exactly when the key is set."""
    sse = {
        "SSEEnabled": _if("NoKey", True, False),
        "KMSMasterKeyId": _if("HasKmsKey", {"Ref": "KmsKeyArn"}, NO_VALUE),
    }
    template = _template(sse)
    template["Conditions"]["NoKey"] = {"Fn::Equals": [{"Ref": "KmsKeyArn"}, ""]}
    with pytest.raises(TranslationError, match="SSEEnabled is off"):
        Translator(template, schema).render()


def test_a_malformed_if_is_refused(schema):
    assert "malformed Fn::If" in refused(
        {"SSEEnabled": {"Fn::If": ["HasKmsKey"]}}, schema
    )


# ------------------------------------------------------------- offline plan

PLAN_TEMPLATE = {
    "AWSTemplateFormatVersion": "2010-09-09",
    "Parameters": {"KmsKeyArn": {"Type": "String", "Default": ""}},
    "Conditions": {
        "HasKmsKey": {"Fn::Not": [{"Fn::Equals": [{"Ref": "KmsKeyArn"}, ""]}]}
    },
    "Resources": {
        name: {
            "Type": "AWS::DynamoDB::Table",
            "Properties": {
                "TableName": name.lower(),
                "BillingMode": "PAY_PER_REQUEST",
                "KeySchema": [{"AttributeName": "pk", "KeyType": "HASH"}],
                "AttributeDefinitions": [{"AttributeName": "pk", "AttributeType": "S"}],
                "SSESpecification": sse,
            },
        }
        for name, sse in {
            "OwnedOrCustomer": {
                "SSEEnabled": _if("HasKmsKey", True, False),
                "KMSMasterKeyId": _if("HasKmsKey", {"Ref": "KmsKeyArn"}, NO_VALUE),
                "SSEType": _if("HasKmsKey", "KMS", NO_VALUE),
            },
            "ManagedOrCustomer": {
                "SSEEnabled": True,
                "SSEType": _if("HasKmsKey", "KMS", NO_VALUE),
                "KMSMasterKeyId": _if("HasKmsKey", {"Ref": "KmsKeyArn"}, NO_VALUE),
            },
            "AlwaysOwned": {"SSEEnabled": False},
            "AlwaysManaged": {"SSEEnabled": True, "SSEType": "KMS"},
            "MixedCaseManaged": {"SSEEnabled": "True"},
        }.items()
    },
}

#: ``terraform test`` runs, one per value of the condition. ``kms_key_arn`` is
#: optional and computed, so where the configuration leaves it null the plan
#: holds it unknown; only a configured ARN can be asserted.
PLAN_TESTS = f"""
mock_provider "aws" {{
  mock_data "aws_partition" {{
    defaults = {{
      partition  = "aws"
      dns_suffix = "amazonaws.com"
    }}
  }}
  mock_data "aws_region" {{
    defaults = {{
      region = "us-east-1"
      name   = "us-east-1"
    }}
  }}
  mock_data "aws_caller_identity" {{
    defaults = {{
      account_id = "123456789012"
    }}
  }}
}}

mock_provider "time" {{}}

variables {{
  stack_name = "idp-sse"
}}

run "no_customer_key" {{
  command = plan

  assert {{
    condition     = aws_dynamodb_table.owned_or_customer.server_side_encryption[0].enabled == false
    error_message = "the AWS-owned branch must plan enabled = false"
  }}
  assert {{
    condition     = aws_dynamodb_table.managed_or_customer.server_side_encryption[0].enabled == true
    error_message = "the AWS-managed branch must plan enabled = true"
  }}
  assert {{
    condition     = aws_dynamodb_table.always_owned.server_side_encryption[0].enabled == false
    error_message = "a literal SSEEnabled false must plan enabled = false"
  }}
  assert {{
    condition     = aws_dynamodb_table.always_managed.server_side_encryption[0].enabled == true
    error_message = "a literal SSEEnabled true must plan enabled = true"
  }}
  assert {{
    condition     = aws_dynamodb_table.mixed_case_managed.server_side_encryption[0].enabled == true
    error_message = "a mixed-case SSEEnabled string must plan enabled = true"
  }}
}}

run "customer_key" {{
  command = plan

  variables {{
    kms_key_arn = "{KEY_ARN}"
  }}

  assert {{
    condition     = aws_dynamodb_table.owned_or_customer.server_side_encryption[0].enabled == true
    error_message = "the customer-key branch must plan enabled = true"
  }}
  assert {{
    condition     = aws_dynamodb_table.owned_or_customer.server_side_encryption[0].kms_key_arn == "{KEY_ARN}"
    error_message = "the customer-key branch must plan the key's ARN"
  }}
  assert {{
    condition     = aws_dynamodb_table.managed_or_customer.server_side_encryption[0].enabled == true
    error_message = "the customer-key branch must plan enabled = true"
  }}
  assert {{
    condition     = aws_dynamodb_table.managed_or_customer.server_side_encryption[0].kms_key_arn == "{KEY_ARN}"
    error_message = "the customer-key branch must plan the key's ARN"
  }}
}}
"""


def _cached_terraform() -> tuple[Path, Path] | None:
    """The oldest cached terraform binary and the provider cache, left by
    ``make terraform-check``."""
    cache = Path(
        os.environ.get("TERRAFORM_CHECK_CACHE", "~/.cache/idp-terraform-check")
    ).expanduser()
    found = sorted(
        cache.glob("bin/terraform/*/*/terraform"),
        key=lambda p: tuple(int(n) for n in p.parents[1].name.split(".")),
    )
    plugins = cache / "plugins"
    if not found or not (plugins / "registry.terraform.io").is_dir():
        return None
    return found[0], plugins


def _load_gate():
    import importlib.util
    import sys

    script = REPO / "scripts" / "terraform_check.py"
    spec = importlib.util.spec_from_file_location("_terraform_check_gate", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _terraform(exe: Path, root: Path, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "TF_IN_AUTOMATION": "1", "CHECKPOINT_DISABLE": "1"}
    # Nothing here may reach AWS: no credentials for the mock plan to find.
    for k in [k for k in env if k.startswith("AWS_") or k == "TF_CLI_ARGS"]:
        env.pop(k)
    return subprocess.run(  # nosec B603 - fixed argv, no shell
        [str(exe), *args],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_each_encryption_branch_plans_offline(tmp_path):
    """Translate a template holding each form, then ``terraform test`` with
    ``command = plan`` under mock providers, once per value of the condition."""
    cached = _cached_terraform()
    if cached is None:
        _no_terraform(
            "no cached terraform binary and providers; run `make terraform-check`"
        )
    exe, plugins = cached
    template = tmp_path / "template.json"
    template.write_text(json.dumps(PLAN_TEMPLATE))
    root = tmp_path / "m"
    args = [str(template), "--offline", "--out", str(root)]
    assert main(args) == 0
    gate = _load_gate()
    (root / gate.OVERRIDE_FILE).write_text(gate.override_tf(gate.gate_providers([])))
    init = _terraform(
        exe,
        root,
        "init",
        "-backend=false",
        "-input=false",
        "-no-color",
        f"-plugin-dir={plugins}",
    )
    if init.returncode != 0:
        _no_terraform(
            f"offline init failed (provider cache incomplete?): {init.stderr}"
        )
    validate = _terraform(exe, root, "validate", "-json", "-no-color")
    report = json.loads(validate.stdout)
    errors = [d for d in report["diagnostics"] if d["severity"] == "error"]
    assert report["valid"] and not errors, errors[:5]
    (root / "tests").mkdir()
    (root / "tests" / "plan.tftest.hcl").write_text(PLAN_TESTS)
    plan = _terraform(exe, root, "test", "-no-color")
    assert plan.returncode == 0, (plan.stdout[-3000:], plan.stderr[-3000:])
    assert "2 passed, 0 failed" in plan.stdout
    shutil.rmtree(root / ".terraform", ignore_errors=True)
