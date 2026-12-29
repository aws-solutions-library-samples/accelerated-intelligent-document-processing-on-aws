# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Build the source bundle locally from an OCI layout and UI lockfiles, with no upload."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path
from typing import List, Optional

from .bundle import INDEX_NAME, build_bundle


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m idp_sdk._core.source_bundle", description=__doc__
    )
    parser.add_argument("--layout", default=".aws-sam/images/oci")
    parser.add_argument(
        "--ui-lockfile",
        action="append",
        default=[],
        help="a web UI package-lock.json; repeatable",
    )
    parser.add_argument("--out", required=True, help="cache and output directory")
    parser.add_argument("--python-index-url")
    parser.add_argument("--maven-mirror-url")
    parser.add_argument("--npm-registry")
    args = parser.parse_args(argv)
    started = time.time()
    bundle = build_bundle(
        Path(args.layout),
        Path(args.out),
        ui_lockfiles=[(f"web UI ({p})", Path(p)) for p in args.ui_lockfile],
        python_index_url=args.python_index_url,
        maven_repository=args.maven_mirror_url,
        npm_registry=args.npm_registry,
        log=print,
    )
    (Path(args.out) / INDEX_NAME).write_bytes(bundle.index)
    sizes, counts = bundle.sizes(), bundle.counts()
    for kind in sorted(set(sizes) | set(counts)):
        print(
            f"  {kind:26} {counts.get(kind, 0):5} components {sizes.get(kind, 0) / 1e6:9.1f} MB"
        )
    fetched = sum(a.size for a in bundle.unique().values() if a.fetched)
    print(
        f"{len(bundle.unique())} files, {bundle.bytes_total / 1e6:.1f} MB "
        f"({fetched / 1e6:.1f} MB downloaded this run) in {time.time() - started:.0f}s; "
        f"{len(bundle.listed)} identified without a source obligation; index at "
        f"{Path(args.out) / INDEX_NAME}"
    )
    if bundle.failures:
        print(f"\n{len(bundle.failures)} UNRESOLVED:")
        for failure in bundle.failures:
            print(f"  - {failure}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
