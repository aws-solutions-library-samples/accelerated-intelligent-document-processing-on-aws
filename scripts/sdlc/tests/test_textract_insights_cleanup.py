# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What the integration suite leaves in Amazon Textract Insights, and Step 14's log
group, are deleted (#2809).

Step 18 syncs a configuration version to a Textract Insights project, which
creates the project and one blueprint per class. A CloudFormation stack delete
does not remove them (`idp-cli delete --wait` does only when that delete is waited
for and succeeds, #2978), and the blueprints count against an account quota that, once full, refuses every new blueprint. Step 14's hook
function leaves the log group Lambda created for it.

Pinned here: Step 18's teardown deletes its project and then every blueprint the
project pinned, versions first; the Step 0 sweep reaps a dead run's projects and
blueprints and keeps a live run's; a Region without Textract Insights is the
quiet path; Step 14 deletes its hook's log group. The Step 0 contract every sweep
shares (findings, quiet path, best effort, the table, main()) is asserted for
this sweep with the rest in test_startup_sweep_outcomes.py.

Every AWS call is a fake: nothing here says the CI role may make them. The grants
are in scripts/sdlc/cfn/codepipeline-s3.yml (`textract:DeleteProject`,
`textract:DeleteBlueprint`, `logs:*`).
"""

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

pytestmark = pytest.mark.unit

STACK = "idp-1222-191849"
DEAD = "idp-0101-000000"


def _not_found(op="DeleteBlueprint"):
    return ClientError(
        {"Error": {"Code": "ResourceNotFoundException", "Message": "gone"}}, op
    )


class _FakeTextract:
    """Textract Insights projects and blueprints, recording every delete in order.

    `versions` is how many versions each blueprint has; deleting one that does not
    exist answers ResourceNotFoundException, and the base delete is refused while
    any version remains, as the service does.
    """

    def __init__(self, projects=(), blueprints=(), pins=None, versions=1):
        self.projects = {name: f"arn:fake:project/{name}" for name in projects}
        self.blueprints = {name: f"arn:fake:blueprint/{name}" for name in blueprints}
        self.pins = pins or {}
        self.remaining = {arn: versions for arn in self.blueprints.values()}
        self.calls = []

    def list_projects(self, **kwargs):
        return {
            "Projects": [
                {"ProjectName": n, "ProjectArn": a} for n, a in self.projects.items()
            ]
        }

    def list_blueprints(self, **kwargs):
        assert kwargs.get("ResourceOwner") == "ACCOUNT"
        return {
            "Blueprints": [
                {"BlueprintName": n, "BlueprintArn": a}
                for n, a in self.blueprints.items()
            ]
        }

    def get_project(self, ProjectArn):  # noqa: N803
        name = ProjectArn.rsplit("/", 1)[-1]
        return {
            "CustomConfiguration": {
                "Blueprints": [
                    {"BlueprintArn": self.blueprints[b], "BlueprintVersion": "1"}
                    for b in self.pins.get(name, [])
                ]
            }
        }

    def delete_project(self, ProjectArn):  # noqa: N803
        self.calls.append(("delete_project", ProjectArn))

    def delete_blueprint(self, BlueprintArn, BlueprintVersion=None):  # noqa: N803
        versions = self.remaining[BlueprintArn]
        gone = [c for c in self.calls if c[:2] == ("delete_version", BlueprintArn)]
        if BlueprintVersion is not None:
            if int(BlueprintVersion) > versions:
                raise _not_found()
            self.calls.append(("delete_version", BlueprintArn, BlueprintVersion))
            return {}
        if len(gone) < versions:
            raise ClientError(
                {"Error": {"Code": "ConflictException", "Message": "has versions"}},
                "DeleteBlueprint",
            )
        self.calls.append(("delete_blueprint", BlueprintArn))
        return {}


def _install(cbd, monkeypatch, fake, live_runs=()):
    monkeypatch.setattr(cbd.boto3, "client", lambda *a, **k: fake)
    monkeypatch.setattr(cbd, "_live_idp_run_prefixes", lambda: set(live_runs))
    monkeypatch.setattr(cbd.time, "sleep", lambda *_a, **_k: None)


class TestStep18Teardown:
    def test_the_project_goes_first_then_every_pinned_blueprint(self, cbd, monkeypatch):
        classes = [f"{STACK}-Payslip-1a2b3c4d", f"{STACK}-W2-5e6f7a8b"]
        project = f"{STACK}-test-textract-insights"
        fake = _FakeTextract(
            projects=[project, f"{STACK}-ocr"],
            blueprints=classes,
            pins={project: classes},
        )
        _install(cbd, monkeypatch, fake)

        deleted = cbd.delete_textract_insights_project(STACK, "test-textract-insights")

        assert deleted == 2
        assert fake.calls[0] == ("delete_project", f"arn:fake:project/{project}")
        # Step 18 deletes only the project its own sync created. The stack's
        # Textract Insights OCR project is the Step 0 sweep's, once the run is over.
        assert ("delete_project", f"arn:fake:project/{STACK}-ocr") not in fake.calls
        for name in classes:
            arn = f"arn:fake:blueprint/{name}"
            version = fake.calls.index(("delete_version", arn, "1"))
            assert version < fake.calls.index(("delete_blueprint", arn))

    def test_no_project_is_reported_and_deletes_nothing(self, cbd, monkeypatch):
        fake = _FakeTextract()
        _install(cbd, monkeypatch, fake)

        assert (
            cbd.delete_textract_insights_project(STACK, "test-textract-insights")
            is None
        )
        assert fake.calls == []

    def test_a_listing_that_fails_does_not_raise(self, cbd, monkeypatch):
        fake = _FakeTextract()
        fake.list_projects = lambda **_k: (_ for _ in ()).throw(RuntimeError("denied"))
        _install(cbd, monkeypatch, fake)

        assert cbd.delete_textract_insights_project(STACK, "x") is None

    def test_step18_calls_it_from_its_finally_block(self, cbd, monkeypatch, tmp_path):
        """On the failure path too: the step raised before it returned."""
        called = []
        preset = tmp_path / "preset.yaml"
        preset.write_text("{}")
        monkeypatch.setattr(cbd, "textract_insights_unavailable", lambda: None)
        monkeypatch.setattr(
            cbd, "_textract_insights_preset", lambda blueprint_mode: str(preset)
        )
        monkeypatch.setattr(
            cbd,
            "delete_textract_insights_project",
            lambda stack, version: called.append((stack, version)),
        )

        def boom(_cmd, **_k):
            raise RuntimeError("config-upload failed")

        monkeypatch.setattr(cbd, "run_command", boom)

        with pytest.raises(RuntimeError):
            cbd.test_step18_textract_insights_blueprint_mode(STACK)

        assert called == [(STACK, "test-textract-insights")]


class TestTheStartupSweep:
    def test_a_dead_runs_project_and_blueprints_are_reaped_and_a_live_runs_kept(
        self, cbd, monkeypatch
    ):
        fake = _FakeTextract(
            projects=[
                f"{DEAD}-test-textract-insights",
                f"{STACK}-test-textract-insights",
            ],
            blueprints=[f"{DEAD}-Payslip-1a2b3c4d", f"{STACK}-Payslip-1a2b3c4d"],
        )
        _install(cbd, monkeypatch, fake, live_runs=[STACK])

        assert cbd.cleanup_stale_textract_insights() == []

        deleted = [c[1] for c in fake.calls if c[0] != "delete_version"]
        assert deleted == [
            f"arn:fake:project/{DEAD}-test-textract-insights",
            f"arn:fake:blueprint/{DEAD}-Payslip-1a2b3c4d",
        ]

    def test_names_without_a_run_prefix_are_never_reaped(self, cbd, monkeypatch):
        fake = _FakeTextract(
            projects=["IDP1-ocr", "idp-ux-nightly-ocr", "xv-1222-191849-test"],
            blueprints=["IDP1-W2-d838e1ab", "idp-ux-nightly-W2-1a2b3c4d"],
        )
        _install(cbd, monkeypatch, fake, live_runs=[])

        assert cbd.cleanup_stale_textract_insights() == []
        assert fake.calls == []

    def test_a_blueprint_with_several_versions_loses_each_before_itself(
        self, cbd, monkeypatch
    ):
        fake = _FakeTextract(blueprints=[f"{DEAD}-W2-1a2b3c4d"], versions=3)
        _install(cbd, monkeypatch, fake)

        assert cbd.cleanup_stale_textract_insights() == []

        arn = f"arn:fake:blueprint/{DEAD}-W2-1a2b3c4d"
        assert fake.calls == [
            ("delete_version", arn, "1"),
            ("delete_version", arn, "2"),
            ("delete_version", arn, "3"),
            ("delete_blueprint", arn),
        ]

    @pytest.mark.parametrize(
        "error",
        [
            EndpointConnectionError(endpoint_url="https://textract.example"),
            ClientError(
                {
                    "Error": {
                        "Code": "AccessDeniedException",
                        "Message": "This account is not allow listed to call ListProjects",
                    }
                },
                "ListProjects",
            ),
        ],
        ids=["no-endpoint", "not-allow-listed"],
    )
    def test_a_region_without_the_service_is_the_quiet_path(
        self, cbd, monkeypatch, capsys, error
    ):
        fake = _FakeTextract()

        def refuse(**_k):
            raise error

        fake.list_projects = refuse
        _install(cbd, monkeypatch, fake)

        assert cbd.cleanup_stale_textract_insights() == []
        assert cbd.SWEEP_NOT_COMPLETED not in capsys.readouterr().out

    def test_any_other_refusal_is_a_finding(self, cbd, monkeypatch):
        fake = _FakeTextract()

        def refuse(**_k):
            raise ClientError(
                {
                    "Error": {
                        "Code": "AccessDeniedException",
                        "Message": "not authorized",
                    }
                },
                "ListProjects",
            )

        fake.list_projects = refuse
        _install(cbd, monkeypatch, fake)

        findings = cbd.cleanup_stale_textract_insights()
        assert findings and findings[0].startswith(cbd.SWEEP_NOT_COMPLETED)


class _FakeLogs:
    def __init__(self, error=None):
        self.error = error
        self.deleted = []

    def delete_log_group(self, logGroupName):  # noqa: N803
        if self.error:
            raise self.error
        self.deleted.append(logGroupName)


class TestStep14HookLogGroup:
    def test_the_hook_functions_log_group_is_deleted(self, cbd, monkeypatch):
        logs = _FakeLogs()
        monkeypatch.setattr(cbd.boto3, "client", lambda *a, **k: logs)

        cbd._delete_hook_log_group("idp-citest-hook-191849")

        assert logs.deleted == ["/aws/lambda/idp-citest-hook-191849"]

    def test_an_absent_group_is_quiet_and_any_failure_does_not_raise(
        self, cbd, monkeypatch, capsys
    ):
        monkeypatch.setattr(
            cbd.boto3, "client", lambda *a, **k: _FakeLogs(_not_found("DeleteLogGroup"))
        )
        cbd._delete_hook_log_group("idp-citest-hook-x")
        assert "could not delete" not in capsys.readouterr().out

        monkeypatch.setattr(
            cbd.boto3, "client", lambda *a, **k: _FakeLogs(RuntimeError("denied"))
        )
        cbd._delete_hook_log_group("idp-citest-hook-x")
        assert "could not delete hook log group" in capsys.readouterr().out

    def test_step14_teardown_calls_it_after_deleting_the_function(self):
        """Read off the source: Step 14's teardown is wired to a live run."""
        import ast
        import inspect

        import codebuild_deployment as module

        source = inspect.getsource(module.test_step14_pipeline_hooks)
        calls = [
            node.func.id
            for node in ast.walk(ast.parse(source.lstrip()))
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
        ]
        assert "_delete_hook_log_group" in calls
