# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Maintain third-party-sources.json and check images against it.

  python -m idp_sdk._core.sources check          # the spec and the licence copies,
                                                 #   offline
  python -m idp_sdk._core.sources pin            # fetch every entry whose sha256 is
                                                 #   64 zeros, check it against
                                                 #   upstream (its verify), and record
                                                 #   its SHA-256 and size
  python -m idp_sdk._core.sources verify         # check every pinned download that
                                                 #   names a verify against upstream
  python -m idp_sdk._core.sources collect DIR    # fetch and check every source into DIR
  python -m idp_sdk._core.sources scan LAYOUT... # check the images of local OCI
                                                 #   layouts, as a publish does
                                                 #   (--no-notices for a release
                                                 #   that predates the notice files;
                                                 #   --stage DIR writes DIR/sources/
                                                 #   as the publish would upload it)

Run from the repository root (or pass --project-dir). To move a component to a new
version (a new base image digest in images/base-images.lock.json), copy its entry,
set the new version, file names and addresses with a sha256 and size of 0 (64
zeros for the sha256s), and run ``pin``: it downloads each such file, checks an
``archiveCheck`` member, and writes the SHA-256 and size into the spec. A source
RPM's address is the one ``dnf download --source --url <name>-<version>`` prints in
an Amazon Linux 2023 container of the base image's release; check it with
``rpm -K`` before committing. A PyPI source distribution names
``"verify": {"pypi": {"project": ..., "version": ...}}`` and a release archive with a
detached signature ``"verify": {"openpgp": {"signatureUrl": ..., "keyUrl": ...,
"fingerprint": ...}}``; ``pin`` refuses a file that does not match what upstream
publishes for it (the signature check needs ``gpg``). ``scan`` then confirms the new
image holds what the spec says.
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
from pathlib import Path

from ..images.sources_spec import (
    SPEC_FILE,
    SourcesError,
    load_spec,
    parse_spec,
    stale_licence_copies,
)
from . import collect, release

DEFAULT_CACHE = Path(".aws-sam", "sources")
ZERO = "0" * 64


def offline_problems(project_dir: Path) -> list:
    """The spec parses, and every licence file the images copy has its pinned SHA-256."""
    return stale_licence_copies(load_spec(project_dir), project_dir)


def pin(
    project_dir: Path,
    cache_dir: Path,
    *,
    fetch: collect.Fetch | None = None,
    signature_check: collect.SignatureCheck | None = None,
) -> list:
    """Fetch, check against upstream and pin every download whose sha256 is zeros;
    the names pinned."""
    path = project_dir / SPEC_FILE
    data = json.loads(path.read_text(encoding="utf-8"))
    pinned = []
    cache_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache_dir) as scratch:
        for entry in data["packages"]:
            for download in entry["downloads"]:
                if download["sha256"] != ZERO:
                    continue
                target = Path(scratch) / "download"
                problems = []
                for url in download["urls"]:
                    try:
                        (fetch or collect.http_fetch)(url, target)
                        break
                    except SourcesError as error:
                        problems.append(str(error))
                else:
                    raise SourcesError(
                        f"{download['name']}: no URL could be fetched: {'; '.join(problems)}"
                    )
                download["sha256"] = collect.sha256_file(target)
                download["size"] = target.stat().st_size
                entry["sha256"], entry["size"] = download["sha256"], download["size"]
                # Checked against upstream before it is recorded: the pin is what
                # every later publish trusts.
                checked = collect.verify_upstream(
                    parse_spec(
                        json.dumps({**data, "packages": [entry]}, ensure_ascii=False)
                    )
                    .packages[0]
                    .download,
                    target,
                    fetch=fetch,
                    signature_check=signature_check,
                )
                shutil.move(str(target), cache_dir / download["sha256"])
                pinned.append(f"{download['name']}: {download['sha256']} ({checked})")
    text = json.dumps(data, indent=1, ensure_ascii=False) + "\n"
    spec = parse_spec(text)
    for package in spec.packages:
        collect.materialize(package, cache_dir, fetch)
    path.write_text(text, encoding="utf-8")
    return pinned


