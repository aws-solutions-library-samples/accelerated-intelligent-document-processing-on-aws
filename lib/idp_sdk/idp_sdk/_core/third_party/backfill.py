# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Write the third-party notice into a release that was published without one.

:func:`backfill_notice` is the notice half of a backfill:
``PublishOperation.backfill_compliance`` (``idp-cli backfill-compliance``) calls it
with the report ``idp_sdk._core.sources.backfill.backfill`` rebuilt from the
release's bucket, whose ``version`` and ``targets`` (each with ``label``,
``prefix_and_version``, ``layout`` and ``lockfiles``) describe the release, after
that plan has checked every key the run writes. For each target (the release, and
each extension published with it) this generates the notice from that layout, the
UI lockfiles of the release's tag, and writes
``THIRD-PARTY-LICENSES.txt`` and ``third-party-inventory.json`` under the target's
``<prefix>/<version>/``.

The writes follow the source bundle's rules: only keys that do not exist yet, each
with the ``acl`` given (``public-read`` by default, as for a public release whose
bucket takes object ACLs; ``None`` sets no ACL, for a bucket that grants read by
policy or a release that is not public); an existing key is refused, never replaced; nothing
outside the target's prefix, and nothing under ``images/``, is written. A dry run
writes nothing and describes the plan. A published web UI bundle is not changed,
so for a backfilled release the notice is beside the images only, and the UI's npm
packages come from its lockfile (the module graph of that build was not recorded),
each entry saying that the bundle's own contents were not inspected, with its
licence files read from the tarball the lockfile pins.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Callable

from botocore.exceptions import ClientError

from . import release_notice, scan_images, webui
from .images import Component
from .notice import ACCELERATOR_ADDRESS, INVENTORY_FILE, NOTICE_FILE
from .publishing import notice_keys, strict_problems


class BackfillError(RuntimeError):
    """A notice key already exists, or a target cannot be read."""


def _exists(s3: Any, bucket: str, key: str) -> bool:
    try:
        s3.head_object(Bucket=bucket, Key=key)
    except ClientError as error:
        if error.response.get("Error", {}).get("Code") in (
            "404",
            "NoSuchKey",
            "NotFound",
        ):
            return False
        raise
    return True


def _ui(
    lockfiles: Any,
    tarball_cache: Path | None = None,
    fetch=None,
    repo_root: Path | None = None,
) -> Any:
    """The published UI's packages, from the release tag's lockfiles.

    The module graph of a released build was not recorded, so every production
    package of its lockfile is listed, which can name a package the bundle left out
    and never misses one it holds (``webui.lockfile_inventory``). With
    ``tarball_cache`` each package's licence files are read from the tarball the
    lockfile pins, checked against its integrity hash.
    """
    from . import UiInventory

    components: list[Component] = []
    texts: dict[str, str] = {}
    for label, path in lockfiles or []:
        found, found_texts = webui.lockfile_inventory(
            Path(path).parent, bundle=str(label), tarball_cache=tarball_cache,
            fetch=fetch,
            registry_ui_dir=Path(repo_root) / "src" / "ui" if repo_root else None,
        )  # fmt: skip
        components.extend(found)
        texts.update(found_texts)
    return UiInventory(components, texts) if components else None


