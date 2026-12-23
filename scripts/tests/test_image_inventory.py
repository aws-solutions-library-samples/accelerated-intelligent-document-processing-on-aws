# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Every Lambda function is a container image.

The prebuilt-image design delivers every function as a container image built at
publish time and pinned by digest. This module is the gate for that rule. It reads the
templates through ``scripts/image_inventory.py``, the canonical inventory, rather than
restating any list of images.

Most functions are still zip or inline today, and the conversion lands in later work
packages. So the rule is enforced as a ratchet rather than switched off:

* ``PENDING_IMAGE_CONVERSION`` names, per template, every function not yet converted.
  It is compared with the inventory in **both** directions: a new zip or inline
  function fails as unaccounted, and a converted (or deleted) function that is still
  listed fails as stale. So the list must be shrunk as functions are converted, and
  growing it takes an edit to this file that a reviewer sees.
* ``test_every_function_is_an_image`` states the end state and is a strict ``xfail``
  for as long as anything is pending. When the list is empty the condition is false
  and the test simply runs.

The design has one exception per image-owning stack: the image bootstrap, an inline
``Code.ZipFile`` function that copies the images into the stack's repository and so
cannot itself be one of them. ``IMAGE_BOOTSTRAP_EXEMPT`` names each one. Its premise is
computed per member (``gate_premises.is_image_bootstrap``: the function's code is the
publisher's bootstrap token and it serves exactly the stack's
``Custom::IdpImageBootstrap`` resources), and its count is pinned at one per template
that declares such a resource, so a second inline function cannot shelter under it.

