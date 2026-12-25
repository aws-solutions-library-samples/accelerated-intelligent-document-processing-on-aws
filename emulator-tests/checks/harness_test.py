# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Test the emulator tests' own support code, without the emulator.

``tests/harness/`` changes the templates, carries every call from the emulator to
a handler, answers the model and writes the verdict. A mistake in it can turn a broken
application green, so each part is checked here.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import textwrap
import threading
from pathlib import Path
from typing import Any

import boto3
import pytest
from moto import mock_aws

EMULATOR = Path(__file__).resolve().parents[1]
EMULATOR_TESTS = EMULATOR / "tests"
sys.path.insert(0, str(EMULATOR_TESTS))

from harness import (  # noqa: E402
    conditions,
    deploy,
    documents,
    emulator,
    stack,
    verdict,
)
from harness.model import FakeModel, MissingAnswer  # noqa: E402
from harness.no_aws import RefusingProxy  # noqa: E402
from harness.templates import (  # noqa: E402
    REPO,
    Function,
    Substituted,
    image_inventory,
    render,
    substitute,
)
from harness.worker import EXCHANGE, Worker  # noqa: E402

UNIFIED = "patterns/unified/template.yaml"


# --- the templates -------------------------------------------------------------


@pytest.fixture(scope="module")
def substituted() -> Substituted:
    tokens = {
        "<CONFIG_FILES_LIST_TOKEN>": "[]",
        "<SAMPLE_FILES_LIST_TOKEN>": "[]",
        "<WEBUI_ZIPFILE_TOKEN>": "webui.zip",
    }
    pseudo = {"AWS::Region": "us-east-1", "AWS::Partition": "aws"}
    return substitute("artifacts", tokens, {**stack.PARAMETERS, **pseudo})


def test_every_function_of_the_stack_becomes_a_forwarder(substituted: Substituted):
    expected = {
        record.member
        for template in image_inventory.root_stack_templates()
        for record in image_inventory.functions_in(
            template, image_inventory.load_template(template)
        )
    }
    assert set(substituted.functions) == expected
    for name, template in substituted.templates.items():
        for logical_id, body in template["Resources"].items():
            if body["Type"] != "AWS::Lambda::Function":
                continue
            properties = body["Properties"]
            assert properties["Handler"] == "index.handler", logical_id
            assert "ImageUri" not in properties.get("Code", {}), logical_id
            variables = properties["Environment"]["Variables"]
            assert variables["IDP_EMULATOR_FUNCTION"] == f"{name}#{logical_id}"


def test_a_function_keeps_its_other_properties(substituted: Substituted):
    function = substituted.templates[UNIFIED]["Resources"]["OCRFunction"]
    source = image_inventory.load_template(UNIFIED)["Resources"]["OCRFunction"]
    written = source["Properties"]
    assert function["Properties"]["Timeout"] == written["Timeout"]
    assert set(written["Environment"]["Variables"]) < set(
        function["Properties"]["Environment"]["Variables"]
    )


def test_no_publish_token_and_no_image_is_left(substituted: Substituted):
    for name, template in substituted.templates.items():
        text = render(template)
        assert "_TOKEN>" not in text, name
        assert "<IMAGE_DIGEST" not in text, name
        assert '"PackageType":"Image"' not in text, name


def test_every_template_is_small_enough_for_the_emulator(substituted: Substituted):
    for name, template in substituted.templates.items():
        assert conditions.count_nodes(template) <= conditions.MAX_NODES, name
        assert len(render(template)) < 1_000_000, name


def test_every_change_is_listed_for_the_verdict(substituted: Substituted):
    listed = "\n".join(substituted.substitutions)
    for member in substituted.functions:
        assert f"{member}: " in listed
    for logical_id in ("UpgradeNeutraliser", "DocumentProcessingStateMachine"):
        assert f"#{logical_id}: " in listed, logical_id


