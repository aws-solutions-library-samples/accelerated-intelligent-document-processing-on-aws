# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The profile-write rule for work that writes a profile after the request returns.

Every host route that writes a configuration profile applies the same two checks to
a caller who is not an Admin:

1. ``ConfigurationManager.profile_write_refusal(profile, creator_scope)``: no write
   to ``default`` or a stack-managed profile, and a new profile only within the
   caller's configuration scope (see ``profile_create_refusal``);
2. for a profile that exists, the caller's scope must cover it
   (``config_scope.scope_allows``).

The Test Set Generator writes a class into a profile from a queue consumer, and for
a job described only by a prompt the profile's name (``bootstrap-<class>``) is known
only once the schema is written. So whoever accepts the job resolves the caller's
authority and puts it on the job as ``writer`` (:func:`writer_decision`), and the
consumer applies the two checks to the profile it is about to write
(:func:`write_refusal`) or read a class from (:func:`read_refusal`).

``writer`` is ``{"admin": <bool>, "scope": <list of str, or null>}``: whether the
caller is an Admin, and their configuration scope as resolved (``None`` for
unrestricted, and the strict-isolation sentinel kept as it is). A job without one
predates this module; the consumer then applies only the ``default`` and
stack-managed part, as before.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

from idp_common.config_scope import normalize_scope, scope_allows

#: The job attribute carrying the writer decision.
WRITER_KEY = "writer"


class ProfileWriteRefused(PermissionError):
    """The job's writer may not write (or read) the profile it names."""


def writer_decision(*, admin: bool, scope: Optional[List[str]]) -> Dict[str, Any]:
    """The ``writer`` attribute for a caller: Admin or not, and their scope."""
    if admin:
        return {"admin": True, "scope": None}
    return {"admin": False, "scope": None if scope is None else list(scope)}


def parse_writer(raw: Any) -> Optional[Dict[str, Any]]:
    """The job's ``writer``, ``None`` when the job carries none.

    A ``writer`` that is present but not of the documented shape is refused rather
    than read as an Admin or as unrestricted.
    """
    if raw is None:
        return None
    if not isinstance(raw, Mapping) or not isinstance(raw.get("admin"), bool):
        raise ProfileWriteRefused(
            "The generation job's writer could not be read, so nothing was written."
        )
    scope = raw.get("scope")
    if scope is not None and (
        not isinstance(scope, list) or not all(isinstance(s, str) for s in scope)
    ):
        raise ProfileWriteRefused(
            "The generation job's writer could not be read, so nothing was written."
        )
    return {"admin": raw["admin"], "scope": scope}


def _out_of_scope(profile: str) -> str:
    return (
        f"Configuration Profile '{profile}' is outside your configuration scope. "
        f"Ask an Admin to add a scope entry that covers it."
    )


def write_refusal(
    profile: str, writer: Optional[Mapping[str, Any]], *, config_manager: Any
) -> Optional[str]:
    """Why ``writer`` may not write ``profile``, or ``None``.

    ``None`` for a job with no writer (see the module docstring) and for an Admin.
    Otherwise the host's two checks, read from the stored profile.
    """
    if writer is None or writer.get("admin") is True:
        return None
    scope = normalize_scope(writer.get("scope"))
    check = config_manager.profile_write_check(profile, scope)
    if check.refusal:
        return check.refusal
    if check.exists and not scope_allows(scope, profile):
        return _out_of_scope(profile)
    return None


def read_refusal(profile: str, writer: Optional[Mapping[str, Any]]) -> Optional[str]:
    """Why ``writer`` may not read a class from ``profile``, or ``None``."""
    if writer is None or writer.get("admin") is True:
        return None
    if not scope_allows(normalize_scope(writer.get("scope")), profile):
        return _out_of_scope(profile)
    return None
