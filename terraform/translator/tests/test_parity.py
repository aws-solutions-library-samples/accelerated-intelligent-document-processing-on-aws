"""Offline tests for terraform/tools/parity.py (``make terraform-parity``).

Recorded response shapes stand in for CloudFormation, S3, Cloud Control and
Lambda; nothing is called. What is pinned: both trees are read down every
nested stack, names that necessarily differ are normalised away, a real
property difference is reported unless the baseline explains it, a resource on
one side only fails, and a baseline entry that explained nothing is stale; and,
from a full-stack comparison, that a name is replaced only as a whole token,
compound Cloud Control identifiers are built and an unreadable one is listed
rather than fatal, generated queue names, key ARNs, empty VPC configurations and
CloudFormation's own tags are representation rather than differences, and a
per-target policy is compared through its target; and, from a full-stack 0.6.17
comparison, that list elements are paired by key and baselined one at a time,
generated attributes, nested stack names and stack ARNs read the same on both
sides, wait condition handles are not compared, and the committed baseline
explains each expected difference while a real one beside it is still reported.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
SCRIPT = REPO / "terraform" / "tools" / "parity.py"
ACCOUNT = "123456789012"
ARN = f"arn:aws:cloudformation:us-west-2:{ACCOUNT}:stack"


@pytest.fixture(scope="module")
def parity():
    spec = importlib.util.spec_from_file_location("_parity", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class Paginator:
    def __init__(self, pages):
        self.pages = pages

    def paginate(self, StackName):
        return [{"StackResourceSummaries": self.pages[StackName]}]


class Cfn:
    def __init__(self, stacks, described=None):
        self.stacks = stacks
        self.described = described or {}

    def get_paginator(self, name):
        assert name == "list_stack_resources"
        return Paginator(self.stacks)

    def describe_stacks(self, StackName):
        return {"Stacks": [self.described[StackName]]}


class S3:
    def __init__(self, objects):
        self.objects = objects

    def get_object(self, Bucket, Key):
        return {"Body": io.BytesIO(json.dumps(self.objects[(Bucket, Key)]).encode())}


class CloudControl:
    def __init__(self, props):
        self.props = props

    def get_resource(self, TypeName, Identifier):
        return {
            "ResourceDescription": {
                "Properties": json.dumps(self.props[(TypeName, Identifier)])
            }
        }


class Lambda:
    def get_function(self, FunctionName):
        return {"Code": {"Location": "https://presigned"}}


def summary(lid, rtype, physical):
    return {
        "LogicalResourceId": lid,
        "ResourceType": rtype,
        "PhysicalResourceId": physical,
    }


CFN_NESTED = f"{ARN}/idp-PATTERNSTACK-1AB2C3/uuid"
CFN = Cfn(
    {
        "idp": [
            summary("InputBucket", "AWS::S3::Bucket", "idp-inputbucket-x1y2"),
            summary("PATTERNSTACK", "AWS::CloudFormation::Stack", CFN_NESTED),
            summary("GetDomain", "Custom::GetDomain", "dom"),
        ],
        CFN_NESTED: [
            summary(
                "OcrFunction", "AWS::Lambda::Function", "idp-PATTERNSTACK-1AB2C3-Ocr-Z9"
            ),
        ],
    }
)
DIRECTORY = {
    "root": {
        "resources": [
            summary("InputBucket", "AWS::S3::Bucket", "tfidp-inputbucket-20261107"),
            summary(
                "PATTERNSTACK",
                "AWS::CloudFormation::Stack",
                f"{ARN}/tfidp-PATTERNSTACK/terraform",
            ),
            summary("GetDomain", "Custom::GetDomain", "dom"),
        ],
        "outputs": {},
        "nested": {
            "PATTERNSTACK": {
                "resources": [
                    summary(
                        "OcrFunction",
                        "AWS::Lambda::Function",
                        "tfidp-PATTERNSTACK-OcrFunction-abcd1234",
                    )
                ],
                "nested": {},
            }
        },
    }
}
LABEL = {
    "StackId": f"{ARN}/tfidp/1",
    "Outputs": [
        {
            "OutputKey": "TerraformResourceDirectory",
            "OutputValue": "s3://bridge/terraform/cfn-resource-directory.json",
        }
    ],
}


def props(bucket_logging="idp-logs"):
    return {
        ("AWS::S3::Bucket", "idp-inputbucket-x1y2"): {
            "BucketName": "idp-inputbucket-x1y2",
            "LoggingConfiguration": {"DestinationBucketName": "logs"},
            "Tags": [{"Key": "aws:cloudformation:stack-name", "Value": "idp"}],
        },
        ("AWS::S3::Bucket", "tfidp-inputbucket-20261107"): {
            "BucketName": "tfidp-inputbucket-20261107",
            "LoggingConfiguration": {"DestinationBucketName": bucket_logging},
        },
        ("AWS::Lambda::Function", "idp-PATTERNSTACK-1AB2C3-Ocr-Z9"): {
            "FunctionName": "idp-PATTERNSTACK-1AB2C3-Ocr-Z9",
            "Environment": {"Variables": {"STACK": "idp-PATTERNSTACK-1AB2C3"}},
            "Arn": "arn:1",
        },
        ("AWS::Lambda::Function", "tfidp-PATTERNSTACK-OcrFunction-abcd1234"): {
            "FunctionName": "tfidp-PATTERNSTACK-OcrFunction-abcd1234",
            "Environment": {"Variables": {"STACK": "tfidp-PATTERNSTACK"}},
            "Arn": "arn:2",
            "Tags": [{"Key": "idp:stack-name", "Value": "tfidp-PATTERNSTACK"}],
        },
    }


def run(parity, cc_props, baseline=(), tf_dir=DIRECTORY):
    tf_side = parity.tf_tree(
        Cfn({}, {"tfidp": LABEL}),
        S3({("bridge", "terraform/cfn-resource-directory.json"): tf_dir}),
        "tfidp",
    )
    return parity.compare(
        parity.cfn_tree(CFN, "idp"),
        tf_side,
        CloudControl(cc_props),
        Lambda(),
        list(baseline),
        log=lambda _: None,
    )


def test_both_trees_are_read_down_every_nested_stack(parity):
    resources, names = parity.cfn_tree(CFN, "idp")
    assert {r.identity for r in resources} == {
        "InputBucket",
        "PATTERNSTACK",
        "GetDomain",
        "PATTERNSTACK/OcrFunction",
    }
    assert names == {"": "idp", "PATTERNSTACK": "idp-PATTERNSTACK-1AB2C3"}
    _, tf_names = parity.tf_tree(
        Cfn({}, {"tfidp": LABEL}),
        S3({("bridge", "terraform/cfn-resource-directory.json"): DIRECTORY}),
        "tfidp",
    )
    assert tf_names == {"": "tfidp", "PATTERNSTACK": "tfidp-PATTERNSTACK"}


def test_names_that_must_differ_are_normalised_away(parity):
    """Stack names, nested stack names, physical ids and tool tags differ on
    every pair; none is a finding."""
    report = run(parity, props(bucket_logging="logs"))
    assert report.compared == 2
    assert report.differences == []
    assert report.ok


def test_a_property_difference_is_reported(parity):
    report = run(parity, props(bucket_logging="elsewhere"))
    assert report.differences == [
        (
            "InputBucket",
            ".LoggingConfiguration.DestinationBucketName",
            'cloudformation="logs" terraform="elsewhere"',
        )
    ]
    assert not report.ok


def test_an_explained_difference_passes_and_an_unused_entry_is_stale(parity):
    entry = {
        "type": "AWS::S3::Bucket",
        "path": ".LoggingConfiguration",
        "reason": "r",
    }
    unused = {"type": "AWS::SQS::Queue", "path": ".X", "reason": "r"}
    report = run(parity, props(bucket_logging="elsewhere"), [entry, unused])
    assert report.differences == []
    assert len(report.explained) == 1
    assert report.stale == [("AWS::SQS::Queue", ".X")]
    assert not report.ok


def test_a_resource_on_one_side_only_fails(parity):
    tf_dir = json.loads(json.dumps(DIRECTORY))
    tf_dir["root"]["nested"]["PATTERNSTACK"]["resources"] = []
    p = props(bucket_logging="logs")
    report = run(parity, p, tf_dir=tf_dir)
    assert report.only_cfn == ["PATTERNSTACK/OcrFunction"]
    assert not report.ok


def test_the_committed_baseline_has_a_reason_per_entry():
    baseline = json.loads((SCRIPT.parent / "parity_baseline.json").read_text())
    keys = [(e["type"], e["path"]) for e in baseline["entries"]]
    assert len(keys) == len(set(keys))
    assert all(e["reason"].strip() for e in baseline["entries"])


# ------------------------------------------------- normalising and identifiers
# The tests below build both sides directly from Resource lists, shaped on a
# full-stack 0.6.16 comparison: Cloud Control reads, CloudFormation's schemas
# and templates, and SQS's queue attributes are recorded dicts.

Q = f"https://sqs.us-west-2.amazonaws.com/{ACCOUNT}"
SQS_ARN = f"arn:aws:sqs:us-west-2:{ACCOUNT}"
KEY_ID = "1111aaaa-2222-bbbb-3333-cccc4444dddd"
TF_KEY_ID = "5555eeee-6666-ffff-7777-0000aaaa1111"


class ClientError(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.response = {"Error": {"Code": code}}


class ReadingCloudControl:
    """Cloud Control that records each identifier it was asked for and raises
    the given error code for the identifiers in ``errors``."""

    def __init__(self, props, errors=None):
        self.props, self.errors, self.asked = props, errors or {}, []

    def get_resource(self, TypeName, Identifier):
        self.asked.append((TypeName, Identifier))
        if Identifier in self.errors:
            raise ClientError(self.errors[Identifier])
        if (TypeName, Identifier) not in self.props:
            raise ClientError("ValidationException")
        return {
            "ResourceDescription": {
                "Properties": json.dumps(self.props[(TypeName, Identifier)])
            }
        }


class SchemaCfn:
    """DescribeType and GetTemplate, as the parity tool reads them."""

    def __init__(self, primary, templates, read_only=None):
        self.primary, self.templates = primary, templates
        self.read_only = read_only or {}

    def describe_type(self, Type, TypeName):
        assert Type == "RESOURCE"
        ids = self.primary.get(TypeName, ["Id"])
        schema = {"primaryIdentifier": [f"/properties/{p}" for p in ids]}
        if TypeName in self.read_only:
            schema["readOnlyProperties"] = [
                f"/properties/{p}" for p in self.read_only[TypeName]
            ]
        return {"Schema": json.dumps(schema)}

    def get_template(self, StackName, TemplateStage):
        return {"TemplateBody": self.templates[StackName]}


class Sqs:
    def __init__(self, policies, fail=False):
        self.policies, self.fail = policies, fail

    def get_queue_attributes(self, QueueUrl, AttributeNames):
        if self.fail:
            raise ClientError("AccessDenied")
        policy = self.policies.get(QueueUrl)
        return {"Attributes": {"Policy": policy} if policy else {}}


def side(name, *resources):
    """One side of a comparison: ``(stack path, logical id, type, physical id)``
    rows under the stack ``name``."""
    module = sys.modules.get("_parity")
    assert module is not None, "the parity fixture registers the tool as _parity"
    resource = module.Resource
    return ([resource(*row) for row in resources], {"": name})


def compare_sides(parity, cfn_side, tf_side, cc, **kw):
    return parity.compare(cfn_side, tf_side, cc, Lambda(), [], log=lambda _: None, **kw)


def test_a_name_is_replaced_only_as_a_whole_token(parity):
    """A group whose physical id is ``Author`` rewrote ``Authorization`` into
    ``<<AuthorGroup>Group>ization`` in a CORS header list: substitution was by
    substring, and a placeholder could itself be rewritten by a later name."""
    subs = parity.Substitutions(
        [("Author", "<AuthorGroup>"), ("AuthorGroup", "<Other>"), ("idp", "<STACK>")]
    )
    assert subs.apply("Authorization") == "Authorization"
    assert subs.apply("Author") == "<AuthorGroup>"
    assert subs.apply("group Author, then AuthorGroup") == (
        "group <AuthorGroup>, then <Other>"
    )
    assert subs.apply("idp-Queue-x") == "<STACK>-Queue-x"
    assert subs.apply("arn:aws:s3:::idp/*") == "arn:aws:s3:::<STACK>/*"
    assert parity.normalise(
        {"AllowedHeaders": ["Authorization", "Content-Type"]}, subs
    ) == {"AllowedHeaders": ["Authorization", "Content-Type"]}


def test_a_compound_identifier_is_built_from_the_template(parity):
    """A user pool group's physical id is its name; Cloud Control reads it by
    ``UserPoolId|GroupName``. Each side's pool id comes from its own resources,
    and the Terraform side is read with the CloudFormation twin's template."""
    template = {
        "Resources": {
            "AdminGroup": {
                "Type": "AWS::Cognito::UserPoolGroup",
                "Properties": {"UserPoolId": {"Ref": "UserPool"}, "GroupName": "Admin"},
            }
        }
    }
    cfn = SchemaCfn(
        {"AWS::Cognito::UserPoolGroup": ["UserPoolId", "GroupName"]},
        {"idp": template},
    )
    cc = ReadingCloudControl(
        {
            ("AWS::Cognito::UserPool", "us-west-2_cfn"): {"UserPoolName": "p"},
            ("AWS::Cognito::UserPool", "us-west-2_tf"): {"UserPoolName": "p"},
            ("AWS::Cognito::UserPoolGroup", "us-west-2_cfn|Admin"): {
                "GroupName": "Admin",
                "UserPoolId": "us-west-2_cfn",
            },
            ("AWS::Cognito::UserPoolGroup", "us-west-2_tf|Admin"): {
                "GroupName": "Admin",
                "UserPoolId": "us-west-2_tf",
            },
        }
    )
    report = compare_sides(
        parity,
        side(
            "idp",
            ("", "UserPool", "AWS::Cognito::UserPool", "us-west-2_cfn"),
            ("", "AdminGroup", "AWS::Cognito::UserPoolGroup", "Admin"),
        ),
        side(
            "tfidp",
            ("", "UserPool", "AWS::Cognito::UserPool", "us-west-2_tf"),
            ("", "AdminGroup", "AWS::Cognito::UserPoolGroup", "Admin"),
        ),
        cc,
        cfn=cfn,
    )
    assert ("AWS::Cognito::UserPoolGroup", "us-west-2_cfn|Admin") in cc.asked
    assert ("AWS::Cognito::UserPoolGroup", "us-west-2_tf|Admin") in cc.asked
    assert report.compared == 2
    assert report.unreadable == []
    assert report.ok


