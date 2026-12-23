# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""botocore's transport failures, derived from botocore rather than listed (#2386).

The Bedrock ladders retry botocore's transient transport base classes, the set
botocore's ``standard`` retry mode uses
(``botocore.retries.standard.TransientRetryableChecker``). A test that
names the subclasses it builds is the same enumeration the defect was: it would keep
passing while a subclass it did not name went unretried. So the universe here is read
off botocore's class tree, and every class in it gets an instance built from its own
``fmt`` template.

:func:`raised_by_botocore` is the other half: the exception a real
``bedrock-runtime`` client raises when the TLS or TCP layer below urllib3 fails, with
urllib3's and botocore's own wrapping applied. Only
``urllib3.connection.HTTPSConnection.connect`` is replaced, so nothing leaves the
process.
"""

from __future__ import annotations

import ssl
import string
from unittest.mock import patch

import boto3
import botocore.exceptions
import urllib3.connection
import urllib3.exceptions
from botocore.config import Config
from botocore.httpsession import URLLib3Session
from botocore.retries.standard import TransientRetryableChecker
from urllib3.util.ssl_match_hostname import CertificateError

#: botocore's real transport, captured at import, before the suite's autouse
#: no-outbound fixture replaces it for each test.
REAL_SEND = URLLib3Session.send


def transport_error_classes() -> list[type[Exception]]:
    """Every botocore class under botocore's transient transport bases, bases
    included.

    A bare ``HTTPClientError`` is real: botocore's ``httpsession.send`` raises it for
    any urllib3 failure it has no specific class for."""
    # From botocore's checker, never from the production tuple: the tests measure
    # the ladders against botocore, so the universe cannot come from the code under
    # test.
    bases = list(TransientRetryableChecker._TRANSIENT_EXCEPTION_CLS)
    assert bases, "botocore's transient exception set could not be read"
    found: list[type[Exception]] = []
    pending = list(bases)
    while pending:
        cls = pending.pop(0)
        if cls in found or not cls.__module__.startswith("botocore"):
            continue
        found.append(cls)
        pending.extend(cls.__subclasses__())
    # An empty universe would collect as a skip, not a failure.
    assert len(found) > len(bases), found
    return found


def transport_error(cls: type[Exception]) -> Exception:
    """An instance of ``cls`` with every field its message template names."""
    fmt = getattr(cls, "fmt", "")
    fields = {name for _, name, _, _ in string.Formatter().parse(fmt) if name}
    return cls(**{name: f"https://bedrock.local/{name}" for name in fields})


def _runtime_client():
    return boto3.client(
        "bedrock-runtime",
        region_name="us-east-1",
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        config=Config(retries={"total_max_attempts": 1, "mode": "standard"}),
    )


#: What the TLS layer raises, as Python's ``ssl`` module raises it. The EOF is a TLS
#: session that broke, which is transient; the
#: verification failure is the one ``SSLError`` that is not transient.
TLS_EOF = ssl.SSLEOFError(
    8, "[SSL: UNEXPECTED_EOF_WHILE_READING] EOF occurred in violation of protocol"
)
CERTIFICATE_UNTRUSTED = ssl.SSLCertVerificationError(
    1,
    "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: "
    "unable to get local issuer certificate",
)
#: urllib3's own hostname check, which carries no OpenSSL reason text: only the class
#: identifies it as a verification failure.
HOSTNAME_MISMATCH = CertificateError(
    "hostname 'bedrock-runtime.us-east-1.amazonaws.com' doesn't match 'proxy.example'"
)


def raised_by_botocore(low_level: BaseException) -> BaseException:
    """What a real client raises when opening the connection raises ``low_level``."""
    client = _runtime_client()

    def connect(self, *args, **kwargs):
        raise low_level

    with (
        patch.object(URLLib3Session, "send", REAL_SEND),
        patch.object(urllib3.connection.HTTPSConnection, "connect", connect),
    ):
        try:
            client.converse(
                modelId="us.amazon.nova-lite-v1:0",
                messages=[{"role": "user", "content": [{"text": "hi"}]}],
            )
        except botocore.exceptions.BotoCoreError as error:
            return error
    raise AssertionError("the stubbed connection did not fail")


#: OpenSSL's reason for an ``https`` client answered by a plaintext port, as the
#: ``ssl`` module raises it (measured against a local plaintext socket).
TLS_WRONG_VERSION = ssl.SSLError(
    1, "[SSL: WRONG_VERSION_NUMBER] wrong version number (_ssl.c:1010)"
)


def real_invalid_header_error() -> BaseException:
    """What a real S3 client raises for a header value it cannot send: botocore's
    ``httpsession.send`` re-raises the ``ValueError`` as ``HTTPClientError``.
    The connection is stubbed to fail, so nothing leaves the process."""
    client = boto3.client(
        "s3",
        region_name="us-east-1",
        # Plain HTTP: urllib3 opens an HTTPS connection before sending the headers,
        # and a plain one only after, which is where the value is refused.
        endpoint_url="http://s3.local",
        aws_access_key_id="AKIAIOSFODNN7EXAMPLE",
        aws_secret_access_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        config=Config(retries={"total_max_attempts": 1, "mode": "standard"}),
    )

    def connect(self, *args, **kwargs):
        raise ConnectionRefusedError(61, "Connection refused")

    with (
        patch.object(URLLib3Session, "send", REAL_SEND),
        patch.object(urllib3.connection.HTTPConnection, "connect", connect),
        patch.object(urllib3.connection.HTTPSConnection, "connect", connect),
    ):
        try:
            client.put_object(Bucket="b", Key="k", Body=b"x", ContentType="a\r\nb")
        except botocore.exceptions.BotoCoreError as error:
            assert type(error) is botocore.exceptions.HTTPClientError, error
            return error
    raise AssertionError("the request did not fail")


def deterministic_transport_failures() -> dict[str, BaseException]:
    """Transport failures under botocore's transient bases that fail the same way on
    every attempt, by name: the shapes a real client raises (or, where noted, the
    chain botocore builds) for a refused TLS negotiation, a missing CA bundle and a
    request botocore could not build. ``model_utils.is_deterministic_transport_failure``
    is the rule every Bedrock ladder and ``utils.transient_errors`` apply to them."""
    return {
        "SSLError (wrong version number, real client)": raised_by_botocore(
            TLS_WRONG_VERSION
        ),
        "SSLError (handshake failure alert, real client)": raised_by_botocore(
            ssl.SSLError(
                1, "[SSL: SSLV3_ALERT_HANDSHAKE_FAILURE] sslv3 alert handshake failure"
            )
        ),
        # The chain botocore raises for ``verify=`` naming a missing file.
        "SSLError (missing CA bundle)": botocore.exceptions.SSLError(
            endpoint_url="https://bedrock.local/",
            error=urllib3.exceptions.SSLError(
                FileNotFoundError(2, "No such file or directory")
            ),
        ),
        "HTTPClientError (invalid header value, real client)": (
            real_invalid_header_error()
        ),
        # The chain botocore raises for a malformed proxy URL.
        "HTTPClientError (malformed proxy URL)": botocore.exceptions.HTTPClientError(
            error=ValueError("Invalid IPv6 URL")
        ),
    }
