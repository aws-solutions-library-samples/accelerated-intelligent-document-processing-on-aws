# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The ECR repository variant probe (`ecrrepo`).

The probe creates an ECR repository of its own, fills it with
`idp-cli publish --ecr-repository`, deploys that publish's template with
`idp-cli deploy --ecr-repository` (ExternalImageRepositoryUri), checks every image
function pulls from the repository by digest, processes a document, and removes
the repository and the publish's objects once the stack is gone. Every ECR and S3
call runs as the run's own deploy role, because the CI build role holds no ECR
grant.

No test reaches AWS: every client and command is replaced.
"""

from types import SimpleNamespace

import pytest

pytestmark = pytest.mark.unit

STACK = "idp-1222-101010-ecrrepo"
ACCOUNT = "123456789012"
URI = f"{ACCOUNT}.dkr.ecr.us-east-1.amazonaws.com/{STACK}-images"
DIGEST = "sha256:" + "ab" * 32


# --------------------------------------------------------------------------- #
# The probe row
# --------------------------------------------------------------------------- #


def test_the_probe_is_in_the_table_with_its_preparation_and_validator(cbd):
    row = next(p for p in cbd.PROBE_VARIANTS if p.stack_suffix == "ecrrepo")
    assert row.prepare_fn is cbd.prepare_ecr_repository_probe
    assert row.validate_fn is cbd.validate_external_image_repository
    assert row.requires_vpc is False
    # The flag, not a raw parameter, sets ExternalImageRepositoryUri, so the CLI's
    # own URI check runs too.
    assert "ExternalImageRepositoryUri" not in row.deploy_params


def test_its_stack_names_fit_the_preflights_25_character_limit(cbd):
    """ImageBootstrapPreflight refuses a new stack whose name is over 25
    characters; the probe's names are generate_stack_name() plus its suffix."""
    name = f"{cbd.generate_stack_name()}-ecrrepo"
    assert len(name) <= 25, name


def test_every_probe_still_runs_at_once_by_default(cbd):
    assert cbd.DEFAULT_PROBE_MAX_CONCURRENCY >= len(cbd.PROBE_VARIANTS)


def test_the_bucket_is_named_after_the_probes_account_not_the_ci_account(cbd):
    assert cbd.ecr_probe_bucket_basename("111122223333") == (
        "genaiic-sdlc-sourcecode-111122223333"
    )


class _Taken(Exception):
    pass


def test_a_repository_name_already_taken_is_never_cleaned_up(cbd, monkeypatch):
    """create_repository refuses a name that exists; the probe did not create
    that repository, so its teardown must not delete it or its prefix."""

    class _Ecr:
        def create_repository(self, **_kw):
            raise _Taken("RepositoryAlreadyExistsException")

    class _Sts:
        def get_caller_identity(self):
            return {"Account": ACCOUNT}

    session = SimpleNamespace(client=lambda name: {"ecr": _Ecr(), "sts": _Sts()}[name])
    monkeypatch.setattr(cbd, "_role_boto_session", lambda *a, **k: session)
    prep = cbd.ProbePreparation()
    with pytest.raises(_Taken):
        cbd.prepare_ecr_repository_probe(STACK, "deploy-role-arn", prep)
    assert prep.cleanup is None


def test_the_names_it_creates_are_its_stacks(cbd):
    assert cbd.ecr_probe_repository_name(STACK) == f"{STACK}-images"
    assert cbd.ecr_probe_publish_prefix(STACK) == f"{STACK}-ecr"


# --------------------------------------------------------------------------- #
# Pure pieces
# --------------------------------------------------------------------------- #


def test_the_repository_policy_is_the_templates_own_lambda_pull_grant(cbd):
    policy = cbd.ecr_repository_policy(ACCOUNT, "us-east-1")
    (statement,) = policy["Statement"]
    assert statement["Effect"] == "Allow"
    assert statement["Principal"] == {"Service": "lambda.amazonaws.com"}
    assert sorted(statement["Action"]) == [
        "ecr:BatchGetImage",
        "ecr:GetDownloadUrlForLayer",
    ]
    assert statement["Condition"] == {
        "StringLike": {
            "aws:sourceArn": f"arn:aws:lambda:us-east-1:{ACCOUNT}:function:*"
        }
    }


