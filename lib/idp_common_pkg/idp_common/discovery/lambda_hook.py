# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Where discovery stages a document for a LambdaHook to read.

Discovery sends the sample document to the model as a Converse ``document``
block. On the ``LambdaHook`` route, ``BedrockClient`` uploads that block's bytes
to S3 and hands the hook an ``s3Location`` instead, because a Lambda payload is
JSON and cannot carry bytes. The processing functions stage in
``WORKING_BUCKET``; the discovery functions do not have one and carry
``DISCOVERY_BUCKET``, so that is the fallback. They may write its
``temp/lambdahook/`` prefix (the upload resolver can write the whole bucket).
"""

import os
from typing import Optional


def discovery_lambda_hook_staging_bucket() -> Optional[str]:
    """``WORKING_BUCKET`` when set, else ``DISCOVERY_BUCKET``, else None."""
    return (
        os.environ.get("WORKING_BUCKET") or os.environ.get("DISCOVERY_BUCKET") or None
    )