def test_a_gateway_response_is_read_by_its_api_and_type(parity):
    """Measured: Cloud Control reads a gateway response by ``<api>:<type>``, which
    is CloudFormation's physical id, and refuses the provider's ``aggr-<api>-<type>``
    with ``Invalid Id``; both sides are read by the id built from the template."""
    template = {
        "Resources": {
            "Response4xx": {
                "Type": "AWS::ApiGateway::GatewayResponse",
                "Properties": {
                    "RestApiId": {"Ref": "Api"},
                    "ResponseType": "DEFAULT_4XX",
                },
            }
        }
    }
    cfn = SchemaCfn(
        {
            "AWS::ApiGateway::GatewayResponse": ["Id"],
            "AWS::ApiGateway::RestApi": ["RestApiId"],
        },
        {"idp": template},
    )
    response = {"ResponseType": "DEFAULT_4XX", "StatusCode": "400"}
    cc = ReadingCloudControl(
        {
            ("AWS::ApiGateway::RestApi", "apicfn"): {"Name": "a"},
            ("AWS::ApiGateway::RestApi", "apitf"): {"Name": "a"},
            ("AWS::ApiGateway::GatewayResponse", "apicfn:DEFAULT_4XX"): {
                **response,
                "RestApiId": "apicfn",
                "Id": "apicfn:DEFAULT_4XX",
            },
            ("AWS::ApiGateway::GatewayResponse", "apitf:DEFAULT_4XX"): {
                **response,
                "RestApiId": "apitf",
                "Id": "apitf:DEFAULT_4XX",
            },
        }
    )
    report = compare_sides(
        parity,
        side(
            "idp",
            ("", "Api", "AWS::ApiGateway::RestApi", "apicfn"),
            (
                "",
                "Response4xx",
                "AWS::ApiGateway::GatewayResponse",
                "apicfn:DEFAULT_4XX",
            ),
        ),
        side(
            "tfidp",
            ("", "Api", "AWS::ApiGateway::RestApi", "apitf"),
            (
                "",
                "Response4xx",
                "AWS::ApiGateway::GatewayResponse",
                "aggr-apitf-DEFAULT_4XX",
            ),
        ),
        cc,
        cfn=cfn,
    )
    assert ("AWS::ApiGateway::GatewayResponse", "apitf:DEFAULT_4XX") in cc.asked
    assert report.refused == [] and report.unreadable == []
    assert report.compared == 2
    assert report.ok


def test_a_service_assigned_identifier_part_is_the_physical_id(parity):
    """An API Gateway resource is read by ``RestApiId|ResourceId``: the template
    sets the API (here through a nested stack parameter and a GetAtt the parent
    resolves) but not the id the service assigned, which is the physical id."""
    parent = {
        "Resources": {
            "API": {
                "Type": "AWS::CloudFormation::Stack",
                "Properties": {"Parameters": {"ApiId": {"Ref": "RestApi"}}},
            }
        }
    }
    child = {
        "Resources": {
            "OpResource": {
                "Type": "AWS::ApiGateway::Resource",
                "Properties": {"RestApiId": {"Ref": "ApiId"}, "PathPart": "op"},
            },
            "Perm": {
                "Type": "AWS::Lambda::Permission",
                "Properties": {"FunctionName": {"Fn::GetAtt": ["Fn", "Arn"]}},
            },
        }
    }
    cfn = SchemaCfn(
        {
            "AWS::ApiGateway::Resource": ["RestApiId", "ResourceId"],
            "AWS::Lambda::Permission": ["FunctionName", "Id"],
        },
        {"idp": parent, "idp-API-1": child},
    )
    props = {}
    for tag in ("c", "t"):
        props[("AWS::ApiGateway::RestApi", f"api{tag}")] = {"Name": "x"}
        props[("AWS::ApiGateway::Resource", f"api{tag}|res{tag}")] = {"PathPart": "op"}
        props[("AWS::Lambda::Function", f"fn{tag}")] = {"Arn": f"arn:fn{tag}"}
        props[("AWS::Lambda::Permission", f"arn:fn{tag}|perm{tag}")] = {"Action": "a"}
    cc = ReadingCloudControl(props)
    cfn_side = (
        [
            parity.Resource("", "RestApi", "AWS::ApiGateway::RestApi", "apic"),
            parity.Resource("", "API", parity.STACK_TYPE, f"{ARN}/idp-API-1/u"),
            parity.Resource("API", "OpResource", "AWS::ApiGateway::Resource", "resc"),
            parity.Resource("API", "Fn", "AWS::Lambda::Function", "fnc"),
            parity.Resource("API", "Perm", "AWS::Lambda::Permission", "permc"),
        ],
        {"": "idp", "API": "idp-API-1"},
    )
    tf_side = (
        [
            parity.Resource("", "RestApi", "AWS::ApiGateway::RestApi", "apit"),
            parity.Resource("", "API", parity.STACK_TYPE, f"{ARN}/tfidp-API/terraform"),
            parity.Resource("API", "OpResource", "AWS::ApiGateway::Resource", "rest"),
            parity.Resource("API", "Fn", "AWS::Lambda::Function", "fnt"),
            parity.Resource("API", "Perm", "AWS::Lambda::Permission", "permt"),
        ],
        {"": "tfidp", "API": "tfidp-API"},
    )
    report = compare_sides(parity, cfn_side, tf_side, cc, cfn=cfn)
    assert ("AWS::ApiGateway::Resource", "apic|resc") in cc.asked
    assert ("AWS::ApiGateway::Resource", "apit|rest") in cc.asked
    assert ("AWS::Lambda::Permission", "arn:fnt|permt") in cc.asked
    assert report.unreadable == []
    assert report.compared == 4