def test_the_publish_is_cis_with_the_repository(cbd):
    cmd = cbd.build_ecr_publish_command("basename", "pfx", "us-east-1", URI)
    assert cmd.startswith(cbd.build_publish_command("basename", "pfx", "us-east-1"))
    assert cmd.endswith(f" --ecr-repository {URI}")
    assert "--terraform" not in cmd


@pytest.mark.parametrize(
    "uri, repository",
    [
        (f"{URI}@{DIGEST}", URI),
        (f"{URI}:latest", URI),
        (URI, URI),
        (
            f"{ACCOUNT}.dkr.ecr.us-east-1.amazonaws.com/a/b@{DIGEST}",
            f"{ACCOUNT}.dkr.ecr.us-east-1.amazonaws.com/a/b",
        ),
    ],
)
def test_an_image_uri_is_read_down_to_its_repository(cbd, uri, repository):
    assert cbd.image_uri_repository(uri) == repository


def test_functions_all_pulling_from_the_repository_by_digest_pass(cbd):
    functions = {"a": f"{URI}@{DIGEST}", "b": f"{URI}@{DIGEST}", "zip": None}
    assert cbd.judge_external_repository_functions(functions, URI) == []


def test_a_function_pulling_from_another_repository_fails(cbd):
    other = f"{ACCOUNT}.dkr.ecr.us-east-1.amazonaws.com/{STACK}-imagerepo@{DIGEST}"
    problems = cbd.judge_external_repository_functions(
        {"a": f"{URI}@{DIGEST}", "b": other}, URI
    )
    assert len(problems) == 1 and problems[0].startswith("b pulls ")


def test_a_function_pulling_by_tag_fails(cbd):
    problems = cbd.judge_external_repository_functions({"a": f"{URI}:x"}, URI)
    assert problems == [f"a names its image by tag, not by digest: {URI}:x"]


def test_finding_no_image_function_at_all_fails(cbd):
    assert cbd.judge_external_repository_functions({"zip": None}, URI) == [
        "no container-image function was found to check"
    ]


def test_the_role_environment_carries_the_roles_credentials_and_no_other(
    cbd, monkeypatch
):
    monkeypatch.setenv("AWS_PROFILE", "default")
    monkeypatch.setenv("AWS_CONTAINER_CREDENTIALS_RELATIVE_URI", "/v2/x")
    monkeypatch.setenv("KEEP_ME", "1")
    calls = []

    class _Sts:
        def assume_role(self, **kw):
            calls.append(kw)
            return {
                "Credentials": {
                    "AccessKeyId": "ASIASCOPEDKEYEXAMPLE",
                    "SecretAccessKey": "secret-EXAMPLE",
                    "SessionToken": "token",
                }
            }

    env = cbd._role_credentials_env("arn:aws:iam::1:role/r", "s" * 80, sts=_Sts())
    assert env["AWS_ACCESS_KEY_ID"] == "ASIASCOPEDKEYEXAMPLE"
    assert env["AWS_SESSION_TOKEN"] == "token"
    assert "AWS_PROFILE" not in env
    assert not any(k.startswith("AWS_CONTAINER_") for k in env)
    assert env["KEEP_ME"] == "1"
    assert len(calls[0]["RoleSessionName"]) == 64
    assert calls[0]["DurationSeconds"] == cbd.ECR_PROBE_SESSION_SECONDS


# --------------------------------------------------------------------------- #
# Removing what the probe created
# --------------------------------------------------------------------------- #


class _NotFound(Exception):
    pass


class _Ecr:
    exceptions = SimpleNamespace(RepositoryNotFoundException=_NotFound)

    def __init__(self, survives=False, delete_error=None):
        self.exists = True
        self.survives = survives
        self.delete_error = delete_error
        self.deleted_with = None

    def delete_repository(self, repositoryName, force):  # noqa: N803
        if self.delete_error:
            raise self.delete_error
        self.deleted_with = (repositoryName, force)
        if not self.survives:
            self.exists = False

    def describe_repositories(self, repositoryNames):  # noqa: N803
        if not self.exists:
            raise _NotFound()
        return {"repositories": [{"repositoryName": repositoryNames[0]}]}