The inventory is also checked against today's build: in each template that declares
``ExpectedImages``, the image keys the functions pull must equal that list, and must
equal the images the template's buildspec loop builds where the buildspec is a file.
That is the three-way equality #1088 asked for, which #2221 made true for the unified
stack. Here it is asserted through the canonical inventory, for every template that
declares ``ExpectedImages`` (the unified and multi-doc-discovery stacks today).
"""

from __future__ import annotations

import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

import gate_premises
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import image_inventory  # noqa: E402

pytestmark = pytest.mark.unit

REPO_ROOT = gate_premises.REPO_ROOT

#: Functions not yet converted to images, per template: the backlog of the template
#: conversion work packages. Each member is one function, named by logical id under its
#: template. The reason is the same for every member and it is a fact about the plan, not
#: about the function: the design converts every function, or removes it where it only
#: builds images at deploy time today, and this one has not been converted or removed yet. Generated from the inventory when the gate was written; remove a member
#: when its function becomes an image, and lower PENDING_CEILING to match. A function
#: added before the publisher stamps image digests has nowhere else to go, so it is added
#: here, in its template's block, and the ceiling is raised in the same change, where a
#: reviewer sees it.
PENDING_IMAGE_CONVERSION: dict[str, frozenset[str]] = {
    "feature-platform/seller-entitlement-service/template.yaml": frozenset(
        {
            "ActivateFunction",
        }
    ),
}

#: The image bootstrap of each image-owning stack, the one function the rule lets stay
#: inline: it fills the repository the images come from, so it cannot be one of them.
#: Each member is ``<template>#<LogicalId>`` with its own reason; its premise is computed
#: by ``gate_premises.is_image_bootstrap`` in
#: ``test_each_image_bootstrap_exemption_is_a_bootstrap``, and the count is pinned at one
#: per template that declares a ``Custom::IdpImageBootstrap``.
IMAGE_BOOTSTRAP_EXEMPT: dict[str, str] = {
    "template.yaml#ImageBootstrapFunction": (
        "the root stack's image bootstrap: it copies the root's and the nested stacks' "
        "images into ImageRepository, and runs the stack-name and export-import "
        "preflight and the CustomerManagedKmsKeyArn check, which cannot be an image "
        "because ImageRepository is encrypted with the key it answers for"
    ),
    "feature-platform/confbench-testset/template.yaml#ImageBootstrapFunction": (
        "the ConfBench extension stack's image bootstrap: it copies that stack's six "
        "function images into its own ImageRepository before any of them is created"
    ),
    "feature-platform/decision-model-decider/template.yaml#ImageBootstrapFunction": (
        "the decider extension stack's image bootstrap: it copies the decider's "
        "multi-gigabyte model image and the UI deployer's into the stack's "
        "ECRRepository before DeciderFunction is updated to the new digest"
    ),
    "feature-platform/feature-template/template.yaml#ImageBootstrapFunction": (
        "the extension scaffold's image bootstrap, so that an extension started from "
        "the scaffold copies its own images into its own repository"
    ),
    "feature-platform/idp-data-generator/template.yaml#ImageBootstrapFunction": (
        "the data generator extension stack's image bootstrap: it copies the "
        "AgentCore Runtime container as well as the function images, before "
        "GeneratorAgentRuntimeG2 names the container by digest"
    ),
    "feature-platform/pii-anonymizer/template.yaml#ImageBootstrapFunction": (
        "the PII anonymizer extension stack's image bootstrap: it copies the hook's, "
        "tokenizer's, API's and UI deployer's images into the stack's ImageRepository"
    ),
    "feature-platform/sample-feature/template.yaml#ImageBootstrapFunction": (
        "the sample extension stack's image bootstrap: it copies the feature API's "
        "and UI deployer's images into the stack's ImageRepository"
    ),
    "feature-platform/sample-health-insurance-review/template.yaml#ImageBootstrapFunction": (
        "the health insurance review extension stack's image bootstrap: it copies the "
        "hook's, API's and UI deployer's images into the stack's ImageRepository"
    ),
}

#: Templates that declare Lambda functions but that the publisher neither packages nor
#: deploys as part of a stack, each with its own reason. The gate does not apply to them
#: because no published artifact contains them. Each member's premise is computed below
#: by two predicates (it is not a nested stack of the root template, and no publisher
#: component builds it), and the list is closed against content-based discovery.
TEMPLATES_NOT_IN_PUBLISH: dict[str, str] = {
    "notebooks/examples/demo-lambda/template.yml": (
        "a notebook's example Lambda, deployed by the notebook user from the notebook"
    ),
    "samples/lambda-hook-inference/template.yaml": (
        "the sample inference hook a customer deploys into their own account"
    ),
    "samples/lambda-hook-inference/GENAIIDP-bedrock-proxy/template.yaml": (
        "a sample hook (Bedrock proxy) a customer deploys into their own account"
    ),
    "samples/lambda-hook-inference/GENAIIDP-bedrock-converse-v2-proxy/template.yaml": (
        "a sample hook (Bedrock Converse v2 proxy) a customer deploys into their own "
        "account"
    ),
    "samples/lambda-hook-inference/GENAIIDP-bedrock-embeddings-proxy/template.yaml": (
        "a sample hook (Bedrock embeddings proxy) a customer deploys into their own "
        "account"
    ),
    "samples/lambda-hook-inference/GENAIIDP-chandra-ocr-hook/template.yaml": (
        "a sample OCR hook (Chandra) a customer deploys into their own account"
    ),
    "samples/lambda-hook-inference/GENAIIDP-cohere-parse-hook/template.yaml": (
        "a sample parse hook (Cohere) a customer deploys into their own account"
    ),
    "samples/lambda-hook-inference/GENAIIDP-mistral-ocr-hook/template.yaml": (
        "a sample OCR hook (Mistral) a customer deploys into their own account"
    ),
    "samples/lambda-hook-inference/GENAIIDP-sagemaker-hook/template.yaml": (
        "a sample hook (SageMaker) a customer deploys into their own account"
    ),
    "samples/lambda-hook-inference/GENAIIDP-w2-copy-consistency/template.yaml": (
        "a sample W-2 consistency hook a customer deploys into their own account"
    ),
    "scripts/security/live_checks/oidc_provider/template.yaml": (
        "throwaway test infrastructure for make verify-idp-federation, created and "
        "deleted by that target"
    ),
}

#: How many functions PENDING_IMAGE_CONVERSION held when this was last edited. The list
#: may not exceed it, and test_the_pending_list_is_pinned_to_its_ceiling requires it to be
#: lowered as functions are converted, so the backlog only grows by a visible edit here.
PENDING_CEILING = 1


def _inventory() -> image_inventory.Inventory:
    return image_inventory.repository_inventory()


def _pending_members() -> set[str]:
    return {
        f"{template}#{logical_id}"
        for template, ids in PENDING_IMAGE_CONVERSION.items()
        for logical_id in ids
    }


def _non_image_members(inventory: image_inventory.Inventory) -> set[str]:
    """Every function that is not an image, except the registered image bootstraps."""
    return {r.member for r in inventory.non_image_functions()} - set(
        IMAGE_BOOTSTRAP_EXEMPT
    )


def _non_image_disagreement(
    non_image: set[str], pending: set[str]
) -> tuple[list[str], list[str]]:
    """``(unaccounted, stale)``: the two directions the pending list can be wrong in."""
    return sorted(non_image - pending), sorted(pending - non_image)


# --------------------------------------------------------------------------- #
# The template universe
# --------------------------------------------------------------------------- #


def test_the_inventory_reads_the_root_stack_and_every_nested_stack() -> None:
    templates = _inventory().templates
    assert templates[0] == image_inventory.ROOT_TEMPLATE
    nested = set(gate_premises.nested_stack_sources().values())
    assert nested, "the root template deploys no nested stack, which it does today"
    missing = sorted(nested - set(templates))
    assert not missing, f"nested stacks the inventory does not read: {missing}"
    assert len(templates) == len(set(templates)), (
        f"a template is read twice: {templates}"
    )


def _templates_declaring_functions() -> set[str]:
    out = subprocess.run(
        ["bash", str(REPO_ROOT / "scripts" / "discover_templates.sh"), "cfn"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split()
    found: set[str] = set()
    unreadable: list[str] = []
    for template in out:
        try:
            document = image_inventory.load_template(template)
        except Exception as error:  # noqa: BLE001 - reported below, never skipped
            unreadable.append(f"{template}: {error}")
            continue
        resources = document.get("Resources") or {}
        if any(
            isinstance(body, dict)
            and body.get("Type") in image_inventory.FUNCTION_TYPES
            for body in resources.values()
        ):
            found.add(template)
    assert not unreadable, (
        "templates the closure check cannot read, so it cannot say whether they "
        f"declare Lambda functions: {unreadable}"
    )
    return found


def _universe_disagreement(
    declaring: set[str], inventoried: set[str], outside: set[str]
) -> tuple[list[str], list[str], list[str]]:
    """``(unaccounted, stale, both)`` for the template universe."""
    return (
        sorted(declaring - inventoried - outside),
        sorted(outside - declaring),
        sorted(outside & inventoried),
    )


def test_every_template_declaring_functions_is_inventoried_or_outside_the_publish() -> (
    None
):
    """Universe closure: a template is in exactly one of the two sets."""
    declaring = _templates_declaring_functions()
    assert len(declaring) > len(TEMPLATES_NOT_IN_PUBLISH), (
        f"content discovery found only {sorted(declaring)}, which cannot be the tree"
    )
    unaccounted, stale, both = _universe_disagreement(
        declaring, set(_inventory().templates), set(TEMPLATES_NOT_IN_PUBLISH)
    )
    assert not unaccounted, (
        "these templates declare Lambda functions and are neither read by the image "
        f"inventory nor listed in TEMPLATES_NOT_IN_PUBLISH: {unaccounted}. If the "
        "publisher deploys one, the inventory must read it (deploy it from the root "
        "template or put it under feature-platform/); otherwise list it with its reason."
    )
    assert not stale, (
        "TEMPLATES_NOT_IN_PUBLISH lists templates that no longer declare a Lambda "
        f"function or no longer exist: {stale}. Delete the stale entries."
    )
    assert not both, f"listed as outside the publish but inventoried: {both}"


@pytest.mark.parametrize("template", sorted(TEMPLATES_NOT_IN_PUBLISH))
def test_a_template_outside_the_publish_is_neither_nested_nor_built(
    template: str,
) -> None:
    """The two computed premises of each ``TEMPLATES_NOT_IN_PUBLISH`` member."""
    assert TEMPLATES_NOT_IN_PUBLISH[template].strip(), f"{template} has no reason"
    nested, why_nested = gate_premises.not_a_nested_stack_of_parent(template)
    assert nested, why_nested
    built, why_built = gate_premises.built_separately_from_main_stack(
        str(Path(template).parent)
    )
    assert built, why_built


# --------------------------------------------------------------------------- #
# Every function is an image
# --------------------------------------------------------------------------- #


def test_the_inventory_finds_images() -> None:
    assert _inventory().images, "the inventory found no image, which it does today"


def test_the_non_image_functions_are_exactly_the_pending_conversions() -> None:
    inventory = _inventory()
    for template in PENDING_IMAGE_CONVERSION:
        assert template in inventory.templates, (
            f"PENDING_IMAGE_CONVERSION names {template}, which the inventory does not "
            "read; the entry is stale"
        )
        assert PENDING_IMAGE_CONVERSION[template], (
            f"{template} has an empty pending set; delete the key instead"
        )
    non_image = _non_image_members(inventory)
    unaccounted, stale = _non_image_disagreement(non_image, _pending_members())
    assert not unaccounted, (
        "these functions are not container images and are not in "
        f"PENDING_IMAGE_CONVERSION: {unaccounted}. Once the publisher stamps image "
        "digests, write a new function as an image (PackageType: Image, ImageUri "
        "${ImageRepositoryUri}@<IMAGE_DIGEST:<key>>, Metadata.IdpImage). Until then, add "
        "it to its template's block in PENDING_IMAGE_CONVERSION."
    )
    assert not stale, (
        "PENDING_IMAGE_CONVERSION lists functions that are now images or no longer "
        f"exist: {stale}. Delete them from the list so it cannot hide a regression."
    )


def test_the_pending_list_is_pinned_to_its_ceiling() -> None:
    pending = len(_pending_members())
    assert pending <= PENDING_CEILING, (
        f"PENDING_IMAGE_CONVERSION holds {pending} functions, more than the pinned "
        f"{PENDING_CEILING}. Write the new function as an image, or raise the ceiling in "
        "this change and say why."
    )
    assert pending == PENDING_CEILING, (
        f"PENDING_IMAGE_CONVERSION holds {pending} functions and the ceiling is "
        f"{PENDING_CEILING}; lower PENDING_CEILING to {pending} so the backlog cannot "
        "grow back unseen."
    )


@pytest.mark.xfail(
    condition=bool(PENDING_IMAGE_CONVERSION),
    reason=(
        f"{sum(len(v) for v in PENDING_IMAGE_CONVERSION.values())} functions await "
        "conversion to images; PENDING_IMAGE_CONVERSION is the backlog"
    ),
    strict=True,
)
def test_every_function_is_an_image() -> None:
    offenders = sorted(_non_image_members(_inventory()))
    assert not offenders, f"functions that are not images: {offenders}"


@pytest.mark.parametrize("member", sorted(IMAGE_BOOTSTRAP_EXEMPT))
def test_each_image_bootstrap_exemption_is_a_bootstrap(member: str) -> None:
    """The computed premise, per member, and that the member is a non-image function."""
    assert IMAGE_BOOTSTRAP_EXEMPT[member].strip(), f"{member} has no reason"
    holds, why = gate_premises.is_image_bootstrap(member)
    assert holds, why
    non_image = {r.member for r in _inventory().non_image_functions()}
    assert member in non_image, (
        f"{member} is exempted but is not a zip or inline function the inventory reads: "
        "the entry hides nothing and would pre-exempt whatever takes the name next"
    )


def _bootstrap_owners(inventory: image_inventory.Inventory) -> list[str]:
    """Templates the inventory reads that declare a Custom::IdpImageBootstrap."""
    return sorted(
        template
        for template in inventory.templates
        if any(
            isinstance(body, dict)
            and body.get("Type") == gate_premises.IMAGE_BOOTSTRAP_TYPE
            for body in (
                image_inventory.load_template(template).get("Resources") or {}
            ).values()
        )
    )


def test_one_image_bootstrap_is_exempt_per_image_owning_stack() -> None:
    """Count pinned at one per template: an owner with none, or two, fails."""
    owners = _bootstrap_owners(_inventory())
    per_template = Counter(m.split("#", 1)[0] for m in IMAGE_BOOTSTRAP_EXEMPT)
    assert owners, "no template declares an image bootstrap, which the root does today"
    assert sorted(per_template) == owners, (
        f"templates with an image bootstrap {owners} and templates with an exempt "
        f"bootstrap {sorted(per_template)} differ"
    )
    assert set(per_template.values()) == {1}, (
        f"more than one per template: {per_template}"
    )


# --------------------------------------------------------------------------- #
# The inventory against today's build
# --------------------------------------------------------------------------- #


def _legacy_keys(template: str) -> set[str]:
    return {
        r.image_key
        for r in _inventory().functions
        if r.template == template and r.image_form == "legacy-tag" and r.image_key
    }


def _templates_with_legacy_build() -> list[str]:
    return [
        t
        for t in _inventory().templates
        if image_inventory.expected_images(image_inventory.load_template(t))
    ]


def test_the_legacy_build_comparison_is_not_vacuous_while_the_legacy_build_exists() -> (
    None
):
    """Both halves of the comparison must still be read for the unified stack.

    The buildspec half reads only a buildspec that is a file in the repository, so
    moving the unified buildspec inline would otherwise stop the pulled-versus-built
    comparison with every test still green.
    """
    unified = "patterns/unified/template.yaml"
    if not _legacy_keys(unified):
        pytest.skip("the unified stack no longer uses the legacy image build")
    for template in (unified, "nested/multi-doc-discovery/template.yaml"):
        if _legacy_keys(template):
            assert image_inventory.expected_images(
                image_inventory.load_template(template)
            ), (
                f"{template} builds images today, and no ExpectedImages was read from "
                "it, so its build is no longer compared with the inventory"
            )
    document = image_inventory.load_template(unified)
    assert image_inventory.buildspec_files(document), (
        "the unified stack builds images today, and no buildspec file was read from "
        "it, so the inventory is no longer compared with what the build produces"
    )


def _build_disagreement(pulled: set[str], listed: list[str]) -> list[str]:
    """Each direction of ``pulled`` versus ``listed``, and any duplicate in ``listed``."""
    problems = [f"pulled, not listed: {k}" for k in sorted(pulled - set(listed))]
    problems += [f"listed, not pulled: {k}" for k in sorted(set(listed) - pulled)]
    problems += [f"listed twice: {k}" for k, n in Counter(listed).items() if n > 1]
    return problems


@pytest.mark.parametrize("template", _templates_with_legacy_build())
def test_the_inventory_equals_expected_images_and_the_buildspec(template: str) -> None:
    """Pulled (the inventory), expected (``ExpectedImages``) and built (the buildspec)."""
    document = image_inventory.load_template(template)
    pulled = _legacy_keys(template)
    for resource, listed in image_inventory.expected_images(document).items():
        problems = _build_disagreement(pulled, listed)
        assert not problems, f"{template}: {resource}.ExpectedImages: {problems}"
    for buildspec in image_inventory.buildspec_files(document):
        built = image_inventory.buildspec_loop_images(buildspec)
        problems = _build_disagreement(pulled, built)
        assert not problems, f"{template}: {buildspec} build loop: {problems}"


# --------------------------------------------------------------------------- #
# The checks above go red on a broken input
# --------------------------------------------------------------------------- #


def test_an_unlisted_zip_function_is_reported_as_unaccounted() -> None:
    unaccounted, stale = _non_image_disagreement(
        {"template.yaml#A", "template.yaml#New"}, {"template.yaml#A"}
    )
    assert unaccounted == ["template.yaml#New"] and stale == []


def test_a_converted_function_still_listed_is_reported_as_stale() -> None:
    unaccounted, stale = _non_image_disagreement(set(), {"template.yaml#A"})
    assert unaccounted == [] and stale == ["template.yaml#A"]


def test_a_template_outside_both_sets_is_reported() -> None:
    assert _universe_disagreement({"a", "b"}, {"a"}, set()) == (["b"], [], [])
    assert _universe_disagreement({"a"}, {"a"}, {"gone"}) == ([], ["gone"], [])
    assert _universe_disagreement({"a"}, {"a"}, {"a"}) == ([], [], ["a"])


def test_the_build_comparison_reports_both_directions_and_duplicates() -> None:
    assert _build_disagreement({"a", "b"}, ["a", "c", "c"]) == [
        "pulled, not listed: b",
        "listed, not pulled: c",
        "listed twice: c",
    ]
    assert _build_disagreement({"a"}, ["a"]) == []


def _write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    (root / "src" / "lambda" / "a").mkdir(parents=True, exist_ok=True)
    (root / "src" / "lambda" / "other").mkdir(parents=True, exist_ok=True)


_SYNTHETIC = """\
AWSTemplateFormatVersion: "2010-09-09"
Transform: AWS::Serverless-2016-10-31
Resources:
  Converted:
    Type: AWS::Serverless::Function
    Metadata:
      IdpImage: {source: src/lambda/a, recipe: python}
    Properties:
      PackageType: Image
      ImageUri: !Sub "${ImageRepositoryUri}@<IMAGE_DIGEST:a>"
  Sibling:
    Type: AWS::Lambda::Function
    Metadata:
      IdpImage: {source: src/lambda/a, recipe: python}
    Properties:
      PackageType: Image
      Code:
        ImageUri: !Sub "${ImageRepositoryUri}@<IMAGE_DIGEST:a>"
  Legacy:
    Type: AWS::Serverless::Function
    Properties:
      PackageType: Image
      ImageUri: !Sub "${ECRRepository.RepositoryUri}:b-function-${ImageVersion}"
  Zipped:
    Type: AWS::Serverless::Function
    Properties:
      CodeUri: src/z
      Handler: index.handler
  Inline:
    Type: AWS::Serverless::Function
    Properties:
      InlineCode: "def handler(e, c): pass"
  ZipFileFunction:
    Type: AWS::Lambda::Function
    Properties:
      Code:
        ZipFile: "def handler(e, c): pass"
