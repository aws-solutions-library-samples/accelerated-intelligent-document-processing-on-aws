# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Tests for scripts/sdlc/request_govcloud_test.py and its GitLab job.

The script asks the GovCloud testers, in Slack, to start the manual GovCloud test on
one pipeline. What matters: it posts for a final version or an explicit request and
stays quiet otherwise, every payload value is a string (a Slack workflow variable is
one), a missing or failing webhook never fails the job, and the webhook URL is never
printed. The job's rules must never ask for a GovCloud button the pipeline lacks.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from unittest import mock

import pytest
import yaml

SCRIPTS = Path(__file__).resolve().parents[1]
REPO_ROOT = SCRIPTS.parent
if str(SCRIPTS / "sdlc") not in sys.path:
    sys.path.insert(0, str(SCRIPTS / "sdlc"))

import request_govcloud_test as rgt  # noqa: E402
from gitlab_rules import predicate  # noqa: E402
from test_ci_gate_parity import SHARED_GATES  # noqa: E402

REQUEST_HOOK = "https://hooks.example.invalid/request/SECRET-REQUEST-TOKEN"
RESULT_HOOK = "https://hooks.example.invalid/result/SECRET-RESULT-TOKEN"

BASE_ENV = {
    "CI_PIPELINE_URL": "https://gitlab.example.invalid/group/project/-/pipelines/42",
    "CI_COMMIT_SHA": "0123456789abcdef0123456789abcdef01234567",
    "CI_COMMIT_REF_NAME": "develop",
    "GOVCLOUD_REQUEST_WEBHOOK_URL": REQUEST_HOOK,
}


