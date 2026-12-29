# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Regenerate the third-party notice from a local image layout and UI build.

    python -m idp_sdk._core.third_party --version 0.7.1 --out <dir> \\
        [--layout .aws-sam/images/oci] [--ui-dir src/ui --ui-graph <module-graph.json>]

Run from the repository root. It writes ``THIRD-PARTY-NOTICES.txt`` and
``third-party-inventory.json`` to ``--out``; the web UI bundle carries the same
notice as ``third-party-notices.txt``. The UI module graph is the file the
UI build writes when ``IDP_UI_MODULE_GRAPH`` names it, for example
``IDP_UI_MODULE_GRAPH=$PWD/graph.json npm run build:checked`` in ``src/ui``. The
publisher does the same thing with the artifacts it is about to upload.
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from . import (
    INVENTORY_FILE,
    NOTICE_FILE,
    release_notice,
    scan_images,
    source_index,
    web_ui_inventory,
)

ENGINE_CACHE = Path(".aws-sam") / "images" / "work" / "cache"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m idp_sdk._core.third_party", description=__doc__.split("\n\n")[0]
    )
    parser.add_argument(
        "--version", required=True, help="the release version the notice names"
    )
    parser.add_argument(
        "--out", required=True, type=Path, help="directory the files are written to"
    )
    parser.add_argument(
        "--layout", type=Path, help="the OCI image layout (.aws-sam/images/oci)"
    )
    parser.add_argument(
        "--ui-dir", type=Path, help="the built web UI's source directory (src/ui)"
    )
    parser.add_argument(
        "--ui-graph", type=Path, help="the module graph the UI build wrote"
    )
    parser.add_argument(
        "--source-index",
        type=Path,
        help="the release's source/index.json (without it the notice says none was found)",
    )
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    parser.add_argument(
        "--cache",
        type=Path,
        default=ENGINE_CACHE / "third-party",
        help="layer scan cache",
    )
    parser.add_argument("--workers", type=int, default=min(8, os.cpu_count() or 4))
    args = parser.parse_args(argv)
    if bool(args.ui_dir) != bool(args.ui_graph):
        parser.error("--ui-dir and --ui-graph go together")
    ui = web_ui_inventory(args.ui_dir, args.ui_graph) if args.ui_dir else None
    engine_cache = args.repo_root / ENGINE_CACHE
    images_found = (
        scan_images(
            args.layout,
            repo_root=args.repo_root,
            cache_dir=args.cache,
            maven_repositories=[engine_cache / "maven-repository"],
            reference_archives=sorted(
                (engine_cache / "terraform" / "archives").glob("*/*.zip")
            ),
            workers=args.workers,
            log=print,
        )
        if args.layout
        else None
    )
    result = release_notice(
        version=args.version,
        images_found=images_found,
        ui=ui,
        web_ui_bundle="the web UI build named by --ui-dir" if ui else "",
        sources=(
            source_index.parse(args.source_index.read_bytes())
            if args.source_index
            else None
        ),
    )
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / NOTICE_FILE).write_text(result.text(), encoding="utf-8")
    (args.out / INVENTORY_FILE).write_text(result.json(), encoding="utf-8")
    print(f"wrote {args.out / NOTICE_FILE} ({len(result.entries)} components listed)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