"""


def test_the_inventory_reads_both_image_forms_and_every_packaging(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "template.yaml", _SYNTHETIC)
    inventory = image_inventory.build_inventory(tmp_path, ["template.yaml"])
    packaging = {r.logical_id: r.packaging for r in inventory.functions}
    assert packaging == {
        "Converted": "image",
        "Sibling": "image",
        "Legacy": "image",
        "Zipped": "zip",
        "Inline": "inline",
        "ZipFileFunction": "inline",
    }
    images = {(i.key, i.form): i.users for i in inventory.images}
    assert images == {
        ("a", "digest"): ("template.yaml#Converted", "template.yaml#Sibling"),
        ("b-function", "legacy-tag"): ("template.yaml#Legacy",),
    }


_CONVERTED_URI = 'ImageUri: !Sub "${ImageRepositoryUri}@<IMAGE_DIGEST:a>"\n  Sibling'


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        (
            "    Metadata:\n      IdpImage: {source: src/lambda/a, recipe: python}\n"
            "    Properties:\n      PackageType: Image\n      ImageUri",
            "    Properties:\n      PackageType: Image\n      ImageUri",
            "no Metadata.IdpImage",
        ),
        (
            'ImageUri: !Sub "${ECRRepository.RepositoryUri}:b-function-${ImageVersion}"',
            "ImageUri: !GetAtt X.Uri",
            "not a string",
        ),
        (
            'ImageUri: !Sub "${ECRRepository.RepositoryUri}:b-function-${ImageVersion}"',
            'ImageUri: "public.ecr.aws/x/y:latest"',
            "cannot read it",
        ),
        (
            "IdpImage: {source: src/lambda/a, recipe: python}\n    Properties:\n"
            "      PackageType: Image\n      Code",
            "IdpImage: {source: src/lambda/other, recipe: python}\n    Properties:\n"
            "      PackageType: Image\n      Code",
            "disagree on how it is built",
        ),
        (
            _CONVERTED_URI,
            'ImageUri: "public.ecr.aws/x/y@<IMAGE_DIGEST:a>"\n  Sibling',
            "carries a digest token but is not exactly",
        ),
        (
            _CONVERTED_URI,
            'ImageUri: !Sub "${OtherRepo.RepositoryUri}@<IMAGE_DIGEST:a>"\n  Sibling',
            "a function in the root stack or a nested stack pulls from",
        ),
        (
            _CONVERTED_URI,
            'ImageUri: !Sub "${ImageRepositoryUri}:latest@<IMAGE_DIGEST:a>"\n  Sibling',
            "carries a digest token but is not exactly",
        ),
        (
            _CONVERTED_URI,
            'ImageUri: !Sub "${ImageRepositoryUri}@<IMAGE_DIGEST:a><IMAGE_DIGEST:b>"\n'
            "  Sibling",
            "carries a digest token but is not exactly",
        ),
        (
            _CONVERTED_URI,
            'ImageUri: !Sub ["${ImageRepositoryUri}@<IMAGE_DIGEST:a>", '
            '{ImageRepositoryUri: "public.ecr.aws/x/y"}]\n  Sibling',
            "without a variable map",
        ),
        (
            _CONVERTED_URI,
            'ImageUri: !Sub "${ImageRepository.RepositoryUri}@<IMAGE_DIGEST:a>"\n'
            "  Sibling",
            "a nested stack pulls from",
        ),
        (
            "IdpImage: {source: src/lambda/a, recipe: python}\n    Properties:\n"
            "      PackageType: Image\n      Code",
            "IdpImage: {source: no/such/dir, recipe: python}\n    Properties:\n"
            "      PackageType: Image\n      Code",
            "does not exist",
        ),
        (
            'ImageUri: !Sub "${ECRRepository.RepositoryUri}:b-function-${ImageVersion}"',
            'ImageUri: !Sub "${SomeoneElsesRepo}:latest"',
            "cannot read it",
        ),
        (
            'ImageUri: !Sub "${ECRRepository.RepositoryUri}:b-function-${ImageVersion}"',
            'ImageUri: !Sub "${ECRRepository.RepositoryUri}:${ImageVersion}-ocr"',
            "starts with a substitution",
        ),
        (
            'ImageUri: !Sub "${ECRRepository.RepositoryUri}:b-function-${ImageVersion}"',
            'ImageUri: !Sub "${ECRRepository.RepositoryUri}:latest"',
            "carries no version",
        ),
    ],
    ids=[
        "digest-without-metadata",
        "computed-uri",
        "unreadable-uri",
        "conflicting-sources",
        "digest-outside-the-stack-repository",
        "digest-on-another-repository",
        "digest-after-a-tag",
        "two-digest-tokens",
        "sub-with-a-variable-map",
        "root-stack-naming-a-feature-repository",
        "missing-source-directory",
        "legacy-tag-on-an-unknown-repository",
        "legacy-tag-without-a-key",
        "legacy-tag-without-a-version",
    ],
)
def test_an_unreadable_image_function_is_refused_rather_than_skipped(
    tmp_path: Path, old: str, new: str, expected: str
) -> None:
    assert old in _SYNTHETIC
    _write(tmp_path, "template.yaml", _SYNTHETIC.replace(old, new, 1))
    with pytest.raises(image_inventory.InventoryError, match=expected):
        image_inventory.build_inventory(tmp_path, ["template.yaml"])


def test_a_feature_stack_digest_names_its_own_repository(tmp_path: Path) -> None:
    feature = "feature-platform/f/template.yaml"
    _write(tmp_path, feature, _feature_text("ImageRepository", "ImageRepository"))
    images = image_inventory.build_inventory(tmp_path, [feature]).images
    assert ("a", "digest") in {(i.key, i.form) for i in images}
    root_form = _SYNTHETIC.replace(
        "Resources:\n", "Resources:\n" + _REPOSITORY.format(name="ImageRepository"), 1
    )
    _write(tmp_path, feature, root_form)
    with pytest.raises(image_inventory.InventoryError, match="a feature stack pulls"):
        image_inventory.build_inventory(tmp_path, [feature])


_FEATURE = "feature-platform/f/template.yaml"
_REPOSITORY = "  {name}:\n    Type: AWS::ECR::Repository\n"


def _feature_text(repository: str, *declared: str) -> str:
    text = _SYNTHETIC.replace(
        "${ImageRepositoryUri}", f"${{{repository}.RepositoryUri}}"
    )
    blocks = "".join(_REPOSITORY.format(name=name) for name in declared)
    return text.replace("Resources:\n", "Resources:\n" + blocks, 1)


def test_a_feature_stack_digest_names_the_one_repository_it_declares(
    tmp_path: Path,
) -> None:
    """The repository may be ImageRepository or the kept ECRRepository, but it must be
    the one AWS::ECR::Repository the template declares."""
    for name in ("ImageRepository", "ECRRepository"):
        _write(tmp_path, _FEATURE, _feature_text(name, name))
        images = image_inventory.build_inventory(tmp_path, [_FEATURE]).images
        assert ("a", "digest") in {(i.key, i.form) for i in images}
    _write(tmp_path, _FEATURE, _feature_text("ECRRepository", "ImageRepository"))
    with pytest.raises(image_inventory.InventoryError, match="a feature stack pulls"):
        image_inventory.build_inventory(tmp_path, [_FEATURE])
    _write(tmp_path, _FEATURE, _feature_text("ImageRepository", "ImageRepository", "B"))
    with pytest.raises(image_inventory.InventoryError, match="declares"):
        image_inventory.build_inventory(tmp_path, [_FEATURE])
    _write(tmp_path, _FEATURE, _feature_text("ImageRepository"))
    with pytest.raises(image_inventory.InventoryError, match="declares none"):
        image_inventory.build_inventory(tmp_path, [_FEATURE])


_CONTAINER = """\
  Runtime:
    Type: Custom::AgentCoreRuntime
    Metadata:
      IdpImage: {source: src/lambda/other, recipe: dockerfile}
    Properties:
      ServiceToken: x
      ContainerUri: !Sub "${ImageRepository.RepositoryUri}@<IMAGE_DIGEST:runtime>"