def _version(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "VERSION"
    path.write_text(text + "\n")
    return path


def _run(tmp_path, env, version="0.7.1", argv=(), status=200):
    """Run main() with the opener mocked; return (exit code, posted payloads, urls)."""
    posted: list[dict] = []
    urls: list[str] = []

    def fake_open(request, timeout):
        assert timeout == 15
        urls.append(request.full_url)
        posted.append(json.loads(request.data.decode()))
        return _answer(status)

    with mock.patch.object(rgt, "_OPENER") as opener:
        opener.open.side_effect = fake_open
        code = rgt.main(list(argv), env=env, version_file=_version(tmp_path, version))
    return code, posted, urls


def _answer(status: int) -> mock.MagicMock:
    response = mock.MagicMock()
    response.__enter__.return_value.status = status
    return response


@pytest.mark.unit
def test_a_final_version_posts_the_request_contract(tmp_path, capsys):
    code, posted, urls = _run(tmp_path, dict(BASE_ENV), "1.2.3")
    assert code == 0
    assert urls == [REQUEST_HOOK]
    (payload,) = posted
    assert tuple(payload) == rgt.REQUEST_KEYS
    assert payload == {
        "status": "GovCloud test needed: release candidate",
        "version": "1.2.3",
        "commit": "01234567",
        "branch": "develop",
        "pipeline_url": BASE_ENV["CI_PIPELINE_URL"],
        "mr_url": "",
        "reason": "release candidate v1.2.3",
        "instructions": rgt.INSTRUCTIONS,
    }
    assert "posted" in capsys.readouterr().out


@pytest.mark.unit
@pytest.mark.parametrize(
    ("extra", "status", "reason"),
    [
        # The release: the main push `make release` makes.
        (
            {"CI_COMMIT_BRANCH": "main", "CI_COMMIT_REF_NAME": "main"},
            "GovCloud test needed: release",
            "release v1.2.3",
        ),
        # A tag pipeline, should one ever exist, is a release too.
        (
            {"CI_COMMIT_TAG": "v1.2.3", "CI_COMMIT_REF_NAME": "v1.2.3"},
            "GovCloud test needed: release",
            "release v1.2.3",
        ),
        # The release candidate on develop and on an MR to it.
        (
            {"CI_COMMIT_BRANCH": "develop"},
            "GovCloud test needed: release candidate",
            "release candidate v1.2.3",
        ),
        (
            {"CI_MERGE_REQUEST_IID": "3", "CI_COMMIT_REF_NAME": "feature/x"},
            "GovCloud test needed: release candidate",
            "release candidate v1.2.3",
        ),
        # A tag that is not a release tag does not make a release.
        (
            {"CI_COMMIT_TAG": "v1.2.3-docs"},
            "GovCloud test needed: release candidate",
            "release candidate v1.2.3",
        ),
        (
            {"CI_COMMIT_BRANCH": "main", "REQUEST_GOVCLOUD_TEST": "true"},
            "GovCloud test needed: requested",
            "requested via REQUEST_GOVCLOUD_TEST",
        ),
    ],
)
def test_the_release_and_the_candidate_are_told_apart(tmp_path, extra, status, reason):
    _, (payload,), _ = _run(tmp_path, {**BASE_ENV, **extra}, "1.2.3")
    assert payload["status"] == status
    assert payload["reason"] == reason


@pytest.mark.unit
def test_main_with_a_dev_version_stays_quiet(tmp_path):
    env = {**BASE_ENV, "CI_COMMIT_BRANCH": "main"}
    _, posted, _ = _run(tmp_path, env, "1.2.4.dev1")
    assert posted == []


@pytest.mark.unit
def test_the_fallback_status_names_the_kind_and_says_it_is_a_request(tmp_path):
    env = {k: v for k, v in BASE_ENV.items() if k != "GOVCLOUD_REQUEST_WEBHOOK_URL"}
    env.update(SLACK_WEBHOOK_URL=RESULT_HOOK, CI_COMMIT_BRANCH="main")
    _, (payload,), _ = _run(tmp_path, env, "1.2.3")
    assert (
        payload["status"] == "GovCloud test needed: release (a request, not a result)"
    )
    assert payload["summary"].startswith("release v1.2.3:")


@pytest.mark.unit
@pytest.mark.parametrize("version", ["0.7.2.dev1", "0.7.2rc1", "0.7.2-rc.1", "1.2", ""])
def test_a_dev_or_rc_version_stays_quiet(tmp_path, capsys, version):
    code, posted, _ = _run(tmp_path, dict(BASE_ENV), version)
    assert code == 0
    assert posted == []
    assert "No GovCloud test request" in capsys.readouterr().out


@pytest.mark.unit
def test_a_missing_version_file_stays_quiet(tmp_path):
    with mock.patch.object(rgt, "_OPENER") as opener:
        code = rgt.main([], env=dict(BASE_ENV), version_file=tmp_path / "absent")
    assert code == 0
    opener.open.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        ({"REQUEST_GOVCLOUD_TEST": "true"}, "requested via REQUEST_GOVCLOUD_TEST"),
        (
            {"CI_MERGE_REQUEST_LABELS": "bug,govcloud-test"},
            "requested via govcloud-test label",
        ),
        (
            {"CI_MERGE_REQUEST_LABELS": "govcloud-test"},
            "requested via govcloud-test label",
        ),
    ],
)
def test_an_explicit_request_posts_on_a_dev_version(tmp_path, extra, reason):
    code, posted, _ = _run(tmp_path, {**BASE_ENV, **extra}, "0.7.2.dev1")
    assert code == 0
    (payload,) = posted
    assert payload["reason"] == reason
    assert payload["version"] == "0.7.2.dev1"


@pytest.mark.unit
@pytest.mark.parametrize(
    "extra",
    [
        {"REQUEST_GOVCLOUD_TEST": "false"},
        {"REQUEST_GOVCLOUD_TEST": "1"},
        {"CI_MERGE_REQUEST_LABELS": "no-govcloud-test,govcloud-testing"},
    ],
)
def test_a_near_miss_is_not_a_request(tmp_path, extra):
    _, posted, _ = _run(tmp_path, {**BASE_ENV, **extra}, "0.7.2.dev1")
    assert posted == []


