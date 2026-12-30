# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Maintain third-party-sources.json and check images against it.

  python -m idp_sdk._core.sources check          # the spec and the licence copies,
                                                 #   offline
  python -m idp_sdk._core.sources pin            # fetch every entry whose sha256 is
                                                 #   64 zeros and record its SHA-256
                                                 #   and size
  python -m idp_sdk._core.sources collect DIR    # fetch and check every source into DIR
  python -m idp_sdk._core.sources scan LAYOUT... # check the images of local OCI
                                                 #   layouts, as a publish does
                                                 #   (--no-notices for a release
                                                 #   that predates the notice files)

Run from the repository root (or pass --project-dir). To move a component to a new
version (a new base image digest in images/base-images.lock.json), copy its entry,
set the new version, file names and addresses with a sha256 and size of 0 (64
zeros for the sha256s), and run ``pin``: it downloads each such file, checks an
``archiveCheck`` member, and writes the SHA-256 and size into the spec. A source
RPM's address is the one ``dnf download --source --url <name>-<version>`` prints in
an Amazon Linux 2023 container of the base image's release; check it with
``rpm -K`` before committing. ``scan`` then confirms the new image holds what the
spec says.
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


def pin(project_dir: Path, cache_dir: Path) -> list:
    """Fetch and pin every download whose sha256 is zeros; the names pinned."""
    path = project_dir / SPEC_FILE
    data = json.loads(path.read_text(encoding="utf-8"))
    pinned = []
    with tempfile.TemporaryDirectory() as scratch:
        for entry in data["packages"]:
            for download in entry["downloads"]:
                if download["sha256"] != ZERO:
                    continue
                target = Path(scratch) / "download"
                problems = []
                for url in download["urls"]:
                    try:
                        collect.http_fetch(url, target)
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
                cache_dir.mkdir(parents=True, exist_ok=True)
                shutil.move(str(target), cache_dir / download["sha256"])
                pinned.append(f"{download['name']}: {download['sha256']}")
    text = json.dumps(data, indent=1, ensure_ascii=False) + "\n"
    spec = parse_spec(text)
    for package in spec.packages:
        collect.materialize(package, cache_dir)
    path.write_text(text, encoding="utf-8")
    return pinned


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
        if args.command == "collect":
            spec = load_spec(project)
            args.out.mkdir(parents=True, exist_ok=True)
            for package in spec.packages:
                path = collect.materialize(package, cache / "downloads")
                shutil.copyfile(path, args.out / package.file_name)
                print(f"{package.file_name}  {package.sha256}  {package.size}")
            return 0
        spec, images = release.check_layouts(
            project, args.layouts, cache, notices=not args.no_notices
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
        return 0
    except SourcesError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
