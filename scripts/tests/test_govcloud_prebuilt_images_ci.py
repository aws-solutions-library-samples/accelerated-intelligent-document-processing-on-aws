# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The GovCloud deploy test publishes images built on a commercial runner.

The `gov:amd64` runner cannot start the docker-in-docker service (its pods have no
CAP_SYS_ADMIN), so `govcloud_build_images` builds the image layout on the
privileged `sandbox:amd64` runner and `govcloud_deploy` publishes it through
`IDP_PREBUILT_IMAGES` with no Docker at all. The build runs on its own in the child
pipeline `.gitlab/govcloud.yml` when a test is requested; the GovCloud jobs run in
the grandchild `.gitlab/govcloud-deploy.yml`, which only a person starts, by
pressing the manual `govcloud_validation`. These tests read the three CI files and
hold the parts of that arrangement a later edit could break without any job
failing until someone presses the GovCloud button.

What this does not cover, so a green run is not over-read: nothing here starts a
GitLab job, a runner or a daemon, and nothing here proves the GovCloud runner
accepts the job; the publish side of the contract is tested in
`lib/idp_sdk/tests/unit/test_prebuilt_images.py`.
"""

import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from repo_files import tracked_paths

from idp_sdk._core.prebuilt_images import SCAN_INPUTS, work_dir_for

ROOT = Path(__file__).resolve().parents[2]
GITLAB = ROOT / ".gitlab-ci.yml"
GOVCLOUD = ROOT / ".gitlab" / "govcloud.yml"
GOVCLOUD_DEPLOY = ROOT / ".gitlab" / "govcloud-deploy.yml"
TRANSFORM_TEST = ROOT / "scripts" / "sdlc" / "transform_deploy_test.py"
LAYOUT = ".aws-sam/images/oci"
if str(ROOT / "scripts" / "sdlc") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts" / "sdlc"))

pytestmark = pytest.mark.unit


def _ci():
    """The GovCloud child pipeline: the check, the image build, the request, the
    button and the build-failure post."""
    return yaml.safe_load(GOVCLOUD.read_text(encoding="utf-8"))


def _deploy_ci():
    """The grandchild the button starts: the GovCloud jobs and the result post."""
    return yaml.safe_load(GOVCLOUD_DEPLOY.read_text(encoding="utf-8"))


def _jobs(config):
    return {
        name
        for name, job in config.items()
        if isinstance(job, dict) and ("script" in job or "trigger" in job)
    }


def _flatten(items):
    for item in items or []:
        if isinstance(item, list):
            yield from _flatten(item)
        else:
            yield item


def _script(job):
    return [
        line for part in ("before_script", "script") for line in _flatten(job.get(part))
    ]


@pytest.fixture(scope="module")
def ci():
    return _ci()


@pytest.fixture(scope="module")
def deploy_ci():
    return _deploy_ci()


def test_the_build_runs_on_the_privileged_commercial_runner_with_docker(ci):
    build = ci["govcloud_build_images"]
    assert build["tags"] == ["sandbox:amd64"]
    assert build["services"] == ci[".docker_in_docker_service"]
    assert build["variables"]["DOCKER_HOST"] == "tcp://127.0.0.1:2375"


def test_the_build_gets_no_govcloud_environment(ci):
    """The govcloud-scoped variables (its role) must not reach a commercial job."""
    build = ci["govcloud_build_images"]
    assert "environment" not in build
    assert "AWS_CREDS_TARGET_ROLE" not in build.get("variables", {})


def test_the_build_waits_for_the_daemon_after_installing_the_docker_cli(ci):
    lines = _script(ci["govcloud_build_images"])
    wait = ci[".wait_for_docker_daemon"][0]
    install = next(i for i, line in enumerate(lines) if "docker.io" in line)
    assert lines.count(wait) == 1
    assert lines.index(wait) > install


def test_the_build_artifact_outlives_the_wait_for_a_person(ci):
    """A person presses the button some time after the build, and the deploy
    downloads the build's artifact then, so it is kept for the week the request
    names."""
    import request_govcloud_test as rgt

    assert ci["govcloud_build_images"]["artifacts"]["expire_in"] == "1 week"
    assert rgt.ARTIFACT_DAYS == 7


def test_the_build_writes_the_layout_it_hands_on(ci):
    build = ci["govcloud_build_images"]
    assert any(
        "python3 -m idp_sdk._core.prebuilt_images_cli build" in line
        for line in _script(build)
    )
    # The layout, and the build cache the deploy's third-party scan reads beside it,
    # at the work directory prebuilt_images.work_dir_for names.
    work = Path(LAYOUT).parent / "work"
    assert build["artifacts"]["paths"] == [
        f"{LAYOUT}/",
        *(f"{(work / relative).as_posix()}/" for relative in SCAN_INPUTS),
    ]
    assert work_dir_for(Path(LAYOUT)) == work


def test_the_full_image_build_has_its_own_resource_and_time_budget(ci):
    build = ci["govcloud_build_images"]
    variables = build["variables"]
    assert variables["KUBERNETES_CPU_REQUEST"] == "12"
    assert variables["KUBERNETES_CPU_LIMIT"] == "12"
    assert variables["KUBERNETES_MEMORY_REQUEST"] == "16Gi"
    assert variables["KUBERNETES_MEMORY_LIMIT"] == "16Gi"
    assert variables["KUBERNETES_EPHEMERAL_STORAGE_REQUEST"] == "100Gi"
    assert variables["KUBERNETES_SERVICE_CPU_REQUEST"] == "8"
    assert variables["KUBERNETES_SERVICE_CPU_LIMIT"] == "8"
    assert variables["KUBERNETES_SERVICE_MEMORY_REQUEST"] == "16Gi"
    assert variables["KUBERNETES_SERVICE_MEMORY_LIMIT"] == "16Gi"
    assert variables["KUBERNETES_SERVICE_EPHEMERAL_STORAGE_REQUEST"] == "50Gi"
    assert build["timeout"] == "2h"
    assert "python3 -m idp_sdk._core.prebuilt_images_cli build --max-workers 12" in (
        _script(build)
    )


def test_both_jobs_leave_out_the_same_images(ci, deploy_ci):
    """The publish refuses a layout built with the other setting; keep them equal."""
    assert ci["govcloud_build_images"]["variables"]["IDP_SKIP_DOCKERFILE_IMAGES"] == "1"
    assert "IDP_SKIP_DOCKERFILE_IMAGES=1 " in TRANSFORM_TEST.read_text("utf-8")
    assert "export IDP_SKIP_DOCKERFILE_IMAGES=1" in _script(
        deploy_ci["govcloud_deploy"]
    )


def test_the_deploy_downloads_the_childs_build_artifact_and_names_it(ci, deploy_ci):
    """The deploy is one pipeline below the build, so it names the build's pipeline,
    which the button passes down as PARENT_PIPELINE_ID."""
    deploy = deploy_ci["govcloud_deploy"]
    assert deploy["needs"] == [
        {"pipeline": "$PARENT_PIPELINE_ID", "job": "govcloud_build_images"}
    ]
    assert ci["govcloud_validation"]["variables"] == {
        "PARENT_PIPELINE_ID": "$CI_PIPELINE_ID"
    }
    exports = [line for line in _script(deploy) if "IDP_PREBUILT_IMAGES=" in line]
    assert exports == [f'export IDP_PREBUILT_IMAGES="$CI_PROJECT_DIR/{LAYOUT}"']


def test_teardown_can_run_after_a_failed_deploy_or_test(deploy_ci):
    ci = deploy_ci
    assert ci["govcloud_deploy"]["allow_failure"] is True
    assert ci["govcloud_test"]["allow_failure"] is True
    assert ci["govcloud_teardown"]["needs"] == ["govcloud_deploy", "govcloud_test"]
    assert ci["govcloud_deploy"]["artifacts"]["when"] == "always"
    assert "transform-deploy-state.json" in ci["govcloud_deploy"]["artifacts"]["paths"]


def test_the_deploy_checks_the_layout_before_it_deploys(deploy_ci):
    lines = _script(deploy_ci["govcloud_deploy"])
    verify = next(
        i for i, line in enumerate(lines) if "prebuilt_images_cli verify" in line
    )
    deploy = next(i for i, line in enumerate(lines) if "transform_deploy_test" in line)
    assert verify < deploy


def test_the_deploy_uses_no_docker(deploy_ci):
    deploy = deploy_ci["govcloud_deploy"]
    assert "services" not in deploy
    lines = _script(deploy)
    assert not any("docker.io" in line for line in lines), lines
    assert not any("DOCKER_HOST" in line for line in lines), lines
    assert not any("setup_build_tools.sh" in line for line in lines), lines


#: govcloud_prepare's rules: the request rules, each saying why in
#: GOVCLOUD_TEST_REASON, which govcloud_test_check reads in the child.
PREPARE_RULES = [
    {
        "if": '$GOVCLOUD_CI_ROLE_ARN == null || $GOVCLOUD_CI_ROLE_ARN == ""',
        "when": "never",
    },
    {"if": '$CI_PIPELINE_SOURCE == "schedule"', "when": "never"},
    {
        "if": '$REQUEST_GOVCLOUD_TEST == "true" && '
        '($CI_MERGE_REQUEST_TARGET_BRANCH_NAME == "develop" || '
        '$CI_COMMIT_BRANCH == "develop" || $CI_COMMIT_BRANCH == "main")',
        "variables": {"GOVCLOUD_TEST_REASON": "explicit"},
    },
    {
        "if": '$CI_MERGE_REQUEST_TARGET_BRANCH_NAME == "develop" && '
        "$CI_MERGE_REQUEST_LABELS =~ /(^|,)govcloud-test(,|$)/",
        "variables": {"GOVCLOUD_TEST_REASON": "label"},
    },
    {
        "if": '$CI_MERGE_REQUEST_TARGET_BRANCH_NAME == "develop"',
        "changes": ["VERSION"],
        "variables": {"GOVCLOUD_TEST_REASON": "candidate"},
    },
    {
        "if": '$CI_COMMIT_BRANCH == "develop" && $CI_PIPELINE_SOURCE == "push"',
        "changes": ["VERSION"],
        "variables": {"GOVCLOUD_TEST_REASON": "candidate"},
    },
    # The released commit: `make release` pushes main, and GitLab runs no tag
    # pipeline (see test_request_govcloud_test.py).
    {
        "if": '$CI_COMMIT_BRANCH == "main" && $CI_PIPELINE_SOURCE == "push"',
        "changes": ["VERSION"],
        "variables": {"GOVCLOUD_TEST_REASON": "release"},
    },
    {"when": "never"},
]


def _parent():
    return yaml.safe_load(GITLAB.read_text(encoding="utf-8"))


def test_govcloud_prepare_starts_the_child_by_itself_when_a_test_is_requested():
    """The parent has one GovCloud job, an automatic trigger that is not a gate."""
    parent = _parent()
    trigger = parent["govcloud_prepare"]
    assert trigger["needs"] == []
    assert trigger["allow_failure"] is True
    assert trigger["inherit"] == {"variables": False}
    assert trigger["trigger"] == {
        "include": [{"local": ".gitlab/govcloud.yml"}],
        "strategy": "mirror",
    }
    assert trigger["rules"] == PREPARE_RULES
    # No rule makes it manual or delayed: the build needs no GovCloud access.
    assert "when" not in trigger
    assert all(
        rule.get("when", "on_success") in ("on_success", "never")
        for rule in trigger["rules"]
    )
    # Only the MR's iid and project URL go down, never its free-text title.
    assert trigger["variables"] == {
        "GOVCLOUD_PARENT_MR_IID": "$CI_MERGE_REQUEST_IID",
        "GOVCLOUD_PARENT_MR_PROJECT_URL": "$CI_MERGE_REQUEST_PROJECT_URL",
    }
    triggers = sorted(
        name
        for name, job in parent.items()
        if isinstance(job, dict) and "trigger" in job
    )
    assert triggers == ["govcloud_prepare"]
    # The button and the request moved to the child; none is left here.
    for name in ("govcloud_validation", "govcloud_test_request", "govcloud_deploy"):
        assert name not in parent, name


def test_the_child_checks_builds_asks_and_then_offers_the_button(ci):
    """build after the check, the request and the button only after the build."""
    assert ci["workflow"]["rules"] == [
        {"if": '$CI_PIPELINE_SOURCE == "parent_pipeline"'},
        {"when": "never"},
    ]
    assert _jobs(ci) == {
        "govcloud_test_check",
        "govcloud_build_images",
        "govcloud_test_request",
        "govcloud_validation",
        "govcloud_build_failed_notification",
    }
    check = ci["govcloud_test_check"]
    assert check["needs"] == []
    assert check["script"] == [
        "python3 scripts/sdlc/request_govcloud_test.py --check",
        "echo requested > govcloud_test_check.status",
    ]
    after = {"job": "govcloud_build_images", "artifacts": False}
    assert ci["govcloud_build_images"]["needs"] == [
        {"job": "govcloud_test_check", "artifacts": False}
    ]
    assert ci["govcloud_test_request"]["needs"] == [after]
    assert ci["govcloud_validation"]["needs"] == [after]
    # The build is automatic, like the check and the request; only the button waits.
    for name in (
        "govcloud_test_check",
        "govcloud_build_images",
        "govcloud_test_request",
    ):
        assert ci[name].get("when", "on_success") == "on_success", name
    assert not ci["govcloud_build_images"].get("allow_failure", False)
    for name in _jobs(ci):
        assert "rules" not in ci[name], name
    # A newer push must not cancel the chain somebody is about to be asked to test.
    for name in (
        "govcloud_test_check",
        "govcloud_build_images",
        "govcloud_test_request",
    ):
        assert ci[name].get("interruptible") is False, name


def test_the_govcloud_button_is_manual_and_starts_the_govcloud_jobs_as_its_presser(
    ci, deploy_ci
):
    """A manual trigger job creates its downstream pipeline as whoever plays it,
    which is what the GovCloud runner's access list checks."""
    button = ci["govcloud_validation"]
    assert button["when"] == "manual"
    assert button["allow_failure"] is True
    assert button["inherit"] == {"variables": False}
    assert button["trigger"] == {"include": [{"local": ".gitlab/govcloud-deploy.yml"}]}
    assert deploy_ci["workflow"]["rules"] == [
        {"if": '$CI_PIPELINE_SOURCE == "parent_pipeline"'},
        {"when": "never"},
    ]
    jobs = _jobs(deploy_ci)
    assert jobs == {
        "govcloud_deploy",
        "govcloud_test",
        "govcloud_teardown",
        "govcloud_notification",
    }
    for name in jobs:
        assert "rules" not in deploy_ci[name], name
        assert deploy_ci[name].get("when", "on_success") == "on_success", name
        assert "trigger" not in deploy_ci[name], name
    # Every GovCloud-runner job is in the grandchild, none in the child.
    gov = {
        name
        for config in (ci, deploy_ci)
        for name in _jobs(config)
        if "gov:amd64" in (config[name].get("tags") or [])
    }
    assert gov == {"govcloud_deploy", "govcloud_test", "govcloud_teardown"}
    assert gov <= jobs
    for name in jobs - {"govcloud_notification"}:
        assert deploy_ci[name].get("interruptible") is False, name
    names = [_jobs(_parent()), _jobs(ci), jobs]
    assert (
        not names[0] & names[1] and not names[0] & names[2] and not names[1] & names[2]
    )