class _Paginator:
    def __init__(self, s3):
        self.s3 = s3

    def paginate(self, Bucket, Prefix):  # noqa: N803
        self.s3.listed.append((Bucket, Prefix))
        yield {
            "Versions": [
                {"Key": k, "VersionId": "v"}
                for k in self.s3.keys
                if k.startswith(Prefix)
            ],
            "DeleteMarkers": [],
        }


class _S3:
    def __init__(self, keys, sticky=False):
        self.keys = list(keys)
        self.sticky = sticky
        self.listed = []

    def get_paginator(self, name):
        assert name == "list_object_versions"
        return _Paginator(self)

    def delete_objects(self, Bucket, Delete):  # noqa: N803
        if not self.sticky:
            gone = {o["Key"] for o in Delete["Objects"]}
            self.keys = [k for k in self.keys if k not in gone]

    def list_object_versions(self, Bucket, Prefix, MaxKeys):  # noqa: N803
        left = [k for k in self.keys if k.startswith(Prefix)]
        return {"Versions": [{"Key": k} for k in left[:MaxKeys]]}


def _session(ecr, s3):
    return SimpleNamespace(client=lambda name: {"ecr": ecr, "s3": s3}[name])


def test_removal_deletes_the_repository_with_its_images_and_only_its_prefix(cbd):
    ecr = _Ecr()
    s3 = _S3([f"{STACK}-ecr/a", f"{STACK}-ecr/b/c", f"{STACK}-ecrx/keep", "other/k"])
    findings = cbd.remove_ecr_probe_resources(
        _session(ecr, s3), f"{STACK}-images", "bucket", f"{STACK}-ecr"
    )
    assert findings == []
    assert ecr.deleted_with == (f"{STACK}-images", True)
    # The prefix is matched with its slash, so a sibling prefix is left alone.
    assert s3.keys == [f"{STACK}-ecrx/keep", "other/k"]
    assert s3.listed == [("bucket", f"{STACK}-ecr/")]


def test_a_repository_still_there_after_its_delete_is_a_finding(cbd):
    findings = cbd.remove_ecr_probe_resources(
        _session(_Ecr(survives=True), _S3([])), "r", "bucket", "p"
    )
    assert findings == ["ECR repository r still exists"]


def test_a_refused_delete_is_a_finding_and_the_objects_still_go(cbd):
    s3 = _S3(["p/a"])
    findings = cbd.remove_ecr_probe_resources(
        _session(_Ecr(survives=True, delete_error=RuntimeError("AccessDenied")), s3),
        "r",
        "bucket",
        "p",
    )
    assert findings[0] == "ECR repository r delete failed: AccessDenied"
    assert "ECR repository r still exists" in findings
    assert s3.keys == []


def test_objects_left_under_the_prefix_are_a_finding(cbd):
    findings = cbd.remove_ecr_probe_resources(
        _session(_Ecr(), _S3(["p/a"], sticky=True)), "r", "bucket", "p"
    )
    assert findings == ["s3://bucket/p/ still holds objects"]


def test_a_repository_already_gone_is_not_a_finding(cbd):
    ecr = _Ecr(delete_error=_NotFound())
    ecr.exists = False
    assert cbd.remove_ecr_probe_resources(_session(ecr, _S3([])), "r", "b", "p") == []


# --------------------------------------------------------------------------- #
# The probe attempt with a preparation
# --------------------------------------------------------------------------- #