@pytest.mark.unit
def test_the_merge_request_url_is_built_when_present(tmp_path):
    env = {
        **BASE_ENV,
        "CI_COMMIT_REF_NAME": "feature/x",
        "CI_MERGE_REQUEST_IID": "17",
        "CI_MERGE_REQUEST_PROJECT_URL": "https://gitlab.example.invalid/group/project/",
        "CI_MERGE_REQUEST_TITLE": "Prepare 1.2.3",
    }
    _, (payload,), _ = _run(tmp_path, env, "1.2.3")
    assert payload["mr_url"] == (
        "https://gitlab.example.invalid/group/project/-/merge_requests/17"
    )
    assert payload["branch"] == "feature/x"
    assert payload["reason"] == "release candidate v1.2.3 (Prepare 1.2.3)"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("extra", "version", "shown"),
    [
        # An explicit request posts whatever VERSION holds, so markup can be in it.
        ({"REQUEST_GOVCLOUD_TEST": "true"}, "<@U123>", "unknown"),
        # Not a version shape at all: never posted as written.
        ({"REQUEST_GOVCLOUD_TEST": "true"}, "evil.example/x", "unknown"),
        ({"REQUEST_GOVCLOUD_TEST": "true"}, "0.7.2.dev1", "0.7.2.dev1"),
        # The release-candidate path, whose reason interpolates VERSION.
        ({}, "1.2.3", "1.2.3"),
    ],
)
def test_author_controlled_text_cannot_mention_or_link(tmp_path, extra, version, shown):
    """The MR title, branch and VERSION reach the channel only as plain words."""
    env = {
        **BASE_ENV,
        "CI_MERGE_REQUEST_TITLE": "Fix <!channel> and <https://evil.example|docs> @here &amp; "
        + "x" * 300,
        "CI_COMMIT_REF_NAME": "feature/a@b<c>\u202e\u200b",
        **extra,
    }
    _, (payload,), _ = _run(tmp_path, env, version)
    for key in ("reason", "branch", "version"):
        assert not set("<>&@|\u202e\u200b") & set(payload[key]), (key, payload[key])
    assert payload["branch"] == "feature/a b c"
    assert payload["version"] == shown
    title_part = payload["reason"].split("(", 1)[1]
    assert len(title_part) <= rgt.PLAIN_LIMIT + 1
    assert title_part.endswith("...)")


@pytest.mark.unit
@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("see https://evil.example/x now", "see https evil example/x now"),
        ("visit evil.example.", "visit evil example."),
        ("Prepare 1.2.3 for release.", "Prepare 1.2.3 for release."),
        ("v1.2.3", "v1.2.3"),
    ],
)
def test_plain_leaves_no_bare_url_or_domain_to_link(text, expected):
    assert rgt.plain(text) == expected


@pytest.mark.unit
def test_the_merge_request_url_is_empty_without_an_iid(tmp_path):
    env = {
        **BASE_ENV,
        "CI_MERGE_REQUEST_PROJECT_URL": "https://gitlab.example.invalid/p",
    }
    _, (payload,), _ = _run(tmp_path, env, "1.2.3")
    assert payload["mr_url"] == ""


@pytest.mark.unit
def test_a_missing_webhook_exits_zero_without_posting(tmp_path, capsys):
    env = {k: v for k, v in BASE_ENV.items() if k != "GOVCLOUD_REQUEST_WEBHOOK_URL"}
    code, posted, _ = _run(tmp_path, env, "1.2.3")
    assert code == 0
    assert posted == []
    assert "not set" in capsys.readouterr().out


