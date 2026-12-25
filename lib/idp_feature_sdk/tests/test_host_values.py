# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The host-value contract: how a template reads host values, and which source an
installer chooses (idp_feature_sdk.host_values).

The checker is driven from a template that satisfies it, and each test breaks it
in one way, so a rule that stopped firing fails its own test rather than leaving
the good case green. The installer's choice is tested both as a function and
through ``idp-feature-cli deploy`` against moto, where what is asserted is the
parameter list handed to CloudFormation, since moto echoes back only declared
parameters.
"""

from __future__ import annotations

import copy
import re
from pathlib import Path

import boto3
import pytest
from click.testing import CliRunner
from moto import mock_aws

from idp_feature_sdk import host_values as hv
from idp_feature_sdk.cli import main

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[3]

_GOOD = """\
AWSTemplateFormatVersion: '2010-09-09'
Parameters:
  MainStackName: {Type: String}
  HostValueSource:
    Type: String
    Default: exports
    AllowedValues: [exports, ssm]
Conditions:
  HostValuesFromSsm: !Equals [!Ref HostValueSource, ssm]
Resources:
  Topic:
    Type: AWS::SNS::Topic
    Properties:
      KmsMasterKeyId: !If [HostValuesFromSsm, !Sub '{{resolve:ssm:/idp/${MainStackName}/CustomerManagedEncryptionKeyArn}}', { 'Fn::ImportValue': !Sub '${MainStackName}-CustomerManagedEncryptionKeyArn' }]
      DisplayName: !Sub
        - '${B}-topic'
        - B:
            Fn::If: [HostValuesFromSsm, !Sub '{{resolve:ssm:/idp/${MainStackName}/WebUIBucketName}}', { 'Fn::ImportValue': !Sub '${MainStackName}-WebUIBucketName' }]
  RegisterFeatureResourceG2:
    Type: AWS::CloudFormation::CustomResource
    Properties:
      ServiceToken: arn
      HostValues: [CustomerManagedEncryptionKeyArn, WebUIBucketName]
