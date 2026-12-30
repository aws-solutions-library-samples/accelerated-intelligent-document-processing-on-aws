# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""What both publishers do with a notice: decide, refuse, read the index, upload.

``idp-cli publish`` (``idp_sdk/_core/publish.py``) and ``idp-feature-cli publish``
(``idp_feature_sdk/publisher.py``) both generate a notice for what they publish and
upload it beside the images, under ``<release or extension prefix>/<version>/``.
This module is the part they share, so that the two cannot differ:

* :func:`notice_enabled`: on by default; ``--third-party-notice off`` or
  ``IDP_THIRD_PARTY_NOTICE=off`` turns it off for either publisher.
* :func:`refuse_blockers`: in strict mode (``IDP_THIRD_PARTY_NOTICE_STRICT=1``, and the
  default for a public publish), a notice with a
  blocker, or with anything it could not read, stops the publish before the notice
  is uploaded (what each publisher has uploaded by then is in its own docstring).
* :func:`refuse_forbidden`: an AGPL component or a JavaScript package manager in an
  image stops any publish.
* :func:`upload`: both files, each only when its bytes changed, with a local copy.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Callable, Mapping

from botocore.exceptions import ClientError

from .notice import INVENTORY_FILE, NOTICE_FILE, Notice

#: ``on`` (the default) or ``off``; what ``--third-party-notice`` sets.
NOTICE_VARIABLE = "IDP_THIRD_PARTY_NOTICE"
#: Set to 1 (or true/yes) to fail a publish whose notice has a blocker.
STRICT_VARIABLE = "IDP_THIRD_PARTY_NOTICE_STRICT"
MODES = ("on", "off")
_AFFIRMATIVE = ("1", "true", "yes", "y", "on")


class NoticeError(ValueError):
    """The notice cannot be published; the message says why."""


def notice_enabled(flag: str | None, environ: Mapping[str, str]) -> bool:
    """Whether to publish the notice: the flag, else the variable, else on."""
    value = (flag or environ.get(NOTICE_VARIABLE) or "on").strip().lower()
    if value not in MODES:
        raise NoticeError(
            f"--third-party-notice / {NOTICE_VARIABLE} must be on or off, not {value!r}"
        )
    return value == "on"


def strict(environ: Mapping[str, str], public: bool = False) -> bool:
    """Whether a blocker fails the publish.

    ``IDP_THIRD_PARTY_NOTICE_STRICT`` decides when it is set (``0`` or ``false`` turns
    strict mode off); unset, a public publish is strict and any other is not, so a
    public release cannot ship a notice with a blocker by accident.
    """
    value = (environ.get(STRICT_VARIABLE) or "").strip().lower()
    if value:
        return value in _AFFIRMATIVE
    return public


def refuse_blockers(
    notice: Notice,
    environ: Mapping[str, str],
    log: Callable[[str], None],
    public: bool = False,
) -> None:
    """Report every blocker; with strict mode, refuse the publish when there is one."""
    blockers = notice.blockers
    for item in notice.unread:
        log(f"Third-party notice: not read: {item}")
    if not blockers and not notice.unread:
        return
    if blockers:
        log(
            f"Third-party notice: {len(blockers)} blockers (a licence or its text is "
            f'missing; each is listed under "blockers" in {INVENTORY_FILE}):'
        )
    for entry in blockers:
        log(
            f"  - [{entry.id}] {entry.component.name} {entry.component.version}: "
            f"{'; '.join(entry.blockers)}"
        )
    if strict(environ, public):
        cause = (
            f"{STRICT_VARIABLE} is set"
            if (environ.get(STRICT_VARIABLE) or "").strip()
            else "the publish is public, which makes it strict"
        )
        raise NoticeError(
            f"{cause}, and the third-party notice has "
            f"{len(blockers)} blockers and {len(notice.unread)} items it could not "
            "read; the notice was not uploaded"
        )


def strict_problems(notice: Notice) -> list[str]:
    """Everything a strict publish refuses a notice for, one line each.

    What no publish may ship (:attr:`Notice.refused`), every blocker, and every item
    the notice could not read. :func:`refuse_blockers` and :func:`refuse_forbidden`
    refuse on these in a publish; a backfill of a public release refuses on all of
    them at once.
    """
    problems = [f"may not ship: {item}" for item in notice.refused]
    problems += [
        f"blocker: {e.component.name} {e.component.version}: {'; '.join(e.blockers)}"
        for e in notice.blockers
    ]
    problems += [f"not read: {item}" for item in notice.unread]
    return problems


def refuse_forbidden(notice: Notice) -> None:
    """Refuse, in any mode, what no publish may ship: an AGPL component, or a
    JavaScript package manager (npm, npx, corepack, yarn, pnpm) in an image."""
    if notice.refused:
        shown = "; ".join(notice.refused[:10])
        more = (
            f" and {len(notice.refused) - 10} more" if len(notice.refused) > 10 else ""
        )
        raise NoticeError(f"the release may not ship: {shown}{more}")


def _missing(error: ClientError) -> bool:
    return error.response.get("Error", {}).get("Code") in (
        "404",
        "NoSuchKey",
        "NotFound",
    )


def notice_keys(prefix_and_version: str) -> tuple[str, str]:
    base = prefix_and_version.strip("/")
    return f"{base}/{NOTICE_FILE}", f"{base}/{INVENTORY_FILE}"


def upload(
    s3: Any,
    bucket: str,
    prefix_and_version: str,
    notice: Notice,
    out_dir: Path,
    text: bytes | None = None,
) -> list[str]:
    """Write both files to ``out_dir`` and upload the ones whose bytes changed.

    ``text`` replaces the rendered notice as ``THIRD-PARTY-LICENSES.txt``: an
    extension uploads its UI build's own file there, beside its ``ui-bundle.js``,
    since each of its images carries its own. Each object carries its SHA-256 as
    ``sha256`` metadata, which is how an unchanged file is recognised without being
    read. Returns the names uploaded.
    """
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    if text is None:
        text = notice.text().encode("utf-8")
    bodies = [
        (NOTICE_FILE, text, "text/plain; charset=utf-8"),
        (INVENTORY_FILE, notice.json().encode("utf-8"), "application/json"),
    ]
    base = prefix_and_version.strip("/")
    uploaded = []
    for name, data, content_type in bodies:
        key = f"{base}/{name}"
        (out_dir / name).write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        try:
            head = s3.head_object(Bucket=bucket, Key=key)
            current = (head.get("Metadata") or {}).get("sha256")
        except ClientError as error:
            if not _missing(error):
                raise
            current = None
        if current == digest:
            continue
        s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=data,
            ContentType=content_type,
            Metadata={"sha256": digest},
        )
        uploaded.append(name)
    return uploaded