def test_a_condition_is_resolved_as_the_parameters_deploy_it():
    template = {
        "Parameters": {
            "Hosting": {"Type": "String", "Default": "CloudFront"},
            "Subnets": {"Type": "CommaDelimitedList", "Default": ""},
        },
        "Conditions": {
            "IsCloudFront": {"Fn::Equals": [{"Ref": "Hosting"}, "CloudFront"]},
            "HasVpc": {
                "Fn::Not": [
                    {"Fn::Equals": [{"Fn::Join": ["", {"Ref": "Subnets"}]}, ""]}
                ]
            },
        },
        "Resources": {
            "Site": {
                "Type": "A",
                "Condition": "IsCloudFront",
                "DependsOn": ["Network"],
                "Metadata": {"note": "creates nothing"},
                "Properties": {
                    "Vpc": {"Fn::If": ["HasVpc", "inside", {"Ref": "AWS::NoValue"}]},
                    "Host": {"Fn::If": ["IsCloudFront", "edge", "api"]},
                },
            },
            "Network": {"Type": "B", "Condition": "HasVpc"},
        },
        "Outputs": {"Address": {"Condition": "HasVpc", "Value": "x"}},
    }

    deployed = conditions.resolve(template, {})
    assert deployed["Resources"] == {
        "Site": {
            "Type": "A",
            "Condition": "IsCloudFront",
            "DependsOn": [],
            "Properties": {"Host": "edge"},
        }
    }
    assert deployed["Outputs"] == {}

    in_vpc = conditions.resolve(template, {"Subnets": "a,b", "Hosting": "ALB"})
    assert set(in_vpc["Resources"]) == {"Network"}
    assert set(in_vpc["Outputs"]) == {"Address"}


# --- a call from the emulator to a handler -------------------------------------