@pytest.fixture
def attempt(cbd, monkeypatch):
    """_run_probe_attempt with IAM, commands and teardown replaced; records what
    the deploy was given and in what order the teardown ran."""
    calls = {"commands": [], "order": []}
    monkeypatch.setattr(cbd, "generate_stack_name", lambda: "idp-1222-101010")
    monkeypatch.setattr(
        cbd,
        "_create_probe_iam_with_deploy_role",
        lambda stack: ("service-role-arn", "boundary-arn", "deploy-role-arn"),
    )
    monkeypatch.setattr(
        cbd,
        "create_iam_resources",
        lambda *a, **k: pytest.fail("a prepared probe uses the deploy-role pre-stack"),
    )

    def _run_command(cmd, **_kw):
        calls["commands"].append(cmd)
        return SimpleNamespace(returncode=0, stdout="CREATE_COMPLETE", stderr="")

    monkeypatch.setattr(cbd, "run_command", _run_command)

    def _cleanup_stack(result, before_iam_cleanup=None, deleted=True):
        calls["order"].append("stack deleted")
        findings = []
        if before_iam_cleanup is not None and deleted:
            findings = list(before_iam_cleanup())
        calls["order"].append("iam deleted")
        return cbd.TeardownFindings(findings, stack_deleted=deleted, stack_finding="")

    monkeypatch.setattr(cbd, "cleanup_stack", _cleanup_stack)
    return calls


def _probe(prepare, validate=None):
    return SimpleNamespace(
        name="p",
        stack_suffix="ecrrepo",
        deploy_params={"A": "1"},
        validate_fn=validate or (lambda stack_name: {"success": True}),
        requires_vpc=False,
        prepare_fn=prepare,
    )


def _prepared(cleanup_findings=()):
    log = []

    def prepare(stack_name, deploy_role_arn, prep):
        log.append(("prepare", stack_name, deploy_role_arn))
        prep.cleanup = lambda: log.append("cleanup") or list(cleanup_findings)
        prep.template_url = "https://s3.us-east-1.amazonaws.com/b/own/idp-main.yaml"
        prep.deploy_args = ["--ecr-repository", URI]
        prep.details = {"ecr_repository_uri": URI}

    return prepare, log


def test_the_deploy_uses_the_preparations_template_and_repository(cbd, attempt):
    prepare, log = _prepared()

    result = cbd._run_probe_attempt(_probe(prepare), "a@b.com", "https://build", {})

    assert result["success"] is True, result
    assert log[0] == ("prepare", STACK, "deploy-role-arn")
    deploy = next(c for c in attempt["commands"] if c.startswith("idp-cli deploy"))
    assert (
        "--template-url https://s3.us-east-1.amazonaws.com/b/own/idp-main.yaml "
        in deploy
    )
    assert "https://build" not in deploy
    assert deploy.endswith(f" --ecr-repository {URI}")
    assert "--role-arn service-role-arn " in deploy
    assert "PermissionsBoundaryArn=boundary-arn,A=1" in deploy
    assert result["ecr_repository_uri"] == URI


def test_the_probes_resources_go_after_the_stack_and_before_its_iam(cbd, attempt):
    prepare, log = _prepared()

    cbd._run_probe_attempt(_probe(prepare), "a@b.com", "https://build", {})

    assert log[-1] == "cleanup"
    assert attempt["order"] == ["stack deleted", "iam deleted"]


def test_a_resource_left_behind_fails_a_probe_that_had_passed(cbd, attempt):
    prepare, _ = _prepared(cleanup_findings=["ECR repository r still exists"])

    result = cbd._run_probe_attempt(_probe(prepare), "a@b.com", "https://build", {})

    assert result["success"] is False
    assert result["failure_type"] == "teardown"
    assert result["error"] == "ECR repository r still exists"


def test_a_failed_preparation_still_removes_what_it_created(cbd, attempt):
    log = []

    def prepare(stack_name, deploy_role_arn, prep):
        prep.cleanup = lambda: log.append("cleanup") or []
        raise RuntimeError("idp-cli publish --ecr-repository exited 1: boom")

    result = cbd._run_probe_attempt(_probe(prepare), "a@b.com", "https://build", {})

    assert result["success"] is False
    assert "exited 1: boom" in result["error"]
    assert log == ["cleanup"]
    assert not any(c.startswith("idp-cli deploy") for c in attempt["commands"])