#: What playing a manual job looks like from code: the jobs API's play endpoint,
#: glab's commands that play one, and python-gitlab's method.
PRESS_PATTERNS = re.compile(
    r"/jobs/[^/\s\"']+/play\b|glab\s+(?:ci|job)\s+(?:trigger|play)\b|\.play\(\s*\)"
)


def test_nothing_in_the_tree_presses_the_govcloud_button():
    """Automation never plays govcloud_validation: only a person on the GovCloud
    access list does. No CI file, script or make target plays any manual job, so a
    change that starts to play one fails here and has to argue with the rule."""
    scopes = (".gitlab-ci.yml", ".gitlab/", "scripts/", "Makefile", "make/")
    candidates = [
        path
        for path in tracked_paths(ROOT, "*")
        if path.relative_to(ROOT).as_posix().startswith(scopes)
    ]
    assert any(p.name == "request_govcloud_test.py" for p in candidates)
    hits = []
    this_file = Path(__file__).resolve()
    for path in candidates:
        name = path.relative_to(ROOT).as_posix()
        if path.resolve() == this_file or path.suffix in {".png", ".jpg", ".mp4"}:
            continue
        try:
            body = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        hits += [f"{name}: {m.group(0)}" for m in PRESS_PATTERNS.finditer(body)]
    assert not hits, hits
    # The rule is written where an editor of the pipeline reads it.
    for path in (GITLAB, GOVCLOUD):
        assert "AUTOMATION NEVER PRESSES govcloud_validation" in path.read_text("utf-8")