@pytest.mark.unit
def test_it_falls_back_to_the_result_workflow_in_that_workflows_keys(tmp_path):
    env = {k: v for k, v in BASE_ENV.items() if k != "GOVCLOUD_REQUEST_WEBHOOK_URL"}
    env["SLACK_WEBHOOK_URL"] = RESULT_HOOK
    env["CI_MERGE_REQUEST_IID"] = "17"
    env["CI_MERGE_REQUEST_PROJECT_URL"] = "https://gitlab.example.invalid/p"
    _, (payload,), urls = _run(tmp_path, env, "1.2.3")
    assert urls == [RESULT_HOOK]
    # The keys govcloud_notification sends, so the existing workflow renders it.
    assert set(payload) == {"status", "commit", "job_url", "summary"}
    assert "request" in payload["status"] and "not a result" in payload["status"]
    assert payload["job_url"] == BASE_ENV["CI_PIPELINE_URL"]
    assert "release candidate v1.2.3" in payload["summary"]
    assert "/-/merge_requests/17" in payload["summary"]
    assert "govcloud_validation" in payload["summary"]


@pytest.mark.unit
def test_the_dedicated_webhook_wins_over_the_fallback(tmp_path):
    env = {**BASE_ENV, "SLACK_WEBHOOK_URL": RESULT_HOOK}
    _, _, urls = _run(tmp_path, env, "1.2.3")
    assert urls == [REQUEST_HOOK]


@pytest.mark.unit
@pytest.mark.parametrize("hook", ["GOVCLOUD_REQUEST_WEBHOOK_URL", "SLACK_WEBHOOK_URL"])
def test_every_payload_value_is_a_string(tmp_path, hook):
    # Nothing but the webhook and an explicit request: every CI variable absent.
    env = {hook: REQUEST_HOOK, "REQUEST_GOVCLOUD_TEST": "true"}
    _, (payload,), _ = _run(tmp_path, env, "")
    assert payload
    assert all(isinstance(value, str) for value in payload.values()), payload


@pytest.mark.unit
@pytest.mark.parametrize(
    "error",
    [OSError("boom " + REQUEST_HOOK), ValueError("unknown url type: " + REQUEST_HOOK)],
)
def test_a_failed_post_exits_zero_and_never_prints_the_webhook(tmp_path, capsys, error):
    with mock.patch.object(rgt, "_OPENER") as opener:
        opener.open.side_effect = error
        code = rgt.main(
            [], env=dict(BASE_ENV), version_file=_version(tmp_path, "1.2.3")
        )
    assert code == 0
    out = capsys.readouterr()
    assert "not posted" in out.out
    assert "SECRET-REQUEST-TOKEN" not in out.out + out.err


@pytest.mark.unit
@pytest.mark.parametrize("argv", [[], ["--dry-run"]])
@pytest.mark.parametrize("hook", ["GOVCLOUD_REQUEST_WEBHOOK_URL", "SLACK_WEBHOOK_URL"])
def test_the_webhook_is_never_printed(tmp_path, capsys, argv, hook):
    env = {k: v for k, v in BASE_ENV.items() if k != "GOVCLOUD_REQUEST_WEBHOOK_URL"}
    env[hook] = REQUEST_HOOK
    _run(tmp_path, env, "1.2.3", argv)
    out = capsys.readouterr()
    assert "SECRET-REQUEST-TOKEN" not in out.out + out.err


@pytest.mark.unit
def test_a_non_https_webhook_is_refused_without_posting(tmp_path, capsys):
    env = {**BASE_ENV, "GOVCLOUD_REQUEST_WEBHOOK_URL": "http://hooks.example.invalid/x"}
    code, posted, _ = _run(tmp_path, env, "1.2.3")
    assert code == 0
    assert posted == []
    assert "hooks.example.invalid" not in capsys.readouterr().out