"""


def test_a_container_resource_is_an_image_user(tmp_path: Path) -> None:
    text = _feature_text("ImageRepository", "ImageRepository") + _CONTAINER
    _write(tmp_path, _FEATURE, text)
    inventory = image_inventory.build_inventory(tmp_path, [_FEATURE])
    (runtime,) = [i for i in inventory.images if i.key == "runtime"]
    assert (runtime.recipe, runtime.source, runtime.users) == (
        "dockerfile",
        "src/lambda/other",
        (f"{_FEATURE}#Runtime",),
    )
    assert [c.logical_id for c in inventory.containers] == ["Runtime"]
    assert "Runtime" not in {f.logical_id for f in inventory.functions}


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        (
            'ContainerUri: !Sub "${ImageRepository.RepositoryUri}@<IMAGE_DIGEST:runtime>"',
            'ContainerUri: !Sub "${ImageRepository.RepositoryUri}:latest"',
            "must be exactly",
        ),
        (
            'ContainerUri: !Sub "${ImageRepository.RepositoryUri}@<IMAGE_DIGEST:runtime>"',
            "Other: 1",
            "exactly one of",
        ),
        (
            "    Metadata:\n      IdpImage: {source: src/lambda/other, recipe: dockerfile}\n",
            "",
            "no Metadata.IdpImage",
        ),
        (
            "IdpImage: {source: src/lambda/other, recipe: dockerfile}",
            "IdpImage: {source: no/such/dir, recipe: dockerfile}",
            "does not exist",
        ),
        (
            'ContainerUri: !Sub "${ImageRepository.RepositoryUri}@<IMAGE_DIGEST:runtime>"',
            'ContainerUri: !Sub "${Other.RepositoryUri}@<IMAGE_DIGEST:runtime>"',
            "a feature stack pulls",
        ),
    ],
    ids=["tag-form", "no-uri", "no-metadata", "missing-source", "other-repository"],
)
def test_an_unreadable_container_resource_is_refused(
    tmp_path: Path, old: str, new: str, expected: str
) -> None:
    text = _feature_text("ImageRepository", "ImageRepository") + _CONTAINER
    assert old in text
    _write(tmp_path, _FEATURE, text.replace(old, new, 1))
    with pytest.raises(image_inventory.InventoryError, match=expected):
        image_inventory.build_inventory(tmp_path, [_FEATURE])


_TASK = """\
  Task:
    Type: AWS::ECS::TaskDefinition
    Metadata:
      IdpImage: {source: src/lambda/other, recipe: python-terraform}
    Properties:
      ContainerDefinitions:
        - Name: sidecar
          Image: public.ecr.aws/example/sidecar:1
        - Name: runner
          Image: !Sub "${ImageRepositoryUri}@<IMAGE_DIGEST:runner>"
