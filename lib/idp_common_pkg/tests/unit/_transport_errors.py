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