def backfill_notice(
    report: Any,
    *,
    dry_run: bool,
    s3: Any,
    bucket: str,
    log: Callable[[str], None] = print,
    repo_root: Path = Path("."),
    acl: str | None = "public-read",
    existing_keys: list | None = None,
    blockers: dict | None = None,
    refuse_blockers: bool = False,
    tarball_cache: Path | None = None,
    maven_repositories: list | None = None,
) -> str:
    """Write each target's notice; one sentence saying what was (or would be) written.

    ``maven_repositories`` are read to identify the classes shaded into a jar, as a
    publish's scan reads the image engine's.

    ``existing_keys``: the notice keys a caller's plan already found in the bucket
    (the backfill's anonymous check), used instead of checking again, so that a dry
    run with no signed client reports the same conflicts as the plan.

    ``blockers``: filled with ``{target label: [problem]}`` for every notice a strict
    publish would refuse (``publishing.strict_problems``: blockers, items not read,
    and what no release may ship). With ``refuse_blockers`` (the release backfill's
    setting, as in a strict ``--public`` publish) such a notice is never written: a
    dry run says so, and an upload raises before writing any.
    """
    found_blockers: dict = {} if blockers is None else blockers
    planned: list[tuple[str, bytes, str]] = []
    for target in report.targets:
        prefix = str(target.prefix_and_version).strip("/")
        notice = release_notice(
            version=str(report.version),
            images_found=scan_images(
                Path(target.layout),
                repo_root=repo_root,
                log=log,
                maven_repositories=[Path(p) for p in maven_repositories or []],
            ),
            ui=_ui(
                getattr(target, "lockfiles", None), tarball_cache, repo_root=repo_root
            ),
            web_ui_bundle="the published build (not changed by the backfill)",
            # Only the release's own notice names the accelerator's repository; an
            # extension's names no address the backfill can know.
            first_party_address=(
                ACCELERATOR_ADDRESS if target.label == "release" else ""
            ),
        )
        log(
            f"{target.label}: {len(notice.entries)} components, {len(notice.blockers)} "
            f"blockers, {len(notice.texts)} licence texts"
        )
        problems = strict_problems(notice)
        if problems:
            found_blockers[target.label] = problems
        notice_key, inventory_key = notice_keys(prefix)
        planned.append(
            (notice_key, notice.text().encode("utf-8"), "text/plain; charset=utf-8")
        )
        planned.append(
            (inventory_key, notice.json().encode("utf-8"), "application/json")
        )
    # The same existence check in a dry run as in a real one, so the plan and the
    # run agree (a dry run with no client cannot look, and says so).
    # A caller's plan seeds the check; with a client this still checks every key
    # itself, with the credentials it writes with, so a key the plan could not see
    # (an anonymous check that was denied) is refused too.
    checked = existing_keys is not None or s3 is not None
    existing = list(dict.fromkeys(existing_keys or []))
    if s3 is not None:
        existing += [
            key
            for key, _, _ in planned
            if key not in existing and _exists(s3, bucket, key)
        ]
    if found_blockers and refuse_blockers:
        total = sum(len(v) for v in found_blockers.values())
        listed = "; ".join(f"{label}: {len(v)}" for label, v in found_blockers.items())
        message = (
            f"the notices have {total} problems a strict publish refuses ({listed}): "
            "blockers, items not read, or what no release may ship, and such a "
            "notice is not published"
        )
        if existing:
            message += (
                "; and these notice keys already exist and are not replaced: "
                + ", ".join(existing)
            )
        if dry_run:
            return f"Would write nothing: {message}; an upload refuses."
        raise BackfillError(message)
    if dry_run:
        if existing:
            return (
                "Would write nothing: these notice keys already exist and are not "
                "replaced: " + ", ".join(existing)
            )
        return (
            f"Would write {len(planned)} new objects ({NOTICE_FILE} and {INVENTORY_FILE} "
            f"for {len(report.targets)} targets) to s3://{bucket}"
            + (f", each {acl}" if acl else ", with no object ACL")
            + ("" if checked else " (existing keys not checked: no client)")
            + "."
        )
    if existing:
        raise BackfillError(
            "these notice keys already exist and are not replaced: "
            + ", ".join(existing)
        )
    for key, body, content_type in planned:
        s3.put_object(
            Bucket=bucket,
            Key=key,
            Body=body,
            ContentType=content_type,
            **({"ACL": acl} if acl else {}),
        )
        log(f"wrote s3://{bucket}/{key}")
    return (
        f"Wrote {len(planned)} new {acl + ' ' if acl else ''}objects ({NOTICE_FILE} and "
        f"{INVENTORY_FILE} for {len(report.targets)} targets) to s3://{bucket}."
    )
