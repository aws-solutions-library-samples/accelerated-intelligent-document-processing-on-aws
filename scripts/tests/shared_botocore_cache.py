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

A test that changes the shared data in place changes it for every later test in the
process. The same files bind `fixture`, which fails the run when that has happened.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from pathlib import Path
from typing import Any

__all__ = ["changed_data", "fixture", "install"]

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


def _with_botocore_changes(name: str, data: Any) -> Any:
    """`data` with every change made to it that botocore itself makes in place.

    The first call of an S3 or S3 Control operation edits that operation in the parsed
    model, and looking up an endpoint fills in that endpoint's defaults. None of these
    changes has an effect the second time, so data that a test used and data fresh from
    the file come out equal.
    """
    from botocore import handlers
    from botocore.model import ServiceModel
    from botocore.regions import EndpointResolver

    if name == "endpoints":
        data = copy.deepcopy(data)
        resolver = EndpointResolver(data)
        for partition in data["partitions"]:
            for service, details in partition["services"].items():
                for region, endpoint in details.get("endpoints", {}).items():
                    endpoint.pop("deprecated", None)  # It logs a warning for each.
                    resolver.construct_endpoint(service, region, partition["partition"])
        return data
    parts = Path(name).parts
    change = {
        ("s3", "service-2"): handlers.remove_bucket_from_url_paths_from_model,
        ("s3control", "service-2"): handlers.remove_accid_host_prefix_from_model,
    }.get((parts[0], parts[-1]))
    if change is None:
        return data
    data = copy.deepcopy(data)
    model = ServiceModel(data)
    for operation in model.operation_names:
        change({}, model.operation_model(operation), {})
    return data


def _differences(parsed: Any, shared: Any, where: str = "") -> Iterator[str]:
    """The path of each value that is not the same in both."""
    if parsed == shared:
        return  # Much faster than visiting each value below.
    if isinstance(parsed, list) and isinstance(shared, list):
        parsed, shared = dict(enumerate(parsed)), dict(enumerate(shared))
    if not (isinstance(parsed, dict) and isinstance(shared, dict)):
        yield where
        return
    for key in {**parsed, **shared}:
        inner = f"{where}.{key}" if where else str(key)
        if key in parsed and key in shared:
            yield from _differences(parsed[key], shared[key], inner)
        else:
            yield inner


def changed_data() -> list[str]:
    """Where the shared data no longer matches the files botocore parsed it from."""
    shared = dict(_parsed_data)
    if not shared:
        return []
    from botocore.loaders import Loader

    changed = []
    try:
        for paths, cache in shared.items():
            # Read every file again, but not the directory listings, which take longer.
            _parsed_data[paths] = {
                key: value
                for key, value in cache.items()
                if not key[0].startswith("load_")
            }
            loader = Loader(
                extra_search_paths=list(paths), include_default_search_paths=False
            )
            # Each parsed file has one entry of this kind. A service model has a second
            # entry, `load_service_model`, that holds the same object.
            for key in [key for key in cache if key[0] == "load_data_with_path"]:
                name = key[1]
                if len(Path(name).parts) == 3 and not name.endswith("-extras"):
                    # This call adds the file's extras, which `load_data` does not.
                    service, version, kind = Path(name).parts
                    parsed = loader.load_service_model(service, kind, version)
                else:
                    parsed = loader.load_data(name)
                changed += [
                    f"{name}: {where}"
                    for where in _differences(
                        _with_botocore_changes(name, parsed),
                        _with_botocore_changes(name, cache[key][0]),
                    )
                ]
    finally:
        _parsed_data.update(shared)
    return changed


def fixture():
    """A fixture for a `conftest.py` to bind, which fails a run that changed the data."""
    import pytest

    @pytest.fixture(scope="session", autouse=True)
    def shared_botocore_data_is_unchanged():
        yield
        changed = changed_data()
        if changed:
            pytest.fail(
                f"A test in this process changed data that botocore parsed, and every "
                f"later AWS session in the process read the changed copy: {changed[:20]}. "
                f"It can be any test that ran, not only the one this error names. Make "
                f"the change on a copy (`copy.deepcopy`), or undo it when the test ends.",
                pytrace=False,
            )

    return shared_botocore_data_is_unchanged
