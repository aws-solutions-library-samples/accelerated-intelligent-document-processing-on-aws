# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Every suite reuses botocore's parsed data between sessions, and nothing else.

Losing the sharing breaks no test. It only makes the suites slower, so without this file
a new package with its own `pytest.ini`, or a botocore upgrade that renames the attribute
`shared_botocore_cache.py` sets, would go unnoticed. Issue #3073.
"""

from __future__ import annotations

import os
import runpy
import subprocess
import sys
from pathlib import Path

import boto3
import botocore.session
import pytest
from conftest_chain import conftest_chain, rootdir_for
from repo_files import tracked_paths

REPO_ROOT = Path(__file__).resolve().parents[2]

pytestmark = pytest.mark.unit


def _turns_sharing_on(conftest: Path) -> bool:
    """Whether `conftest` names the helper. The probe below checks that it works."""
    return "shared_botocore_cache" in conftest.read_text(encoding="utf-8")


def _sharing_conftests() -> list[Path]:
    return [
        path
        for path in tracked_paths(REPO_ROOT, "*.py")
        if path.name == "conftest.py" and _turns_sharing_on(path)
    ]


def _new_session() -> botocore.session.Session:
    """A new botocore session, set up by boto3 the way `boto3.client` sets one up."""
    session = botocore.session.Session()
    boto3.Session(botocore_session=session)
    return session


def test_every_directory_of_tests_loads_the_sharing():
    directories = {
        path.parent
        for path in tracked_paths(REPO_ROOT, "*.py")
        if path.name.startswith("test_") or path.name.endswith("_test.py")
    }
    assert directories, "no directory of tests was found"
    missing = sorted(
        f"{directory.relative_to(REPO_ROOT)} "
        f"(pytest.ini in {rootdir_for(directory).relative_to(REPO_ROOT)})"
        for directory in directories
        if not any(_turns_sharing_on(path) for path in conftest_chain(directory))
    )
    assert not missing, (
        f"these directories load no conftest.py that shares botocore's parsed data, so "
        f"each new AWS session in them reads it from disk again: {missing}. pytest does "
        f"not load the repository's root conftest.py for a package with its own "
        f"pytest.ini. Copy `_share_botocore_cache` from the root conftest.py into that "
        f"package's conftest.py."
    )


_PROBE = """
import importlib.util
import sys
from pathlib import Path

conftest = Path(sys.argv[1])
sys.path.insert(0, str(conftest.parent))
spec = importlib.util.spec_from_file_location("conftest_under_probe", conftest)
module = importlib.util.module_from_spec(spec)
sys.modules["conftest_under_probe"] = module
spec.loader.exec_module(module)

import boto3
import botocore.session

sessions = [botocore.session.Session() for _ in range(2)]
for session in sessions:
    boto3.Session(botocore_session=session)
first, second = sessions
assert first.get_service_data("sts") is second.get_service_data("sts"), (
    "sessions no longer share parsed service data"
)
loaders = [session.get_component("data_loader") for session in sessions]
assert loaders[0] is not loaders[1], "sessions share one loader"
assert loaders[0].search_paths == loaders[1].search_paths, "search paths differ"
"""


@pytest.mark.parametrize(
    "conftest",
    _sharing_conftests(),
    ids=lambda path: path.relative_to(REPO_ROOT).as_posix(),
)
def test_each_conftest_shares_parsed_data_and_not_the_loader(conftest: Path):
    """In a process of its own, because loading another suite's conftest changes this one.

    The loader has to stay separate because boto3 adds its data directory to the
    loader's search paths once per session, so a shared loader slows down over a run.
    """
    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    try:
        from first_party_paths import pinned_environment
    finally:
        sys.path.pop(0)
    result = subprocess.run(
        [sys.executable, "-c", _PROBE, str(conftest)],
        cwd=REPO_ROOT,
        env=pinned_environment(REPO_ROOT, dict(os.environ)),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr[-3000:]


def test_loading_a_second_conftest_keeps_the_shared_data():
    """One run can load several of these files, and each one turns the sharing on."""
    before = _new_session().get_service_data("sts")
    runpy.run_path(str(REPO_ROOT / "conftest.py"))
    assert _new_session().get_service_data("sts") is before


@pytest.fixture
def made_up_service(tmp_path) -> str:
    """A data directory that holds one service botocore does not have."""
    model = tmp_path / "made-up-service" / "2020-01-01" / "service-2.json"
    model.parent.mkdir(parents=True)
    model.write_text("{}", encoding="utf-8")
    return str(tmp_path)


def test_a_session_with_its_own_data_path_reads_that_path(made_up_service, monkeypatch):
    assert "made-up-service" not in _new_session().get_available_services()
    monkeypatch.setenv("AWS_DATA_PATH", made_up_service)
    assert "made-up-service" in _new_session().get_available_services()
    monkeypatch.delenv("AWS_DATA_PATH")
    assert "made-up-service" not in _new_session().get_available_services()


def test_a_search_path_added_to_one_session_does_not_reach_another(made_up_service):
    """boto3 adds a search path after botocore creates the loader, and a test can too."""
    changed = _new_session()
    changed.get_component("data_loader").search_paths.append(made_up_service)
    assert "made-up-service" in changed.get_available_services()
    assert "made-up-service" not in _new_session().get_available_services()


def test_credentials_and_region_stay_with_their_session():
    sessions = [
        boto3.Session(
            aws_access_key_id=key, aws_secret_access_key="unused", region_name=region
        )
        for key, region in (("first", "us-west-2"), ("second", "eu-west-1"))
    ]
    urls = [
        session.client("sts").generate_presigned_url("get_caller_identity")
        for session in sessions
    ]
    assert "Credential=first%2F" in urls[0] and "%2Fus-west-2%2F" in urls[0]
    assert "Credential=second%2F" in urls[1] and "%2Feu-west-1%2F" in urls[1]


def test_the_root_conftest_loads_without_botocore(monkeypatch):
    """A suite that needs no AWS SDK still runs in an environment without one."""
    for name in ("botocore", "botocore.loaders", "botocore.session"):
        monkeypatch.setitem(sys.modules, name, None)
    runpy.run_path(str(REPO_ROOT / "conftest.py"))
