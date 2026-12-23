# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""``python -m idp_sdk._core.prebuilt_images_cli``: build or check a prebuilt layout.

    build  [--source-dir .] [--max-workers N] [--verbose]
    verify --layout <dir> [--source-dir .]

``build`` builds the images a publish of the checkout needs into
``.aws-sam/images/oci`` (Docker required, no AWS call) and writes the provenance file
the publish checks. ``verify`` runs the check a publish with ``IDP_PREBUILT_IMAGES``
runs, on its own. Both read ``IDP_SKIP_DOCKERFILE_IMAGES`` from the environment. See
``prebuilt_images.py``; this is a separate module so that it and the publisher do
not import each other.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from .prebuilt_images import PrebuiltImagesError, layout_bytes
from .publish import IDPPublisher


def main(argv: list[str] | None = None) -> int:
    """``build`` the layout a publish of this checkout needs, or ``verify`` one."""
    parser = argparse.ArgumentParser(prog="python -m idp_sdk._core.prebuilt_images_cli")
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser(
        "build",
        help="build the publish's images into .aws-sam/images/oci (needs Docker; "
        "no AWS)",
    )
    build.add_argument("--source-dir", default=".")
    build.add_argument(
        "--max-workers", type=int, help="maximum concurrent image build workers"
    )
    build.add_argument("--verbose", action="store_true")
    verify = sub.add_parser(
        "verify",
        help="check a layout the way a publish with IDP_PREBUILT_IMAGES would",
    )
    verify.add_argument("--source-dir", default=".")
    verify.add_argument("--layout", required=True)
    args = parser.parse_args(argv)
    if (
        args.command == "build"
        and args.max_workers is not None
        and args.max_workers < 1
    ):
        build.error("argument --max-workers: must be at least 1")

    layout = Path(args.layout).resolve() if args.command == "verify" else None
    os.chdir(args.source_dir)
    publisher = IDPPublisher(verbose=getattr(args, "verbose", False))
    try:
        if layout is None:
            publisher.max_workers = args.max_workers
            try:
                path = publisher.build_prebuilt_image_layout()
            except PrebuiltImagesError:
                raise
            except Exception as error:  # noqa: BLE001 - the build's own failure
                print(f"image build failed: {error}", file=sys.stderr)
                return 1
            print(
                f"prebuilt image layout: {path.parent} ({path.name} written, "
                f"{layout_bytes(path.parent) / 1e6:.1f} MB of blobs)"
            )
            return 0
        records = publisher.verify_prebuilt_image_layout(layout)
        print(
            f"{len(records)} images in {layout} match this checkout; "
            f"{layout_bytes(layout) / 1e6:.1f} MB of blobs"
        )
        return 0
    except PrebuiltImagesError as error:
        print(f"prebuilt image layout refused: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":  # pragma: no cover - exercised through main()
    sys.exit(main())
