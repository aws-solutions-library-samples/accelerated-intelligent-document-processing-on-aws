# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The images a publish builds, read from the checkout's template inventory.

The inventory itself is ``scripts/image_inventory.py`` in the checkout being
published: it is the single reader of ``Metadata.IdpImage`` across every template,
and the gate in ``scripts/tests/test_image_inventory.py`` holds it to the templates.
It is loaded from the checkout by path rather than copied into the SDK, so the
publish and the gate can never disagree about which images exist.

Only **digest-form** images are built here (``ImageUri:
${ImageRepositoryUri}@<IMAGE_DIGEST:<key>>``). The legacy tag form belongs to
releases before 0.7.0, whose stacks built their own images; no template in this
tree uses it, and a function in that form would not be an image this build produces.

Keys: an image of the root stack or a nested stack keeps its template key; an image
of a feature stack, which has a repository of its own, is keyed
``<feature directory>/<key>`` so the one layout can hold both.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path, PurePosixPath
from types import ModuleType

from .engine import ImageSpec
from .python_build import ignored_by_git
from .tools import BuildError

INVENTORY_SCRIPT = Path("scripts") / "image_inventory.py"


def load_inventory_module(source_dir: Path) -> ModuleType:
    path = Path(source_dir) / INVENTORY_SCRIPT
    if not path.is_file():
        raise BuildError(f"{path} does not exist; it lists the images to build")
    name = f"_idp_image_inventory_{abs(hash(str(path.resolve())))}"
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise BuildError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module  # dataclasses resolve their module by name
    spec.loader.exec_module(module)
    return module


def image_key(scope: str, key: str) -> str:
    if scope == "root":
        return key
    return f"{PurePosixPath(scope).parent.name}/{key}"


def _templates(module: ModuleType, root: Path) -> list[str]:
    """The inventory's template universe, also outside a git checkout.

    The inventory lists the feature templates with git ls-files. A source tree
    with no .git (an archive, or a CI source artifact), or one an enclosing
    repository ignores, has no such answer, so
    there every feature-platform/*/template.yaml present is read instead; the
    root stack's closure needs no git either way.
    """
    if not ignored_by_git(root):
        try:
            return list(module.inventory_templates(root))
        except (OSError, subprocess.CalledProcessError):
            pass
    templates = list(module.root_stack_templates(root))
    for path in sorted(root.glob(module.FEATURE_TEMPLATE_GLOB)):
        relative = path.relative_to(root).as_posix()
        if relative not in templates:
            templates.append(relative)
    return templates


def specs_from_inventory(
    source_dir: Path,
    templates: list[str] | None = None,
    *,
    inventory_dir: Path | None = None,
    key_scope: str | None = None,
) -> list[ImageSpec]:
    """One :class:`ImageSpec` per digest-form image in the checkout's templates.

    ``templates`` (repository-relative paths) limits the read to those templates;
    ``idp-feature-cli publish`` passes the one extension template it publishes. By
    default every template of the inventory's universe is read.

    ``inventory_dir`` is the checkout whose ``scripts/image_inventory.py`` reads the
    templates, when that is not ``source_dir``. ``idp-feature-cli publish`` passes it
    for an extension project outside the checkout, together with ``key_scope``: the
    templates and image sources are then named relative to the project
    (``source_dir``), no template is the main stack's, and every image is keyed
    ``<key_scope>/<key>`` rather than by its template's directory, which a template
    at the root of the project does not have. A source spelled
    ``${IDP_PLATFORM_CHECKOUT}/<path>`` is then the checkout's ``<path>``, and stays
    spelled that way in the spec, so that what ``images.json`` records names no
    machine's checkout; the engine resolves it (``BuildOptions.platform_dir``).
    """
    module = load_inventory_module(
        source_dir if inventory_dir is None else inventory_dir
    )
    root = Path(source_dir).resolve()
    chosen = list(templates) if templates is not None else _templates(module, root)
    try:
        if inventory_dir is None:
            inventory = module.build_inventory(root, chosen)
        else:
            inventory = module.build_inventory(
                root,
                chosen,
                root_templates=(),
                platform_root=Path(inventory_dir).resolve(),
            )
    except module.InventoryError as error:
        raise BuildError(f"image inventory: {error}") from None
    commands: dict[tuple[str, str], set] = {}
    for function in inventory.functions:
        if function.image_form == "digest":
            scope = (
                "root"
                if function.image_repository == "ImageRepositoryUri"
                else function.template
            )
            commands.setdefault((scope, function.image_key), set()).add(
                function.command
            )
    specs: list[ImageSpec] = []
    for image in inventory.images:
        if image.form != "digest":
            continue
        found = commands.get((image.scope, image.key), set())
        command = next(iter(found)) if len(found) == 1 else None
        specs.append(
            ImageSpec(
                key=(
                    f"{key_scope}/{image.key}"
                    if key_scope is not None and image.scope != "root"
                    else image_key(image.scope, image.key)
                ),
                recipe=image.recipe,
                source=image.source,
                command=tuple(command) if command else None,
                stacks=tuple(sorted({u.split("#", 1)[0] for u in image.users})),
                users=tuple(image.users),
                add_files=tuple(getattr(image, "add_files", ())),
            )
        )
    return specs