@pytest.mark.unit
@pytest.mark.parametrize(
    "url",
    [
        "https://user:pass@hooks.example.invalid/x",
        "https://hooks.example.invalid/x#fragment",
        "https:///no-host",
        "https://hooks.example.invalid/a b",
        "https://hooks.example.invalid:99999/x",
    ],
)
def test_an_unusable_webhook_is_refused_without_posting(tmp_path, capsys, url):
    env = {**BASE_ENV, "GOVCLOUD_REQUEST_WEBHOOK_URL": url}
    code, posted, _ = _run(tmp_path, env, "1.2.3")
    assert code == 0
    assert posted == []
    assert "hooks.example.invalid" not in capsys.readouterr().out


@pytest.mark.unit
def test_a_non_2xx_answer_is_reported_and_exits_zero(tmp_path, capsys):
    code, posted, _ = _run(tmp_path, dict(BASE_ENV), "1.2.3", status=302)
    assert code == 0
    assert len(posted) == 1
    out = capsys.readouterr().out
    assert "Slack answered 302" in out
    assert "posted through" not in out
    assert "SECRET-REQUEST-TOKEN" not in out


@pytest.mark.unit
def test_an_http_error_is_reported_by_code_and_exits_zero(tmp_path, capsys):
    import io
    from urllib.error import HTTPError

    error = HTTPError(REQUEST_HOOK, 404, "gone " + REQUEST_HOOK, None, io.BytesIO(b"x"))  # type: ignore[arg-type]
    with mock.patch.object(rgt, "_OPENER") as opener:
        opener.open.side_effect = error
        code = rgt.main(
            [], env=dict(BASE_ENV), version_file=_version(tmp_path, "1.2.3")
        )
    assert code == 0
    out = capsys.readouterr().out
    assert "Slack answered 404" in out
    assert "SECRET-REQUEST-TOKEN" not in out


@pytest.mark.unit
def test_a_redirect_is_never_followed():
    """The real opener refuses a redirect, so the post cannot leave the named host."""
    import urllib.request

    handler = rgt._RedirectRefused()
    request = urllib.request.Request(REQUEST_HOOK, data=b"{}", method="POST")
    assert (
        handler.redirect_request(
            request, None, 302, "Found", {}, "https://elsewhere.invalid/"
        )
        is None
    )
    assert any(isinstance(h, rgt._RedirectRefused) for h in rgt._OPENER.handlers)


@pytest.mark.unit
def test_dry_run_prints_the_payload_and_posts_nothing(tmp_path, capsys):
    code, posted, _ = _run(tmp_path, dict(BASE_ENV), "1.2.3", ["--dry-run"])
    assert code == 0
    assert posted == []
    out = capsys.readouterr().out
    assert "GOVCLOUD_REQUEST_WEBHOOK_URL" in out
    payload = json.loads(out[out.index("{") :])
    assert payload["reason"] == "release candidate v1.2.3"


@pytest.mark.unit
def test_dry_run_with_no_webhook_says_so(tmp_path, capsys):
    env = {k: v for k, v in BASE_ENV.items() if k != "GOVCLOUD_REQUEST_WEBHOOK_URL"}
    code, posted, _ = _run(tmp_path, env, "1.2.3", ["--dry-run"])
    assert code == 0 and posted == []
    assert "unset" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# The GitLab job: it exists only where the govcloud_validation button does.
# --------------------------------------------------------------------------- #

#: The button the request asks testers to press, in .gitlab-ci.yml. It starts the
#: child pipeline in .gitlab/govcloud.yml, which holds the GovCloud jobs.
BUTTON = "govcloud_validation"
FOLLOW_UPS = (
    "govcloud_deploy",
    "govcloud_test",
    "govcloud_teardown",
    "govcloud_notification",
)


def _ci() -> dict:
    return yaml.safe_load((REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))


def _child() -> dict:
    return yaml.safe_load(
        (REPO_ROOT / ".gitlab" / "govcloud.yml").read_text(encoding="utf-8")
    )


