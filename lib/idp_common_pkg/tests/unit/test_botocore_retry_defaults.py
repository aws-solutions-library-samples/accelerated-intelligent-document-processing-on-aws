# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What a boto3 client built with NO retry config does, measured on the installed botocore.

Most clients in this repository are built without a ``retries`` setting, so their
behaviour under throttling and transient faults is botocore's default, and botocore
1.44.0 changed that default from ``legacy`` to ``standard``. The difference is large:

- DynamoDB: ``legacy`` makes 10 attempts with 25.5 s of sleeps; ``standard`` makes 4.
- Other services: 5 attempts become 3.
- ``standard`` keeps a per-client **retry quota**, so a long-lived client (a warm
  Lambda's module-level one) stops retrying altogether after a run of failures and
  starts again as calls succeed. ``legacy`` has no quota.

Code that sizes a timeout, a ladder of its own, or a comment against those numbers
depends on them, so they are measured here through a real client, with the transport
replaced and ``time.sleep`` recorded rather than spent. When a botocore upgrade changes
any of them, a test here fails and names what to re-check. The places that state the
figures are listed in ``DEPENDENT_SITES``.
"""

from __future__ import annotations

import io
import json
import pathlib
import time
from typing import Callable, List

import boto3
import botocore
import pytest
import urllib3
from botocore.httpsession import URLLib3Session

pytestmark = pytest.mark.unit

#: botocore's real transport, captured at import, before the suite's autouse
#: no-outbound fixture replaces it. Put back only while urllib3's ``urlopen`` is
#: replaced, so nothing can leave the process.
_REAL_SEND = URLLib3Session.send

#: Code and documents that state a figure measured here. A failure below means each
#: of them needs re-reading against the new behaviour.
DEPENDENT_SITES = (
    "lib/idp_common_pkg/idp_common/aws_retry.py (docstring table and the attempt counts)",
    "lib/idp_common_pkg/idp_common/delete_documents.py (retry-layer note and docstring)",
    "lib/idp_common_pkg/idp_common/README.md (document deletion notes)",
    "lib/idp_common_pkg/idp_common/dynamodb/README.md (Retries)",
    "lib/idp_common_pkg/idp_common/s3/README.md (Retries)",
    "docs/configuration.md (Throttling and Retry)",
    "lib/idp_common_pkg/tests/unit/test_delete_documents_coverage.py (RETRYABLE_BY_CODE note)",
    "lib/idp_common_pkg/tests/unit/classification/test_throttle_fault_injection.py (metrics patch)",
    "lib/idp_common_pkg/idp_common/reporting/s3_retry.py (module docstring: the client's three attempts that the writer's own ladder replaced)",
)

_KEY = dict(
    region_name="us-east-1",
    aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
    aws_secret_access_key="1234abcd" * 5,
)
_DDB = "com.amazonaws.dynamodb.v20120810"


def _why(measured: str) -> str:
    return (
        f"botocore {botocore.__version__}: {measured}. The default retry behaviour of a "
        "client with no retries config has changed; re-check "
        + "; ".join(DEPENDENT_SITES)
    )


def _json_error(prefix: str, code: str, status: int) -> Callable[[], object]:
    body = json.dumps({"__type": f"{prefix}#{code}", "message": "x"}).encode()

    def answer():
        return urllib3.HTTPResponse(
            body=io.BytesIO(body),
            status=status,
            preload_content=False,
            headers={
                "x-amzn-RequestId": "r",
                "Content-Type": "application/x-amz-json-1.0",
                "Content-Length": str(len(body)),
            },
        )

    return answer


def _xml_error(code: str, status: int) -> Callable[[], object]:
    body = (
        f'<?xml version="1.0"?><Error><Code>{code}</Code><Message>x</Message>'
        "<RequestId>r</RequestId></Error>"
    ).encode()

    def answer():
        return urllib3.HTTPResponse(
            body=io.BytesIO(body),
            status=status,
            preload_content=False,
            headers={
                "x-amz-request-id": "r",
                "Content-Type": "application/xml",
                "Content-Length": str(len(body)),
            },
        )

    return answer


def _connection_refused() -> Callable[[], object]:
    def answer():
        raise urllib3.exceptions.NewConnectionError(None, "refused")  # type: ignore[arg-type]

    return answer


class _Transport:
    """Counts requests and answers each with ``answer``; records requested sleeps."""

    def __init__(self, monkeypatch, answer: Callable[[], object]):
        self.sent = 0
        self.slept: List[float] = []
        self.answer = answer

        def urlopen(*_args, **_kwargs):
            self.sent += 1
            return self.answer()

        monkeypatch.setattr(
            urllib3.connectionpool.HTTPConnectionPool, "urlopen", urlopen
        )
        monkeypatch.setattr(URLLib3Session, "send", _REAL_SEND)
        monkeypatch.setattr(time, "sleep", lambda s: self.slept.append(float(s)))


def _attempts(client_call: Callable[[], object], transport: _Transport) -> int:
    transport.sent = 0
    transport.slept.clear()
    with pytest.raises(Exception):
        client_call()
    return transport.sent


def _ddb_update(client) -> Callable[[], object]:
    return lambda: client.update_item(TableName="t", Key={"k": {"S": "v"}})


def test_the_default_retry_mode_is_standard():
    client = boto3.client("dynamodb", **_KEY)
    assert client.meta.config.retries.get("mode") == "standard", _why(
        f"default retries config is {client.meta.config.retries}"
    )


@pytest.mark.parametrize(
    "code,status",
    [
        ("ProvisionedThroughputExceededException", 400),
        ("ThrottlingException", 400),
        ("InternalServerError", 500),
    ],
)
def test_a_default_dynamodb_client_makes_four_attempts(monkeypatch, code, status):
    transport = _Transport(monkeypatch, _json_error(_DDB, code, status))
    client = boto3.client("dynamodb", **_KEY)
    attempts = _attempts(_ddb_update(client), transport)
    assert attempts == 4, _why(f"DynamoDB {code} got {attempts} attempts, not 4")


def test_a_default_dynamodb_client_survives_a_short_throttle_burst(monkeypatch):
    """Three throttles then success completes inside one call: the ordinary momentary
    throttle never reaches the caller."""
    throttle = _json_error(_DDB, "ProvisionedThroughputExceededException", 400)
    ok_body = b"{}"
    answers = [throttle, throttle, throttle]

    def answer():
        if answers:
            return answers.pop(0)()
        return urllib3.HTTPResponse(
            body=io.BytesIO(ok_body),
            status=200,
            preload_content=False,
            headers={
                "x-amzn-RequestId": "r",
                "Content-Type": "application/x-amz-json-1.0",
                "Content-Length": str(len(ok_body)),
            },
        )

    transport = _Transport(monkeypatch, answer)
    client = boto3.client("dynamodb", **_KEY)
    client.update_item(TableName="t", Key={"k": {"S": "v"}})
    assert transport.sent == 4
    assert len(transport.slept) == 3


@pytest.mark.parametrize(
    "code,status",
    [("ConditionalCheckFailedException", 400), ("TransactionConflictException", 400)],
)
def test_a_default_dynamodb_client_does_not_retry_a_logical_failure(
    monkeypatch, code, status
):
    transport = _Transport(monkeypatch, _json_error(_DDB, code, status))
    client = boto3.client("dynamodb", **_KEY)
    attempts = _attempts(_ddb_update(client), transport)
    assert attempts == 1, _why(f"DynamoDB {code} got {attempts} attempts, not 1")


def test_a_default_dynamodb_client_retries_a_replicated_write_conflict(monkeypatch):
    """Retried through ``ModeledRetryableChecker`` (the service model marks it
    retryable), not through the transient or throttling checkers that
    ``idp_common.delete_documents`` consults for its own ladder."""
    transport = _Transport(
        monkeypatch, _json_error(_DDB, "ReplicatedWriteConflictException", 409)
    )
    client = boto3.client("dynamodb", **_KEY)
    attempts = _attempts(_ddb_update(client), transport)
    assert attempts == 4, _why(f"ReplicatedWriteConflict got {attempts} attempts")


@pytest.mark.parametrize(
    "answer,label",
    [
        (_xml_error("SlowDown", 503), "SlowDown 503"),
        (_xml_error("InternalError", 500), "InternalError 500"),
        (_connection_refused(), "connection refused"),
    ],
)
def test_a_default_s3_client_makes_three_attempts(monkeypatch, answer, label):
    transport = _Transport(monkeypatch, answer)
    client = boto3.client("s3", **_KEY)
    attempts = _attempts(lambda: client.get_object(Bucket="b", Key="k"), transport)
    assert attempts == 3, _why(f"S3 {label} got {attempts} attempts, not 3")


def test_a_default_dynamodb_sleeps_stay_far_below_the_legacy_25_seconds(monkeypatch):
    """The figure ``delete_documents`` sizes its elapsed budget against is legacy's
    25.5 s per call. Standard's backoff is jittered, so the bound asserted is its
    ceiling: three sleeps of at most 20 s each in principle, measured far lower; the
    assertion is that no single call sleeps longer than legacy's worst case."""
    transport = _Transport(
        monkeypatch,
        _json_error(_DDB, "ProvisionedThroughputExceededException", 400),
    )
    totals = []
    for _ in range(20):
        client = boto3.client("dynamodb", **_KEY)
        _attempts(_ddb_update(client), transport)
        totals.append(sum(transport.slept))
    assert max(totals) < 25.5, _why(f"a DynamoDB call slept {max(totals):.1f}s")


def test_a_long_lived_client_stops_retrying_when_its_retry_quota_runs_out(monkeypatch):
    """The behaviour ``legacy`` does not have. Under sustained throttling one client
    stops retrying after a run of failed calls, so a warm Lambda's module-level client
    fails fast and the caller's own retry (a Step Functions ``Retry``, an application
    ladder) is what carries the work."""
    transport = _Transport(
        monkeypatch,
        _json_error(_DDB, "ProvisionedThroughputExceededException", 400),
    )
    client = boto3.client("dynamodb", **_KEY)
    retried = []
    for _ in range(100):
        retried.append(_attempts(_ddb_update(client), transport) > 1)
    assert not all(retried), _why("a long-lived client retried 100 failed calls")
    first_unretried = retried.index(False)
    assert 10 <= first_unretried <= 60, _why(
        f"the retry quota ran out after {first_unretried} throttled calls"
    )


def _raised(call: Callable[[], object]) -> BaseException:
    try:
        call()
    except Exception as exc:  # noqa: BLE001 - the exception itself is the subject
        return exc
    raise AssertionError("the call did not raise")


#: What a default client raises once its own retries are spent, for each fault the
#: per-document path can meet. A ``standard`` client spends far fewer attempts than a
#: ``legacy`` one, so more of these reach the handler; what keeps that from failing a
#: document is that each is classified transient, which is what lets the state
#: machine's ``Retry`` take the step again.
_EXHAUSTED_CLIENT_FAULTS = [
    ("dynamodb", _json_error(_DDB, "ProvisionedThroughputExceededException", 400)),
    ("dynamodb", _json_error(_DDB, "ThrottlingException", 400)),
    ("dynamodb", _json_error(_DDB, "InternalServerError", 500)),
    ("dynamodb", _connection_refused()),
    ("s3", _xml_error("SlowDown", 503)),
    ("s3", _xml_error("InternalError", 500)),
    ("s3", _connection_refused()),
]


def _call_for(service: str, client) -> Callable[[], object]:
    if service == "dynamodb":
        return _ddb_update(client)
    return lambda: client.get_object(Bucket="b", Key="k")


@pytest.mark.parametrize(
    "service,answer",
    _EXHAUSTED_CLIENT_FAULTS,
    ids=[f"{s}-{i}" for i, (s, _) in enumerate(_EXHAUSTED_CLIENT_FAULTS)],
)
def test_what_an_exhausted_default_client_raises_is_classified_transient(
    monkeypatch, service, answer
):
    from idp_common.utils.transient_errors import is_transient_error

    _Transport(monkeypatch, answer)
    client = boto3.client(service, **_KEY)
    exc = _raised(_call_for(service, client))
    assert is_transient_error(exc), (
        f"{type(exc).__name__}: {exc} is raised by a default {service} client once "
        "its retries are spent, and is_transient_error does not classify it as "
        "transient, so a step that meets it fails the document instead of being "
        "retried by the state machine."
    )


def test_a_logical_dynamodb_failure_is_not_classified_transient(monkeypatch):
    from idp_common.utils.transient_errors import is_transient_error

    _Transport(monkeypatch, _json_error(_DDB, "ConditionalCheckFailedException", 400))
    client = boto3.client("dynamodb", **_KEY)
    assert not is_transient_error(_raised(_ddb_update(client)))


def test_every_dependent_site_exists():
    """The list is what a failure above sends a maintainer to read, so a path in it
    that no longer exists would send them nowhere."""
    root = pathlib.Path(__file__).resolve().parents[4]
    missing = [
        site for site in DEPENDENT_SITES if not (root / site.split(" (")[0]).is_file()
    ]
    assert not missing, f"DEPENDENT_SITES names files that do not exist: {missing}"
