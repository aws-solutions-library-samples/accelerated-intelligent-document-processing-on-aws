# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The GovCloud deploy test publishes images built on a commercial runner.

The `gov:amd64` runner cannot start the docker-in-docker service (its pods have no
CAP_SYS_ADMIN), so `govcloud_build_images` builds the image layout on the
privileged `sandbox:amd64` runner and `govcloud_deploy` publishes it through
`IDP_PREBUILT_IMAGES` with no Docker at all. These tests read `.gitlab-ci.yml` and
hold the parts of that arrangement a later edit could break without any job
failing until someone presses the GovCloud button.

What this does not cover, so a green run is not over-read: nothing here starts a
GitLab job, a runner or a daemon, and nothing here proves the GovCloud runner
accepts the job; the publish side of the contract is tested in
`lib/idp_sdk/tests/unit/test_prebuilt_images.py`.
"""

from pathlib import Path

import pytest
import yaml

from idp_sdk._core.prebuilt_images import SCAN_INPUTS, work_dir_for

ROOT = Path(__file__).resolve().parents[2]
GITLAB = ROOT / ".gitlab-ci.yml"
GOVCLOUD = ROOT / ".gitlab" / "govcloud.yml"
TRANSFORM_TEST = ROOT / "scripts" / "sdlc" / "transform_deploy_test.py"
LAYOUT = ".aws-sam/images/oci"

pytestmark = pytest.mark.unit


def _ci():
    return yaml.safe_load(GOVCLOUD.read_text(encoding="utf-8"))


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


def test_both_jobs_leave_out_the_same_images(ci):
    """The publish refuses a layout built with the other setting; keep them equal."""
    assert ci["govcloud_build_images"]["variables"]["IDP_SKIP_DOCKERFILE_IMAGES"] == "1"
    assert "IDP_SKIP_DOCKERFILE_IMAGES=1 " in TRANSFORM_TEST.read_text("utf-8")
    assert "export IDP_SKIP_DOCKERFILE_IMAGES=1" in _script(ci["govcloud_deploy"])


def test_the_deploy_needs_the_build_artifact_and_names_it(ci):
    deploy = ci["govcloud_deploy"]
    assert {"job": "govcloud_build_images", "artifacts": True} in deploy["needs"]
    exports = [line for line in _script(deploy) if "IDP_PREBUILT_IMAGES=" in line]
    assert exports == [f'export IDP_PREBUILT_IMAGES="$CI_PROJECT_DIR/{LAYOUT}"']


def test_teardown_can_run_after_a_failed_deploy_or_test(ci):
    assert ci["govcloud_deploy"]["allow_failure"] is True
    assert ci["govcloud_test"]["allow_failure"] is True
    assert ci["govcloud_teardown"]["needs"] == ["govcloud_deploy", "govcloud_test"]
    assert ci["govcloud_deploy"]["artifacts"]["when"] == "always"
    assert "transform-deploy-state.json" in ci["govcloud_deploy"]["artifacts"]["paths"]


def test_the_deploy_checks_the_layout_before_it_deploys(ci):
    lines = _script(ci["govcloud_deploy"])
    verify = next(
        i for i, line in enumerate(lines) if "prebuilt_images_cli verify" in line
    )
    deploy = next(i for i, line in enumerate(lines) if "transform_deploy_test" in line)
    assert verify < deploy


def test_the_deploy_uses_no_docker(ci):
    deploy = ci["govcloud_deploy"]
    assert "services" not in deploy
    lines = _script(deploy)
    assert not any("docker.io" in line for line in lines), lines
    assert not any("DOCKER_HOST" in line for line in lines), lines
    assert not any("setup_build_tools.sh" in line for line in lines), lines


def test_govcloud_validation_has_one_optional_manual_trigger():
    parent = yaml.safe_load(GITLAB.read_text(encoding="utf-8"))
    trigger = parent["govcloud_validation"]
    assert trigger["needs"] == []
    assert trigger["inherit"] == {"variables": False}
    assert trigger["trigger"] == {
        "include": [{"local": ".gitlab/govcloud.yml"}],
        "strategy": "mirror",
    }
    assert trigger["rules"] == [
        {
            "if": '$GOVCLOUD_CI_ROLE_ARN == null || $GOVCLOUD_CI_ROLE_ARN == ""',
            "when": "never",
        },
        {
            "if": '$CI_MERGE_REQUEST_TARGET_BRANCH_NAME == "develop"',
            "when": "manual",
            "allow_failure": True,
        },
        {
            "if": '$CI_COMMIT_BRANCH == "develop" && $CI_PIPELINE_SOURCE != "schedule"',
            "when": "manual",
            "allow_failure": True,
        },
        # The released commit: `make release` pushes main, and GitLab runs no
        # tag pipeline (see govcloud_test_request).
        {
            "if": '$CI_COMMIT_BRANCH == "main" && $CI_PIPELINE_SOURCE != "schedule"',
            "when": "manual",
            "allow_failure": True,
        },
        {"when": "never"},
    ]
    child = yaml.safe_load(GOVCLOUD.read_text(encoding="utf-8"))
    assert child["workflow"]["rules"] == [
        {"if": '$CI_PIPELINE_SOURCE == "parent_pipeline"'},
        {"when": "never"},
    ]
    jobs = {
        name for name, job in child.items() if isinstance(job, dict) and "script" in job
    }
    assert jobs == {
        "govcloud_build_images",
        "govcloud_deploy",
        "govcloud_test",
        "govcloud_teardown",
        "govcloud_notification",
        "govcloud_build_failed_notification",
    }
    assert jobs.isdisjoint(parent)
    for name in jobs - {"govcloud_build_failed_notification"}:
        assert child[name].get("when", "on_success") == "on_success"
    for name in jobs:
        assert "rules" not in child[name]
    assert not child["govcloud_build_images"].get("allow_failure", False)
    # A newer push must not cancel a run somebody started by hand.
    for name in jobs - {"govcloud_notification", "govcloud_build_failed_notification"}:
        assert child[name].get("interruptible") is False, name


def test_child_uses_the_same_setup_and_runner_defaults_as_the_parent(ci):
    parent = yaml.safe_load(GITLAB.read_text(encoding="utf-8"))
    for key in (
        "variables",
        ".python_setup",
        ".node_setup",
        ".docker_in_docker_service",
        ".wait_for_docker_daemon",
    ):
        assert ci[key] == parent[key], key
    # The child's jobs run on the parent's default image.
    assert ci["default"]["image"] == parent["image"]
    assert ci["default"]["timeout"] == parent["default"]["timeout"]


def test_a_failed_image_build_is_reported_and_fails_the_child(ci, tmp_path):
    """A failed build skips the whole chain, so its own job posts the FAIL."""
    import http.server
    import json
    import re
    import subprocess
    import sys
    import textwrap
    import threading

    job = ci["govcloud_build_failed_notification"]
    assert job["when"] == "on_failure"
    assert job["needs"] == [{"job": "govcloud_build_images", "artifacts": False}]
    assert job["stage"] == "notify"
    (step,) = job["script"]
    body = re.search(r"<<'PY'\n(.*?)\n\s*PY\s*$", step, re.S | re.M).group(1)
    script = tmp_path / "build_failed.py"
    script.write_text(textwrap.dedent(body))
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
    thread.join(10)
    server.server_close()
    assert result.returncode != 0
    (payload,) = posted
    assert payload["status"] == "GovCloud integration tests (FAIL)"
    assert payload["commit"] == "abcdef12"
    assert "image build failed" in payload["summary"]
    assert "\n" not in payload["summary"]
