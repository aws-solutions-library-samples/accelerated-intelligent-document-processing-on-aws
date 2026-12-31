# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Tests for scripts/sdlc/request_govcloud_test.py and the jobs that run it.

The script decides, in the GovCloud child pipeline, whether a test was requested
(``--check``, before the image build), and after the build asks the GovCloud
testers in Slack to press the manual ``govcloud_validation`` in that pipeline. What
matters: it asks for a final version or an explicit request and for nothing else,
every payload value is a string (a Slack workflow variable is one), a missing or
failing webhook never fails the job, and the webhook URL is never printed. The
pipeline must build images only when a test was requested, and ask only once the
build has succeeded and the button exists.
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
    # What govcloud_prepare's rules set for a VERSION change on develop or an MR.
    "GOVCLOUD_TEST_REASON": "candidate",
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
    ("reason_kind", "status", "reason"),
    [
        # The release: the main push `make release` makes.
        ("release", "GovCloud test needed: release", "release v1.2.3"),
        # The release candidate on develop and on an MR to it.
        (
            "candidate",
            "GovCloud test needed: release candidate",
            "release candidate v1.2.3",
        ),
        # An explicit request outranks the reading of VERSION.
        (
            "explicit",
            "GovCloud test needed: requested",
            "requested via REQUEST_GOVCLOUD_TEST",
        ),
        (
            "label",
            "GovCloud test needed: requested",
            "requested via govcloud-test label",
        ),
    ],
)
def test_the_release_and_the_candidate_are_told_apart(
    tmp_path, reason_kind, status, reason
):
    env = {**BASE_ENV, "GOVCLOUD_TEST_REASON": reason_kind}
    _, (payload,), _ = _run(tmp_path, env, "1.2.3")
    assert payload["status"] == status
    assert payload["reason"] == reason


@pytest.mark.unit
def test_main_with_a_dev_version_stays_quiet(tmp_path):
    env = {**BASE_ENV, "GOVCLOUD_TEST_REASON": "release"}
    _, posted, _ = _run(tmp_path, env, "1.2.4.dev1")
    assert posted == []


@pytest.mark.unit
def test_the_fallback_status_names_the_kind_and_says_it_is_a_request(tmp_path):
    env = {k: v for k, v in BASE_ENV.items() if k != "GOVCLOUD_REQUEST_WEBHOOK_URL"}
    env.update(SLACK_WEBHOOK_URL=RESULT_HOOK, GOVCLOUD_TEST_REASON="release")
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
    ("kind", "reason"),
    [
        ("explicit", "requested via REQUEST_GOVCLOUD_TEST"),
        ("label", "requested via govcloud-test label"),
    ],
)
def test_an_explicit_request_posts_on_a_dev_version(tmp_path, kind, reason):
    env = {**BASE_ENV, "GOVCLOUD_TEST_REASON": kind}
    code, posted, _ = _run(tmp_path, env, "0.7.2.dev1")
    assert code == 0
    (payload,) = posted
    assert payload["reason"] == reason
    assert payload["version"] == "0.7.2.dev1"


@pytest.mark.unit
@pytest.mark.parametrize(
    "kind", ["", "Explicit", "true", "candidate ", "$GOVCLOUD_TEST_REASON"]
)
def test_anything_but_a_known_reason_is_not_a_request(tmp_path, kind):
    """A child pipeline started without a reason it understands builds nothing.

    ``candidate `` with a trailing space is stripped and so still a candidate, which
    the dev version below then refuses."""
    env = {**BASE_ENV, "GOVCLOUD_TEST_REASON": kind}
    _, posted, _ = _run(tmp_path, env, "0.7.2.dev1")
    assert posted == []
    assert rgt.decide(env, "0.7.2.dev1")[0] is False


