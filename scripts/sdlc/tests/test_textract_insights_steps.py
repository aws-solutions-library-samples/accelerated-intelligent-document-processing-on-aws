# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The integration steps for Amazon Textract Insights (steps 18 and 19).

What is pinned here is the logic that decides what those steps report: they
skip only where the service itself refuses (a Region or account it does not
serve), they test the setting they name, and a document that ran on another
service fails rather than passing.
"""

import os
from unittest.mock import MagicMock

import pytest
import yaml
from botocore.exceptions import ClientError, EndpointConnectionError


def _denied(message):
    return ClientError(
        {"Error": {"Code": "AccessDeniedException", "Message": message}},
        "ListBlueprints",
    )


@pytest.mark.unit
class TestTheAvailabilityProbe:
    def test_a_region_that_answers_is_available(self, cbd):
        client = MagicMock()
        client.list_blueprints.return_value = {"Blueprints": []}
        assert cbd.textract_insights_unavailable(client) is None

    def test_an_account_outside_the_access_list_skips(self, cbd):
        client = MagicMock()
        client.list_blueprints.side_effect = _denied(
            "This account is not allow listed to call ListBlueprints"
        )
        assert "access" in cbd.textract_insights_unavailable(client)

    def test_a_region_without_an_endpoint_skips(self, cbd):
        client = MagicMock()
        client.list_blueprints.side_effect = EndpointConnectionError(
            endpoint_url="https://textract.example"
        )
        assert "endpoint" in cbd.textract_insights_unavailable(client)

    def test_a_permissions_denial_is_raised_not_skipped(self, cbd):
        """An AccessDenied that is neither the service's access-list answer nor
        an IAM refusal (those raise TextractInsightsRefusedByIam, tested below) is
        re-raised as it came; reporting it as a skip would hide every Textract
        Insights regression behind a green mark."""
        client = MagicMock()
        client.list_blueprints.side_effect = _denied("User is not authorized")
        with pytest.raises(ClientError):
            cbd.textract_insights_unavailable(client)

    # The shape IAM returns when the role's own policies refuse the call, which a
    # weekly regional run received from a pipeline stack deployed before the
    # grant existed. The account id is a placeholder.
    IAM_REFUSAL = (
        "User: arn:aws:sts::123456789012:assumed-role/genaiic-sdlc-codepipeline-"
        "CodeBuildRole-EXAMPLE/AWSCodeBuild-0000 is not authorized to perform: "
        "textract:ListBlueprints on resource: arn:aws:textract:eu-central-1:aws:"
        "blueprint/* because no identity-based policy allows the "
        "textract:ListBlueprints action"
    )

    def test_an_iam_refusal_fails_and_names_the_stale_regional_stack(self, cbd):
        """A refusal by the role's own policy still fails the step, and says
        which stack to redeploy, rather than surfacing a bare AccessDenied."""
        client = MagicMock()
        client.meta.region_name = "eu-central-1"
        client.list_blueprints.side_effect = _denied(self.IAM_REFUSAL)
        with pytest.raises(cbd.TextractInsightsRefusedByIam) as raised:
            cbd.textract_insights_unavailable(client)
        message = str(raised.value)
        assert "genaiic-sdlc-codepipeline stack in eu-central-1" in message
        assert "redeploy" in message
        assert "codepipeline-s3.yml" in message
        assert self.IAM_REFUSAL in message
        assert isinstance(raised.value.__cause__, ClientError)

    # Denials a redeploy of the pipeline stack cannot fix. Same prefix as the
    # missing-grant shape, different reason.
    OTHER_IAM_DENIALS = [
        "with an explicit deny in an identity-based policy",
        "with an explicit deny in a service control policy",
        "with an explicit deny in a resource control policy",
        "because no permissions boundary allows the textract:ListBlueprints action",
        "because no session policy allows the textract:ListBlueprints action",
    ]

    @pytest.mark.parametrize("reason", OTHER_IAM_DENIALS)
    def test_another_iam_denial_fails_without_blaming_the_stack(self, cbd, reason):
        """Only a missing grant points at the stale stack; any other deny fails
        with a message that does not send the reader to redeploy it."""
        denial = (
            "User: arn:aws:sts::123456789012:assumed-role/Example/session is not "
            "authorized to perform: textract:ListBlueprints on resource: "
            f"arn:aws:textract:eu-central-1:aws:blueprint/* {reason}"
        )
        client = MagicMock()
        client.meta.region_name = "eu-central-1"
        client.list_blueprints.side_effect = _denied(denial)
        with pytest.raises(cbd.TextractInsightsRefusedByIam) as raised:
            cbd.textract_insights_unavailable(client)
        message = str(raised.value)
        assert "predates" not in message
        assert "does not change" in message
        assert denial in message

    @pytest.mark.parametrize(
        "message",
        [IAM_REFUSAL.replace("eu-central-1", "ca-central-1")]
        + [
            "User: x is not authorized to perform: textract:ListBlueprints " + r
            for r in OTHER_IAM_DENIALS
        ],
    )
    def test_an_iam_refusal_is_not_a_skip(self, cbd, message):
        """Whether the service is available is unknown behind any IAM refusal,
        so none may be reported as the service's own access-list answer."""
        client = MagicMock()
        client.meta.region_name = "ca-central-1"
        client.list_blueprints.side_effect = _denied(message)
        with pytest.raises(RuntimeError):
            cbd.textract_insights_unavailable(client)

    @pytest.mark.parametrize(
        "step",
        [
            "test_step18_textract_insights_blueprint_mode",
            "test_step19_textract_insights_ocr",
        ],
    )
    def test_both_steps_skip_without_running_anything(self, cbd, monkeypatch, step):
        monkeypatch.setattr(
            cbd, "textract_insights_unavailable", lambda: "no access here"
        )
        ran = []
        monkeypatch.setattr(cbd, "run_command", lambda *a, **k: ran.append(a))
        result = getattr(cbd, step)("idp-test")
        assert result == {"success": True, "skipped": True, "reason": "no access here"}
        assert ran == []


REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))


@pytest.mark.unit
class TestThePresets:
    @pytest.fixture(autouse=True)
    def _at_the_repository_root(self, monkeypatch):
        # The step reads the preset by its repository-relative path, as CI runs it.
        monkeypatch.chdir(REPO_ROOT)

    def test_blueprint_mode_selects_textract_insights(self, cbd):
        path = cbd._textract_insights_preset(blueprint_mode=True)
        try:
            config = yaml.safe_load(open(path))
        finally:
            os.unlink(path)
        assert config["use_aws_blueprints"] is True
        assert config["blueprint_service"] == "textract-insights"
        assert "use_bda" not in config

    def test_the_ocr_preset_is_pipeline_mode_on_the_new_backend(self, cbd):
        path = cbd._textract_insights_preset(blueprint_mode=False)
        try:
            config = yaml.safe_load(open(path))
        finally:
            os.unlink(path)
        assert config["use_aws_blueprints"] is False
        assert config["ocr"]["backend"] == "textract-insights"
        assert "blueprint_service" not in config


@pytest.mark.unit
class TestTheMeteringCheck:
    def test_textract_insights_metering_passes(self, cbd, monkeypatch):
        monkeypatch.setattr(
            cbd,
            "_document_metering",
            lambda s, k: {
                "TextractInsights/textract-insights/documents-custom": {"pages": 6}
            },
        )
        assert cbd._metering_check("s", "b/d.pdf", "TextractInsights/", "x") is None

    def test_another_service_fails_and_names_what_ran(self, cbd, monkeypatch):
        monkeypatch.setattr(
            cbd,
            "_document_metering",
            lambda s, k: {"BDAProject/bda/documents-custom": {"pages": 6}},
        )
        error = cbd._metering_check(
            "s", "b/d.pdf", "TextractInsights/", "Textract Insights"
        )
        assert "BDAProject/bda/documents-custom" in error

    def test_the_steps_are_in_the_suite(self, cbd):
        names = [entry[0].__name__ for entry in cbd.PARALLEL_TEST_STEPS]
        assert "test_step18_textract_insights_blueprint_mode" in names
        assert "test_step19_textract_insights_ocr" in names