def test_an_identifier_that_cannot_be_built_or_read_is_listed_not_fatal(parity):
    """Cloud Control's ValidationException for an identifier it does not accept
    stopped the whole run at the first such resource. It is now listed as
    refused, which fails the comparison. A compound identifier with two parts
    the template does not give is not sent at all, and is listed with the
    unreadable types without failing it."""
    cfn = SchemaCfn(
        {
            "AWS::Cognito::UserPoolGroup": ["UserPoolId", "GroupName"],
            "AWS::Glue::Table": ["CatalogId", "DatabaseName", "TableName"],
        },
        {"idp": {"Resources": {}}},
    )
    cc = ReadingCloudControl(
        {},
        errors={
            "Admin": "ValidationException",
            "t1": "UnsupportedActionException",
            "t2": "UnsupportedActionException",
        },
    )
    report = compare_sides(
        parity,
        side(
            "idp",
            ("", "AdminGroup", "AWS::Cognito::UserPoolGroup", "Admin"),
            ("", "Table", "AWS::Glue::Table", "t1"),
        ),
        side(
            "tfidp",
            ("", "AdminGroup", "AWS::Cognito::UserPoolGroup", "Admin"),
            ("", "Table", "AWS::Glue::Table", "t2"),
        ),
        cc,
    )
    # Without a CloudFormation client the physical id is sent, as before.
    assert report.refused == ["AdminGroup (AWS::Cognito::UserPoolGroup)"]
    assert report.unreadable == ["Table (AWS::Glue::Table)"]
    cc = ReadingCloudControl({})
    report = compare_sides(
        parity,
        side("idp", ("", "Table", "AWS::Glue::Table", "t1")),
        side("tfidp", ("", "Table", "AWS::Glue::Table", "t2")),
        cc,
        cfn=cfn,
    )
    # An identifier the template does not give is a listed limit, not a failure.
    assert report.refused == []
    assert report.unreadable == ["Table (AWS::Glue::Table, identifier not built)"]
    assert report.ok
    assert cc.asked == []


def test_an_identifier_naming_nothing_is_refused(parity):
    """ResourceNotFoundException is what a built identifier whose guessed part
    is wrong gets; it is a refusal, not the end of the comparison."""
    cc = ReadingCloudControl({}, errors={"b1": "ResourceNotFoundException"})
    report = compare_sides(
        parity,
        side("idp", ("", "B", "AWS::S3::Bucket", "b1")),
        side("tfidp", ("", "B", "AWS::S3::Bucket", "b2")),
        cc,
    )
    assert report.refused == ["B (AWS::S3::Bucket)"]


def test_a_denied_schema_or_template_read_stops_the_run(parity):
    """A denial on DescribeType or GetTemplate would otherwise turn every
    compound identifier into a refusal with nothing louder than a count."""

    class Denied(SchemaCfn):
        def __init__(self, on):
            super().__init__({"AWS::Cognito::UserPoolGroup": ["A", "B"]}, {"idp": {}})
            self.on = on

        def describe_type(self, Type, TypeName):
            if self.on == "describe_type":
                raise ClientError("AccessDeniedException")
            return super().describe_type(Type, TypeName)

        def get_template(self, StackName, TemplateStage):
            if self.on == "get_template":
                raise ClientError("AccessDenied")
            return super().get_template(StackName, TemplateStage)

    for on in ("describe_type", "get_template"):
        with pytest.raises(ClientError):
            compare_sides(
                parity,
                side("idp", ("", "G", "AWS::Cognito::UserPoolGroup", "g1")),
                side("tfidp", ("", "G", "AWS::Cognito::UserPoolGroup", "g2")),
                ReadingCloudControl({}),
                cfn=Denied(on),
            )
    # A type with no registry schema is read by its physical id, as before.
    missing = SchemaCfn({}, {"idp": {}})
    missing.describe_type = lambda **_kw: (_ for _ in ()).throw(
        ClientError("TypeNotFoundException")
    )
    report = compare_sides(
        parity,
        side("idp", ("", "B", "AWS::S3::Bucket", "b1")),
        side("tfidp", ("", "B", "AWS::S3::Bucket", "b2")),
        ReadingCloudControl(
            {("AWS::S3::Bucket", "b1"): {}, ("AWS::S3::Bucket", "b2"): {}}
        ),
        cfn=missing,
    )
    assert report.compared == 1


class MessageError(ClientError):
    def __init__(self, code, message):
        super().__init__(code)
        self.args = (message,)


def test_a_handler_refusing_the_id_is_a_refusal_not_a_stop(parity):
    """The gateway-response handler refuses a Terraform deployment's id under
    GeneralServiceException; the run lists it as refused and goes on."""
    refusal = MessageError(
        "GeneralServiceException",
        "An error occurred (GeneralServiceException) when calling the GetResource "
        "operation: AWS::ApiGateway::GatewayResponse Handler returned status "
        "FAILED: Invalid Id for GatewayResponse resource",
    )

    class Refusing(ReadingCloudControl):
        def get_resource(self, TypeName, Identifier):
            if Identifier == "gr2":
                raise refusal
            return super().get_resource(TypeName, Identifier)

    assert parity.read_or_refused(Refusing({}), "T", "gr2") == parity.REFUSED
    other = MessageError("GeneralServiceException", "Internal failure")

    class Failing(ReadingCloudControl):
        def get_resource(self, TypeName, Identifier):
            raise other

    with pytest.raises(MessageError):
        parity.read_or_refused(Failing({}), "T", "x")


def test_another_cloud_control_error_still_stops_the_run(parity):
    cc = ReadingCloudControl({}, errors={"b1": "ThrottlingException"})
    with pytest.raises(ClientError):
        compare_sides(
            parity,
            side("idp", ("", "B", "AWS::S3::Bucket", "b1")),
            side("tfidp", ("", "B", "AWS::S3::Bucket", "b2")),
            cc,
        )


def queue_pair(cfn_name, tf_name):
    return f"{Q}/{cfn_name}", f"{Q}/{tf_name}"


def test_generated_queue_names_and_the_arns_holding_them_are_normalised(parity):
    """Terraform names a queue with a generated string, CloudFormation with the
    stack name, logical id and a suffix. The queue's physical id is its URL, so
    the name inside it is what the queue's name, its ARN in an event source
    mapping, a dead-letter target, a redrive policy and an alarm dimension
    carry."""
    cfn_dlq, tf_dlq = queue_pair(
        "idp-DiscoveryDLQ-FZ25SCRDdF24", "PawaKXiSXj9pxDW15aTSgjmsH-pPpyg6XFGi2O"
    )
    cfn_q, tf_q = queue_pair(
        "idp-DiscoveryQueue-4gMvuJYkaz4F", "koOY85AklHsondRXMph7fSr2P-W7KjpyfNhMAQ"
    )

    def queue_props(name, dlq_name):
        return {
            "QueueName": name,
            "RedrivePolicy": json.dumps(
                {"deadLetterTargetArn": f"{SQS_ARN}:{dlq_name}", "maxReceiveCount": 3}
            ),
        }

    props = {}
    for dlq, q, fn in ((cfn_dlq, cfn_q, "fnc"), (tf_dlq, tf_q, "fnt")):
        dlq_name, q_name = dlq.rsplit("/", 1)[1], q.rsplit("/", 1)[1]
        props[("AWS::SQS::Queue", dlq)] = {"QueueName": dlq_name}
        props[("AWS::SQS::Queue", q)] = queue_props(q_name, dlq_name)
        props[("AWS::Lambda::EventSourceMapping", f"esm-{fn}")] = {
            "EventSourceArn": f"{SQS_ARN}:{q_name}"
        }
        props[("AWS::Lambda::Function", fn)] = {
            "DeadLetterConfig": {"TargetArn": f"{SQS_ARN}:{dlq_name}"}
        }
        props[("AWS::CloudWatch::Alarm", f"alarm-{fn}")] = {
            "Dimensions": [{"Name": "QueueName", "Value": dlq_name}]
        }
    rows = (
        ("DLQ", "AWS::SQS::Queue"),
        ("Queue", "AWS::SQS::Queue"),
        ("Mapping", "AWS::Lambda::EventSourceMapping"),
        ("Fn", "AWS::Lambda::Function"),
        ("Alarm", "AWS::CloudWatch::Alarm"),
    )
    cfn_ids = (cfn_dlq, cfn_q, "esm-fnc", "fnc", "alarm-fnc")
    tf_ids = (tf_dlq, tf_q, "esm-fnt", "fnt", "alarm-fnt")
    report = compare_sides(
        parity,
        side("idp", *[("", lid, t, i) for (lid, t), i in zip(rows, cfn_ids)]),
        side("tfidp", *[("", lid, t, i) for (lid, t), i in zip(rows, tf_ids)]),
        ReadingCloudControl(props),
    )
    assert report.compared == 5
    assert report.differences == []


def test_a_key_arn_and_its_key_id_are_the_same_key(parity):
    def bucket(key):
        return {
            "BucketEncryption": {
                "ServerSideEncryptionConfiguration": [
                    {"ServerSideEncryptionByDefault": {"KMSMasterKeyID": key}}
                ]
            }
        }

    props = {
        ("AWS::KMS::Key", KEY_ID): {"KeyId": KEY_ID},
        ("AWS::KMS::Key", TF_KEY_ID): {"KeyId": TF_KEY_ID},
        ("AWS::S3::Bucket", "bc"): bucket(KEY_ID),
        ("AWS::S3::Bucket", "bt"): bucket(
            f"arn:aws:kms:us-west-2:{ACCOUNT}:key/{TF_KEY_ID}"
        ),
    }
    report = compare_sides(
        parity,
        side(
            "idp",
            ("", "Key", "AWS::KMS::Key", KEY_ID),
            ("", "B", "AWS::S3::Bucket", "bc"),
        ),
        side(
            "tfidp",
            ("", "Key", "AWS::KMS::Key", TF_KEY_ID),
            ("", "B", "AWS::S3::Bucket", "bt"),
        ),
        ReadingCloudControl(props),
    )
    assert report.differences == []