"""


def _good() -> dict:
    return hv.load_template_text(_GOOD)


def _problems(document: dict) -> list:
    return hv.template_problems(document)


def _one(problems: list, fragment: str) -> None:
    assert problems, "the broken template passed"
    assert any(fragment in p for p in problems), problems


# --------------------------------------------------------------------------- #
# The template checker
# --------------------------------------------------------------------------- #


def test_the_well_formed_template_passes_and_reads_its_two_values():
    document = _good()
    assert _problems(document) == []
    assert hv.host_values_read(document) == {
        "CustomerManagedEncryptionKeyArn",
        "WebUIBucketName",
    }


def test_the_long_and_short_forms_parse_to_the_same_pair():
    document = _good()
    short = document["Resources"]["Topic"]["Properties"]["KmsMasterKeyId"]
    long = document["Resources"]["Topic"]["Properties"]["DisplayName"]["Fn::Sub"][1][
        "B"
    ]
    assert list(short) == list(long) == ["Fn::If"]


def test_a_bare_host_import_is_refused():
    text = _GOOD.replace(
        "KmsMasterKeyId: !If [HostValuesFromSsm, !Sub '{{resolve:ssm:/idp/${MainStackName}/CustomerManagedEncryptionKeyArn}}', { 'Fn::ImportValue': !Sub '${MainStackName}-CustomerManagedEncryptionKeyArn' }]",
        "KmsMasterKeyId: { 'Fn::ImportValue': !Sub '${MainStackName}-CustomerManagedEncryptionKeyArn' }",
    )
    _one(_problems(hv.load_template_text(text)), "outside a !If [HostValuesFromSsm")


def test_a_bare_dynamic_reference_is_refused():
    text = _GOOD.replace(
        "KmsMasterKeyId: !If [HostValuesFromSsm, !Sub '{{resolve:ssm:/idp/${MainStackName}/CustomerManagedEncryptionKeyArn}}', { 'Fn::ImportValue': !Sub '${MainStackName}-CustomerManagedEncryptionKeyArn' }]",
        "KmsMasterKeyId: !Sub '{{resolve:ssm:/idp/${MainStackName}/CustomerManagedEncryptionKeyArn}}'",
    )
    _one(_problems(hv.load_template_text(text)), "previous release")


def test_a_pair_naming_two_different_values_is_refused():
    text = _GOOD.replace(
        "!Sub '${MainStackName}-CustomerManagedEncryptionKeyArn'",
        "!Sub '${MainStackName}-WebUIBucketName'",
    )
    _one(_problems(hv.load_template_text(text)), "both branches must name the same")


def test_a_name_outside_the_contract_is_refused():
    text = _GOOD.replace("WebUIBucketName", "WebUiBucketName")
    _one(_problems(hv.load_template_text(text)), "is not a host value a host publishes")


def test_a_pair_on_another_condition_is_not_a_pair():
    text = _GOOD.replace(
        "KmsMasterKeyId: !If [HostValuesFromSsm,",
        "KmsMasterKeyId: !If [OtherCondition,",
    )
    _one(_problems(hv.load_template_text(text)), "outside a !If [HostValuesFromSsm")


def test_a_malformed_true_branch_is_refused():
    text = _GOOD.replace(
        "!Sub '{{resolve:ssm:/idp/${MainStackName}/CustomerManagedEncryptionKeyArn}}'",
        "!Sub '{{resolve:ssm:/${MainStackName}/CustomerManagedEncryptionKeyArn}}'",
    )
    _one(_problems(hv.load_template_text(text)), "whose true branch is not")


def test_a_malformed_false_branch_is_refused():
    text = _GOOD.replace(
        "{ 'Fn::ImportValue': !Sub '${MainStackName}-CustomerManagedEncryptionKeyArn' }",
        "!Ref CustomerManagedEncryptionKeyArn",
    )
    _one(_problems(hv.load_template_text(text)), "whose false branch is not")


@pytest.mark.parametrize(
    "mutate, fragment",
    [
        (
            lambda d: d["Parameters"].pop("HostValueSource"),
            "declares no HostValueSource",
        ),
        (
            lambda d: d["Parameters"]["HostValueSource"].update(Default="ssm"),
            "must default to 'exports'",
        ),
        (
            lambda d: d["Parameters"]["HostValueSource"].update(AllowedValues=["ssm"]),
            "must allow exactly",
        ),
        (
            lambda d: d["Parameters"]["HostValueSource"].update(Type="Number"),
            "must be a String",
        ),
        (lambda d: d["Conditions"].pop("HostValuesFromSsm"), "the condition"),
        (
            lambda d: d["Conditions"].update(
                HostValuesFromSsm={
                    "Fn::Equals": [{"Ref": "HostValueSource"}, "exports"]
                }
            ),
            "the condition",
        ),
        (lambda d: d["Parameters"].pop("MainStackName"), "declares no MainStackName"),
    ],
)
def test_the_source_parameter_and_condition_are_required_as_written(mutate, fragment):
    document = _good()
    mutate(document)
    _one(_problems(document), fragment)


def test_more_than_sixty_dynamic_references_is_refused():
    document = _good()
    pair = document["Resources"]["Topic"]["Properties"]["KmsMasterKeyId"]
    # The good template holds two references; 58 more make exactly 60.
    tags = [
        {"Key": f"k{i}", "Value": copy.deepcopy(pair)}
        for i in range(hv.MAX_DYNAMIC_REFERENCES - 2)
    ]
    document["Resources"]["Topic"]["Properties"]["Tags"] = tags
    assert _problems(document) == []
    tags.append({"Key": "one-more", "Value": copy.deepcopy(pair)})
    _one(_problems(document), "61 dynamic references")


def test_a_template_reading_no_host_values_needs_no_parameter():
    document = hv.load_template_text("Resources:\n  T:\n    Type: AWS::SNS::Topic\n")
    assert _problems(document) == []
    assert hv.manifest_fields(document) == {}


# --------------------------------------------------------------------------- #
# The registration record
# --------------------------------------------------------------------------- #


def test_a_registration_omitting_a_value_read_is_refused():
    text = _GOOD.replace(
        "HostValues: [CustomerManagedEncryptionKeyArn, WebUIBucketName]",
        "HostValues: [WebUIBucketName]",
    )
    _one(
        _problems(hv.load_template_text(text)),
        "omits ['CustomerManagedEncryptionKeyArn']",
    )


def test_a_registration_may_add_a_value_read_at_run_time():
    text = _GOOD.replace(
        "HostValues: [CustomerManagedEncryptionKeyArn, WebUIBucketName]",
        "HostValues: [CustomerManagedEncryptionKeyArn, HostVersion, WebUIBucketName]",
    )
    assert _problems(hv.load_template_text(text)) == []


def test_a_registration_naming_a_non_contract_value_is_refused():
    text = _GOOD.replace(
        "HostValues: [CustomerManagedEncryptionKeyArn, WebUIBucketName]",
        "HostValues: [CustomerManagedEncryptionKeyArn, WebUIBucketName, Nope]",
    )
    _one(_problems(hv.load_template_text(text)), "names ['Nope']")


def test_a_template_reading_values_with_no_registration_list_is_refused():
    text = _GOOD.replace(
        "      HostValues: [CustomerManagedEncryptionKeyArn, WebUIBucketName]\n", ""
    )
    _one(_problems(hv.load_template_text(text)), "no resource declares HostValues")


def test_a_registration_list_built_by_an_intrinsic_is_refused():
    text = _GOOD.replace(
        "HostValues: [CustomerManagedEncryptionKeyArn, WebUIBucketName]",
        "HostValues: !Split [',', 'CustomerManagedEncryptionKeyArn,WebUIBucketName']",
    )
    _one(_problems(hv.load_template_text(text)), "must be a literal list")


# --------------------------------------------------------------------------- #
# The contract's names
# --------------------------------------------------------------------------- #


def test_every_name_fits_parameter_store_for_the_longest_host_name():
    host = "a" * 128  # CloudFormation's limit on a stack name
    # The ARN form in the longest partition and Region name counts toward the
    # 1,011-character limit on a parameter name.
    prefix = "arn:aws-iso-b:ssm:us-isob-east-1:123456789012:parameter"
    for name in (*hv.HOST_VALUE_NAMES, hv.CONTRACT_VERSION_NAME):
        full = hv.parameter_name(host, name)
        assert re.fullmatch(r"[a-zA-Z0-9_.\-/]+", full)
        assert len(prefix + full) <= 1011
        assert full.count("/") <= 15
        assert not re.match(r"(?i)/?(aws|ssm)", full)


def test_the_names_are_sorted_and_distinct():
    assert list(hv.HOST_VALUE_NAMES) == sorted(set(hv.HOST_VALUE_NAMES))
    assert hv.CONTRACT_VERSION_NAME not in hv.HOST_VALUE_NAMES


def test_the_manifest_advertises_both_sources_when_the_template_accepts_them():
    assert hv.manifest_fields(_good()) == {"hostValueSources": ["exports", "ssm"]}


# --------------------------------------------------------------------------- #
# Choosing the source
# --------------------------------------------------------------------------- #

_CFN_HOST = {"StackName": "h", "Description": "AWS GenAI IDP Accelerator (v0.6.18)"}
_TF_LABEL = {
    "StackName": "h",
    "Description": "AWS GenAI IDP Accelerator (v0.7.0) (Terraform) - READ-ONLY label",
    "Outputs": [{"OutputKey": "TerraformResourceDirectory", "OutputValue": "s3://x"}],
}


@pytest.mark.parametrize(
    "accepts, version, stack, expected",
    [
        (True, "1", _CFN_HOST, "ssm"),
        (True, "1", _TF_LABEL, "ssm"),
        (True, "1", None, "ssm"),
        (True, None, _CFN_HOST, "exports"),
        (False, None, _CFN_HOST, None),
        (False, "1", _CFN_HOST, None),
    ],
)
def test_the_source_chosen(accepts, version, stack, expected):
    assert (
        hv.choose_source(
            host="h",
            template_accepts_source=accepts,
            contract_version=version,
            host_stack=stack,
        )
        == expected
    )


@pytest.mark.parametrize(
    "accepts, version, stack, fragment",
    [
        (True, None, _TF_LABEL, "Terraform deployment that publishes no host values"),
        (False, None, _TF_LABEL, "Terraform deployment that publishes no host values"),
        (True, None, None, "has no CloudFormation stack"),
        (False, "1", _TF_LABEL, "reads host values only through exports"),
        (False, "1", None, "reads host values only through exports"),
        (True, "2", _CFN_HOST, "contract version '2'"),
    ],
)
def test_the_source_is_refused_rather_than_guessed(accepts, version, stack, fragment):
    with pytest.raises(hv.HostValueSourceError, match=re.escape(fragment)):
        hv.choose_source(
            host="h",
            template_accepts_source=accepts,
            contract_version=version,
            host_stack=stack,
        )


def test_a_label_needs_both_marks():
    assert hv.is_terraform_label(_TF_LABEL)
    assert not hv.is_terraform_label({**_TF_LABEL, "Outputs": []})
    assert not hv.is_terraform_label({**_TF_LABEL, "Description": "(v0.7.0)"})


class _Error(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class _Ssm:
    def __init__(self, outcome):
        self.outcome = outcome
        self.names = []

    def get_parameter(self, Name):  # noqa: N803 - boto3's keyword
        self.names.append(Name)
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return {"Parameter": {"Value": self.outcome}}


def test_the_contract_version_is_read_from_its_parameter():
    ssm = _Ssm("1")
    assert hv.published_contract_version(ssm, "my-host") == "1"
    assert ssm.names == ["/idp/my-host/ContractVersion"]


@pytest.mark.parametrize(
    "outcome, tool",
    [
        ("terraform", "terraform"),
        ("cloudformation", "cloudformation"),
        ("pulumi", None),
        (_Error("ParameterNotFound"), None),
        (_Error("AccessDeniedException"), None),
    ],
)
def test_the_deployment_tool_is_read_and_anything_else_is_unknown(outcome, tool):
    ssm = _Ssm(outcome)
    assert hv.published_deployment_tool(ssm, "my-host") == tool
    assert ssm.names == ["/idp/my-host/HostDeploymentTool"]


def test_an_absent_contract_version_is_none():
    assert hv.published_contract_version(_Ssm(_Error("ParameterNotFound")), "h") is None


def test_an_unreadable_contract_version_is_not_read_as_absent():
    with pytest.raises(hv.HostValueSourceError, match="ssm:GetParameter"):
        hv.published_contract_version(_Ssm(_Error("AccessDeniedException")), "h")


def test_a_throttled_read_is_refused_without_blaming_permissions():
    with pytest.raises(hv.HostValueSourceError) as raised:
        hv.published_contract_version(_Ssm(_Error("ThrottlingException")), "h")
    assert "ThrottlingException" in str(raised.value)
    assert "ssm:GetParameter" not in str(raised.value)


# --------------------------------------------------------------------------- #
# A refused read names the permission, the ARN and the identity
# --------------------------------------------------------------------------- #

_CALLER = "arn:aws-us-gov:sts::111122223333:assumed-role/ci-builder/build-7"
_DENIED_TEXT = (
    f"User: {_CALLER} is not authorized to perform: ssm:GetParameter on resource: "
    "arn:aws-us-gov:ssm:us-gov-west-1:111122223333:parameter/idp/my-host/"
    "ContractVersion because no identity-based policy allows the ssm:GetParameter "
    "action"
)


class _Denied(Exception):
    def __init__(self, message=_DENIED_TEXT):
        super().__init__(message)
        self.response = {"Error": {"Code": "AccessDeniedException", "Message": message}}


class _Meta:
    partition = "aws-us-gov"
    region_name = "us-gov-west-1"


class _DeniedSsm(_Ssm):
    meta = _Meta()

    def __init__(self, message=_DENIED_TEXT):
        super().__init__(_Denied(message))


class _Sts:
    def __init__(self, arn=_CALLER, fails=False):
        self.arn, self.fails = arn, fails

    def get_caller_identity(self):
        if self.fails:
            raise RuntimeError("no route to STS")
        return {"Arn": self.arn, "Account": self.arn.split(":")[4]}


_WANTED_ARN = "arn:aws-us-gov:ssm:us-gov-west-1:111122223333:parameter/idp/my-host/*"


def _refusal(ssm, **kwargs) -> str:
    with pytest.raises(hv.HostValueSourceError) as raised:
        hv.published_contract_version(ssm, "my-host", **kwargs)
    return str(raised.value)


def test_an_access_denied_names_the_action_the_arn_and_the_identity():
    message = _refusal(_DeniedSsm(), sts=_Sts())
    assert f"ssm:GetParameter on {_WANTED_ARN} " in message
    assert _CALLER in message
    assert "/idp/my-host/ContractVersion" in message
    assert "AccessDeniedException" in message


def test_the_identity_comes_from_sts_rather_than_the_error_text():
    other = "arn:aws-us-gov:iam::111122223333:user/operator"
    message = _refusal(_DeniedSsm(), sts=_Sts(arn=other))
    assert other in message
    assert _CALLER not in message


def test_without_sts_the_identity_is_read_from_the_access_denied_text():
    message = _refusal(_DeniedSsm(), sts=_Sts(fails=True))
    assert _CALLER in message
    assert _WANTED_ARN in message
    assert _refusal(_DeniedSsm()) == message


def test_an_identity_nobody_names_is_not_guessed():
    message = _refusal(_DeniedSsm(message="denied"), sts=_Sts(fails=True))
    assert "STS did not name it" in message
    assert (
        "arn:aws-us-gov:ssm:us-gov-west-1:<account>:parameter/idp/my-host/*" in message
    )


def test_the_refusal_says_it_does_not_fall_back_to_exports():
    message = _refusal(_DeniedSsm(), sts=_Sts())
    assert "does not fall back to the host's exports" in message


def test_the_cloudformation_advice_names_the_service_role_and_get_parameters():
    message = _refusal(_DeniedSsm(), sts=_Sts())
    assert "--role-arn does not make this read" in message
    assert "ssm:GetParameters on the same ARN" in message


def test_the_terraform_advice_does_not_mention_a_service_role():
    message = _refusal(_DeniedSsm(), sts=_Sts(), installer=hv.INSTALLER_TERRAFORM)
    assert "--role-arn" not in message
    assert "ssm:GetParameters" not in message
    assert "Terraform then reads each value as this identity" in message
    assert f"ssm:GetParameter on {_WANTED_ARN} " in message


# --------------------------------------------------------------------------- #
# Through idp-feature-cli deploy
# --------------------------------------------------------------------------- #

_HOST = "idp-main"
_FEATURE_ID = "demo-feature"
_BUCKET = "published-bkt"
_HOST_TEMPLATE = (
    '{"AWSTemplateFormatVersion":"2010-09-09",'
    '"Resources":{"T":{"Type":"AWS::SNS::Topic"}}}'
)
_FEATURE_TEMPLATE = (
    "AWSTemplateFormatVersion: '2010-09-09'\n"
    "Parameters:\n"
    "  MainStackName: {Type: String}\n"
    "  FeatureBucket: {Type: String}\n"
    "  HostValueSource: {Type: String, Default: exports, AllowedValues: [exports, ssm]}\n"
    "Resources:\n"
    "  Dummy:\n"
    "    Type: AWS::SNS::Topic\n"
    "    Properties:\n"
    "      DisplayName: {'Fn::Join': ['-', [{Ref: MainStackName}, {Ref: FeatureBucket},"
    " {Ref: HostValueSource}]]}\n"
)
_OLD_FEATURE_TEMPLATE = _FEATURE_TEMPLATE.replace(
    "  HostValueSource: {Type: String, Default: exports, AllowedValues: [exports, ssm]}\n",
    "",
).replace(", {Ref: HostValueSource}", "")


@pytest.fixture
def aws_env(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("COLUMNS", "400")


@pytest.fixture
def deployed(monkeypatch):
    """The parameters handed to CloudFormation, and the template's real parameters
    for ValidateTemplate (moto answers it with none)."""
    import yaml

    import idp_feature_sdk.pack as pack

    captured: list = []
    real = pack.create_or_update_stack

    def _spy(**kwargs):
        captured.append(
            {p["ParameterKey"]: p["ParameterValue"] for p in kwargs["parameters"]}
        )
        return real(**kwargs)

    monkeypatch.setattr(pack, "create_or_update_stack", _spy)

    real_client = boto3.client

    def _client(service, **kwargs):
        client = real_client(service, **kwargs)
        if service == "cloudformation":

            def _validate(**kw):
                key = kw["TemplateURL"].split(".amazonaws.com/", 1)[1]
                body = (
                    real_client("s3", region_name="us-east-1")
                    .get_object(Bucket=_BUCKET, Key=key)["Body"]
                    .read()
                )
                names = list((yaml.safe_load(body) or {}).get("Parameters") or {})
                return {"Parameters": [{"ParameterKey": n} for n in names]}

            client.validate_template = _validate  # type: ignore[method-assign]
        return client

    monkeypatch.setattr("boto3.client", _client)
    return captured


def _publish(body: str) -> str:
    s3 = boto3.client("s3", region_name="us-east-1")
    s3.create_bucket(Bucket=_BUCKET)
    key = f"extensions/{_FEATURE_ID}/template.yaml"
    s3.put_object(Bucket=_BUCKET, Key=key, Body=body)
    return f"https://{_BUCKET}.s3.us-east-1.amazonaws.com/{key}"


def _host_stack(description: str = "AWS GenAI IDP Accelerator (v0.6.18)", label=False):
    template = (
        '{"AWSTemplateFormatVersion":"2010-09-09","Description":"%s",'
        '"Resources":{"T":{"Type":"AWS::SNS::Topic"}}%s}'
        % (
            description,
            ',"Outputs":{"TerraformResourceDirectory":{"Value":"s3://b/k"}}'
            if label
            else "",
        )
    )
    boto3.client("cloudformation", region_name="us-east-1").create_stack(
        StackName=_HOST, TemplateBody=template
    )


def _publish_set():
    boto3.client("ssm", region_name="us-east-1").put_parameter(
        Name=hv.contract_version_parameter(_HOST), Value="1", Type="String"
    )


def _deploy(url: str):
    return CliRunner().invoke(
        main,
        [
            "deploy",
            "--host-stack-name",
            _HOST,
            "--region",
            "us-east-1",
            "--template-url",
            url,
            "--wait",
        ],
    )


def test_a_cloudformation_host_publishing_the_set_gets_ssm(aws_env, deployed):
    with mock_aws():
        _host_stack("AWS GenAI IDP Accelerator (v0.7.0)")
        _publish_set()
        result = _deploy(_publish(_FEATURE_TEMPLATE))
    assert result.exit_code == 0, result.output
    assert deployed[-1]["HostValueSource"] == "ssm"


def test_a_host_of_the_previous_release_gets_exports(aws_env, deployed):
    with mock_aws():
        _host_stack()
        result = _deploy(_publish(_FEATURE_TEMPLATE))
    assert result.exit_code == 0, result.output
    assert deployed[-1]["HostValueSource"] == "exports"


def test_a_terraform_host_without_a_label_gets_ssm(aws_env, deployed):
    with mock_aws():
        _publish_set()
        result = _deploy(_publish(_FEATURE_TEMPLATE))
    assert result.exit_code == 0, result.output
    assert deployed[-1]["HostValueSource"] == "ssm"


def test_a_terraform_host_with_a_label_gets_ssm(aws_env, deployed):
    with mock_aws():
        _host_stack("IDP (v0.7.0) (Terraform) - READ-ONLY label", label=True)
        _publish_set()
        result = _deploy(_publish(_FEATURE_TEMPLATE))
    assert result.exit_code == 0, result.output
    assert deployed[-1]["HostValueSource"] == "ssm"


def test_a_terraform_host_publishing_no_set_is_refused(aws_env, deployed):
    with mock_aws():
        _host_stack("IDP (v0.6.15) (Terraform) - READ-ONLY label", label=True)
        result = _deploy(_publish(_FEATURE_TEMPLATE))
    assert result.exit_code == 1
    assert "Terraform deployment that publishes no host values" in result.output
    assert deployed == []


def test_no_host_at_all_is_refused(aws_env, deployed):
    with mock_aws():
        result = _deploy(_publish(_FEATURE_TEMPLATE))
    assert result.exit_code == 1
    assert "not found" in result.output
    assert deployed == []


@pytest.fixture
def ssm_denied(monkeypatch):
    """Every ``ssm:GetParameter`` the CLI makes is refused as AccessDenied, the way
    IAM refuses an identity with no grant on ``parameter/idp/*`` (moto enforces no
    IAM). Applied over ``deployed``, so the stack calls are still observed."""
    from botocore.exceptions import ClientError

    inner = boto3.client

    def _client(service, **kwargs):
        client = inner(service, **kwargs)
        if service == "ssm":

            def _get_parameter(**kw):
                raise ClientError(
                    {
                        "Error": {
                            "Code": "AccessDeniedException",
                            "Message": f"User: {_MOTO_CALLER} is not authorized to "
                            "perform: ssm:GetParameter",
                        }
                    },
                    "GetParameter",
                )

            client.get_parameter = _get_parameter  # type: ignore[method-assign]
        return client

    monkeypatch.setattr("boto3.client", _client)


#: A principal the error text names, which is not the one STS (moto) reports.
_MOTO_CALLER = "arn:aws:sts::123456789012:assumed-role/from-error-text/s"


def test_a_denied_read_refuses_the_install_on_a_host_that_publishes(
    aws_env, deployed, ssm_denied
):
    """The regression this guards: the host publishes the set, the identity may not
    read it, and the install must neither proceed against exports nor fail without
    saying which permission on which ARN is missing for whom."""
    with mock_aws():
        _host_stack("AWS GenAI IDP Accelerator (v0.7.0)")
        _publish_set()
        result = _deploy(_publish(_FEATURE_TEMPLATE))
    assert result.exit_code == 1, result.output
    assert deployed == [], "the install went ahead after the read was refused"
    text = " ".join(result.output.split())
    assert (
        "ssm:GetParameter on "
        f"arn:aws:ssm:us-east-1:123456789012:parameter/idp/{_HOST}/*" in text
    )
    assert "arn:aws:sts::123456789012:user/moto needs" in text  # from STS
    assert "from-error-text" not in text
    assert "does not fall back to the host's exports" in text


def test_a_denied_read_refuses_the_install_on_a_host_of_the_previous_release(
    aws_env, deployed, ssm_denied
):
    """A 0.6.18 host publishes nothing, but a refused read cannot tell that from a
    set it may not see, so it is refused too rather than read as exports."""
    with mock_aws():
        _host_stack()
        result = _deploy(_publish(_FEATURE_TEMPLATE))
    assert result.exit_code == 1, result.output
    assert deployed == []
    assert "ssm:GetParameter on" in " ".join(result.output.split())


def test_an_extension_published_before_the_switch_gets_no_source(aws_env, deployed):
    with mock_aws():
        _host_stack("AWS GenAI IDP Accelerator (v0.7.0)")
        _publish_set()
        result = _deploy(_publish(_OLD_FEATURE_TEMPLATE))
    assert result.exit_code == 0, result.output
    assert "HostValueSource" not in deployed[-1]


def test_an_extension_published_before_the_switch_is_refused_on_terraform(
    aws_env, deployed
):
    with mock_aws():
        _publish_set()
        result = _deploy(_publish(_OLD_FEATURE_TEMPLATE))
    assert result.exit_code == 1
    assert "reads host values only through exports" in result.output
    assert deployed == []


# --------------------------------------------------------------------------- #
# idp-feature-cli validate
# --------------------------------------------------------------------------- #


def test_validate_refuses_a_template_that_breaks_the_contract(tmp_path):
    project = tmp_path / "ext"
    project.mkdir()
    manifest = (
        REPO / "feature-platform" / "sample-feature" / "feature.yaml"
    ).read_text(encoding="utf-8")
    (project / "feature.yaml").write_text(manifest, encoding="utf-8")
    (project / "feature-ui" / "dist").mkdir(parents=True)
    (project / "template.yaml").write_text(
        _GOOD.replace(
            "KmsMasterKeyId: !If [HostValuesFromSsm, !Sub '{{resolve:ssm:/idp/${MainStackName}/CustomerManagedEncryptionKeyArn}}', { 'Fn::ImportValue': !Sub '${MainStackName}-CustomerManagedEncryptionKeyArn' }]",
            "KmsMasterKeyId: { 'Fn::ImportValue': !Sub '${MainStackName}-CustomerManagedEncryptionKeyArn' }",
        ),
        encoding="utf-8",
    )
    result = CliRunner().invoke(main, ["validate", str(project)])
    assert result.exit_code == 1, result.output
    assert "host-value contract" in result.output

    (project / "template.yaml").write_text(_GOOD, encoding="utf-8")
    result = CliRunner().invoke(main, ["validate", str(project)])
    assert result.exit_code == 0, result.output
    assert (
        "host values: CustomerManagedEncryptionKeyArn, WebUIBucketName" in result.output
    )


# --------------------------------------------------------------------------- #
# What the public functions accept
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("as_type", [Path, str])
def test_the_checks_accept_the_path_of_a_template(tmp_path, as_type):
    path = tmp_path / "template.yaml"
    path.write_text(_GOOD, encoding="utf-8")
    assert hv.template_problems(as_type(path)) == []
    assert hv.host_values_read(as_type(path)) == hv.host_values_read(_good())
    assert hv.manifest_fields(as_type(path)) == {"hostValueSources": ["exports", "ssm"]}
    assert list(hv.registered_host_values(as_type(path))) == [
        "RegisterFeatureResourceG2"
    ]
    assert hv.declares_source_parameter(as_type(path))


def test_a_path_to_no_file_is_an_error_not_an_empty_template(tmp_path):
    with pytest.raises(FileNotFoundError, match="no template file"):
        hv.template_problems(tmp_path / "missing.yaml")
    with pytest.raises(FileNotFoundError):
        hv.template_problems(_GOOD)  # template text is not a path


@pytest.mark.parametrize("value", [None, 3, ["Resources"], b"Resources: {}"])
def test_anything_else_is_a_type_error(value):
    with pytest.raises(TypeError, match="expected a loaded template"):
        hv.template_problems(value)


def test_the_identity_lookup_cannot_hold_up_the_refusal(aws_env):
    """A refused read asks STS who the caller is. Where STS is unreachable that call
    must fail fast, so the client makes one attempt with short timeouts."""
    from idp_feature_sdk import cli as cli_module

    client = cli_module._identity_client("us-east-1")
    config = client.meta.config
    assert client.meta.service_model.service_name == "sts"
    assert config.connect_timeout <= 5 and config.read_timeout <= 5
    assert config.retries["total_max_attempts"] == 1


class _ByName:
    """An SSM client answering each parameter name from ``values``; a name it
    does not hold is ParameterNotFound, and an Exception value is raised."""

    def __init__(self, values):
        self.values = values
        self.names = []

    def get_parameter(self, Name):  # noqa: N803 - boto3's keyword
        self.names.append(Name)
        value = self.values.get(Name, _Error("ParameterNotFound"))
        if isinstance(value, Exception):
            raise value
        return {"Parameter": {"Value": value}}


def test_logging_bucket_is_a_host_value_of_revision_four():
    assert "LoggingBucketName" in hv.HOST_VALUE_NAMES
    assert hv.LOGGING_BUCKET_NAME == "LoggingBucketName"
    assert int(hv.CONTRACT_REVISION) >= int(hv.LOGGING_BUCKET_REVISION) == 4


@pytest.mark.parametrize(
    "values, expected, read",
    [
        # 0.7.0: no ContractRevision, so revision 1; the name is not read.
        ({}, None, ["ContractRevision"]),
        # A revision before 4 is not asked for the name, even if it held one.
        (
            {"ContractRevision": "3", "LoggingBucketName": "logs"},
            None,
            ["ContractRevision"],
        ),
        (
            {"ContractRevision": "4", "LoggingBucketName": "logs"},
            "logs",
            ["ContractRevision", "LoggingBucketName"],
        ),
        # Revision 4 with no logging bucket (the parameter is conditional).
        ({"ContractRevision": "4"}, None, ["ContractRevision", "LoggingBucketName"]),
        (
            {"ContractRevision": "5", "LoggingBucketName": "logs"},
            "logs",
            ["ContractRevision", "LoggingBucketName"],
        ),
    ],
)
def test_the_logging_bucket_is_read_only_from_a_host_that_publishes_it(
    values, expected, read
):
    ssm = _ByName({f"/idp/h/{k}": v for k, v in values.items()})
    assert hv.published_logging_bucket(ssm, "h") == expected
    assert ssm.names == [f"/idp/h/{n}" for n in read]


@pytest.mark.parametrize(
    "values",
    [
        {"ContractRevision": _Error("AccessDeniedException")},
        {"ContractRevision": "4", "LoggingBucketName": _Error("ThrottlingException")},
        {"ContractRevision": "four"},
    ],
)
def test_an_unreadable_logging_bucket_is_not_read_as_absent(values):
    ssm = _ByName({f"/idp/h/{k}": v for k, v in values.items()})
    with pytest.raises(hv.HostValueSourceError):
        hv.published_logging_bucket(ssm, "h")


_KEY = "arn:aws:kms:us-east-1:111122223333:key/example"  # arn-partition-ok: test value


def test_the_data_retention_period_is_a_client_value_of_revision_seven():
    assert "DataRetentionInDays" in hv.CLIENT_VALUE_NAMES
    assert "DataRetentionInDays" not in hv.HOST_VALUE_NAMES
    assert int(hv.DATA_RETENTION_REVISION) == 7
    assert int(hv.CONTRACT_REVISION) >= int(hv.DATA_RETENTION_REVISION)


def test_the_reporting_bucket_key_is_a_host_value_of_revision_six():
    assert "ReportingBucketKmsKeyArn" in hv.HOST_VALUE_NAMES
    assert hv.REPORTING_BUCKET_KMS_KEY_NAME == "ReportingBucketKmsKeyArn"
    assert int(hv.REPORTING_BUCKET_KMS_KEY_REVISION) == 6
    assert int(hv.CONTRACT_REVISION) >= int(hv.REPORTING_BUCKET_KMS_KEY_REVISION)


@pytest.mark.parametrize(
    "values, expected, read",
    [
        # 0.7.0: no ContractRevision, so revision 1; the name is not read.
        ({}, None, ["ContractRevision"]),
        # A revision before 6 is not asked for the name, even if it held one.
        (
            {"ContractRevision": "5", "ReportingBucketKmsKeyArn": _KEY},
            None,
            ["ContractRevision"],
        ),
        (
            {"ContractRevision": "6", "ReportingBucketKmsKeyArn": _KEY},
            _KEY,
            ["ContractRevision", "ReportingBucketKmsKeyArn"],
        ),
        # Revision 6 with no reporting bucket (the parameter is conditional).
        (
            {"ContractRevision": "6"},
            None,
            ["ContractRevision", "ReportingBucketKmsKeyArn"],
        ),
    ],
)
def test_the_reporting_bucket_key_is_read_only_from_a_host_that_publishes_it(
    values, expected, read
):
    ssm = _ByName({f"/idp/h/{k}": v for k, v in values.items()})
    assert hv.published_reporting_bucket_kms_key(ssm, "h") == expected
    assert ssm.names == [f"/idp/h/{n}" for n in read]


@pytest.mark.parametrize(
    "values",
    [
        {"ContractRevision": _Error("AccessDeniedException")},
        {
            "ContractRevision": "6",
            "ReportingBucketKmsKeyArn": _Error("ThrottlingException"),
        },
    ],
)
def test_an_unreadable_reporting_bucket_key_is_not_read_as_absent(values):
    ssm = _ByName({f"/idp/h/{k}": v for k, v in values.items()})
    with pytest.raises(hv.HostValueSourceError):
        hv.published_reporting_bucket_kms_key(ssm, "h")


_BACKFILL = "arn:aws:states:us-east-1:111122223333:stateMachine:h-GSIBackfill"  # arn-partition-ok: test value


def test_the_backfill_state_machine_is_a_host_value_of_revision_six():
    assert "TrackingIndexBackfillStateMachineArn" in hv.HOST_VALUE_NAMES
    assert hv.TRACKING_INDEX_BACKFILL_NAME == "TrackingIndexBackfillStateMachineArn"
    assert int(hv.TRACKING_INDEX_BACKFILL_REVISION) == 6
    assert int(hv.CONTRACT_REVISION) >= int(hv.TRACKING_INDEX_BACKFILL_REVISION)


@pytest.mark.parametrize(
    "values, expected, read",
    [
        ({}, None, ["ContractRevision"]),
        (
            {
                "ContractRevision": "5",
                "TrackingIndexBackfillStateMachineArn": _BACKFILL,
            },
            None,
            ["ContractRevision"],
        ),
        (
            {
                "ContractRevision": "6",
                "TrackingIndexBackfillStateMachineArn": _BACKFILL,
            },
            _BACKFILL,
            ["ContractRevision", "TrackingIndexBackfillStateMachineArn"],
        ),
        (
            {"ContractRevision": "6"},
            None,
            ["ContractRevision", "TrackingIndexBackfillStateMachineArn"],
        ),
    ],
)
def test_the_backfill_state_machine_is_read_only_from_a_host_that_publishes_it(
    values, expected, read
):
    ssm = _ByName({f"/idp/h/{k}": v for k, v in values.items()})
    assert hv.published_tracking_index_backfill(ssm, "h") == expected
    assert ssm.names == [f"/idp/h/{n}" for n in read]


@pytest.mark.parametrize(
    "values",
    [
        {"ContractRevision": _Error("AccessDeniedException")},
        {
            "ContractRevision": "6",
            "TrackingIndexBackfillStateMachineArn": _Error("ThrottlingException"),
        },
    ],
)
def test_an_unreadable_backfill_state_machine_is_not_read_as_absent(values):
    ssm = _ByName({f"/idp/h/{k}": v for k, v in values.items()})
    with pytest.raises(hv.HostValueSourceError):
        hv.published_tracking_index_backfill(ssm, "h")