HANDLER = """
    import os

    class DocumentUnreadable(Exception):
        pass

    def handler(event, context):
        if event.get("fail"):
            raise DocumentUnreadable("page 2 is blank")
        return {"stage": os.environ["STAGE"], "name": context.function_name}
"""


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A worker with one handler behind it, and the way a call reaches it."""
    source = tmp_path / "function"
    source.mkdir()
    (source / "index.py").write_text(textwrap.dedent(HANDLER))
    keys = {
        "AWS_ACCESS_KEY_ID": "ASIASCOPEDKEYEXAMPLE",
        "AWS_SECRET_ACCESS_KEY": "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        "AWS_SESSION_TOKEN": "session-EXAMPLE",
    }
    for name, value in {**keys, "AWS_DEFAULT_REGION": "us-east-1"}.items():
        monkeypatch.setenv(name, value)
    functions = {
        "t#Reader": Function("t#Reader", str(source), "index.handler", "python"),
        "t#Decisions": Function("t#Decisions", str(source), "index.handler", "java"),
    }
    with mock_aws():
        session = boto3.Session(region_name="us-east-1")
        role = session.client("iam").create_role(
            RoleName="reader", AssumeRolePolicyDocument="{}"
        )["Role"]["Arn"]
        session.client("lambda").create_function(
            FunctionName="reader",
            Runtime="python3.12",
            Handler="index.handler",
            Role=role,
            Code={"ZipFile": stack.forwarder_package()},
            Environment={"Variables": {"STAGE": "from the template"}},
        )
        worker = Worker(
            session, functions, {"PATH": "/usr/bin:/bin"}, tmp_path / "logs"
        )
        worker.start()
        try:
            yield worker, _forwarder(monkeypatch), session
        finally:
            worker.stop()


def _forwarder(monkeypatch: pytest.MonkeyPatch):
    """The code that runs in the emulator, called as Lambda would call it."""

    class Context:
        function_name = "reader"
        invoked_function_arn = "arn:aws:lambda:us-east-1:123456789012:function:reader"
        aws_request_id = "request-1"

    def call(member: str, event: Any, wait: float = 19) -> Any:
        monkeypatch.setenv("IDP_EMULATOR_FUNCTION", member)
        path = EMULATOR_TESTS / "harness" / "forwarder.py"
        spec = importlib.util.spec_from_file_location("forwarder", path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        monkeypatch.setattr(module, "WAIT_SECONDS", wait)
        return module.handler(event, Context())

    return call


def test_the_checkouts_handler_answers_with_the_functions_environment(host):
    _, call, _ = host
    assert call("t#Reader", {}) == {"stage": "from the template", "name": "reader"}


def test_a_handlers_error_keeps_its_type_and_its_traceback(host):
    worker, call, _ = host
    with pytest.raises(Exception, match="page 2 is blank") as raised:
        call("t#Reader", {"fail": True})
    # Step Functions matches Retry and Catch on this name.
    assert type(raised.value).__name__ == "DocumentUnreadable"
    (failed,) = worker.calls
    assert failed.error == "DocumentUnreadable: page 2 is blank"
    assert "in handler" in failed.traceback


def test_a_function_this_tier_does_not_run_says_so(host):
    _, call, _ = host
    with pytest.raises(Exception, match="t#Decisions is a Java function, which the"):
        call("t#Decisions", {})


def test_a_call_that_outlasts_the_wait_names_the_function_and_the_time(host):
    worker, call, _ = host
    worker.stop()
    with pytest.raises(TimeoutError, match=r"t#Reader did not answer within 1 s"):
        call("t#Reader", {}, wait=0.6)


def test_one_call_can_be_made_to_fail(host):
    worker, call, _ = host
    worker.fail_next("t#Reader", "the disk is full")
    with pytest.raises(Exception, match="the disk is full"):
        call("t#Reader", {})
    assert call("t#Reader", {})["name"] == "reader"


def test_nothing_is_left_in_the_exchange_but_the_answer(host):
    _, call, session = host
    call("t#Reader", {})
    listed = session.client("s3").list_objects_v2(Bucket=EXCHANGE)["Contents"]
    assert [item["Key"].split("/")[0] for item in listed] == ["answers"]


def test_a_request_to_any_other_host_is_refused_and_remembered():
    proxy = RefusingProxy()
    try:
        client = boto3.client(
            "sts",
            region_name="us-east-1",
            aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
            aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
            config=boto3.session.Config(
                proxies={"https": proxy.url}, retries={"total_max_attempts": 1}
            ),
        )
        with pytest.raises(Exception, match="[Pp]roxy"):
            client.get_caller_identity()
        assert proxy.attempts == ["sts.us-east-1.amazonaws.com:443"]
    finally:
        proxy.close()


# --- the fake model ------------------------------------------------------------

ANSWERS = {
    "Extraction": [
        {"document": "Harbor Supplies", "answer": {"total": 125.5}},
        {"document": "Birch Motors", "answer": {"total": 80}},
    ]
}


def _request(text: str, step: str = "Extraction", **more: Any) -> dict[str, Any]:
    message = {"role": "user", "content": [{"text": text}]}
    return {"context": step, "messages": [message], **more}


def _answer(reply: dict[str, Any]) -> Any:
    return json.loads(reply["output"]["message"]["content"][0]["text"])


@pytest.fixture
def model(tmp_path: Path) -> FakeModel:
    return FakeModel("invoice", ANSWERS, tmp_path)


def test_the_model_answers_by_step_and_document_whatever_the_prompt_says(model):
    assert _answer(model(_request("Extract this. Birch Motors"))) == {"total": 80}
    assert _answer(model(_request("Reworded!\nBirch Motors"))) == {"total": 80}
    assert model.steps() == ["Extraction", "Extraction"]


def test_an_agent_gets_the_answer_through_its_tool_and_then_ends(model):
    tools = {"toolConfig": {"tools": [{"toolSpec": {"name": "extraction_tool"}}]}}
    request = _request("Harbor Supplies", **tools)
    first = model(request)
    (block,) = first["output"]["message"]["content"]
    assert first["stopReason"] == "tool_use"
    assert block["toolUse"]["input"] == {"extraction": {"total": 125.5}}

    result = {"role": "user", "content": [{"toolResult": {"toolUseId": "tooluse_1"}}]}
    request["messages"].append(result)
    assert model(request)["stopReason"] == "end_turn"


def test_a_missing_answer_names_the_step_the_documents_and_the_request(model, tmp_path):
    with pytest.raises(MissingAnswer) as raised:
        model(_request("Alder Bakery"))
    message = str(raised.value)
    for part in ("invoice", "'Extraction'", "Harbor Supplies", "Birch Motors"):
        assert part in message
    assert (tmp_path / "invoice.unanswered.txt").read_text() == "Alder Bakery"
    assert model.missing == [message]


def test_a_document_the_emulator_would_misread_is_refused(tmp_path):
    letter = tmp_path / "letter.txt"
    letter.write_text("From: Birch Motors\n---\nCedar Lane\n")
    with pytest.raises(ValueError, match="'Cedar Lane' without 'C'"):
        documents.pdf(letter)
    letter.write_text("From: Birch Motors\n---\nAlder Lane\n")
    assert documents.pdf(letter) == documents.pdf(letter)


# --- the verdict ---------------------------------------------------------------


def test_a_failed_state_is_named_with_its_input():
    history = [
        {"id": 1, "type": "ExecutionStarted"},
        {
            "id": 2,
            "previousEventId": 1,
            "type": "TaskStateEntered",
            "stateEnteredEventDetails": {
                "name": "OCRStep",
                "input": '{"key": "a.pdf"}',
            },
        },
        {"id": 3, "previousEventId": 2, "type": "LambdaFunctionScheduled"},
        {
            "id": 4,
            "previousEventId": 3,
            "type": "LambdaFunctionFailed",
            "lambdaFunctionFailedEventDetails": {
                "error": "DocumentUnreadable",
                "cause": "page 2 is blank",
            },
        },
        {
            "id": 5,
            "previousEventId": 4,
            "type": "ExecutionFailed",
            "executionFailedEventDetails": {"error": "DocumentUnreadable"},
        },
    ]
    assert verdict.failed_states(history) == [
        {
            "state": "OCRStep",
            "input": '{"key": "a.pdf"}',
            "output": None,
            "error": "DocumentUnreadable",
            "cause": "page 2 is blank",
        }
    ]


FAKE_RUN = """
    import sys
    from pathlib import Path
    from types import SimpleNamespace

    import pytest

    sys.path.insert(0, {harness!r})
    from harness.verdict import Verdict
    from harness.worker import Call

    HERE = Path(__file__).parent

    def pytest_configure(config):
        config.pluginmanager.register(Verdict(HERE / "verdict.json"))

    @pytest.fixture
    def deployment():
        worker = SimpleNamespace(calls=[Call("t#Earlier", {{}}, 0.1, error="old")])
        yield SimpleNamespace(worker=worker, substitutions=["t#Reader: a forwarder"])

    @pytest.fixture
    def handler_fails(deployment):
        log = HERE / "reader.log"
        log.write_text("reading page 2")

        def fail():
            deployment.worker.calls.append(
                Call("t#Reader", {{"key": "a.pdf"}}, 0.2, "Unreadable: page 2", "Trace", log)
            )
        return fail