def test_an_empty_vpc_config_is_no_vpc_but_a_real_one_still_differs(parity):
    empty = {"Ipv6AllowedForDualStack": False, "SecurityGroupIds": [], "SubnetIds": []}
    assert parity.normalise({"VpcConfig": empty, "Runtime": "x"}, []) == {
        "Runtime": "x"
    }
    real = {"SecurityGroupIds": ["sg-1"], "SubnetIds": ["subnet-1"]}
    found = parity.diff(
        parity.normalise({"VpcConfig": real}, []), parity.normalise({}, [])
    )
    assert [p for p, _ in found] == [".VpcConfig"]


def test_cloudformations_own_tags_are_dropped_in_every_shape(parity):
    """``UserPoolTags`` and an SSM parameter's ``Tags`` are maps, an identity
    pool's ``IdentityPoolTags`` a Key/Value list; all three carried
    ``aws:cloudformation:*`` tags the Terraform side does not."""
    cfn_tags = {
        "aws:cloudformation:logical-id": "UserPool",
        "aws:cloudformation:stack-name": "idp",
    }
    assert parity.normalise({"UserPoolTags": cfn_tags}, []) == {}
    assert parity.normalise({"Tags": {**cfn_tags, "team": "a"}}, []) == {
        "Tags": {"team": "a"}
    }
    listed = [{"Key": k, "Value": v} for k, v in cfn_tags.items()]
    assert parity.normalise({"IdentityPoolTags": listed}, []) == parity.normalise(
        {"IdentityPoolTags": []}, []
    )


def test_a_custom_resources_id_is_a_placeholder_though_it_is_not_compared(parity):
    """A knowledge base made by a custom resource is not compared, but its id is
    in the data source and the parameter that hold it."""
    props = {
        ("AWS::SSM::Parameter", "pc"): {"Value": "BBUMWOC77H"},
        ("AWS::SSM::Parameter", "pt"): {"Value": "YHRDPGUSYZ"},
    }
    report = compare_sides(
        parity,
        side(
            "idp",
            ("", "KnowledgeBase", "Custom::KnowledgeBase", "BBUMWOC77H"),
            ("", "Param", "AWS::SSM::Parameter", "pc"),
        ),
        side(
            "tfidp",
            ("", "KnowledgeBase", "Custom::KnowledgeBase", "YHRDPGUSYZ"),
            ("", "Param", "AWS::SSM::Parameter", "pt"),
        ),
        ReadingCloudControl(props),
    )
    assert report.differences == []
    assert report.compared == 1


POLICY_TEMPLATE = {
    "Resources": {
        "DocumentQueuePolicy": {
            "Type": "AWS::SQS::QueuePolicy",
            "Properties": {"Queues": [{"Ref": "DocumentQueue"}]},
        },
        "RolePolicy": {
            "Type": "AWS::IAM::Policy",
            "Properties": {"Roles": [{"Ref": "Role"}]},
        },
        "OtherPolicy": {
            "Type": "AWS::IAM::Policy",
            "Properties": {"Roles": [{"Ref": "Role"}, {"Ref": "OtherRole"}]},
        },
    }
}
#: The schemas (every type single-identifier) and the twin's template.
POLICY_CFN = SchemaCfn({}, {"idp": POLICY_TEMPLATE})


def _policy_sides():
    cfn_q, tf_q = queue_pair("idp-DocumentQueue-abc12345", "tfgeneratedname12345")
    props = {
        ("AWS::SQS::Queue", cfn_q): {"QueueName": "idp-DocumentQueue-abc12345"},
        ("AWS::SQS::Queue", tf_q): {"QueueName": "tfgeneratedname12345"},
        ("AWS::IAM::Role", "rc"): {"Policies": [{"PolicyName": "p"}]},
        ("AWS::IAM::Role", "rt"): {"Policies": [{"PolicyName": "p"}]},
    }
    cfn_side = side(
        "idp",
        ("", "DocumentQueue", "AWS::SQS::Queue", cfn_q),
        ("", "DocumentQueuePolicy", "AWS::SQS::QueuePolicy", "idp-DocumentQueuePolicy"),
        ("", "Role", "AWS::IAM::Role", "rc"),
        ("", "RolePolicy", "AWS::IAM::Policy", "idp-RolePolicy-1"),
    )
    tf_side = side(
        "tfidp",
        ("", "DocumentQueue", "AWS::SQS::Queue", tf_q),
        ("", "Role", "AWS::IAM::Role", "rt"),
    )

    def policy(q):
        statement = {"Effect": "Allow", "Action": "sqs:SendMessage", "Resource": q}
        return json.dumps({"Statement": [statement]})

    return cfn_side, tf_side, props, cfn_q, tf_q, policy


def test_a_per_target_policy_is_compared_through_its_target(parity):
    """Terraform writes an SQS queue policy as one resource per queue and an
    IAM policy as one per role, with no directory entry for either, so both
    were reported only in CloudFormation. They are compared through the queue's
    policy and the role's inline policies instead."""
    cfn_side, tf_side, props, cfn_q, tf_q, policy = _policy_sides()
    cfn_arn = f"{SQS_ARN}:idp-DocumentQueue-abc12345"
    tf_arn = f"{SQS_ARN}:tfgeneratedname12345"
    sqs = Sqs({cfn_q: policy(cfn_arn), tf_q: policy(tf_arn)})
    report = compare_sides(
        parity, cfn_side, tf_side, ReadingCloudControl(props), sqs=sqs, cfn=POLICY_CFN
    )
    assert report.only_cfn == []
    assert [t.split(" ")[0] for t in report.through_target] == [
        "DocumentQueuePolicy",
        "RolePolicy",
    ]
    assert report.differences == []
    assert report.ok

    # A policy Terraform did not apply is a difference on the queue.
    sqs = Sqs({cfn_q: policy(cfn_arn)})
    report = compare_sides(
        parity, cfn_side, tf_side, ReadingCloudControl(props), sqs=sqs, cfn=POLICY_CFN
    )
    assert [(who, prop) for who, prop, _ in report.differences] == [
        ("DocumentQueue", ".Policy")
    ]

    # And one Terraform wrote differently is a difference on the role, at
    # each inline policy's own path.
    props[("AWS::IAM::Role", "rt")] = {"Policies": [{"PolicyName": "other"}]}
    sqs = Sqs({cfn_q: policy(cfn_arn), tf_q: policy(tf_arn)})
    report = compare_sides(
        parity, cfn_side, tf_side, ReadingCloudControl(props), sqs=sqs, cfn=POLICY_CFN
    )
    assert [(who, prop) for who, prop, _ in report.differences] == [
        ("Role", ".Policies[PolicyName=other]"),
        ("Role", ".Policies[PolicyName=p]"),
    ]


def test_a_queue_policy_nothing_compared_is_still_one_sided(parity):
    cfn_side, tf_side, props, *_ = _policy_sides()
    report = compare_sides(
        parity, cfn_side, tf_side, ReadingCloudControl(props), cfn=POLICY_CFN
    )
    assert report.only_cfn == ["DocumentQueuePolicy"]
    # Without the template no policy can be traced to its targets.
    report = compare_sides(
        parity, cfn_side, tf_side, ReadingCloudControl(props), sqs=Sqs({})
    )
    assert report.only_cfn == ["DocumentQueuePolicy", "RolePolicy"]
    # An SQS client but no queue pair: no queue policy was read.
    no_queue = (
        [r for r in cfn_side[0] if r.cfn_type != "AWS::SQS::Queue"],
        cfn_side[1],
    )
    report = compare_sides(
        parity,
        no_queue,
        tf_side,
        ReadingCloudControl(props),
        sqs=Sqs({}),
        cfn=POLICY_CFN,
    )
    assert "DocumentQueuePolicy" in report.only_cfn
    report = compare_sides(
        parity,
        cfn_side,
        tf_side,
        ReadingCloudControl(props),
        sqs=Sqs({}, fail=True),
        cfn=POLICY_CFN,
    )
    assert report.only_cfn == ["DocumentQueuePolicy"]
    assert report.policy_unread == ["DocumentQueue"]
    assert report.unreadable == []
    # The queue's other properties are still compared.
    assert report.compared == 2


def test_each_policy_is_decided_by_its_own_targets(parity):
    """A policy on a role that was compared is compared through it; one that
    also names a role Cloud Control refused is not, though another role was."""
    cfn_side, tf_side, props, *_ = _policy_sides()
    cfn_side = (
        [
            *cfn_side[0],
            parity.Resource("", "OtherRole", "AWS::IAM::Role", "oc"),
            parity.Resource("", "OtherPolicy", "AWS::IAM::Policy", "idp-Other-1"),
        ],
        cfn_side[1],
    )
    tf_side = (
        [*tf_side[0], parity.Resource("", "OtherRole", "AWS::IAM::Role", "ot")],
        tf_side[1],
    )
    cc = ReadingCloudControl(props, errors={"oc": "ValidationException"})
    report = compare_sides(parity, cfn_side, tf_side, cc, cfn=POLICY_CFN)
    assert report.refused == ["OtherRole (AWS::IAM::Role)"]
    assert [t.split(" ")[0] for t in report.through_target] == ["RolePolicy"]
    assert report.only_cfn == ["DocumentQueuePolicy", "OtherPolicy"]


def test_a_list_difference_names_the_elements_that_differ(parity):
    """A list with no key to pair by is reported at the list's path, naming
    only the elements that differ."""
    found = parity.diff(
        {"CorsRules": [{"MaxAge": 1}, {"MaxAge": 2}]},
        {"CorsRules": [{"MaxAge": 1}, {"MaxAge": 3}]},
    )
    assert found == [
        (
            ".CorsRules",
            'only in cloudformation=[{"MaxAge": 2}] only in terraform=[{"MaxAge": 3}]',
        )
    ]


def test_an_iam_policy_with_no_compared_role_is_still_one_sided(parity):
    report = compare_sides(
        parity,
        side("idp", ("", "RolePolicy", "AWS::IAM::Policy", "idp-RolePolicy-1")),
        side("tfidp"),
        ReadingCloudControl({}),
        cfn=POLICY_CFN,
    )
    assert report.only_cfn == ["RolePolicy"]
    assert report.through_target == []


