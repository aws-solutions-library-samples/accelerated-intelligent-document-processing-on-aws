# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Which `conftest.py` files pytest loads for a directory of tests in this repository.

`test_no_outbound_aws_is_universal.py` checks the premise both functions rely on: only a
`pytest.ini` configures pytest here.
"""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def rootdir_for(root: Path) -> Path:
    """The directory pytest would compute as rootdir for `pytest <root>`.

    pytest walks from the argument upwards and takes the first ancestor holding an
    inifile; `confcutdir` then defaults to that, so it is also the highest directory
    whose `conftest.py` is loaded.
    """
    for candidate in (root, *root.parents):
        if (candidate / "pytest.ini").is_file():
            return candidate
        if candidate == REPO_ROOT:
            break
    return REPO_ROOT


def conftest_chain(root: Path) -> list[Path]:
    """The `conftest.py` files pytest loads for `pytest <root>`, outermost first.

    From the rootdir down to the root itself. Conftests *below* the root are loaded
    too, per collected directory, and are deliberately not counted here: a control
    present in one subdirectory does not cover the root.
    """
    top = rootdir_for(root)
    chain: list[Path] = []
    for candidate in (root, *root.parents):
        conftest = candidate / "conftest.py"
        if conftest.is_file():
            chain.append(conftest)
        if candidate == top:
            break
    return list(reversed(chain))
