# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""``repo_files.files_by_directory`` finds every file below a directory.

Gates look up the source files of every Lambda function through it. A lookup that missed
a file would fail none of them: the gate would check less and still pass.

``tracked_paths`` is driven against a real tree in
``test_repo_walk_guards_prune_local_work.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from repo_files import files_by_directory

pytestmark = pytest.mark.unit


def test_a_directory_holds_every_file_below_it_in_the_given_order() -> None:
    handler, helper, sibling, _top = paths = [
        Path("src/b/index.py"),
        Path("src/b/lib/helper.py"),
        Path("src/bc/index.py"),
        Path("src/a.py"),
    ]

    found = files_by_directory(paths)

    assert found == {
        Path("."): paths,
        Path("src"): paths,
        Path("src/b"): [handler, helper],
        Path("src/b/lib"): [helper],
        Path("src/bc"): [sibling],
    }