# ------------------------------------------- the v0.6.17 full-stack comparison
# The tests below are shaped on the differences a fresh pair of 0.6.17
# deployments reported (one CloudFormation, one Terraform, same parameters),
# none of which was a translator defect: each was a gap in this tool.

COMMITTED_BASELINE = json.loads((SCRIPT.parent / "parity_baseline.json").read_text())[
    "entries"
]
STREAM = f"arn:aws:dynamodb:us-west-2:{ACCOUNT}:table/{{}}/stream/{{}}"


def compare_with(parity, cfn_side, tf_side, props, baseline=(), cfn=None):
    return parity.compare(
        cfn_side,
        tf_side,
        ReadingCloudControl(props),
        Lambda(),
        list(baseline),
        log=lambda _: None,
        cfn=cfn,
    )


def pair_props(rows):
    """``{(type, cfn id): cfn props, (type, tf id): tf props}`` from
    ``(logical id, type, cfn id, tf id, cfn props, tf props)`` rows."""
    out = {}
    for _lid, rtype, cid, tid, cprops, tprops in rows:
        out[(rtype, cid)] = cprops
        out[(rtype, tid)] = tprops
    return out


def sides(rows, cfn_names=None, tf_names=None):
    cfn_side = (
        [Resource_(stack_of(lid), leaf(lid), t, c) for lid, t, c, *_ in rows],
        cfn_names or {"": "idp"},
    )
    tf_side = (
        [Resource_(stack_of(lid), leaf(lid), t, x) for lid, t, _c, x, *_ in rows],
        tf_names or {"": "tfidp"},
    )
    return cfn_side, tf_side


def stack_of(identity):
    return identity.rpartition("/")[0]


def leaf(identity):
    return identity.rpartition("/")[2]


def Resource_(*args):
    return sys.modules["_parity"].Resource(*args)


def rule(targets):
    return {"EventPattern": {"source": ["aws.states"]}, "Targets": targets}


def target(**retry):
    return {
        "Id": "TrackWorkflowCompletion",
        "Arn": f"arn:aws:lambda:us-west-2:{ACCOUNT}:function:fn",
        "RetryPolicy": {"MaximumRetryAttempts": 185, **retry},
    }


def test_list_elements_are_paired_by_key_and_reported_at_their_own_path(parity):
    """Terraform writes EventBridge's default MaximumEventAgeInSeconds (86400)
    on a target; reported at the whole ``.Targets`` list it could not be
    baselined without hiding every other target difference."""
    found = parity.diff(
        parity.normalise(rule([target()]), []),
        parity.normalise(rule([target(MaximumEventAgeInSeconds=86400)]), []),
    )
    assert found == [
        (
            ".Targets[Id=TrackWorkflowCompletion].RetryPolicy.MaximumEventAgeInSeconds",
            "only in terraform = 86400",
        )
    ]
    entry = {
        "type": "AWS::Events::Rule",
        "path": ".Targets[*].RetryPolicy.MaximumEventAgeInSeconds",
    }
    assert parity.explained_by([entry], "AWS::Events::Rule", found[0][0])
    # The entry covers that one property of any target, and nothing else.
    for other in (
        ".Targets[Id=TrackWorkflowCompletion].RetryPolicy.MaximumRetryAttempts",
        ".Targets[Id=TrackWorkflowCompletion].Arn",
        ".Targets",
    ):
        assert parity.explained_by([entry], "AWS::Events::Rule", other) is None


def test_a_real_target_difference_is_still_reported_with_the_baseline(parity):
    """The committed baseline explains the default, but not a retry count the
    Terraform side got wrong, nor a target only one side has."""
    rows = [
        (
            "WorkflowStateChangeRule",
            "AWS::Events::Rule",
            "idp-WorkflowStateChangeRule-1",
            "tfidp-WorkflowStateChangeRule-1",
            rule([target()]),
            rule(
                [
                    target(MaximumEventAgeInSeconds=86400, MaximumRetryAttempts=3),
                    {**target(), "Id": "Extra"},
                ]
            ),
        )
    ]
    report = compare_with(parity, *sides(rows), pair_props(rows), COMMITTED_BASELINE)
    assert [p for _, p, _ in report.differences] == [
        ".Targets[Id=Extra]",
        ".Targets[Id=TrackWorkflowCompletion].RetryPolicy.MaximumRetryAttempts",
    ]
    assert [p for _, p, _ in report.explained] == [
        ".Targets[Id=TrackWorkflowCompletion].RetryPolicy.MaximumEventAgeInSeconds"
    ]


DIRECTORY_POLICY = {
    "PolicyName": "terraform-resource-directory-read",
    "PolicyDocument": {
        "Statement": [
            {
                "Action": "s3:GetObject",
                "Effect": "Allow",
                "Resource": "arn:aws:s3:::tfidp-cfnbridge-1/terraform/dir.json",
            }
        ]
    },
}
DIRECTORY_URL = "s3://tfidp-cfnbridge-1/terraform/cfn-resource-directory.json"


def full_stack_rows(tf_role_policies=None, tf_env=None, tf_sub_email="a@x"):
    """One resource per baseline entry, shaped like the 0.6.17 run."""
    invite = {"EmailMessage": "Your username is {username}", "EmailSubject": "s"}
    glue_s3 = {"S3Encryptions": [{"S3EncryptionMode": "SSE-KMS", "KmsKeyArn": "k"}]}
    return [
        (
            "UserPool",
            "AWS::Cognito::UserPool",
            "us-west-2_cfn",
            "us-west-2_tf",
            {"AdminCreateUserConfig": {"InviteMessageTemplate": invite}},
            {
                "AdminCreateUserConfig": {
                    "InviteMessageTemplate": {
                        **invite,
                        "SMSMessage": (
                            "Your username is {username} and temporary "
                            "password is {####}."
                        ),
                    }
                }
            },
        ),
        (
            "DataMartRollupFunction",
            "AWS::Lambda::Function",
            "idp-DataMartRollup-1",
            "tfidp-DataMartRollup-1",
            {"Environment": {"Variables": {"LOG_LEVEL": "INFO"}}},
            {
                "Environment": {
                    "Variables": {
                        "LOG_LEVEL": "INFO",
                        "IDP_TF_RESOURCE_DIRECTORY": DIRECTORY_URL,
                        **(tf_env or {}),
                    }
                }
            },
        ),
        (
            "DataMartRollupFunctionRole",
            "AWS::IAM::Role",
            "idp-DataMartRollupRole-1",
            "tfidp-DataMartRollupRole-1",
            {"RoleName": "idp-DataMartRollupRole-1"},
            {
                "RoleName": "tfidp-DataMartRollupRole-1",
                "Policies": [DIRECTORY_POLICY, *(tf_role_policies or [])],
            },
        ),
        (
            "AdminUser",
            "AWS::Cognito::UserPoolUser",
            "us-west-2_cfn|admin",
            "us-west-2_tf|admin",
            {
                "UserAttributes": [
                    {"Name": "sub", "Value": "3801f390-e021-70f2-80ac-87dc91088607"},
                    {"Name": "email", "Value": "a@x"},
                ]
            },
            {
                "UserAttributes": [
                    {"Name": "sub", "Value": "1811f3f0-5071-7042-28a5-58a4a3e3c67f"},
                    {"Name": "email", "Value": tf_sub_email},
                ]
            },
        ),
        (
            "WorkflowStateChangeRule",
            "AWS::Events::Rule",
            "idp-WorkflowStateChangeRule-1",
            "tfidp-WorkflowStateChangeRule-1",
            rule([target()]),
            rule([target(MaximumEventAgeInSeconds=86400)]),
        ),
        (
            "DocumentSectionsCrawlerSecurityConfigurationV2",
            "AWS::Glue::SecurityConfiguration",
            "idp-document-sections-crawler-security-config-v2",
            "tfidp-document-sections-crawler-security-config-v2",
            {"EncryptionConfiguration": glue_s3},
            {
                "EncryptionConfiguration": {
                    **glue_s3,
                    "CloudWatchEncryption": {"CloudWatchEncryptionMode": "DISABLED"},
                    "JobBookmarksEncryption": {
                        "JobBookmarksEncryptionMode": "DISABLED"
                    },
                }
            },
        ),
    ]


def test_the_committed_baseline_explains_each_expected_difference(parity):
    """Every committed entry explains a difference shaped like the one it was
    written for, and none is stale."""
    rows = full_stack_rows()
    report = compare_with(parity, *sides(rows), pair_props(rows), COMMITTED_BASELINE)
    assert report.differences == []
    assert report.stale == []
    assert sorted(p for _, p, _ in report.explained) == [
        ".AdminCreateUserConfig.InviteMessageTemplate.SMSMessage",
        ".EncryptionConfiguration.CloudWatchEncryption",
        ".EncryptionConfiguration.JobBookmarksEncryption",
        ".Environment.Variables.IDP_TF_RESOURCE_DIRECTORY",
        ".Policies[PolicyName=terraform-resource-directory-read]",
        ".Targets[Id=TrackWorkflowCompletion].RetryPolicy.MaximumEventAgeInSeconds",
        ".UserAttributes[Name=sub].Value",
    ]
    assert report.ok


def test_the_committed_baseline_hides_no_neighbouring_difference(parity):
    """A second Terraform-only inline policy, another Terraform-only variable
    and a different email address are each still a finding."""
    rows = full_stack_rows(
        tf_role_policies=[{"PolicyName": "extra", "PolicyDocument": {}}],
        tf_env={"IDP_OTHER": "x"},
        tf_sub_email="b@x",
    )
    report = compare_with(parity, *sides(rows), pair_props(rows), COMMITTED_BASELINE)
    assert sorted((who, p) for who, p, _ in report.differences) == [
        ("AdminUser", ".UserAttributes[Name=email].Value"),
        ("DataMartRollupFunction", ".Environment.Variables.IDP_OTHER"),
        ("DataMartRollupFunctionRole", ".Policies[PolicyName=extra]"),
    ]


