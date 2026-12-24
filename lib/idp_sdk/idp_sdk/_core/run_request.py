# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The input a test set run sends to the stack's test runner.

One function, used by ``IDPClient.batch.process(test_set=...)`` and by
``idp-cli process --test-set``, so the two cannot disagree about what a run pins.
The field names are the ones the web UI's ``startTestRun`` sends.
"""

from typing import Any, Dict, Optional


def validate_test_set_version(test_set_version: Any) -> Optional[int]:
    """``test_set_version`` as a positive int, or ``None`` when it was not given.

    Raises ``ValueError`` for anything else. The test runner refuses a version the
    set has not published; this refuses only what cannot be a version at all, so a
    typo fails before a run is started.
    """
    if test_set_version is None:
        return None
    if isinstance(test_set_version, bool) or not isinstance(test_set_version, int):
        raise ValueError(
            f"test_set_version must be a positive integer, got {test_set_version!r}"
        )
    if test_set_version < 1:
        raise ValueError(
            f"test_set_version must be a positive integer, got {test_set_version}"
        )
    return test_set_version


def test_runner_input(
    test_set: str,
    *,
    context: Optional[str] = None,
    number_of_files: Optional[int] = None,
    config_version: Optional[str] = None,
    config_revision: Optional[int] = None,
    test_set_version: Optional[int] = None,
) -> Dict[str, Any]:
    """The ``arguments.input`` object of a test runner invocation.

    ``test_set_version`` pins the labels the run is scored against. Left out, the
    run scores the set's current labels, including corrections still in progress,
    which is the test runner's default and the web UI's **Current labels**.
    ``config_revision`` pins the configuration the same way: without it the run
    records the profile while using whatever that profile currently holds.
    """
    run_input: Dict[str, Any] = {"testSetId": test_set}
    if context:
        run_input["context"] = context
    if number_of_files is not None:
        run_input["numberOfFiles"] = number_of_files
    if config_version:
        run_input["configVersion"] = config_version
    if config_revision is not None:
        run_input["configRevision"] = int(config_revision)
    version = validate_test_set_version(test_set_version)
    if version is not None:
        run_input["testSetVersion"] = version
    return run_input


# Not a pytest test, despite the name.
test_runner_input.__test__ = False  # type: ignore[attr-defined]