def _outcome(rules: list[dict], env: dict[str, str], changed: set[str]) -> str:
    """The first matching rule's `when`, as GitLab picks it.

    `rules:if` is read by :mod:`gitlab_rules`, whose grammar the story-job tests
    pin. `changes:` is read against ``changed``, the paths the
    pipeline's comparison covers: an MR's diff, a push's diff, or, for a source
    GitLab treats `changes` as always true for (web, api), every path a case names.
    """
    for rule in rules:
        if "if" in rule and not predicate(str(rule["if"]))(env):
            continue
        if "changes" in rule and not set(rule["changes"]) & changed:
            continue
        return rule.get("when", "on_success")
    return "never"


ROLE = {"GOVCLOUD_CI_ROLE_ARN": "arn:aws-us-gov:iam::role-placeholder"}
MR = {
    "CI_PIPELINE_SOURCE": "merge_request_event",
    "CI_MERGE_REQUEST_TARGET_BRANCH_NAME": "develop",
}
DEVELOP_PUSH = {"CI_PIPELINE_SOURCE": "push", "CI_COMMIT_BRANCH": "develop"}
MAIN_PUSH = {"CI_PIPELINE_SOURCE": "push", "CI_COMMIT_BRANCH": "main"}

PIPELINES = {
    "mr, VERSION changed": ({**ROLE, **MR}, {"VERSION"}, True),
    "mr, other change": ({**ROLE, **MR}, {"src/x.py"}, False),
    "mr, label": (
        {**ROLE, **MR, "CI_MERGE_REQUEST_LABELS": "a,govcloud-test"},
        set(),
        True,
    ),
    "mr, near-miss label": (
        {**ROLE, **MR, "CI_MERGE_REQUEST_LABELS": "no-govcloud-test"},
        set(),
        False,
    ),
    "mr, explicit": ({**ROLE, **MR, "REQUEST_GOVCLOUD_TEST": "true"}, set(), True),
    "mr to main": (
        {
            **ROLE,
            "CI_PIPELINE_SOURCE": "merge_request_event",
            "CI_MERGE_REQUEST_TARGET_BRANCH_NAME": "main",
        },
        {"VERSION"},
        False,
    ),
    "develop push, VERSION changed": ({**ROLE, **DEVELOP_PUSH}, {"VERSION"}, True),
    "develop push, other change": ({**ROLE, **DEVELOP_PUSH}, {"docs/x.md"}, False),
    "develop web, explicit": (
        {
            **ROLE,
            "CI_PIPELINE_SOURCE": "web",
            "CI_COMMIT_BRANCH": "develop",
            "REQUEST_GOVCLOUD_TEST": "true",
        },
        set(),
        True,
    ),
    # `changes` is always true off push and MR events, so this must not match.
    "develop web, no request": (
        {**ROLE, "CI_PIPELINE_SOURCE": "web", "CI_COMMIT_BRANCH": "develop"},
        {"VERSION"},
        False,
    ),
    "develop schedule, explicit": (
        {
            **ROLE,
            "CI_PIPELINE_SOURCE": "schedule",
            "CI_COMMIT_BRANCH": "develop",
            "REQUEST_GOVCLOUD_TEST": "true",
        },
        {"VERSION"},
        False,
    ),
    "feature branch push, explicit": (
        {
            **ROLE,
            "CI_PIPELINE_SOURCE": "push",
            "CI_COMMIT_BRANCH": "feature/x",
            "REQUEST_GOVCLOUD_TEST": "true",
        },
        {"VERSION"},
        False,
    ),
    # The release: `make release` pushes the --no-ff merge to main.
    "main push, VERSION changed": ({**ROLE, **MAIN_PUSH}, {"VERSION"}, True),
    "main push, other change": ({**ROLE, **MAIN_PUSH}, {"README.md"}, False),
    "main web, no request": (
        {**ROLE, "CI_PIPELINE_SOURCE": "web", "CI_COMMIT_BRANCH": "main"},
        {"VERSION"},
        False,
    ),
    "main web, explicit": (
        {
            **ROLE,
            "CI_PIPELINE_SOURCE": "web",
            "CI_COMMIT_BRANCH": "main",
            "REQUEST_GOVCLOUD_TEST": "true",
        },
        set(),
        True,
    ),
    "main schedule": (
        {
            **ROLE,
            "CI_PIPELINE_SOURCE": "schedule",
            "CI_COMMIT_BRANCH": "main",
            "REQUEST_GOVCLOUD_TEST": "true",
        },
        {"VERSION"},
        False,
    ),
    # Never reached today (the workflow admits no tag pipeline, see below), and
    # the job would not exist in one either.
    "release tag": (
        {**ROLE, "CI_PIPELINE_SOURCE": "push", "CI_COMMIT_TAG": "v1.2.3"},
        {"VERSION"},
        False,
    ),
    "no role, mr VERSION": ({**MR}, {"VERSION"}, False),
    "empty role, develop explicit": (
        {**DEVELOP_PUSH, "GOVCLOUD_CI_ROLE_ARN": "", "REQUEST_GOVCLOUD_TEST": "true"},
        {"VERSION"},
        False,
    ),
}