def test_a_map_of_empty_strings_is_no_map(parity):
    """The REST API's OPTIONS method has ``ResponseTemplates: {application/json:
    ""}``; the translator drops the empty template and so the map."""

    def method(templates=None):
        response = {"StatusCode": "200"}
        if templates is not None:
            response["ResponseTemplates"] = templates
        return {"Integration": {"Type": "MOCK", "IntegrationResponses": [response]}}

    same = parity.diff(
        parity.normalise(method({"application/json": ""}), []),
        parity.normalise(method(), []),
    )
    assert same == []
    # A template with content is still a difference, at its response's path.
    found = parity.diff(
        parity.normalise(method({"application/json": "{}"}), []),
        parity.normalise(method(), []),
    )
    assert [p for p, _ in found] == [
        ".Integration.IntegrationResponses[StatusCode=200].ResponseTemplates"
    ]


def test_a_stack_arn_ends_in_one_placeholder_on_both_sides(parity):
    """CloudFormation's stack ARN ends in the stack id, the Terraform side's in
    ``terraform`` (the StackId the bridge sends); a grant on a different
    stack is still a difference."""
    cfn_arn = f"{ARN}/idp/aee9b820-f5be-11f1-ba7c-06dc508105f1"

    def role(resource):
        statement = {
            "Action": "cloudformation:DescribeStacks",
            "Effect": "Allow",
            "Resource": resource,
        }
        return {
            "Policies": [
                {
                    "PolicyName": "Policy0",
                    "PolicyDocument": json.dumps({"Statement": [statement]}),
                }
            ]
        }

    subs = parity.Substitutions([("idp", "<STACK>"), ("tfidp", "<STACK>")])
    assert (
        parity.diff(
            parity.normalise(role(cfn_arn), subs),
            parity.normalise(role(f"{ARN}/tfidp/terraform"), subs),
        )
        == []
    )
    found = parity.diff(
        parity.normalise(role(cfn_arn), subs),
        parity.normalise(role(f"{ARN}/other/terraform"), subs),
    )
    assert [p for p, _ in found] == [
        ".Policies[PolicyName=Policy0].PolicyDocument.Statement"
    ]


CFN_DOMAIN, TF_DOMAIN = "d3g6qcbortvppt.cloudfront.net", "d1dybkk00doti6.cloudfront.net"
CFN_URL = "https://x4uipafy7rkhemnxt42mcjj3ki0eiisj.lambda-url.us-west-2.on.aws/"
TF_URL = "https://2ozz5uk7onedg6fefoqo2kanyy0oohaz.lambda-url.us-west-2.on.aws/"
BDA = f"arn:aws:bedrock:us-west-2:{ACCOUNT}:data-automation-project/{{}}"
GENERATED_SCHEMAS = {
    "AWS::CloudFront::Distribution": ["Id", "DomainName"],
    "AWS::Lambda::Url": ["FunctionArn", "FunctionUrl"],
    "AWS::DynamoDB::Table": ["Arn", "StreamArn"],
    "AWS::ApiGateway::RestApi": ["RestApiId", "RootResourceId"],
}
GENERATED_TEMPLATE = {
    "Resources": {
        "OCRFunction": {
            "Type": "AWS::Lambda::Function",
            "Properties": {
                "Environment": {
                    "Variables": {
                        "BDA_OCR_PROJECT_ARN": {
                            "Fn::If": [
                                "ShouldCreateBDAOCRProject",
                                {"Fn::GetAtt": ["BDAOCRProject", "ProjectArn"]},
                                "",
                            ]
                        }
                    }
                }
            },
        }
    }
}


def generated_rows(tf_origin=None, tf_region="us-west-2"):
    """Each generated attribute of the 0.6.17 run, on its own resource and
    where another resource holds it."""

    def per_side(domain, url, stream, root, bda, origin):
        site = f"https://{domain}"
        return {
            "dist": {"DomainName": domain, "DistributionConfig": {"Enabled": True}},
            "url": {"FunctionUrl": url, "AuthType": "AWS_IAM"},
            "bucket": {
                "CorsConfiguration": {
                    "CorsRules": [
                        {
                            "AllowedMethods": ["GET", "PUT"],
                            "AllowedOrigins": ["http://localhost:3000", origin or site],
                        }
                    ]
                }
            },
            "codebuild": {
                "Environment": {
                    "EnvironmentVariables": [
                        {"Name": "VITE_CLOUDFRONT_DOMAIN", "Value": f"{site}/"},
                        {"Name": "VITE_STREAM_URL", "Value": url},
                        {"Name": "VITE_REGION", "Value": "us-west-2"},
                    ]
                }
            },
            "pool": {
                "AdminCreateUserConfig": {
                    "InviteMessageTemplate": {
                        "EmailMessage": f"log in here:\n<p>     {site}/\n<p>Thanks"
                    }
                }
            },
            "client": {"CallbackURLs": [site, f"{site}/"]},
            "table": {"StreamArn": stream, "TableName": "x"},
            "mapping": {"EventSourceArn": stream, "BatchSize": 10},
            "api": {"RootResourceId": root, "Name": "api"},
            "resource": {"ParentId": root, "PathPart": "op"},
            "fn": {"Environment": {"Variables": {"BDA_OCR_PROJECT_ARN": bda}}},
        }

    cfn = per_side(
        CFN_DOMAIN,
        CFN_URL,
        STREAM.format("idp-UsersTable-1", "2026-12-11T23:58:59.748"),
        "wu8bhnsak1",
        BDA.format("8467e35533b0"),
        None,
    )
    tf = per_side(
        TF_DOMAIN,
        TF_URL,
        STREAM.format("tfidp-UsersTable-1", "2026-12-12T01:39:12.428"),
        "r0zl9dof41",
        BDA.format("eab639b90333"),
        tf_origin,
    )
    tf["codebuild"]["Environment"]["EnvironmentVariables"][2]["Value"] = tf_region
    layout = [
        ("CloudFrontDistribution", "AWS::CloudFront::Distribution", "dist"),
        ("ChatStreamProcessorUrl", "AWS::Lambda::Url", "url"),
        ("InputBucket", "AWS::S3::Bucket", "bucket"),
        ("UICodeBuildProject", "AWS::CodeBuild::Project", "codebuild"),
        ("UserPool", "AWS::Cognito::UserPool", "pool"),
        ("UserPoolClient", "AWS::Cognito::UserPoolClient", "client"),
        ("UsersTable", "AWS::DynamoDB::Table", "table"),
        (
            "UserSyncFunctionDynamoDBStream",
            "AWS::Lambda::EventSourceMapping",
            "mapping",
        ),
        ("HttpApi", "AWS::ApiGateway::RestApi", "api"),
        ("HttpApiOpResource", "AWS::ApiGateway::Resource", "resource"),
        ("OCRFunction", "AWS::Lambda::Function", "fn"),
    ]
    rows = [
        (lid, rtype, f"idp-{lid}-c1", f"tfidp-{lid}-t1", cfn[k], tf[k])
        for lid, rtype, k in layout
    ]
    rows.append(
        (
            "BDAOCRProject",
            "Custom::BDAOCRProject",
            "bda-ocr-project:idp",
            "bda-ocr-project:tfidp",
            {},
            {},
        )
    )
    return rows


def test_generated_attributes_of_paired_resources_are_placeholders(parity):
    """A read-only property in the type's schema is generated by the service,
    so it differs on every pair, and so does every value holding it: a CORS
    origin, a CodeBuild variable, an invitation email, callback URLs, an event
    source mapping, a child resource's parent. A custom resource's attribute
    is recognised where the template takes it with GetAtt."""
    rows = generated_rows()
    cfn = SchemaCfn({}, {"idp": GENERATED_TEMPLATE}, read_only=GENERATED_SCHEMAS)
    report = compare_with(parity, *sides(rows), pair_props(rows), cfn=cfn)
    assert report.differences == []
    assert report.compared == 11
    assert report.ok


def test_a_writable_difference_beside_a_generated_attribute_is_reported(parity):
    """An origin that is not the deployment's own domain, and a CodeBuild
    variable that is configuration rather than a generated value, are still
    findings."""
    rows = generated_rows(tf_origin="https://elsewhere.example.com", tf_region="x")
    cfn = SchemaCfn({}, {"idp": GENERATED_TEMPLATE}, read_only=GENERATED_SCHEMAS)
    report = compare_with(parity, *sides(rows), pair_props(rows), cfn=cfn)
    assert sorted((who, p) for who, p, _ in report.differences) == [
        ("InputBucket", ".CorsConfiguration.CorsRules"),
        (
            "UICodeBuildProject",
            ".Environment.EnvironmentVariables[Name=VITE_REGION].Value",
        ),
    ]


NESTED_CFN_NAMES = {
    "": "idp",
    "PATTERNSTACK": "idp-PATTERNSTACK-1AB2C3",
    "FeaturePlatformStack": "idp-FeaturePlatformStack-9ZY8XW",
    "DOCUMENTKB": "idp-DOCUMENTKB-1E2UQ7M8CIBLN",
}
NESTED_TF_NAMES = {
    "": "tfidp",
    "PATTERNSTACK": "tfidp-PATTERNSTACK",
    "FeaturePlatformStack": "tfidp-FeaturePlatformStack",
    "DOCUMENTKB": "tfidp-DOCUMENTKB",
}
S3V = f"arn:aws:s3vectors:us-west-2:{ACCOUNT}:bucket/{{}}-s3-vectors"
DDB = f"arn:aws:dynamodb:us-west-2:{ACCOUNT}:table/{{}}-FeaturePlatformStack-*"


