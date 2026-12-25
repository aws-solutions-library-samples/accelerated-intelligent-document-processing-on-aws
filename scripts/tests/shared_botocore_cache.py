# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Let every AWS session in one test process reuse the data botocore has already parsed.

botocore gives each new session a `Loader` with an empty cache, so each session lists
every service's data directory and parses its JSON files again. Issue #3073.

Measured on Linux on 2026-12-24 with boto3 1.44.22 and moto 5.1.8: creating a session and
an S3 or DynamoDB client took about 100 ms of CPU, and about 10 ms with the sharing.

Only the cache is shared, between loaders that search the same directories. Each session
keeps its own `Loader`, credentials and region. Sharing the `Loader` itself would be
slower: boto3 adds its data directory to the loader's search paths once per session, so
the list would grow for the whole run.

The repository's root `conftest.py` calls `install`, and so does each package that has
its own `pytest.ini`, because pytest does not load the root file for those.
`test_shared_botocore_cache.py` fails when a suite is missed or the sharing stops working.
"""

from __future__ import annotations

from typing import Any

__all__ = ["install"]

#: The parsed data for each list of directories that a loader searches.
_parsed_data: dict[tuple[str, ...], dict[Any, Any]] = {}


def install() -> None:
    """Share parsed data between the sessions in this process."""
    try:
        from botocore.loaders import Loader
    except ImportError:
        return  # Without botocore there are no sessions.

    # A property, because the search paths can change after a loader is created. The
    # setter ignores the empty cache that `Loader.__init__` assigns.
    def shared_cache(loader: Loader) -> dict[Any, Any]:
        return _parsed_data.setdefault(tuple(loader.search_paths), {})

    setattr(Loader, "_cache", property(shared_cache, lambda loader, cache: None))