@pytest.mark.unit
@pytest.mark.parametrize(
    ("kind", "version", "requested"),
    [
        ("candidate", "1.2.3", True),
        ("release", "1.2.3", True),
        ("explicit", "0.7.2.dev1", True),
        ("label", "0.7.2.dev1", True),
        # The post-release bump changes VERSION too, and asks for nothing.
        ("candidate", "0.7.2.dev1", False),
        ("release", "0.7.2rc1", False),
        ("candidate", "", False),
        ("", "1.2.3", False),
    ],
)
def test_check_exits_zero_only_when_a_test_is_requested(
    tmp_path, capsys, kind, version, requested
):
    """``--check`` gates the image build: non-zero stops the child pipeline."""
    env = {**BASE_ENV, "GOVCLOUD_TEST_REASON": kind}
    code, posted, _ = _run(tmp_path, env, version, ["--check"])
    assert posted == [], "--check never posts"
    out = capsys.readouterr().out
    if requested:
        assert code == 0
        assert out.startswith("GovCloud test requested")
    else:
        assert code == rgt.NOT_REQUESTED_EXIT != 0
        assert "no images are built" in out
        assert "no govcloud_validation button is offered" in out


@pytest.mark.unit
def test_the_merge_request_url_is_built_when_present(tmp_path):
    env = {
        **BASE_ENV,
        "CI_COMMIT_REF_NAME": "feature/x",
        "GOVCLOUD_PARENT_MR_IID": "17",
        "GOVCLOUD_PARENT_MR_PROJECT_URL": "https://gitlab.example.invalid/group/project/",
    }
    _, (payload,), _ = _run(tmp_path, env, "1.2.3")
    assert payload["mr_url"] == (
        "https://gitlab.example.invalid/group/project/-/merge_requests/17"
    )
    assert payload["branch"] == "feature/x"
    assert payload["reason"] == "release candidate v1.2.3"


@pytest.mark.unit
@pytest.mark.parametrize(
    ("iid", "project"),
    [
        # What a reference to an unset variable may arrive as on a branch pipeline.
        ("$CI_MERGE_REQUEST_IID", "$CI_MERGE_REQUEST_PROJECT_URL"),
        ("", ""),
        ("17", ""),
        ("17", "$CI_MERGE_REQUEST_PROJECT_URL"),
        ("17x", "https://gitlab.example.invalid/p"),
        ("17", "http://gitlab.example.invalid/p"),
    ],
)
def test_an_unpassed_merge_request_gives_no_url(tmp_path, iid, project):
    env = {
        **BASE_ENV,
        "GOVCLOUD_PARENT_MR_IID": iid,
        "GOVCLOUD_PARENT_MR_PROJECT_URL": project,
    }
    _, (payload,), _ = _run(tmp_path, env, "1.2.3")
    assert payload["mr_url"] == ""


@pytest.mark.unit
def test_the_merge_request_title_is_never_posted(tmp_path):
    """The parent does not pass the author's free-text title down, and a title the
    child pipeline happened to have would not be read either."""
    env = {**BASE_ENV, "CI_MERGE_REQUEST_TITLE": "Prepare 1.2.3 <!channel>"}
    _, (payload,), _ = _run(tmp_path, env, "1.2.3")
    assert "Prepare" not in json.dumps(payload)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("kind", "version", "shown"),
    [
        # An explicit request posts whatever VERSION holds, so markup can be in it.
        ("explicit", "<@U123>", "unknown"),
        # Not a version shape at all: never posted as written.
        ("explicit", "evil.example/x", "unknown"),
        ("explicit", "0.7.2.dev1", "0.7.2.dev1"),
        # The release-candidate path, whose reason interpolates VERSION.
        ("candidate", "1.2.3", "1.2.3"),
    ],
)
def test_author_controlled_text_cannot_mention_or_link(tmp_path, kind, version, shown):
    """The branch and VERSION reach the channel only as plain words."""
    env = {
        **BASE_ENV,
        "GOVCLOUD_TEST_REASON": kind,
        "CI_COMMIT_REF_NAME": "feature/a@b<c>\u202e\u200b",
    }
    _, (payload,), _ = _run(tmp_path, env, version)
    for key in ("reason", "branch", "version"):
        assert not set("<>&@|\u202e\u200b") & set(payload[key]), (key, payload[key])
    assert payload["branch"] == "feature/a b c"
    assert payload["version"] == shown