"""


def test_a_task_definition_container_is_an_image_user(tmp_path: Path) -> None:
    """The built container may sit at any index; another container's image is not
    the build's and is ignored."""
    _write(tmp_path, image_inventory.ROOT_TEMPLATE, _SYNTHETIC + _TASK)
    inventory = image_inventory.build_inventory(
        tmp_path, [image_inventory.ROOT_TEMPLATE]
    )
    (runner,) = [i for i in inventory.images if i.key == "runner"]
    assert (runner.scope, runner.recipe, runner.source, runner.users) == (
        "root",
        "python-terraform",
        "src/lambda/other",
        (f"{image_inventory.ROOT_TEMPLATE}#Task",),
    )
    (task,) = [c for c in inventory.containers if c.logical_id == "Task"]
    assert (task.resource_type, task.image_form, task.image_repository) == (
        "AWS::ECS::TaskDefinition",
        "digest",
        "ImageRepositoryUri",
    )


def test_a_task_definition_with_no_built_image_is_not_read(tmp_path: Path) -> None:
    """No Metadata.IdpImage and no token: a task definition the build does not
    touch, whatever its Image says."""
    text = _SYNTHETIC + _TASK.replace(
        "    Metadata:\n      IdpImage: {source: src/lambda/other, recipe: python-terraform}\n",
        "",
    ).replace('!Sub "${ImageRepositoryUri}@<IMAGE_DIGEST:runner>"', "busybox:1")
    _write(tmp_path, image_inventory.ROOT_TEMPLATE, text)
    inventory = image_inventory.build_inventory(
        tmp_path, [image_inventory.ROOT_TEMPLATE]
    )
    assert "Task" not in {c.logical_id for c in inventory.containers}