@pytest.mark.unit
@pytest.mark.parametrize("name", sorted(PIPELINES))
def test_the_request_job_exists_only_where_the_deploy_button_does(name):
    env, changed, expected = PIPELINES[name]
    ci = _ci()
    request = _outcome(ci["govcloud_test_request"]["rules"], env, changed)
    button = _outcome(ci[BUTTON]["rules"], env, changed)
    assert (request != "never") is expected, (name, request)
    if request != "never":
        assert button == "manual", f"{name}: a request with no {BUTTON} button"
        # The rest of the chain exists too, so the result reaches Slack: the child
        # pipeline's jobs carry no rules of their own, so the button starts them all.
        child = _child()
        for follow_up in FOLLOW_UPS:
            assert "rules" not in child[follow_up], f"{name}: {follow_up} has rules"


@pytest.mark.unit
def test_the_deploy_button_on_main_stays_manual_and_off_schedules():
    """The GovCloud button also exists on main, and is still manual there."""
    rules = _ci()[BUTTON]["rules"]
    main_push = _outcome(rules, {**ROLE, **MAIN_PUSH}, set())
    assert main_push == "manual"
    for rule in rules:
        assert rule.get("when") in ("manual", "never"), rule
    schedule = {**ROLE, "CI_PIPELINE_SOURCE": "schedule", "CI_COMMIT_BRANCH": "main"}
    assert _outcome(rules, schedule, set()) == "never"


@pytest.mark.unit
def test_gitlab_creates_no_tag_pipeline_so_main_is_the_one_release_post():
    """The release request rides on the main push because no tag pipeline exists.

    `make release` pushes main and then the tag. If the workflow ever admits tag
    pipelines, the tag pipeline is the better place for the release post (it names
    the release), and the main rule must then go, or each release posts twice.
    """
    workflow = _ci()["workflow"]["rules"]
    tag = {
        "CI_PIPELINE_SOURCE": "push",
        "CI_COMMIT_TAG": "v1.2.3",
        "CI_COMMIT_REF_NAME": "v1.2.3",
    }
    assert _outcome(workflow, tag, set()) == "never"
    assert _outcome(workflow, dict(MAIN_PUSH), set()) != "never"


@pytest.mark.unit
def test_the_request_job_is_advisory_early_and_off_the_govcloud_runner():
    ci = _ci()
    job = ci["govcloud_test_request"]
    assert job["allow_failure"] is True
    assert job["needs"] == []
    assert "environment" not in job and "tags" not in job
    assert "AWS_CREDS_TARGET_ROLE" not in job.get("variables", {})
    assert job["script"] == ["python3 scripts/sdlc/request_govcloud_test.py"]
    # Not a gate: it runs none of the gates the parity test keeps in both CIs.
    script = "\n".join(job["script"])
    assert not [gate for gate in SHARED_GATES if gate in script]