@pytest.mark.unit
def test_a_long_branch_name_is_truncated(tmp_path):
    env = {**BASE_ENV, "CI_COMMIT_REF_NAME": "feature/" + "x" * 300}
    _, (payload,), _ = _run(tmp_path, env, "1.2.3")
    assert len(payload["branch"]) <= rgt.PLAIN_LIMIT
    assert payload["branch"].endswith("...")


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
def test_the_instructions_name_the_button_and_say_no_automation_presses_it():
    assert rgt.BUTTON_JOB == "govcloud_validation"
    assert "Click ▶ on govcloud_validation in this pipeline" in rgt.INSTRUCTIONS
    assert "no automation presses it" in rgt.INSTRUCTIONS
    assert "The images for this commit are built" in rgt.INSTRUCTIONS
    assert f"within {rgt.ARTIFACT_DAYS} days" in rgt.INSTRUCTIONS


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
    env["GOVCLOUD_PARENT_MR_IID"] = "17"
    env["GOVCLOUD_PARENT_MR_PROJECT_URL"] = "https://gitlab.example.invalid/p"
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
    env = {hook: REQUEST_HOOK, "GOVCLOUD_TEST_REASON": "explicit"}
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
# The GitLab jobs: a requested test builds by itself, then asks, then waits for a
# person to press govcloud_validation; an unrequested pipeline does none of it.
# --------------------------------------------------------------------------- #

#: The parent's automatic trigger, and the button in the child it leads to.
PREPARE = "govcloud_prepare"
BUTTON = "govcloud_validation"


def _ci() -> dict:
    return yaml.safe_load((REPO_ROOT / ".gitlab-ci.yml").read_text(encoding="utf-8"))


def _child() -> dict:
    return yaml.safe_load(
        (REPO_ROOT / ".gitlab" / "govcloud.yml").read_text(encoding="utf-8")
    )