_TASK_RUNNER_IMAGE = 'Image: !Sub "${ImageRepositoryUri}@<IMAGE_DIGEST:runner>"'


@pytest.mark.parametrize(
    ("old", "new", "expected"),
    [
        (
            "Image: public.ecr.aws/example/sidecar:1",
            'Image: !Sub "${ImageRepositoryUri}@<IMAGE_DIGEST:other>"',
            r"exactly one container definition.*2 do \(ContainerDefinitions \[0, 1\]\)",
        ),
        (_TASK_RUNNER_IMAGE, "Image: busybox:1", "exactly one container.*0 do"),
        (
            _TASK_RUNNER_IMAGE,
            'Image: !Sub "${ImageRepositoryUri}@<IMAGE_DIGEST:runner>-x"',
            r"ContainerDefinitions\[1\]\.Image must be exactly",
        ),
        (
            "    Metadata:\n      IdpImage: {source: src/lambda/other, recipe: python-terraform}\n",
            "",
            "no Metadata.IdpImage",
        ),
        (
            "IdpImage: {source: src/lambda/other, recipe: python-terraform}",
            "IdpImage: {source: no/such/dir, recipe: python-terraform}",
            "does not exist",
        ),
        (
            "${ImageRepositoryUri}@<IMAGE_DIGEST:runner>",
            "${Other.RepositoryUri}@<IMAGE_DIGEST:runner>",
            "pulls from",
        ),
        (
            "      ContainerDefinitions:\n",
            "      ContainerDefinitions: !If [C, [], []]\n      Unused:\n",
            "must be a list",
        ),
    ],
    ids=[
        "two-tokens",
        "no-token",
        "not-digest-form",
        "no-metadata",
        "missing-source",
        "other-repository",
        "not-a-list",
    ],
)
def test_an_unreadable_task_definition_is_refused(
    tmp_path: Path, old: str, new: str, expected: str
) -> None:
    text = _SYNTHETIC + _TASK
    assert old in text
    _write(tmp_path, image_inventory.ROOT_TEMPLATE, text.replace(old, new, 1))
    with pytest.raises(image_inventory.InventoryError, match=expected):
        image_inventory.build_inventory(tmp_path, [image_inventory.ROOT_TEMPLATE])


def test_the_publisher_stamps_a_token_inside_a_container_definition() -> None:
    """The stamp is textual over the template, so a token in a nested list of
    container definitions is replaced like one in a function's ImageUri."""
    from idp_sdk._core.image_publish import stamp_image_digests, unresolved_tokens

    digest = "sha256:" + "ab" * 32
    stamped, used = stamp_image_digests(_TASK, {"runner": digest})
    assert used == {"runner"}
    assert f"${{ImageRepositoryUri}}@{digest}" in stamped
    assert unresolved_tokens(stamped) == []


_TOKEN = re.compile(r"<IMAGE_DIGEST:([a-z0-9][a-z0-9._-]*)>")