def nested_rows(tf_grant_stack="tfidp"):
    def role(resource):
        return {
            "Policies": [
                {
                    "PolicyName": "Policy9",
                    "PolicyDocument": {
                        "Statement": [{"Effect": "Allow", "Resource": resource}]
                    },
                }
            ]
        }

    def alarm(stack):
        return {"AlarmDescription": f"list on the /{stack}-PATTERNSTACK prefix"}

    return [
        (
            "AgentChatProcessorFunctionRole",
            "AWS::IAM::Role",
            "rc1",
            "rt1",
            role(DDB.format("idp")),
            role(DDB.format(tf_grant_stack)),
        ),
        (
            "AssessmentConfidenceUnavailableAlarm",
            "AWS::CloudWatch::Alarm",
            "ac1",
            "at1",
            alarm("idp"),
            alarm("tfidp"),
        ),
        (
            "DOCUMENTKB/KnowledgeBaseServiceRole",
            "AWS::IAM::Role",
            "kc1",
            "kt1",
            role(S3V.format("idp-documentkb-1e2uq7m8cibln")),
            role(S3V.format("tfidp-documentkb")),
        ),
    ]


def test_nested_stack_names_read_the_same_on_both_sides(parity):
    """CloudFormation's nested names carry a random suffix and Terraform's do
    not, so a value the template builds from ``${AWS::StackName}-<logical id>``
    matched the Terraform nested name and not the CloudFormation one; and an S3
    vector bucket's name is the nested stack's name lowercased."""
    rows = nested_rows()
    report = compare_with(
        parity,
        *sides(rows, NESTED_CFN_NAMES, NESTED_TF_NAMES),
        pair_props(rows),
    )
    assert report.differences == []
    # A grant on another stack's tables is still a finding.
    rows = nested_rows(tf_grant_stack="other")
    report = compare_with(
        parity,
        *sides(rows, NESTED_CFN_NAMES, NESTED_TF_NAMES),
        pair_props(rows),
    )
    assert [(who, p) for who, p, _ in report.differences] == [
        (
            "AgentChatProcessorFunctionRole",
            ".Policies[PolicyName=Policy9].PolicyDocument.Statement",
        )
    ]


def test_a_wait_condition_handle_is_not_compared(parity):
    """Its physical id is a presigned URL Cloud Control refuses, and it holds
    no configuration; it was listed as refused, which failed the run."""
    url = "https://cloudformation-waitcondition-us-west-2.s3.amazonaws.com/x"
    rows = [
        (
            "ExternalIdentityProviderReady",
            "AWS::CloudFormation::WaitConditionHandle",
            f"{url}?sig=1",
            f"{url}?sig=2",
            {},
            {},
        )
    ]
    report = parity.compare(
        *sides(rows), ReadingCloudControl({}), Lambda(), [], log=lambda _: None
    )
    assert report.refused == []
    assert report.compared == 0
    assert report.ok


def test_a_failed_template_read_leaves_custom_attributes_as_differences(parity):
    """The template is read for a custom resource's attributes only in a stack
    that holds one; a read that fails there does not stop the run, and the
    values holding the attribute are reported rather than hidden."""

    class Denied(SchemaCfn):
        def get_template(self, StackName, TemplateStage):
            raise ClientError("AccessDenied")

    rows = generated_rows()
    cfn = Denied({}, {}, read_only=GENERATED_SCHEMAS)
    lines = []
    report = parity.compare(
        *sides(rows),
        ReadingCloudControl(pair_props(rows)),
        Lambda(),
        [],
        log=lines.append,
        cfn=cfn,
    )
    assert [(who, p) for who, p, _ in report.differences] == [
        ("OCRFunction", ".Environment.Variables.BDA_OCR_PROJECT_ARN")
    ]
    assert any("template of the main stack not read" in line for line in lines)
    # A stack with no custom resource on both sides has its template not read.
    asked = []

    class Counting(SchemaCfn):
        def get_template(self, StackName, TemplateStage):
            asked.append(StackName)
            return super().get_template(StackName, TemplateStage)

    no_custom = [r for r in rows if not r[1].startswith("Custom::")]
    compare_with(
        parity,
        *sides(no_custom),
        pair_props(no_custom),
        cfn=Counting({}, {"idp": {}}, read_only=GENERATED_SCHEMAS),
    )
    assert asked == []


def test_a_map_of_nulls_is_no_map(parity):
    """Cloud Control reads CloudFormation's OPTIONS method back with
    ``ResponseTemplates: {"application/json": null}`` where the template wrote
    ``""`` (the 0.6.18 full-stack run); the translator drops the map."""

    def method(templates=None):
        response = {"StatusCode": "200"}
        if templates is not None:
            response["ResponseTemplates"] = templates
        return {"Integration": {"Type": "MOCK", "IntegrationResponses": [response]}}

    assert (
        parity.diff(
            parity.normalise(method({"application/json": None}), []),
            parity.normalise(method(), []),
        )
        == []
    )
    # A map holding one real template beside a null is still a map.
    found = parity.diff(
        parity.normalise(method({"application/json": None, "text/plain": "x"}), []),
        parity.normalise(method(), []),
    )
    assert [p for p, _ in found] == [
        ".Integration.IntegrationResponses[StatusCode=200].ResponseTemplates"
    ]


KEY_CHOICE = {
    "Fn::If": [
        "UseSuppliedKmsKey",
        {"Fn::GetAtt": ["CustomerManagedKmsKeyCheck", "KeyArn"]},
        {"Ref": "CustomerManagedEncryptionKey"},
    ]
}
KEY_TEMPLATE = {
    "Conditions": {
        "UseSuppliedKmsKey": {
            "Fn::Not": [{"Fn::Equals": [{"Ref": "CustomerManagedKmsKeyArn"}, ""]}]
        }
    },
    "Resources": {
        "McpCallerSigningSecret": {
            "Type": "AWS::SecretsManager::Secret",
            "Properties": {"KmsKeyId": KEY_CHOICE},
        },
        **{
            name: {
                "Type": "AWS::S3::Bucket",
                "Properties": {
                    "BucketEncryption": {
                        "ServerSideEncryptionConfiguration": [
                            {
                                "ServerSideEncryptionByDefault": {
                                    "SSEAlgorithm": "aws:kms",
                                    "KMSMasterKeyID": KEY_CHOICE,
                                }
                            }
                        ]
                    }
                },
            }
            for name in ("InputBucket", "OutputBucket")
        },
    },
}
SUPPLIED_KEY_ARN = (
    f"arn:aws:kms:us-west-2:{ACCOUNT}:key/9999aaaa-8888-bbbb-7777-cccc6666dddd"
)


class KeyCfn(SchemaCfn):
    """The template above, and the main stack's parameters as DescribeStacks
    reports them (``None``: DescribeStacks fails)."""

    def __init__(self, supplied="", parameters=True):
        super().__init__({}, {"idp": KEY_TEMPLATE})
        self.supplied, self.parameters = supplied, parameters

    def describe_stacks(self, StackName):
        if not self.parameters:
            raise ClientError("AccessDenied")
        assert StackName == "idp"
        return {
            "Stacks": [
                {
                    "StackName": "idp",
                    "StackId": f"{ARN}/idp/aee9b820-f5be-11f1-ba7c-06dc508105f1",
                    "Parameters": [
                        {
                            "ParameterKey": "CustomerManagedKmsKeyArn",
                            "ParameterValue": self.supplied,
                        }
                    ],
                }
            ]
        }


def key_rows(cfn_key=KEY_ID, tf_key=f"arn:aws:kms:us-west-2:{ACCOUNT}:key/{TF_KEY_ID}"):
    """The 0.6.18 run's shape: CloudFormation's ``!Ref`` of the stack's key
    stores its key id, the Terraform side stores the key ARN, in a secret's
    ``KmsKeyId`` and in every bucket's default encryption."""

    def bucket(key):
        default = {"SSEAlgorithm": "aws:kms"}
        if key is None:
            default = {"SSEAlgorithm": "AES256"}
        else:
            default["KMSMasterKeyID"] = key
        return {
            "BucketEncryption": {
                "ServerSideEncryptionConfiguration": [
                    {
                        "BlockedEncryptionTypes": {"EncryptionType": ["SSE-C"]},
                        "BucketKeyEnabled": False,
                        "ServerSideEncryptionByDefault": default,
                    }
                ]
            }
        }

    tf_secret_key = f"arn:aws:kms:us-west-2:{ACCOUNT}:key/{TF_KEY_ID}"
    return [
        (
            "CustomerManagedEncryptionKey",
            "AWS::KMS::Key",
            KEY_ID,
            TF_KEY_ID,
            {"KeyId": KEY_ID},
            {"KeyId": TF_KEY_ID},
        ),
        (
            "CustomerManagedKmsKeyCheck",
            "Custom::CustomerManagedKmsKeyCheck",
            "kms-key-check-idp",
            "kms-key-check-tfidp",
            {},
            {},
        ),
        (
            "McpCallerSigningSecret",
            "AWS::SecretsManager::Secret",
            f"arn:aws:secretsmanager:us-west-2:{ACCOUNT}:secret:idp-signing-AbCdEf",
            f"arn:aws:secretsmanager:us-west-2:{ACCOUNT}:secret:tfidp-signing-GhIjKl",
            {"KmsKeyId": KEY_ID},
            {"KmsKeyId": tf_secret_key},
        ),
        (
            "InputBucket",
            "AWS::S3::Bucket",
            "idp-in",
            "tfidp-in",
            bucket(cfn_key),
            bucket(tf_key),
        ),
        (
            "OutputBucket",
            "AWS::S3::Bucket",
            "idp-out",
            "tfidp-out",
            bucket(cfn_key),
            bucket(tf_key),
        ),
    ]


@pytest.mark.parametrize(
    "parameters", [True, False], ids=["condition-read", "condition-unknown"]
)
def test_the_stacks_own_key_reads_the_same_whichever_spelling_each_side_holds(
    parity, parameters
):
    """The 0.6.18 full-stack run reported every bucket's default encryption:
    the secret's ``KmsKeyId`` sits under ``!If [UseSuppliedKmsKey, !GetAtt
    CustomerManagedKmsKeyCheck.KeyArn, !Ref CustomerManagedEncryptionKey]``,
    and the GetAtt branch was taken as authoritative although the stack took
    the other one, so the Terraform key ARN was named after the custom
    resource's attribute while CloudFormation's key id kept the key's own
    placeholder. Whether the condition is read from the parameters or cannot
    be, the default configuration compares equal."""
    rows = key_rows()
    report = compare_with(
        parity, *sides(rows), pair_props(rows), cfn=KeyCfn(parameters=parameters)
    )
    assert report.differences == []
    assert report.compared == 4


