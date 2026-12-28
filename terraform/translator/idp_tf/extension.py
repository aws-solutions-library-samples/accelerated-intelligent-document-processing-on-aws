"""Prepare a feature-platform extension template for translation (``--extension``).

An extension template reads every value of its host through a pair,
``!If [HostValuesFromSsm, '{{resolve:ssm:/idp/<host>/<Name>}}', ImportValue]``,
chosen by its ``HostValueSource`` parameter (``exports`` or ``ssm``; see
``docs/feature-platform-developer-guide.md``). A Terraform module of an extension
installs on a host that publishes the Parameter Store values, and a Terraform host
has no exports at all, so the parameter is fixed to ``ssm`` before translation:

* the parameter is removed and every ``Ref`` to it becomes ``"ssm"``;
* every condition whose value is then known (``HostValuesFromSsm`` and any
  condition built only from known ones) is folded: an ``Fn::If`` on it is replaced
  by the branch it selects, a resource or output under it is kept without the
  condition or dropped, and the condition itself is removed (``idp_tf.fold``,
  shared with the host's fixed parameters, ``expand.TERRAFORM_FIXED_PARAMETERS``);
* an ``Fn::ImportValue`` left anywhere afterwards refuses the translation, naming
  the resource, because an export is something no Terraform host has.

The ``{{resolve:ssm:...}}`` references that remain become ``aws_ssm_parameter``
data sources in the translator itself (``Translator.ssm_parameter``).

The extension's upgrade neutraliser is left out, as the host's is
(``expand.CLOUDFORMATION_UPDATE_RESOURCES``): it stops the Deletes a CloudFormation
update sends a renamed custom resource's old handler, and Terraform sends none. An
extension's neutraliser also has a role of its own, which goes with it, and every
``DependsOn`` naming a resource left out is dropped.

Nothing here is best-effort. A template that is not an extension of the host-value
contract is refused with :class:`ExtensionError`.
"""

from __future__ import annotations

import copy
from typing import Any

from . import fold
from .expand import CLOUDFORMATION_UPDATE_RESOURCES

#: The extension contract's names (``idp_feature_sdk.host_values``: SOURCE_PARAMETER,
#: SOURCE_SSM and CONDITION). Restated rather than imported, because the translator
#: does not depend on the feature SDK; ``tests/test_extension.py`` checks they agree.
SOURCE_PARAMETER = "HostValueSource"
SOURCE_SSM = "ssm"
CONDITION = "HostValuesFromSsm"

#: Resources of an extension template that exist for CloudFormation's update alone:
#: the host's three, plus the role an extension's neutraliser function has (the
#: host's neutraliser runs under a role declared elsewhere in the root template).
EXTENSION_UPDATE_RESOURCES = (
    *CLOUDFORMATION_UPDATE_RESOURCES,
    "UpgradeNeutraliserRole",
)


class ExtensionError(ValueError):
    """The template cannot be translated as an extension."""


def _import_values(value: Any, path: str) -> list[str]:
    found: list[str] = []
    if isinstance(value, dict):
        if "Fn::ImportValue" in value:
            found.append(path)
        for k, v in value.items():
            found.extend(_import_values(v, f"{path}.{k}"))
    elif isinstance(value, list):
        for i, v in enumerate(value):
            found.extend(_import_values(v, f"{path}[{i}]"))
    return found


def _check_contract(template: dict[str, Any]) -> None:
    parameters = template.get("Parameters") or {}
    parameter = parameters.get(SOURCE_PARAMETER)
    if not isinstance(parameter, dict):
        raise ExtensionError(
            f"the template declares no {SOURCE_PARAMETER} parameter, so it reads its "
            "host's values from CloudFormation exports only, which a Terraform host "
            "does not have. Read them through the host-value pair (see "
            "docs/feature-platform-developer-guide.md) and publish again"
        )
    allowed = parameter.get("AllowedValues")
    if not isinstance(allowed, list) or SOURCE_SSM not in allowed:
        raise ExtensionError(
            f"{SOURCE_PARAMETER} does not allow {SOURCE_SSM!r} (AllowedValues "
            f"{allowed!r}), so the template cannot read the Parameter Store values"
        )


def prepare(template: dict[str, Any]) -> dict[str, Any]:
    """The extension template with ``HostValueSource`` fixed to ``ssm`` and the
    CloudFormation-update resources left out (module docstring)."""
    _check_contract(template)
    out = copy.deepcopy(template)
    del out["Parameters"][SOURCE_PARAMETER]
    out = fold.replace_refs(out, SOURCE_PARAMETER, SOURCE_SSM)

    known = fold.known_conditions(dict(out.get("Conditions") or {}))
    if known.get(CONDITION) is not True:
        raise ExtensionError(
            f"the condition {CONDITION} does not evaluate to true with "
            f"{SOURCE_PARAMETER}={SOURCE_SSM}; it must be "
            f"!Equals [!Ref {SOURCE_PARAMETER}, {SOURCE_SSM}]"
        )
    # The neutraliser may already be gone: load_template leaves the host's three out.
    fold.apply_known(out, known, drop=EXTENSION_UPDATE_RESOURCES)

    leftovers = [
        found
        for section in ("Globals", "Resources", "Outputs")
        for found in _import_values(out.get(section), section)
    ]
    if leftovers:
        raise ExtensionError(
            "Fn::ImportValue outside the host-value pair, at "
            + ", ".join(leftovers)
            + ": a Terraform host has no CloudFormation exports. Read the value "
            f"through !If [{CONDITION}, '{{{{resolve:ssm:/idp/${{MainStackName}}/"
            "<Name>}}', ...]"
        )
    return out