@pytest.mark.parametrize("template", sorted(set(_inventory().templates)))
def test_every_digest_token_names_an_image_of_its_template(template: str) -> None:
    """A digest token outside an ImageUri is the stamper's to replace too.

    The decider names its digest in DECIDER_PUBLISHED_AS and in its published
    version's Description, so a new image changes the function and publishes a new
    version. That holds only if the publisher replaces every occurrence of a token,
    not only the one in the ImageUri. Each occurrence must therefore name an image
    that template's functions or containers pull, or nothing could replace it.
    """
    text = (REPO_ROOT / template).read_text(encoding="utf-8")
    keys = {
        i.key
        for i in _inventory().images
        if any(u.split("#", 1)[0] == template for u in i.users)
    }
    unknown = sorted(set(_TOKEN.findall(text)) - keys)
    assert not unknown, f"{template}: digest tokens naming no image here: {unknown}"


def test_the_decider_names_its_digest_where_a_new_image_must_change_things() -> None:
    """Non-vacuity of the test above, and the decider's dependence on it."""
    text = (
        REPO_ROOT / "feature-platform/decision-model-decider/template.yaml"
    ).read_text(encoding="utf-8")
    assert text.count("<IMAGE_DIGEST:decider>") == 4  # URI, env, version, output


def test_the_tree_reads_the_data_generator_runtime_as_an_image_user() -> None:
    """Non-vacuity of the container reader against the real tree."""
    member = "feature-platform/idp-data-generator/template.yaml#GeneratorAgentRuntimeG2"
    users = {
        u for i in _inventory().images if i.recipe == "dockerfile" for u in i.users
    }
    assert member in users
    assert member in {c.member for c in _inventory().containers}


_ROOT_BOUND_URI = (
    'ImageUri: !Sub ["${ImageRepositoryUri}@<IMAGE_DIGEST:a>", '
    "{ImageRepositoryUri: !If [UseExternalImageRepository, "
    "!Ref ExternalImageRepositoryUri, !GetAtt ImageRepository.RepositoryUri]}]\n"
    "  Sibling"
)


def test_the_root_template_may_bind_its_repository_switch(tmp_path: Path) -> None:
    """The root stack has no ImageRepositoryUri parameter: it binds the switch."""
    _write(
        tmp_path, "template.yaml", _SYNTHETIC.replace(_CONVERTED_URI, _ROOT_BOUND_URI)
    )
    inventory = image_inventory.build_inventory(tmp_path, ["template.yaml"])
    (converted,) = [f for f in inventory.functions if f.logical_id == "Converted"]
    assert (converted.packaging, converted.image_key, converted.image_form) == (
        "image",
        "a",
        "digest",
    )
    assert converted.image_repository == "ImageRepositoryUri"


@pytest.mark.parametrize(
    "binding",
    [
        # the branches swapped, so a stack that owns its repository pulls elsewhere
        "{ImageRepositoryUri: !If [UseExternalImageRepository, "
        "!GetAtt ImageRepository.RepositoryUri, !Ref ExternalImageRepositoryUri]}",
        # another condition
        "{ImageRepositoryUri: !If [SomethingElse, "
        "!Ref ExternalImageRepositoryUri, !GetAtt ImageRepository.RepositoryUri]}",
        # the switch plus a second variable
        "{ImageRepositoryUri: !If [UseExternalImageRepository, "
        "!Ref ExternalImageRepositoryUri, !GetAtt ImageRepository.RepositoryUri], "
        "Other: x}",
        # the external repository alone
        "{ImageRepositoryUri: !Ref ExternalImageRepositoryUri}",
    ],
    ids=["swapped", "other-condition", "extra-variable", "external-only"],
)
def test_any_other_root_binding_is_refused(tmp_path: Path, binding: str) -> None:
    uri = (
        f'ImageUri: !Sub ["${{ImageRepositoryUri}}@<IMAGE_DIGEST:a>", {binding}]\n'
        "  Sibling"
    )
    _write(tmp_path, "template.yaml", _SYNTHETIC.replace(_CONVERTED_URI, uri))
    with pytest.raises(image_inventory.InventoryError, match="without a variable map"):
        image_inventory.build_inventory(tmp_path, ["template.yaml"])


@pytest.mark.parametrize(
    "template",
    ["nested/x/template.yaml", "feature-platform/f/template.yaml"],
)
def test_the_root_binding_is_refused_outside_the_root_template(
    tmp_path: Path, template: str
) -> None:
    """A nested stack receives ImageRepositoryUri as a parameter, and a feature stack
    has its own repository, so neither may rebind it."""
    _write(tmp_path, template, _SYNTHETIC.replace(_CONVERTED_URI, _ROOT_BOUND_URI))
    with pytest.raises(image_inventory.InventoryError, match="without a variable map"):
        image_inventory.build_inventory(tmp_path, [template])


def test_a_leading_dot_slash_names_the_same_source(tmp_path: Path) -> None:
    text = _SYNTHETIC.replace(
        "IdpImage: {source: src/lambda/a, recipe: python}\n    Properties:\n"
        "      PackageType: Image\n      Code",
        "IdpImage: {source: ./src/lambda/a/, recipe: python}\n    Properties:\n"
        "      PackageType: Image\n      Code",
    )
    _write(tmp_path, "template.yaml", text)
    images = image_inventory.build_inventory(tmp_path, ["template.yaml"]).images
    (shared,) = [i for i in images if i.key == "a"]
    assert shared.source == "src/lambda/a" and len(shared.users) == 2


def test_a_globals_package_type_is_honoured(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "template.yaml",
        "Globals:\n  Function:\n    PackageType: Image\nResources:\n  F:\n"
        "    Type: AWS::Serverless::Function\n    Properties:\n"
        '      ImageUri: !Sub "${Repo.RepositoryUri}:k-${V}"\n',
    )
    (record,) = image_inventory.build_inventory(tmp_path, ["template.yaml"]).functions
    assert (record.packaging, record.image_key) == ("image", "k")


def test_a_buildspec_loop_variable_without_an_export_is_refused(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "b.yml",
        'phases:\n  build:\n    commands:\n      - export FUNCTION_a="x/a_function"\n'
        "      - for func_var in FUNCTION_a FUNCTION_b; do echo; done\n",
    )
    with pytest.raises(image_inventory.InventoryError, match="FUNCTION_b"):
        image_inventory.buildspec_loop_images("b.yml", tmp_path)
    _write(
        tmp_path,
        "b.yml",
        'phases:\n  build:\n    commands:\n      - export FUNCTION_a="x/a_function"\n'
        "      - for func_var in FUNCTION_a; do echo; done\n",
    )
    assert image_inventory.buildspec_loop_images("b.yml", tmp_path) == ["a-function"]