def test_the_press_patterns_match_what_they_name():
    for text in (
        'glab api -X POST "projects/1/jobs/123/play"',
        "curl -X POST https://example.invalid/api/v4/projects/1/jobs/$ID/play",
        "glab ci trigger govcloud_validation",
        "job.play()",
    ):
        assert PRESS_PATTERNS.search(text), text
    for text in ("player", "govcloud_validation (MANUAL)", "the play button"):
        assert not PRESS_PATTERNS.search(text), text


def test_child_uses_the_same_setup_and_runner_defaults_as_the_parent(ci, deploy_ci):
    parent = yaml.safe_load(GITLAB.read_text(encoding="utf-8"))
    for key in (
        "variables",
        ".python_setup",
        ".node_setup",
        ".docker_in_docker_service",
        ".wait_for_docker_daemon",
    ):
        assert ci[key] == parent[key], key
    # The grandchild runs no Docker, so it carries no Docker fragments.
    for key in ("variables", ".python_setup", ".node_setup"):
        assert deploy_ci[key] == parent[key], key
    assert ".docker_in_docker_service" not in deploy_ci
    # The children's jobs run on the parent's default image.
    for config in (ci, deploy_ci):
        assert config["default"]["image"] == parent["image"]
        assert config["default"]["timeout"] == parent["default"]["timeout"]
        assert config["stages"] == ["integration_tests", "notify"]


