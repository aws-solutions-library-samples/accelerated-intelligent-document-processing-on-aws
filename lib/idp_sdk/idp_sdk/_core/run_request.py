# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The input a test set run sends to the stack's test runner.

Holds the shape of the test runner's ``arguments.input`` for its one caller,
``BatchOperation._process_test_set``, which is how both the SDK and ``idp-cli process
--test-set`` start a run. The field names are the ones the web UI's ``startTestRun``
sends.
"""

import json
import logging
from typing import Any, Dict, Optional

logger = logging.getLogger(__name__)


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


def build_test_run_input(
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


def version_has_stored_labels(
    lambda_client, resolver_function: Optional[str], test_set: str, version: int
) -> Optional[bool]:
    """Whether published ``version`` of ``test_set`` holds stored labels.

    A version with none has nothing for the file copier to stage, so a run pinned to
    it scores the set's **current** labels while recording the version it was asked
    for. The web UI labels such a version on the run form from the same
    ``getTestSetVersions`` answer. ``None`` when it cannot be told (no resolver, a
    failed call, a version the answer does not list); the test runner still refuses
    a version the set has not published.
    """
    if not resolver_function:
        return None
    try:
        response = lambda_client.invoke(
            FunctionName=resolver_function,
            Payload=json.dumps(
                {
                    "info": {"fieldName": "getTestSetVersions"},
                    "arguments": {"testSetId": test_set},
                }
            ),
        )
        versions = json.loads(response["Payload"].read())
    except Exception as exc:  # noqa: BLE001 - advisory read; the run decides
        logger.debug(
            "getTestSetVersions failed for %s: %s", test_set, exc, exc_info=True
        )
        return None
    if not isinstance(versions, list):
        return None
    for item in versions:
        if isinstance(item, dict) and item.get("version") == version:
            stored = item.get("hasStoredLabels")
            return stored if isinstance(stored, bool) else None
    return None


def no_stored_labels_warning(test_set: str, version: int) -> str:
    """What to tell a caller who pinned a version with no stored labels."""
    return (
        f"Test set '{test_set}' version {version} has no stored labels, so this run "
        f"scores the set's current labels while recording version {version}. "
        "Publish a new version to pin the labels as they are now."
    )
