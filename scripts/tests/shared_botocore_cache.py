# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Let every AWS session in one test process reuse the data botocore has already parsed.

botocore gives each new session a `Loader` with an empty cache, so each session lists
every service's data directory and parses its JSON files again. That is most of the cost
of creating a client in a new session. Issue #3073.

Only the cache is shared. Each session keeps its own `Loader`, credentials and region.
Sharing the `Loader` itself would be slower: boto3 adds its data directory to the
loader's search paths once per session, so the list would grow for the whole run.

The repository's root `conftest.py` calls `install`, and so does each package that has
its own `pytest.ini`, because pytest does not load the root file for those.
`test_shared_botocore_cache.py` fails when a suite is missed or the sharing stops working.
"""

from __future__ import annotations

from typing import Any

__all__ = ["install"]

#: The parsed data for each `AWS_DATA_PATH` value. The key is None when it is not set.
_parsed_data: dict[str | None, dict[Any, Any]] = {}


def install() -> None:
    """Share parsed data between the sessions this process creates from now on."""
    try:
        import botocore.session
        from botocore.loaders import create_loader
    except ImportError:
        return  # Without botocore there are no sessions.

    def create_sharing_loader(search_path_string=None):
        loader = create_loader(search_path_string)
        loader._cache = _parsed_data.setdefault(search_path_string, {})
        return loader

    botocore.session.create_loader = create_sharing_loader
