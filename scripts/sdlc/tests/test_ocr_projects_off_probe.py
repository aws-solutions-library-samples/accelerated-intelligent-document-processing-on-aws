# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The 'OCR projects off' deployment-variant probe (issue #2575).

It deploys with both OCR project switches off and must fail when either project
was created anyway, when the OCR function still names one, or when a Pipeline mode
document does not process; and pass only when none of those holds.
"""

from unittest.mock import MagicMock

import pytest

PATTERN = "stack-PATTERNSTACK-ABC"


def _not_found(logical_id):
    from botocore.exceptions import ClientError

    return ClientError(
        {
            "Error": {
                "Code": "ValidationError",
                "Message": f"Resource {logical_id} does not exist for stack",
            }
        },
        "DescribeStackResource",
    )


def _clients(pattern_resources, env, with_pattern=True):
    cfn = MagicMock()

    def describe(StackName, LogicalResourceId):
        if StackName == "stack":
            if LogicalResourceId == "PATTERNSTACK" and with_pattern:
                return {"StackResourceDetail": {"PhysicalResourceId": PATTERN}}
            raise _not_found(LogicalResourceId)
        if LogicalResourceId in pattern_resources:
            return {
                "StackResourceDetail": {"PhysicalResourceId": f"{LogicalResourceId}-id"}
            }
        raise _not_found(LogicalResourceId)

    cfn.describe_stack_resource.side_effect = describe
    lam = MagicMock()
    lam.get_function_configuration.return_value = {"Environment": {"Variables": env}}
    return lambda service, **_: {"cloudformation": cfn, "lambda": lam}[service]


@pytest.fixture
def probe(cbd, monkeypatch):
    calls = []

    def step3(stack_name):
        calls.append(stack_name)
        return {"success": True}

    monkeypatch.setattr(cbd, "test_step3_default_config", step3)
    return cbd, calls


@pytest.mark.unit
def test_the_probe_is_registered_with_both_switches_off(cbd):
    row = next(p for p in cbd.PROBE_VARIANTS if p.stack_suffix == "noocrproj")
    assert row.deploy_params == {
        "EnableBDAOCRProject": "false",
        "EnableTextractInsightsOCRProject": "false",
    }
    assert row.validate_fn is cbd.validate_ocr_projects_disabled


@pytest.mark.unit
def test_a_stack_with_neither_project_that_processes_passes(probe, monkeypatch):
    cbd, calls = probe
    env = {"BDA_OCR_PROJECT_ARN": "", "TEXTRACT_INSIGHTS_OCR_PROJECT_ARN": ""}
    monkeypatch.setattr(cbd.boto3, "client", _clients(["OCRFunction"], env))
    assert cbd.validate_ocr_projects_disabled("stack") == {"success": True}
    assert calls == ["stack"]


@pytest.mark.unit
@pytest.mark.parametrize("left_in", ["BDAOCRProjectG2", "TextractInsightsOCRProjectG2"])
def test_a_project_created_anyway_fails(probe, monkeypatch, left_in):
    cbd, calls = probe
    monkeypatch.setattr(cbd.boto3, "client", _clients(["OCRFunction", left_in], {}))
    result = cbd.validate_ocr_projects_disabled("stack")
    assert result["success"] is False and left_in in result["error"]
    assert calls == []


@pytest.mark.unit
def test_an_ocr_function_that_still_names_a_project_fails(probe, monkeypatch):
    cbd, _ = probe
    env = {
        "BDA_OCR_PROJECT_ARN": "arn:project",
        "TEXTRACT_INSIGHTS_OCR_PROJECT_ARN": "",
    }
    monkeypatch.setattr(cbd.boto3, "client", _clients(["OCRFunction"], env))
    result = cbd.validate_ocr_projects_disabled("stack")
    assert result["success"] is False and "BDA_OCR_PROJECT_ARN" in result["error"]


@pytest.mark.unit
def test_a_document_that_does_not_process_fails(probe, monkeypatch):
    cbd, _ = probe
    monkeypatch.setattr(cbd.boto3, "client", _clients(["OCRFunction"], {}))
    monkeypatch.setattr(
        cbd, "test_step3_default_config", lambda s: {"success": False, "error": "x"}
    )
    result = cbd.validate_ocr_projects_disabled("stack")
    assert result["success"] is False and "Pipeline mode" in result["error"]


@pytest.mark.unit
def test_a_stack_without_its_pattern_stack_or_ocr_function_fails(cbd, monkeypatch):
    monkeypatch.setattr(cbd.boto3, "client", _clients([], {}, with_pattern=False))
    assert "PATTERNSTACK" in cbd.validate_ocr_projects_disabled("stack")["error"]
    monkeypatch.setattr(cbd.boto3, "client", _clients([], {}))
    assert "OCRFunction" in cbd.validate_ocr_projects_disabled("stack")["error"]


@pytest.mark.unit
def test_a_lookup_error_other_than_not_found_is_raised(cbd):
    from botocore.exceptions import ClientError

    cfn = MagicMock()
    cfn.describe_stack_resource.side_effect = ClientError(
        {"Error": {"Code": "Throttling", "Message": "slow down"}},
        "DescribeStackResource",
    )
    with pytest.raises(ClientError):
        cbd._stack_resource_id(cfn, "stack", "PATTERNSTACK")