def test_a_probe_without_a_preparation_is_unchanged(cbd, monkeypatch):
    monkeypatch.setattr(cbd, "generate_stack_name", lambda: "idp-1222-101010")
    monkeypatch.setattr(
        cbd,
        "create_iam_resources",
        lambda stack_name, shared_boundary=False: ("role-arn", "boundary-arn"),
    )
    commands = []
    monkeypatch.setattr(
        cbd,
        "run_command",
        lambda cmd, **_kw: (
            commands.append(cmd)
            or SimpleNamespace(returncode=0, stdout="CREATE_COMPLETE", stderr="")
        ),
    )
    seen = []
    monkeypatch.setattr(cbd, "cleanup_stack", lambda result: seen.append(result) or [])
    probe = SimpleNamespace(
        name="p",
        stack_suffix="p",
        deploy_params={},
        validate_fn=lambda stack_name: {"success": True},
    )

    result = cbd._run_probe_attempt(probe, "a@b.com", "https://tmpl", {})

    assert result["success"] is True
    deploy = next(c for c in commands if c.startswith("idp-cli deploy"))
    assert "--template-url https://tmpl " in deploy
    assert "--ecr-repository" not in deploy
    assert seen == [{"stack_name": "idp-1222-101010-p"}]


# --------------------------------------------------------------------------- #
# The validator
# --------------------------------------------------------------------------- #


class _Cfn:
    def __init__(self, own_repository=False, parameter=URI):
        self.own_repository = own_repository
        self.parameter = parameter

    def describe_stacks(self, StackName):  # noqa: N803
        return {
            "Stacks": [
                {
                    "Parameters": [
                        {
                            "ParameterKey": "ExternalImageRepositoryUri",
                            "ParameterValue": self.parameter,
                        }
                    ]
                }
            ]
        }


@pytest.fixture
def validator(cbd, monkeypatch):
    state = {
        "functions": {
            STACK: {"f1": f"{URI}@{DIGEST}"},
            "pattern": {"f2": f"{URI}@{DIGEST}"},
        }
    }
    cfn = _Cfn()
    state["cfn"] = cfn

    def _resource(client, stack, logical):
        if logical == "ImageRepository":
            return "repo" if state["cfn"].own_repository else None
        if logical == "PATTERNSTACK":
            return "pattern"
        return None

    monkeypatch.setattr(cbd, "_stack_resource_id", _resource)
    # The build role's own clients: CloudFormation only. A Lambda client made
    # from them would be the build role's, which cannot read GENAIIDP-* functions.
    monkeypatch.setattr(
        cbd.boto3,
        "client",
        lambda service, **_kw: {"cloudformation": state["cfn"]}[service],
    )
    role_lambda = object()
    state["role_lambda"] = role_lambda
    state["sessions"] = []

    def _session(role_arn, session_name, sts=None):
        state["sessions"].append(role_arn)
        return SimpleNamespace(client=lambda name: {"lambda": role_lambda}[name])

    monkeypatch.setattr(cbd, "_role_boto_session", _session)
    state["lambda_clients"] = []

    def _functions(cfn, lam, stack):
        state["lambda_clients"].append(lam)
        return dict(state["functions"][stack])

    monkeypatch.setattr(cbd, "_stack_image_functions", _functions)
    state["step3"] = {"success": True}
    monkeypatch.setattr(cbd, "test_step3_default_config", lambda stack: state["step3"])
    monkeypatch.setitem(cbd._ECR_PROBE_REPOSITORIES, STACK, URI)
    monkeypatch.setitem(cbd._ECR_PROBE_DEPLOY_ROLES, STACK, "deploy-role-arn")
    return state


def test_a_stack_on_the_repository_that_processes_passes(cbd, validator):
    result = cbd.validate_external_image_repository(STACK)
    assert result == {"success": True, "ecr_functions_checked": 2}


def test_a_stack_that_created_its_own_repository_fails(cbd, validator):
    validator["cfn"] = _Cfn(own_repository=True)
    result = cbd.validate_external_image_repository(STACK)
    assert result["success"] is False and "created ImageRepository" in result["error"]


def test_a_stack_deployed_without_the_parameter_fails(cbd, validator):
    validator["cfn"] = _Cfn(parameter="")
    result = cbd.validate_external_image_repository(STACK)
    assert (
        result["success"] is False
        and "ExternalImageRepositoryUri is ''" in result["error"]
    )