def test_a_supplied_key_reads_the_same_on_both_sides(parity):
    rows = key_rows(cfn_key=SUPPLIED_KEY_ARN, tf_key=SUPPLIED_KEY_ARN)
    for row in rows:
        if row[0] == "McpCallerSigningSecret":
            row[4]["KmsKeyId"] = row[5]["KmsKeyId"] = SUPPLIED_KEY_ARN
    report = compare_with(
        parity, *sides(rows), pair_props(rows), cfn=KeyCfn(supplied=SUPPLIED_KEY_ARN)
    )
    assert report.differences == []


@pytest.mark.parametrize(
    "tf_key",
    [SUPPLIED_KEY_ARN, None],
    ids=["another-key", "sse-s3"],
)
@pytest.mark.parametrize(
    "parameters", [True, False], ids=["condition-read", "condition-unknown"]
)
def test_a_real_encryption_difference_is_still_reported(parity, tf_key, parameters):
    """A bucket encrypted with a different key, or with SSE-S3 rather than
    KMS, on the Terraform side is a finding at its own path."""
    rows = key_rows()
    rows[-1] = rows[-1][:5] + (key_rows(tf_key=tf_key)[-1][5],)
    report = compare_with(
        parity, *sides(rows), pair_props(rows), cfn=KeyCfn(parameters=parameters)
    )
    assert [(who, p) for who, p, _ in report.differences] == [
        ("OutputBucket", ".BucketEncryption.ServerSideEncryptionConfiguration")
    ]


def test_an_if_branch_counts_only_when_the_deployment_took_it(parity):
    attr = ("CustomerManagedKmsKeyCheck", "KeyArn")
    assert parity._custom_attribute(KEY_CHOICE, {"UseSuppliedKmsKey": True}) == attr
    assert parity._custom_attribute(KEY_CHOICE, {"UseSuppliedKmsKey": False}) is None
    # Unknown, beside a reference to another resource: not the attribute.
    assert parity._custom_attribute(KEY_CHOICE, {}) is None
    # Unknown, beside a literal (identical on both sides): the attribute.
    literal = {"Fn::If": ["C", "", {"Fn::GetAtt": ["P", "ProjectArn"]}]}
    assert parity._custom_attribute(literal, {}) == ("P", "ProjectArn")
    assert parity._custom_attribute(literal, {"C": True}) is None


def test_conditions_are_evaluated_from_the_parameters(parity):
    section = {
        "Supplied": {"Fn::Not": [{"Fn::Equals": [{"Ref": "Key"}, ""]}]},
        "East": {"Fn::Equals": [{"Ref": "AWS::Region"}, "us-east-1"]},
        "Both": {"Fn::And": [{"Condition": "Supplied"}, {"Condition": "East"}]},
        "Either": {"Fn::Or": [{"Condition": "Supplied"}, {"Condition": "Masked"}]},
        "Masked": {"Fn::Equals": [{"Ref": "Secret"}, "x"]},
        "Loop": {"Condition": "Loop"},
    }
    params = {"Key": "", "AWS::Region": "us-west-2"}
    assert parity.resolve_conditions(section, params) == {
        "Supplied": False,
        "East": False,
        "Both": False,
    }
    params = {"Key": "arn", "AWS::Region": "us-east-1"}
    assert parity.resolve_conditions(section, params) == {
        "Supplied": True,
        "East": True,
        "Both": True,
        "Either": True,
    }


def test_a_key_arn_is_its_key_id_before_any_name_is_replaced(parity):
    """A key ARN that some other substitution names must still read as the
    key it is."""
    arn = f"arn:aws:kms:us-west-2:{ACCOUNT}:key/{TF_KEY_ID}"
    subs = parity.Substitutions(
        [(KEY_ID, "<Key>"), (TF_KEY_ID, "<Key>"), (arn, "<Other.KeyArn>")]
    )
    assert parity.normalise(arn, subs) == parity.normalise(KEY_ID, subs) == "<Key>"


def test_a_paired_physical_id_is_never_renamed_as_an_attribute(parity):
    """Even when the condition says the GetAtt branch was taken (the Terraform
    side's parameters may differ), a value that is a paired resource's own id,
    or the ARN of a key whose id is one, keeps that resource's name."""
    arn = f"arn:aws:kms:us-west-2:{ACCOUNT}:key/{TF_KEY_ID}"
    found = parity.custom_attribute_values(
        {"KmsKeyId": KEY_CHOICE},
        {"KmsKeyId": KEY_ID},
        {"KmsKeyId": arn},
        lambda _lid: "CustomerManagedKmsKeyCheck",
        {"UseSuppliedKmsKey": True},
        {KEY_ID, TF_KEY_ID},
    )
    assert found == []
    other = f"arn:aws:kms:us-west-2:{ACCOUNT}:key/{SUPPLIED_KEY_ARN[-36:]}"
    found = parity.custom_attribute_values(
        {"KmsKeyId": KEY_CHOICE},
        {"KmsKeyId": SUPPLIED_KEY_ARN},
        {"KmsKeyId": other.replace("9999", "8888")},
        lambda _lid: "CustomerManagedKmsKeyCheck",
        {"UseSuppliedKmsKey": True},
        {KEY_ID, TF_KEY_ID},
    )
    assert [tag for *_, tag in found] == ["<CustomerManagedKmsKeyCheck.KeyArn>"]


# --------------------------------------------- same configuration, other shape


def _client_rows(tf_refresh=720, tf_unit="hours"):
    cfn = {
        "ClientName": "c",
        "AccessTokenValidity": 1,
        "IdTokenValidity": 1,
        "RefreshTokenValidity": 30,
        "TokenValidityUnits": {},
    }
    tf = {
        "ClientName": "c",
        "AccessTokenValidity": 1,
        "IdTokenValidity": 1,
        "RefreshTokenValidity": tf_refresh,
        "TokenValidityUnits": {
            "AccessToken": "hours",
            "IdToken": "hours",
            "RefreshToken": tf_unit,
        },
    }
    return [
        (
            "UserPoolClient",
            "AWS::Cognito::UserPoolClient",
            "client-cfn",
            "client-tf",
            cfn,
            tf,
        )
    ]


def test_a_clients_token_lifetimes_are_compared_not_their_units(parity):
    """Measured on the full-stack run: CloudFormation's client holds 30 (days) and
    no units, the module's 720 hours with every unit named (the translator's
    UserPoolClientMapper), the same lifetimes."""
    rows = _client_rows()
    report = compare_with(parity, *sides(rows), pair_props(rows), [])
    assert report.differences == [] and report.ok


@pytest.mark.parametrize(
    "refresh, unit", [(30, "hours"), (720, "minutes"), (31, "days")]
)
def test_a_client_whose_lifetime_differs_is_still_a_difference(parity, refresh, unit):
    rows = _client_rows(tf_refresh=refresh, tf_unit=unit)
    report = compare_with(parity, *sides(rows), pair_props(rows), [])
    assert [p for _, p, _ in report.differences] == [
        ".TokenLifetimeMinutes.RefreshToken"
    ]


def test_a_clients_unset_validity_is_cognitos_default():
    spec = importlib.util.spec_from_file_location("_parity_defaults", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    assert module.token_lifetimes({})["TokenLifetimeMinutes"] == {
        "AccessToken": 60,
        "IdToken": 60,
        "RefreshToken": 43200,
    }


# ------------------------------------------ one-sided because of the translation


def test_the_translations_one_sided_resources_are_its_own_tables(parity):
    """Read from the translator's source, so the tool cannot drift from it."""
    from idp_tf import expand, oauth_urls

    found = parity.one_sided_by_translation()
    assert set(expand.CLOUDFORMATION_UPDATE_RESOURCES) <= found["cfn"]
    assert found["cfn"] - set(expand.CLOUDFORMATION_UPDATE_RESOURCES) == {
        "UpgradeNeutraliserFunctionRole"
    }
    assert found["terraform"] == set(oauth_urls.POST_DEPLOY_RESOURCES)


def _one_sided_rows():
    return [
        (
            "Bucket",
            "AWS::S3::Bucket",
            "idp-bucket-1",
            "tfidp-bucket-1",
            {"BucketName": "idp-bucket-1"},
            {"BucketName": "tfidp-bucket-1"},
        )
    ]


def test_a_resource_the_translation_drops_or_adds_is_listed_not_failed(parity):
    rows = _one_sided_rows()
    cfn_side, tf_side = sides(rows)
    cfn_side[0].append(
        parity.Resource("", "UpgradeNeutraliserFunctionRole", "AWS::IAM::Role", "r1")
    )
    tf_side[0].append(
        parity.Resource(
            "", "WebUIClientOAuthUrlsFunction", "AWS::Lambda::Function", "f1"
        )
    )
    report = compare_with(parity, cfn_side, tf_side, pair_props(rows), [])
    assert report.only_cfn == [] and report.only_tf == []
    assert report.by_translation == [
        "UpgradeNeutraliserFunctionRole (only in CloudFormation)",
        "WebUIClientOAuthUrlsFunction (only in Terraform)",
    ]
    assert report.ok


def test_any_other_one_sided_resource_still_fails(parity):
    rows = _one_sided_rows()
    cfn_side, tf_side = sides(rows)
    # On the wrong side, in a nested stack, or not the translation's at all.
    cfn_side[0].append(
        parity.Resource(
            "", "WebUIClientOAuthUrlsFunction", "AWS::Lambda::Function", "f"
        )
    )
    tf_side[0].append(
        parity.Resource(
            "PATTERNSTACK", "UpgradeNeutraliserFunction", "AWS::Lambda::Function", "g"
        )
    )
    tf_side[0].append(parity.Resource("", "OtherRole", "AWS::IAM::Role", "o"))
    report = compare_with(parity, cfn_side, tf_side, pair_props(rows), [])
    assert report.only_cfn == ["WebUIClientOAuthUrlsFunction"]
    assert report.only_tf == ["OtherRole", "PATTERNSTACK/UpgradeNeutraliserFunction"]
    assert report.by_translation == []
    assert not report.ok
