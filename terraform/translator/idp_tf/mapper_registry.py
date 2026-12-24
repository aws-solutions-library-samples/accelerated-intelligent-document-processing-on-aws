"""Every hand mapping to hashicorp/aws, gathered from the modules that hold them.

The mappings are split by service family so each module stays readable. A type
must appear in exactly one module; :func:`all_mappers` refuses a duplicate.

**Adoption.** A type that releases before the ``aws`` mode sent to ``awscc`` (it
is in the vendored awscc schema and not in ``aws_mappers.HYBRID_TYPES``) has
deployments whose state holds an ``awscc_*`` resource for it. Terraform cannot
move a resource between types, so an upgrade adopts it instead: the old address
is removed from state (the resource stays in AWS), and the new address is
imported with an ``import`` block. Each such mapper therefore says what import
id each address it writes needs, as a template over the old ``awscc`` resource's
state attributes (:func:`adoption_targets`); ``idp-terraform.json`` carries the
result as ``adoptions`` and ``idp-cli deploy --terraform`` performs it.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any, cast

from .translate import TranslationError

if TYPE_CHECKING:
    from .translate import Plan, Translator

#: A placeholder in an import-id template: ``{attr}`` or ``{attr.sub}``, read from
#: the old awscc resource's state attributes (``id`` is Cloud Control's
#: identifier). Everything else in the template is literal.
PLACEHOLDER = re.compile(r"\{([a-z_][a-z0-9_]*(?:\.[a-z_][a-z0-9_]*)*)\}")


def family_modules() -> list[Any]:
    from . import (
        aws_mappers,
        aws_mappers_apigw,
        aws_mappers_compute,
        aws_mappers_data,
        aws_mappers_identity,
        aws_mappers_messaging,
        aws_mappers_s3vectors,
        aws_mappers_storage,
    )

    return [
        aws_mappers,
        aws_mappers_storage,
        aws_mappers_apigw,
        aws_mappers_compute,
        aws_mappers_data,
        aws_mappers_identity,
        aws_mappers_messaging,
        aws_mappers_s3vectors,
    ]


def all_mappers() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for module in family_modules():
        table = module.MAPPERS if hasattr(module, "MAPPERS") else module.STORAGE_MAPPERS
        for cfn_type, mapper in table.items():
            if cfn_type in out:
                raise TranslationError(
                    f"{cfn_type} is mapped twice (again in {module.__name__})"
                )
            out[cfn_type] = mapper
    return out


def needs_adoption(tr: Translator, plan: Plan) -> bool:
    """Whether deployments of earlier releases hold this resource as awscc."""
    from .aws_mappers import HYBRID_TYPES

    return (
        plan.kind == "aws"
        and plan.cfn_type not in HYBRID_TYPES
        and tr.schema.has(plan.cfn_type)
        and not not_adopted_reason(tr, plan)
    )


def not_adopted_reason(tr: Translator, plan: Plan) -> str | None:
    """Why a mapper's type is deliberately not adopted, if it says so
    (``not_adopted``): an upgrade then leaves the old awscc resource in state, the
    plan destroys it through awscc, and the module creates the resource anew, as
    CloudFormation replaces one. Only for a resource that holds no state and whose
    replacement nothing depends on keeping."""
    reason = getattr(tr.mappers.get(plan.cfn_type), "not_adopted", None)
    return reason or None


def adoption_targets(tr: Translator, plan: Plan) -> list[tuple[str, str]]:
    """``(address, import id template)`` for every resource the plan writes that
    an upgrade imports, addresses relative to the plan's module.

    A mapper declares them with an ``adoptions(tr, plan)`` method, or, for a
    :class:`~idp_tf.aws_mappers.SpecMapper` writing one resource, with its
    ``import_id`` template. An empty list means the old resource is forgotten and
    nothing is imported (it has no counterpart worth keeping). A mapper that
    declares neither fails the translation, so a newly converted type cannot ship
    without saying how a deployment's existing resource is kept.
    """
    mapper = tr.mappers[plan.cfn_type]
    adopt = getattr(mapper, "adoptions", None)
    targets: list[tuple[str, str]]
    if callable(adopt):
        targets = cast("list[tuple[str, str]]", adopt(tr, plan))
    else:
        template = getattr(mapper, "import_id", None)
        if not template:
            raise TranslationError(
                f"{plan.logical_id}: {plan.cfn_type} was an awscc resource in earlier "
                "releases, and its mapper declares no import id, so an upgrade "
                "could not adopt the deployment's existing resource"
            )
        targets = [(plan.address, template)]
    for address, template in targets:
        if not PLACEHOLDER.search(template) and "{" in template:
            raise TranslationError(
                f"{plan.logical_id}: malformed import id template {template!r}"
            )
    return targets


def fallback_adoption_targets(
    tr: Translator, plan: Plan
) -> list[tuple[str, list[tuple[str, str]]]]:
    """``(regex over the old "<type>.<name>", targets)`` to try when the old
    address of ``plan`` is not in state: a resource whose logical id an earlier
    release spelled differently (SAM's hashed deployment ids). Matched only within
    the plan's module, and only when exactly one old resource matches."""
    fallback = getattr(tr.mappers[plan.cfn_type], "fallback_adoptions", None)
    if not callable(fallback):
        return []
    return cast("list[tuple[str, list[tuple[str, str]]]]", fallback(tr, plan))