def test_a_nested_function_from_another_repository_fails(cbd, validator):
    validator["functions"]["pattern"]["f3"] = (
        f"{ACCOUNT}.dkr.ecr.us-east-1.amazonaws.com/x@{DIGEST}"
    )
    result = cbd.validate_external_image_repository(STACK)
    assert result["success"] is False and result["error"].startswith("f3 pulls ")


def test_a_document_that_does_not_process_fails(cbd, validator):
    validator["step3"] = {"success": False, "error": "timed out"}
    result = cbd.validate_external_image_repository(STACK)
    assert result == {
        "success": False,
        "error": "processing with an external repository: timed out",
    }


def test_a_stack_with_no_prepared_repository_fails(cbd, validator):
    cbd._ECR_PROBE_REPOSITORIES.pop(STACK)
    result = cbd.validate_external_image_repository(STACK)
    assert result["success"] is False


def test_the_functions_are_read_as_the_deploy_role(cbd, validator):
    """The build role may read only functions named idp-*, and the stack's
    functions include GENAIIDP-<stack>-* ones, so lambda:GetFunction must run as
    the deploy role the probe was prepared with, for the root and the pattern
    stack alike."""
    result = cbd.validate_external_image_repository(STACK)
    assert result["success"] is True
    assert validator["sessions"] == ["deploy-role-arn"]
    assert validator["lambda_clients"] == [validator["role_lambda"]] * 2


def test_a_deploy_role_that_cannot_be_assumed_fails_validation_not_the_deploy(
    cbd, validator, monkeypatch
):
    def _refused(*_a, **_k):
        raise RuntimeError("AccessDenied on sts:AssumeRole")

    monkeypatch.setattr(cbd, "_role_boto_session", _refused)
    result = cbd.validate_external_image_repository(STACK)
    assert result == {
        "success": False,
        "error": "could not assume the deploy role to read the functions: "
        "AccessDenied on sts:AssumeRole",
    }


def test_a_stack_with_no_recorded_deploy_role_fails(cbd, validator):
    cbd._ECR_PROBE_DEPLOY_ROLES.pop(STACK)
    result = cbd.validate_external_image_repository(STACK)
    assert result == {
        "success": False,
        "error": "no deploy role was recorded for this stack's ECR probe",
    }
    assert validator["sessions"] == []


def test_a_prepared_probe_records_its_deploy_role_for_the_validator(cbd, monkeypatch):
    class _Ecr:
        def create_repository(self, **_kw):
            return {
                "repository": {
                    "repositoryUri": URI,
                    "repositoryArn": f"arn:aws:ecr:us-east-1:{ACCOUNT}:repository/x",
                }
            }

        def set_repository_policy(self, **_kw):
            return {}

        def describe_images(self, **_kw):
            return {"imageDetails": [{"imageDigest": DIGEST}]}

    class _Sts:
        def get_caller_identity(self):
            return {"Account": ACCOUNT}

    session = SimpleNamespace(client=lambda name: {"ecr": _Ecr(), "sts": _Sts()}[name])
    monkeypatch.setattr(cbd, "_role_boto_session", lambda *a, **k: session)
    monkeypatch.setattr(cbd, "_role_credentials_env", lambda *a, **k: {})
    monkeypatch.setattr(
        cbd,
        "run_command",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout="", stderr=""),
    )
    template = f"https://bucket.s3.amazonaws.com/{STACK}-ecr/0.7.0/idp-main.yaml"
    monkeypatch.setattr(
        cbd, "parse_publish_output", lambda _out: {"template_url": template}
    )
    monkeypatch.setattr(cbd, "_ECR_PROBE_DEPLOY_ROLES", {})
    monkeypatch.setattr(cbd, "_ECR_PROBE_REPOSITORIES", {})
    prep = cbd.ProbePreparation()
    cbd.prepare_ecr_repository_probe(STACK, "deploy-role-arn", prep)
    assert cbd._ECR_PROBE_DEPLOY_ROLES[STACK] == "deploy-role-arn"
    assert cbd._ECR_PROBE_REPOSITORIES[STACK] == URI
    assert prep.template_url == template
