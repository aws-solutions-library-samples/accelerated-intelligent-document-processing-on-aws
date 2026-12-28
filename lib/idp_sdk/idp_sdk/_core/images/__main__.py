# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""``python -m idp_sdk._core.images``: build images outside a publish.

    build --source-dir . --store <layout> --work <dir> [--plan plan.json]
          [--jobs N] [--no-cache] [--builder NAME] [--only KEY ...]
          [--skip-recipe RECIPE ...] [mirror options]
          [--remote-arm64-builder auto|always|never --remote-bucket B --region R]
    check-bytecode --store <layout>

``build`` builds the checkout's digest-form images (the template inventory), or the
images a plan file lists: ``{"images": [{"key", "recipe", "source",
"command"?, "stacks"?}]}``. ``check-bytecode`` reads every Python image in a layout
back and fails on any ``.py`` under ``/var/task`` without an unchecked-hash ``.pyc``.
Mirror options are the publish flags; their environment variables apply as well.
"""

from __future__ import annotations

import argparse
import importlib
import json
import sys
from pathlib import Path

from . import remote
from .engine import (
    DEFAULT_BUILDER,
    BuildOptions,
    ImageSpec,
    build_images,
    bytecode_report,
)
from .inventory import specs_from_inventory
from .settings import MirrorSettings, SettingsError
from .tools import BuildError

MIRROR_OPTIONS = (
    "python-index-url",
    "python-extra-index-url",
    "npm-registry",
    "node-mirror",
    "maven-mirror-url",
    "lambda-python-base-image",
    "lambda-java-base-image",
    "maven-image",
    "lambda-adapter-image",
    "buildkit-image",
)


def read_plan(path: Path) -> list[ImageSpec]:
    document = json.loads(path.read_text(encoding="utf-8"))
    specs = []
    for entry in document.get("images", []):
        specs.append(
            ImageSpec(
                key=entry["key"],
                recipe=entry["recipe"],
                source=entry["source"],
                command=tuple(entry["command"]) if entry.get("command") else None,
                stacks=tuple(entry.get("stacks", ())),
                users=tuple(entry.get("users", ())),
            )
        )
    return specs


def select_specs(
    specs: list[ImageSpec],
    only: list[str] | None,
    skip_recipes: list[str] | None,
) -> list[ImageSpec]:
    """``specs`` narrowed by ``--only`` and ``--skip-recipe``; an unknown key fails."""
    if only:
        known = {s.key for s in specs}
        unknown = sorted(set(only) - known)
        if unknown:
            raise ValueError(f"--only names images that do not exist: {unknown}")
        specs = [s for s in specs if s.key in set(only)]
    if skip_recipes:
        specs = [s for s in specs if s.recipe not in set(skip_recipes)]
    return specs


#: The CodeBuild implementation of the remote arm64 builder. It needs boto3, which
#: this package must not import (it is loaded standalone in CI jobs that install
#: nothing else), so it is loaded by name only when ``--remote-bucket`` asks for it.
REMOTE_BUILDER_MODULE = "idp_sdk._core.remote_arm64_builder"


def remote_builder(mode: str, bucket: str | None, region: str | None):
    """The CodeBuild remote arm64 builder, or ``None`` when not asked for."""
    if mode == "never" or not bucket:
        return None
    if not region:
        raise ValueError("--remote-bucket needs --region")
    module = importlib.import_module(REMOTE_BUILDER_MODULE)
    # The bucket must be this account's: the role in it can reach no other.
    return module.CodeBuildArm64Builder(
        region, bucket, expected_bucket_owner=module.OWN_ACCOUNT
    )


def _print_flushed(line: str) -> None:
    print(line, flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m idp_sdk._core.images")
    sub = parser.add_subparsers(dest="command", required=True)
    build = sub.add_parser("build")
    build.add_argument("--source-dir", default=".")
    build.add_argument("--store", required=True)
    build.add_argument("--work", required=True)
    build.add_argument("--plan")
    build.add_argument("--jobs", type=int)
    build.add_argument("--no-cache", action="store_true")
    build.add_argument("--builder", default=DEFAULT_BUILDER)
    for option in MIRROR_OPTIONS:
        build.add_argument(
            f"--{option}",
            action="append" if option.endswith("extra-index-url") else None,
        )
    build.add_argument("--registry-mirror", action="append")
    build.add_argument(
        "--only",
        action="append",
        metavar="KEY",
        help="build only this image key (repeatable)",
    )
    build.add_argument(
        "--skip-recipe",
        action="append",
        metavar="RECIPE",
        help="leave out every image of this recipe (repeatable), for example "
        "dockerfile, whose arm64 build steps need an arm64 host or QEMU",
    )
    build.add_argument(
        "--remote-arm64-builder",
        choices=remote.MODES,
        default=None,
        help="where a dockerfile-recipe image is built when this host cannot run "
        f"its arm64 steps (default: {remote.MODE_VARIABLE}, then auto); the remote "
        "builder needs --remote-bucket and --region",
    )
    build.add_argument(
        "--remote-bucket",
        metavar="BUCKET",
        help="S3 bucket, in --region, for the remote arm64 builder's staged input "
        "and output (the publish uses its artifacts bucket)",
    )
    build.add_argument("--region", help="AWS Region of the remote arm64 builder")
    check = sub.add_parser("check-bytecode")
    check.add_argument("--store", required=True)
    args = parser.parse_args(argv)

    try:
        if args.command == "check-bytecode":
            records = json.loads((Path(args.store) / "images.json").read_text())[
                "images"
            ]
            report = bytecode_report(Path(args.store), records)
            bad = {k: v for k, v in report.items() if v}
            for key, findings in sorted(bad.items()):
                print(f"{key}: {len(findings)} findings, first: {findings[0]}")
            print(
                f"{len(report) - len(bad)} of {len(report)} Python images carry "
                "unchecked-hash bytecode for every .py"
            )
            return 1 if bad or not report else 0

        flags = {
            o.replace("-", "_"): getattr(args, o.replace("-", "_"))
            for o in MIRROR_OPTIONS
        }
        flags["registry_mirrors"] = args.registry_mirror
        settings = MirrorSettings.from_sources(flags)
        source = Path(args.source_dir).resolve()
        specs = (
            read_plan(Path(args.plan)) if args.plan else specs_from_inventory(source)
        )
        specs = select_specs(specs, args.only, args.skip_recipe)
        mode = remote.resolve_mode(args.remote_arm64_builder)
        report = build_images(
            specs,
            BuildOptions(
                source_dir=source,
                work_dir=Path(args.work),
                store_dir=Path(args.store),
                settings=settings,
                builder=args.builder,
                jobs=args.jobs,
                no_cache=args.no_cache,
                remote_arm64_builder=mode,
                remote_builder=remote_builder(mode, args.remote_bucket, args.region),
                # Flushed per line, so a redirected run streams a remote build's log
                # as it arrives instead of holding it in a block buffer.
                log=_print_flushed,
            ),
        )
    except (BuildError, SettingsError, ValueError) as error:
        print(f"image build failed: {error}", file=sys.stderr)
        return 1
    print(
        f"{len(report.records)} images ({len(report.built)} built, "
        f"{len(report.cached)} cached) in {report.seconds:.0f} s; layout "
        f"{report.store_bytes / 1e6:.1f} MB; {report.images_json}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
