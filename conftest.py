# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Test setup for every suite whose pytest rootdir is the repository root.

pytest does not load this file for a package with its own `pytest.ini`. Such a package
makes the same call from its own `conftest.py`, and
`scripts/tests/test_shared_botocore_cache.py` fails until it does.
"""


# Reuse the data botocore parsed for one AWS session in the next one, so that creating a
# client in a test costs less (#3073), and fail the run if a test changed that data. See
# scripts/tests/shared_botocore_cache.py.
def _share_botocore_cache():
    import pathlib as _pathlib
    import sys as _sys

    for ancestor in _pathlib.Path(__file__).resolve().parents:
        helper = ancestor / "scripts" / "tests"
        if not (helper / "shared_botocore_cache.py").is_file():
            continue
        _sys.path.insert(0, str(helper))
        try:
            from shared_botocore_cache import fixture, install

            install()
            return fixture()
        finally:
            _sys.path.pop(0)
    return None


shared_botocore_data = _share_botocore_cache()
