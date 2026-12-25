# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Runs the checkout's real handlers on this host for the functions in the emulator.

A forwarder (``harness/forwarder.py``) names the function and leaves its event in the
exchange bucket. The worker starts that function's own process on the first call, with
the environment read back from the deployed function, and reuses it. A function called
again while busy gets another process, as Lambda gives it another execution environment.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
import urllib.request
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .emulator import ACCOUNT_ID, REGION
from .templates import REPO, Function

EXCHANGE = "idp-emulator-exchange"
#: What each recipe other than ``python`` is, for the error that says it does not run.
NOT_RUN = {
    "java": "a Java function",
    "python-lwa": "a web server behind the Lambda Web Adapter",
}
MAX_CALLS_AT_ONCE = 64
#: Answers a call in this process instead of running a handler: the fake model.
Builtin = Callable[[dict[str, Any]], Any]


@dataclass
class Call:
    """One call the worker answered, for the verdict."""

    function: str
    event: Any
    seconds: float
    error: str | None = None
    traceback: str | None = None
    log: Path | None = None


@dataclass
class _Deployed:
    environment: dict[str, str]
    timeout: float
    log: Path
    idle: list[subprocess.Popen[str]] = field(default_factory=list)


class Worker:
    def __init__(
        self,
        session: Any,
        functions: Mapping[str, Function],
        environment: Mapping[str, str],
        logs: Path,
    ) -> None:
        self._functions = functions
        self._builtins: dict[str, Builtin] = {}
        self._to_fail: dict[str, dict[str, str]] = {}
        #: The role sessions the functions ran with, by access key ID.
        self.sessions: dict[str, dict[str, str]] = {}
        self._environment = dict(environment)
        self.logs = logs
        self._s3 = session.client("s3")
        self._sqs = session.client("sqs")
        self._lambda = session.client("lambda")
        self._deployed: dict[str, _Deployed] = {}
        self._processes: list[subprocess.Popen[str]] = []
        self._lock = threading.Lock()
        self._stopping = threading.Event()
        self._pool = ThreadPoolExecutor(MAX_CALLS_AT_ONCE)
        self.calls: list[Call] = []
        self._running = 0
        self._began = time.monotonic()
        self._last = time.monotonic()
        logs.mkdir(parents=True, exist_ok=True)

    def add_builtin(self, member: str, answer: Builtin) -> None:
        self._builtins[member] = answer

    def fail_next(self, member: str, message: str, error: str = "RuntimeError") -> None:
        """Answer the next call to ``member`` with an error instead of its handler.

        ``error`` is the error's class name, which a workflow's Retry and Catch match.
        """
        self._to_fail[member] = {"type": error, "error": message}

    def start(self) -> None:
        # The emulator evaluates IAM, and the functions' roles do not name the
        # exchange, so the exchange admits this account's principals itself.
        def policy(actions: list[str], resources: list[str]) -> str:
            statement = {
                "Effect": "Allow",
                "Principal": "*",
                "Action": actions,
                "Resource": resources,
                "Condition": {"StringEquals": {"aws:PrincipalAccount": ACCOUNT_ID}},
            }
            return json.dumps({"Version": "2012-10-17", "Statement": [statement]})

        self._s3.create_bucket(Bucket=EXCHANGE)
        self._s3.put_bucket_policy(
            Bucket=EXCHANGE,
            Policy=policy(
                # Without the listing, S3 answers a read of an object that is not there
                # yet with AccessDenied instead of NoSuchKey.
                ["s3:GetObject", "s3:PutObject", "s3:ListBucket"],
                [f"arn:aws:s3:::{EXCHANGE}", f"arn:aws:s3:::{EXCHANGE}/*"],
            ),
        )
        self._queue = self._sqs.create_queue(QueueName=EXCHANGE)["QueueUrl"]
        self._sqs.set_queue_attributes(
            QueueUrl=self._queue,
            Attributes={
                "Policy": policy(
                    ["sqs:GetQueueUrl", "sqs:SendMessage"],
                    [f"arn:aws:sqs:{REGION}:{ACCOUNT_ID}:{EXCHANGE}"],
                )
            },
        )
        self._receiver = threading.Thread(target=self._receive, daemon=True)
        self._receiver.start()

    def stop(self) -> None:
        self._stopping.set()
        self._receiver.join(timeout=10)
        for process in self._processes:
            process.kill()
        self._pool.shutdown(wait=True, cancel_futures=True)

    def reconfigured(self, member: str) -> None:
        """Read a function's environment again, for its next call."""
        with self._lock:
            self._deployed.pop(member, None)

    def wait_until_idle(self, quiet: float = 1.5, limit: float = 30) -> None:
        """Wait until no function has been called for ``quiet`` seconds.

        A workflow's end starts more functions, which report usage and free its slot.
        Stopping them half way would leave the slot taken.
        """
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            with self._lock:
                if not self._running and time.monotonic() - self._last > quiet:
                    return
            time.sleep(0.1)

    def _receive(self) -> None:
        while not self._stopping.is_set():
            try:
                reply = self._sqs.receive_message(
                    QueueUrl=self._queue, MaxNumberOfMessages=10, WaitTimeSeconds=1
                )
            except Exception:  # noqa: BLE001 - the emulator may be stopping
                time.sleep(0.5)
                continue
            for message in reply.get("Messages", []):
                self._sqs.delete_message(
                    QueueUrl=self._queue, ReceiptHandle=message["ReceiptHandle"]
                )
                with self._lock:
                    self._running += 1
                self._pool.submit(self._answer_one, json.loads(message["Body"]))

    def _answer_one(self, message: dict[str, Any]) -> None:
        try:
            self._answer(message)
        finally:
            with self._lock:
                self._running -= 1
                self._last = time.monotonic()

    def _answer(self, message: dict[str, Any]) -> None:
        started = time.monotonic()
        member = message["function"]
        event: Any = None
        try:
            key = f"events/{message['call']}"
            event = json.loads(
                self._s3.get_object(Bucket=EXCHANGE, Key=key)["Body"].read()
            )
            self._s3.delete_object(Bucket=EXCHANGE, Key=key)
            if failure := self._to_fail.pop(member, None):
                answer = failure
            elif member in self._builtins:
                answer = {"result": self._builtins[member](event)}
            else:
                answer = self._run(member, message, event)
        except Exception as error:  # noqa: BLE001 - becomes the function's error
            answer = {"type": type(error).__name__, "error": str(error)}
        call = Call(
            function=member,
            event=event,
            seconds=time.monotonic() - started,
            error=f"{answer['type']}: {answer['error']}" if "error" in answer else None,
            traceback=answer.pop("traceback", None),
            log=self._log(member),
        )
        self.calls.append(call)
        with self._lock, (self.logs / "calls.log").open("a") as log:
            log.write(
                f"{started - self._began:7.1f} s  +{call.seconds:.1f} s  {member}  "
                f"{call.error or ''}\n"
            )
        if isinstance(event, dict) and "ResponseURL" in event:
            if call.error:
                self._fail_custom_resource(event, call.error)
            return
        self._s3.put_object(
            Bucket=EXCHANGE,
            Key=f"answers/{message['call']}",
            Body=json.dumps(answer).encode(),
        )

    def _log(self, member: str) -> Path:
        return self.logs / f"{member.replace('/', '-').replace('#', '.')}.log"

    def _run(self, member: str, message: dict[str, Any], event: Any) -> dict[str, Any]:
        function = self._functions[member]
        if function.recipe in NOT_RUN:
            raise NotImplementedError(
                f"{member} is {NOT_RUN[function.recipe]}, which the emulator tests do "
                "not run"
            )
        credentials = message["credentials"]
        self.sessions[credentials["AWS_ACCESS_KEY_ID"]] = credentials
        deployed = self._configuration(member, message["name"])
        with self._lock:
            process = deployed.idle.pop() if deployed.idle else None
        if process is None:
            process = self._spawn(function, deployed, credentials)
        assert process.stdin is not None and process.stdout is not None
        process.stdin.write(json.dumps({**message, "event": event}) + "\n")
        process.stdin.flush()
        line = process.stdout.readline()
        if not line:
            raise RuntimeError(
                f"the process running {member} exited with status {process.wait()}; "
                f"see {deployed.log}"
            )
        with self._lock:
            deployed.idle.append(process)
        return json.loads(line)

    def _configuration(self, member: str, name: str) -> _Deployed:
        with self._lock:
            known = self._deployed.get(member)
        if known is not None:
            return known
        reply = self._lambda.get_function_configuration(FunctionName=name)
        variables = reply.get("Environment", {}).get("Variables", {})
        environment = {
            **variables,
            **self._environment,
            "AWS_LAMBDA_FUNCTION_NAME": name,
            "AWS_LAMBDA_FUNCTION_VERSION": "$LATEST",
            "AWS_LAMBDA_FUNCTION_MEMORY_SIZE": str(reply["MemorySize"]),
            "AWS_LAMBDA_LOG_GROUP_NAME": reply.get("LoggingConfig", {}).get(
                "LogGroup", f"/aws/lambda/{name}"
            ),
            # No tracing daemon listens here.
            "AWS_XRAY_SDK_ENABLED": "false",
            "AWS_XRAY_CONTEXT_MISSING": "IGNORE_ERROR",
            "PYTHONPATH": str(REPO / "lib" / "idp_common_pkg"),
            "PYTHONDONTWRITEBYTECODE": "1",
            "IDP_EMULATOR_TIMEOUT": str(reply["Timeout"]),
        }
        deployed = _Deployed(environment, reply["Timeout"], self._log(member))
        with self._lock:
            return self._deployed.setdefault(member, deployed)

    def _spawn(
        self, function: Function, deployed: _Deployed, credentials: Mapping[str, str]
    ) -> subprocess.Popen[str]:
        with deployed.log.open("a") as log:
            process = subprocess.Popen(
                [
                    sys.executable,
                    str(Path(__file__).with_name("runner.py")),
                    str(REPO / function.source),
                    function.handler,
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=log,
                text=True,
                env={**deployed.environment, **credentials},
            )
        with self._lock:
            self._processes.append(process)
        return process

    def _fail_custom_resource(self, event: dict[str, Any], reason: str) -> None:
        """Tell CloudFormation at once, instead of leaving it to time out."""
        body = json.dumps(
            {
                "Status": "FAILED",
                "Reason": reason[:2000],
                "PhysicalResourceId": event.get("PhysicalResourceId") or "failed",
                "StackId": event["StackId"],
                "RequestId": event["RequestId"],
                "LogicalResourceId": event["LogicalResourceId"],
            }
        ).encode()
        request = urllib.request.Request(
            event["ResponseURL"], data=body, method="PUT", headers={"Content-Type": ""}
        )
        with urllib.request.urlopen(request, timeout=10):  # nosec B310
            pass