"""
FAKE_TEST = """
    import pytest

    def test_passes(deployment):
        pass

    def test_fails(deployment, handler_fails):
        handler_fails()
        assert "FAILED" == "COMPLETED"

    @pytest.mark.skip(reason="no browser")
    def test_skipped(deployment):
        pass
"""


def test_the_verdict_names_what_failed_and_what_was_not_run(tmp_path):
    theme = tmp_path / "ingest"
    theme.mkdir()
    (tmp_path / "pytest.ini").write_text("[pytest]\npython_files = *_test.py\n")
    (tmp_path / "conftest.py").write_text(
        textwrap.dedent(FAKE_RUN).format(harness=str(EMULATOR_TESTS))
    )
    (theme / "upload_test.py").write_text(textwrap.dedent(FAKE_TEST))

    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(tmp_path)],
        capture_output=True,
        text=True,
        cwd=tmp_path,
    )

    assert done.returncode == 1, done.stdout + done.stderr
    assert "NOT RUN ingest/upload: no browser" in done.stdout
    found = json.loads((tmp_path / "verdict.json").read_text())
    assert found["result"] == "failed"
    assert found["emulator"] == emulator.EMULATOR_VERSION
    assert found["substitutions"] == ["t#Reader: a forwarder"]
    passed, failed, skipped = found["tests"]
    assert (passed["test"], passed["result"]) == ("test_passes", "passed")
    assert (skipped["result"], skipped["reason"]) == ("not run", "no browser")
    assert (failed["theme"], failed["scenario"]) == ("ingest", "upload")
    assert "assert 'FAILED' == 'COMPLETED'" in failed["error"]
    assert failed["functions"] == [
        {
            "function": "t#Reader",
            "event": '{"key": "a.pdf"}',
            "error": "Unreadable: page 2",
            "traceback": "Trace",
            "log": ["reading page 2"],
        }
    ]


# --- one run at a time ---------------------------------------------------------


def test_a_second_run_waits_for_the_first(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(deploy, "LOCK", tmp_path / "lock")
    told = threading.Event()
    order = []

    def second() -> None:
        with deploy.the_only_run(lambda _: told.set()):
            order.append("second")

    other = threading.Thread(target=second)
    with deploy.the_only_run(pytest.fail):
        other.start()
        assert told.wait(timeout=10), "the second run did not say that it waits"
        order.append("first")
    other.join(timeout=10)
    assert order == ["first", "second"]


def test_every_checkout_uses_the_same_lock():
    assert not deploy.LOCK.is_relative_to(REPO)


# --- the command line ----------------------------------------------------------


def _emulator_pytest(*arguments: str) -> subprocess.CompletedProcess[str]:
    ini = str(EMULATOR_TESTS / "pytest.ini")
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-c", ini, str(EMULATOR_TESTS), *arguments],
        capture_output=True,
        text=True,
        # No Docker on this path: a run that got as far as the emulator would say so.
        env={"PATH": "/usr/bin:/bin", "HOME": "/nonexistent"},
        cwd=EMULATOR,
    )


def test_the_scenarios_are_listed_by_theme():
    listed = _emulator_pytest("--scenarios")
    assert listed.returncode == 0, listed.stderr
    themes = listed.stdout.split("\n")
    assert themes.index("ingest") < themes.index("  upload_starts_workflow")


def test_an_unknown_name_stops_the_run_and_lists_the_names():
    refused = _emulator_pytest("--only", "ingset")
    assert refused.returncode == pytest.ExitCode.USAGE_ERROR
    assert "no theme or scenario is named 'ingset'" in refused.stderr
    assert "upload_starts_workflow" in refused.stderr


@pytest.mark.parametrize(
    ("only", "pattern"),
    [
        ("ingest", "*_test.py"),
        ("upload_starts_workflow", "upload_starts_workflow_test.py"),
        ("ingest/upload_starts_workflow", "upload_starts_workflow_test.py"),
    ],
)
def test_a_name_selects_its_scenarios(only: str, pattern: str):
    collected = _emulator_pytest("--only", only, "--collect-only", "-q")
    files = {
        line.split("::")[0] for line in collected.stdout.splitlines() if "::" in line
    }
    ingest = (EMULATOR_TESTS / "ingest").glob(pattern)
    assert files == {f"ingest/{path.name}" for path in ingest}


def test_the_stop_target_names_the_tests_container():
    recipe = (EMULATOR / "Makefile").read_text().split("\nemulator-test-stop:")[1]
    assert recipe.split("\n")[1].split()[-1] == emulator.CONTAINER


def test_a_run_writes_a_junit_report_that_git_ignores():
    done = subprocess.run(
        ["make", "-n", "-f", str(EMULATOR / "Makefile"), "emulator-test"],
        capture_output=True,
        text=True,
        cwd=REPO,
    )
    report = REPO / "test-reports" / "emulator-tests.xml"
    assert f"--junitxml={report} " in done.stdout, done.stderr
    ignored = subprocess.run(["git", "check-ignore", "-q", str(report)], cwd=REPO)
    assert ignored.returncode == 0