def test_a_commented_buildspec_loop_builds_nothing(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "b.yml",
        'phases:\n  build:\n    commands:\n      - export FUNCTION_a="x/a_function"\n'
        '      # - export FUNCTION_old="x/old_function"\n'
        "      # - for func_var in FUNCTION_old; do echo; done\n"
        "      - for func_var in FUNCTION_a; do echo; done\n",
    )
    assert image_inventory.buildspec_loop_images("b.yml", tmp_path) == ["a-function"]


def test_a_source_outside_the_checkout_is_refused(tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    text = _SYNTHETIC.replace(
        "source: src/lambda/a, recipe: python}\n    Properties:\n      PackageType: Image\n      Code",
        "source: .., recipe: python}\n    Properties:\n      PackageType: Image\n      Code",
    )
    text = text.replace("source: src/lambda/a,", "source: ..,")
    _write(checkout, "template.yaml", text)
    with pytest.raises(image_inventory.InventoryError, match="inside the checkout"):
        image_inventory.build_inventory(checkout, ["template.yaml"])


# --------------------------------------------------------------------------- #
# An extension project outside the checkout
# --------------------------------------------------------------------------- #


def test_root_templates_says_an_out_of_tree_template_yaml_is_not_the_main_stack(
    tmp_path: Path,
) -> None:
    """An out-of-tree project is read with its own directory as the root, where its
    template.yaml would otherwise be taken for the main stack's."""
    project = tmp_path / "my-ext"
    _write(
        project, "template.yaml", _feature_text("ImageRepository", "ImageRepository")
    )
    with pytest.raises(image_inventory.InventoryError, match="the root stack"):
        image_inventory.build_inventory(project, ["template.yaml"])
    images = image_inventory.build_inventory(
        project, ["template.yaml"], root_templates=()
    ).images
    assert {i.scope for i in images if i.form == "digest"} == {"template.yaml"}


def test_a_checkout_source_resolves_against_the_platform_root_only(
    tmp_path: Path,
) -> None:
    checkout, project = tmp_path / "checkout", tmp_path / "my-ext"
    (checkout / "src" / "lambda" / "shared").mkdir(parents=True)
    text = _feature_text("ImageRepository", "ImageRepository").replace(
        "source: src/lambda/a",
        "source: '${IDP_PLATFORM_CHECKOUT}/src/lambda/shared'",
    )
    _write(project, "template.yaml", text)
    inventory = image_inventory.build_inventory(
        project, ["template.yaml"], root_templates=(), platform_root=checkout
    )
    assert "${IDP_PLATFORM_CHECKOUT}/src/lambda/shared" in {
        i.source for i in inventory.images
    }
    # Without a platform root the same spelling names nothing.
    with pytest.raises(image_inventory.InventoryError, match="does not exist"):
        image_inventory.build_inventory(project, ["template.yaml"], root_templates=())


@pytest.mark.parametrize(
    "source",
    ["${IDP_PLATFORM_CHECKOUT}/src/lambda/gone", "${IDP_PLATFORM_CHECKOUT}/../out"],
)
def test_a_checkout_source_that_is_missing_or_leaves_the_checkout_is_refused(
    tmp_path: Path, source: str
) -> None:
    checkout, project = tmp_path / "checkout", tmp_path / "my-ext"
    checkout.mkdir()
    (tmp_path / "out").mkdir()
    text = _feature_text("ImageRepository", "ImageRepository").replace(
        "source: src/lambda/a", f"source: '{source}'"
    )
    _write(project, "template.yaml", text)
    with pytest.raises(image_inventory.InventoryError, match="does not exist"):
        image_inventory.build_inventory(
            project, ["template.yaml"], root_templates=(), platform_root=checkout
        )


# --------------------------------------------------------------------------- #
# Metadata.IdpImage.addFiles (python recipes)
# --------------------------------------------------------------------------- #

_ADDED = "addFiles: [{to: /opt/trust/t.json, context: trust/t.json}]"


def _with_added(text: str, added: str, which: int = 2) -> str:
    return text.replace(
        "IdpImage: {source: src/lambda/a, recipe: python}",
        f"IdpImage: {{source: src/lambda/a, recipe: python, {added}}}",
        which,
    )


def test_added_files_are_read_in_order_and_kept_with_the_image(tmp_path: Path) -> None:
    _write(tmp_path, "template.yaml", _with_added(_SYNTHETIC, _ADDED))
    inventory = image_inventory.build_inventory(tmp_path, ["template.yaml"])
    (image,) = [i for i in inventory.images if i.key == "a" and i.form == "digest"]
    assert image.add_files == (("/opt/trust/t.json", "trust/t.json"),)


def test_users_of_one_image_must_agree_on_its_added_files(tmp_path: Path) -> None:
    _write(tmp_path, "template.yaml", _with_added(_SYNTHETIC, _ADDED, which=1))
    with pytest.raises(image_inventory.InventoryError, match="disagree"):
        image_inventory.build_inventory(tmp_path, ["template.yaml"])


@pytest.mark.parametrize(
    "added, message",
    [
        ("addFiles: {to: /x, context: y}", "is not a list"),
        ("addFiles: [{to: relative, context: y}]", "absolute path"),
        ("addFiles: [{to: /a/../b, context: y}]", "absolute path"),
        ("addFiles: [{to: /x, context: y, extra: 1}]", "absolute path"),
        ("addFiles: [{to: /x, context: a}, {to: /x, context: b}]", "two entries at /x"),
    ],
)
def test_a_malformed_added_files_list_is_refused(
    tmp_path: Path, added: str, message: str
) -> None:
    _write(tmp_path, "template.yaml", _with_added(_SYNTHETIC, added))
    with pytest.raises(image_inventory.InventoryError, match=message):
        image_inventory.build_inventory(tmp_path, ["template.yaml"])


def test_a_dockerfile_image_lists_its_added_files_in_its_image_json(
    tmp_path: Path,
) -> None:
    text = _with_added(_SYNTHETIC, _ADDED).replace(
        "recipe: python, addFiles", "recipe: dockerfile, addFiles"
    )
    _write(tmp_path, "template.yaml", text)
    with pytest.raises(image_inventory.InventoryError, match="image.json"):
        image_inventory.build_inventory(tmp_path, ["template.yaml"])
