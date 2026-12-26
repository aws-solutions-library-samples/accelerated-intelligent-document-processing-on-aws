# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``s3.write_content`` stores each object with its content type.

The type is inferred from the content when the caller gives none, and the caller's
wins when it does. The test was written against a fault the rest of the suite let
through (#3182): with the condition reversed, no ``ContentType`` would be sent at all.
"""

from unittest.mock import MagicMock, patch

import pytest

from idp_common import s3

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "content, content_type, expected",
    [
        ({"a": 1}, None, "application/json"),
        ([1, 2], None, "application/json"),
        ("text", None, "text/plain"),
        (b"\x00\x01", None, "application/octet-stream"),
        ("<p/>", "text/html", "text/html"),
    ],
)
def test_the_object_is_stored_with_its_content_type(content, content_type, expected):
    client = MagicMock()
    with patch.object(s3, "get_s3_client", return_value=client):
        s3.write_content(content, "bucket", "key", content_type=content_type)

    assert client.put_object.call_args.kwargs["ContentType"] == expected