@pytest.mark.parametrize("requested", [True, False])
def test_a_failed_image_build_is_reported_and_fails_the_child(ci, tmp_path, requested):
    """A failed build skips the whole chain, so its own job posts the FAIL.

    The job also starts when the check found no request, and perhaps when the
    build was only skipped, so without the check's marker it posts nothing."""
    import http.server
    import json
    import textwrap
    import threading

    job = ci["govcloud_build_failed_notification"]
    assert job["when"] == "on_failure"
    assert job["needs"] == [
        {"job": "govcloud_test_check", "artifacts": True},
        {"job": "govcloud_build_images", "artifacts": False},
    ]
    assert job["stage"] == "notify"
    check = ci["govcloud_test_check"]
    assert check["artifacts"]["paths"] == ["govcloud_test_check.status"]
    # The marker is written after --check, so only a passing check writes it.
    assert check["script"][-1] == "echo requested > govcloud_test_check.status"
    assert check["script"].index(check["script"][-1]) > 0
    (step,) = job["script"]
    body = re.search(r"<<'PY'\n(.*?)\n\s*PY\s*$", step, re.S | re.M).group(1)
    script = tmp_path / "build_failed.py"
    script.write_text(textwrap.dedent(body))
    if requested:
        (tmp_path / "govcloud_test_check.status").write_text("requested\n")
    posted = []

    class Hook(http.server.BaseHTTPRequestHandler):
        def do_POST(self):  # noqa: N802 - the stdlib's handler name
            posted.append(
                json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            )
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Hook)
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    env = {
        "PATH": "/usr/bin:/bin",
        "CI_COMMIT_SHA": "abcdef123456",
        "CI_PIPELINE_URL": "https://pipeline/1",
        "SLACK_WEBHOOK_URL": f"http://127.0.0.1:{server.server_port}/hook",
        "NO_PROXY": "127.0.0.1",
        "no_proxy": "127.0.0.1",
    }
    result = subprocess.run(
        [sys.executable, "-S", str(script)], cwd=tmp_path, env=env, capture_output=True
    )
    thread.join(2 if not requested else 10)
    server.server_close()
    if not requested:
        assert result.returncode == 0, result.stderr
        assert posted == []
        assert b"No GovCloud test was requested" in result.stdout
        return
    assert result.returncode != 0
    (payload,) = posted
    assert payload["status"] == "GovCloud integration tests (FAIL)"
    assert payload["commit"] == "abcdef12"
    assert "image build failed" in payload["summary"]
    # Nothing is waiting for a GovCloud tester: the button is never offered.
    assert "no GovCloud test is waiting to be pressed" in payload["summary"]
    assert "govcloud_validation was not offered" in payload["summary"]
    assert "\n" not in payload["summary"]