def _match(rules: list[dict], env: dict[str, str], changed: set[str]) -> dict | None:
    """The first matching rule, as GitLab picks it, or None when none matches.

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
        return rule
    return None


def _outcome(rules: list[dict], env: dict[str, str], changed: set[str]) -> str:
    rule = _match(rules, env, changed)
    return "never" if rule is None else rule.get("when", "on_success")


def _child_pipeline(env: dict[str, str], changed: set[str]) -> dict[str, str] | None:
    """The variables govcloud_prepare hands its child, or None if it creates none."""
    rule = _match(_ci()[PREPARE]["rules"], env, changed)
    if rule is None or rule.get("when", "on_success") == "never":
        return None
    return dict(rule.get("variables", {}))


ROLE = {"GOVCLOUD_CI_ROLE_ARN": "arn:aws-us-gov:iam::role-placeholder"}
MR = {
    "CI_PIPELINE_SOURCE": "merge_request_event",
    "CI_MERGE_REQUEST_TARGET_BRANCH_NAME": "develop",
}
DEVELOP_PUSH = {"CI_PIPELINE_SOURCE": "push", "CI_COMMIT_BRANCH": "develop"}
MAIN_PUSH = {"CI_PIPELINE_SOURCE": "push", "CI_COMMIT_BRANCH": "main"}

#: name -> (pipeline variables, changed paths, GOVCLOUD_TEST_REASON or None when no
#: GovCloud child pipeline may exist).
PIPELINES = {
    "mr, VERSION changed": ({**ROLE, **MR}, {"VERSION"}, "candidate"),
    "mr, other change": ({**ROLE, **MR}, {"src/x.py"}, None),
    "mr, label": (
        {**ROLE, **MR, "CI_MERGE_REQUEST_LABELS": "a,govcloud-test"},
        set(),
        "label",
    ),
    "mr, near-miss label": (
        {**ROLE, **MR, "CI_MERGE_REQUEST_LABELS": "no-govcloud-test"},
        set(),
        None,
    ),
    "mr, explicit": (
        {**ROLE, **MR, "REQUEST_GOVCLOUD_TEST": "true"},
        set(),
        "explicit",
    ),
    "mr, near-miss explicit": (
        {**ROLE, **MR, "REQUEST_GOVCLOUD_TEST": "1"},
        set(),
        None,
    ),
    "mr to main": (
        {
            **ROLE,
            "CI_PIPELINE_SOURCE": "merge_request_event",
            "CI_MERGE_REQUEST_TARGET_BRANCH_NAME": "main",
        },
        {"VERSION"},
        None,
    ),
    "develop push, VERSION changed": (
        {**ROLE, **DEVELOP_PUSH},
        {"VERSION"},
        "candidate",
    ),
    "develop push, other change": ({**ROLE, **DEVELOP_PUSH}, {"docs/x.md"}, None),
    "develop web, explicit": (
        {
            **ROLE,
            "CI_PIPELINE_SOURCE": "web",
            "CI_COMMIT_BRANCH": "develop",
            "REQUEST_GOVCLOUD_TEST": "true",
        },
        set(),
        "explicit",
    ),
    # `changes` is always true off push and MR events, so this must not match.
    "develop web, no request": (
        {**ROLE, "CI_PIPELINE_SOURCE": "web", "CI_COMMIT_BRANCH": "develop"},
        {"VERSION"},
        None,
    ),
    "develop schedule, explicit": (
        {
            **ROLE,
            "CI_PIPELINE_SOURCE": "schedule",
            "CI_COMMIT_BRANCH": "develop",
            "REQUEST_GOVCLOUD_TEST": "true",
        },
        {"VERSION"},
        None,
    ),
    "feature branch push, explicit": (
        {
            **ROLE,
            "CI_PIPELINE_SOURCE": "push",
            "CI_COMMIT_BRANCH": "feature/x",
            "REQUEST_GOVCLOUD_TEST": "true",
        },
        {"VERSION"},
        None,
    ),
    # The release: `make release` pushes the --no-ff merge to main.
    "main push, VERSION changed": ({**ROLE, **MAIN_PUSH}, {"VERSION"}, "release"),
    "main push, other change": ({**ROLE, **MAIN_PUSH}, {"README.md"}, None),
    "main web, no request": (
        {**ROLE, "CI_PIPELINE_SOURCE": "web", "CI_COMMIT_BRANCH": "main"},
        {"VERSION"},
        None,
    ),
    "main web, explicit": (
        {
            **ROLE,
            "CI_PIPELINE_SOURCE": "web",
            "CI_COMMIT_BRANCH": "main",
            "REQUEST_GOVCLOUD_TEST": "true",
        },
        set(),
        "explicit",
    ),
    "main schedule": (
        {
            **ROLE,
            "CI_PIPELINE_SOURCE": "schedule",
            "CI_COMMIT_BRANCH": "main",
            "REQUEST_GOVCLOUD_TEST": "true",
        },
        {"VERSION"},
        None,
    ),
    # Never reached today (the workflow admits no tag pipeline, see below), and
    # the job would not exist in one either.
    "release tag": (
        {**ROLE, "CI_PIPELINE_SOURCE": "push", "CI_COMMIT_TAG": "v1.2.3"},
        {"VERSION"},
        None,
    ),
    "no role, mr VERSION": ({**MR}, {"VERSION"}, None),
    "empty role, develop explicit": (
        {**DEVELOP_PUSH, "GOVCLOUD_CI_ROLE_ARN": "", "REQUEST_GOVCLOUD_TEST": "true"},
        {"VERSION"},
        None,
    ),
}


@pytest.mark.unit
@pytest.mark.parametrize("name", sorted(PIPELINES))
def test_a_child_pipeline_starts_by_itself_exactly_when_a_test_may_be_requested(name):
    """An ordinary MR or push creates no GovCloud pipeline and so builds nothing."""
    env, changed, expected = PIPELINES[name]
    variables = _child_pipeline(env, changed)
    if expected is None:
        assert variables is None, f"{name}: a GovCloud child pipeline was created"
        return
    assert variables == {"GOVCLOUD_TEST_REASON": expected}, name
    # Automatic: nobody has to press anything for the build to start.
    rule = _match(_ci()[PREPARE]["rules"], env, changed)
    assert rule is not None and rule.get("when", "on_success") == "on_success", name


@pytest.mark.unit
@pytest.mark.parametrize("name", sorted(PIPELINES))
@pytest.mark.parametrize("version", ["1.2.3", "1.2.4.dev1"])
def test_images_are_built_only_when_the_check_finds_a_request(tmp_path, name, version):
    """Pipeline shape and VERSION together decide whether the image build runs.

    The build needs govcloud_test_check, so it runs exactly when the child pipeline
    exists and ``--check`` exits 0 with the variables govcloud_prepare passed. A
    VERSION change that is not final (the post-release `.dev1` bump) builds
    nothing."""
    env, changed, expected = PIPELINES[name]
    variables = _child_pipeline(env, changed)
    if variables is None:
        built = False
    else:
        with mock.patch.object(rgt, "_OPENER") as opener:
            code = rgt.main(
                ["--check"],
                env={**BASE_ENV, **variables},
                version_file=_version(tmp_path, version),
            )
        opener.open.assert_not_called()
        built = code == 0
    if expected in ("explicit", "label"):
        assert built, name
    elif expected in ("candidate", "release"):
        assert built is (version == "1.2.3"), (name, version)
    else:
        assert not built, name


@pytest.mark.unit
def test_the_request_goes_out_only_after_the_build_and_with_the_button():
    """The request needs the image build, and so does the button, so there is
    always a button to press when the request arrives, and a failed build asks no
    one."""
    child = _child()
    request = child["govcloud_test_request"]
    button = child[BUTTON]
    build = {"job": "govcloud_build_images", "artifacts": False}
    assert request["needs"] == [build]
    assert button["needs"] == [build]
    assert request.get("when", "on_success") == "on_success"
    assert button["when"] == "manual"
    # The build in turn waits for the check, so neither starts unrequested.
    assert child["govcloud_build_images"]["needs"] == [
        {"job": "govcloud_test_check", "artifacts": False}
    ]
    # A failed build reports itself instead: no request, no button.
    failed = child["govcloud_build_failed_notification"]
    assert failed["when"] == "on_failure"
    assert failed["needs"] == [
        {"job": "govcloud_test_check", "artifacts": True},
        {"job": "govcloud_build_images", "artifacts": False},
    ]
    # No job in either GovCloud pipeline carries rules that could drop the button.
    for name, job in child.items():
        if isinstance(job, dict) and ("script" in job or "trigger" in job):
            assert "rules" not in job, name


@pytest.mark.unit
def test_the_parent_offers_no_govcloud_button_and_asks_nothing_itself():
    """The old parent button and request are gone; nothing in the parent is manual
    for GovCloud, and the only GovCloud job there is the automatic trigger."""
    ci = _ci()
    assert BUTTON not in ci
    assert "govcloud_test_request" not in ci
    gov = [name for name in ci if isinstance(ci[name], dict) and "govcloud" in name]
    assert gov == [PREPARE]
    for rule in ci[PREPARE]["rules"]:
        assert rule.get("when", "on_success") in ("on_success", "never"), rule
    schedule = {**ROLE, "CI_PIPELINE_SOURCE": "schedule", "CI_COMMIT_BRANCH": "main"}
    assert _outcome(ci[PREPARE]["rules"], schedule, {"VERSION"}) == "never"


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
def test_the_check_and_request_jobs_are_off_the_govcloud_runner():
    child = _child()
    for name, script in (
        (
            "govcloud_test_check",
            "python3 scripts/sdlc/request_govcloud_test.py --check",
        ),
        ("govcloud_test_request", "python3 scripts/sdlc/request_govcloud_test.py"),
    ):
        job = child[name]
        assert "environment" not in job and "tags" not in job, name
        assert "AWS_CREDS_TARGET_ROLE" not in job.get("variables", {}), name
        assert job["script"][0] == script, name
        # Not a gate: it runs none of the gates the parity test keeps in both CIs.
        assert not [gate for gate in SHARED_GATES if gate in script], name
    # Advisory: a failed post never turns anything red. The check is not: when it
    # fails, the build must not start.
    assert child["govcloud_test_request"]["allow_failure"] is True
    assert not child["govcloud_test_check"].get("allow_failure", False)
    assert _ci()[PREPARE]["allow_failure"] is True