def verify(
    project_dir: Path,
    cache_dir: Path,
    *,
    fetch: collect.Fetch | None = None,
    signature_check: collect.SignatureCheck | None = None,
) -> list:
    """Check every pinned download that names a ``verify`` against upstream again."""
    lines = []
    for package in load_spec(project_dir).packages:
        if not package.download.verify:
            continue
        path = collect.materialize(package, cache_dir, fetch)
        lines.append(
            collect.verify_upstream(
                package.download, path, fetch=fetch, signature_check=signature_check
            )
        )
    return lines


def main(argv: list | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m idp_sdk._core.sources",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--project-dir", type=Path, default=Path.cwd())
    parser.add_argument("--cache-dir", type=Path, default=None)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check")
    sub.add_parser("pin")
    sub.add_parser("verify")
    c = sub.add_parser("collect")
    c.add_argument("out", type=Path)
    s = sub.add_parser("scan")
    s.add_argument("layouts", type=Path, nargs="+")
    s.add_argument(
        "--no-notices",
        action="store_true",
        help="leave out the notice files, for a release published before the build "
        "added them",
    )
    s.add_argument(
        "--work-dir",
        type=Path,
        metavar="DIR",
        help="the image engine's work directory the layouts were built with "
        "(.aws-sam/images/work for a publish), so the scan reads what the build used "
        "as the publish does",
    )
    s.add_argument(
        "--extension",
        action="store_true",
        help="the layouts are one extension's, as idp-feature-cli publish checks "
        "them: each image's components, not the host spec's groups' completeness",
    )
    s.add_argument(
        "--web-ui",
        action="store_true",
        help="with --stage, also stage the web UI group's packages, as the release's "
        "sources/ holds them",
    )
    s.add_argument(
        "--stage",
        type=Path,
        metavar="DIR",
        help="also fetch and check the sources the images hold, and write "
        "DIR/sources/ with its manifest as the publish would upload it (nothing is "
        "uploaded)",
    )
    s.add_argument(
        "--version",
        default="0.0.0",
        help="the version --stage records in the manifest (the release's, or the "
        "extension's)",
    )
    args = parser.parse_args(argv)
    project = args.project_dir.resolve()
    cache = (args.cache_dir or project / DEFAULT_CACHE).resolve()
    try:
        if args.command == "check":
            problems = offline_problems(project)
            for problem in problems:
                print(problem, file=sys.stderr)
            return 1 if problems else 0
        if args.command == "pin":
            for line in pin(project, cache / "downloads"):
                print(line)
            return 0
        if args.command == "verify":
            for line in verify(project, cache / "downloads"):
                print(line)
            return 0
        if args.command == "collect":
            spec = load_spec(project)
            args.out.mkdir(parents=True, exist_ok=True)
            for package in spec.packages:
                path = collect.materialize(package, cache / "downloads")
                shutil.copyfile(path, args.out / package.file_name)
                print(f"{package.file_name}  {package.sha256}  {package.size}")
            return 0
        spec, images = release.check_layouts(
            project,
            args.layouts,
            cache,
            notices=not args.no_notices,
            work_dir=args.work_dir,
            whole_release=not args.extension,
        )
        for image in images:
            held = sorted(
                {
                    f"{f.name} {f.version}"
                    for f in image.findings
                    if f.kind != "licence-file"
                }
            )
            print(
                f"{image.key} ({image.group or 'no group'}): {', '.join(held) or '-'}"
            )
        if args.stage:
            document = collect.stage_sources(
                spec,
                release.plan_sources(
                    spec,
                    images,
                    web_ui=args.web_ui,
                    derive=release.deriver(cache / "downloads"),
                ).release,
                cache / "downloads",
                args.stage,
                args.version,
            )
            for package in document["packages"]:
                for item in package["files"]:
                    print(f"{item['path']}  {item['size']}  {item['sha256']}")
            print(f"{args.stage / 'sources' / 'SOURCES-MANIFEST.json'}")
        return 0
    except SourcesError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
