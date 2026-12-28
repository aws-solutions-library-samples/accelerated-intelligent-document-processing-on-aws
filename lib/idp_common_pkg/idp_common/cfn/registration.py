# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""What an extension's RegisterFeature custom resource adds to its registration.

The host stores two records with each installed extension, both for an installer
that has to act on installed extensions after the host changes:

* ``hostValues``: the host values (``/idp/<host>/<Name>`` in Parameter Store) the
  extension reads, from the custom resource's ``HostValues`` property, which
  ``idp-feature-cli validate`` checks against the template;
* ``artifact``: the published artifact the stack was installed from (bucket,
  version-free prefix and version) and the stack's own parameters, so it can be
  applied again.

A host before 0.7.0 ignores both fields.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: What DescribeStacks returns in place of a NoEcho parameter's value.
NO_ECHO = "****"

#: The most characters of parameter keys and values recorded. The host's
#: ``registerFeature`` refuses more than 64 KB (``_MAX_PARAMETER_TOTAL`` in
#: ``register_feature/index.py``), and a refusal fails the custom resource, so the
#: record stays well under it, leaving room for the keys of withheld values.
MAX_RECORDED_CHARACTERS = 48 * 1024
#: The longest single value recorded: CloudFormation's own limit, and the host's.
MAX_RECORDED_VALUE = 4096


def host_values(properties: Dict[str, Any]) -> List[str]:
    """The ``HostValues`` property of the custom resource, as a list of names."""
    value = (properties or {}).get("HostValues") or []
    return sorted({str(v) for v in value}) if isinstance(value, list) else []


def _bounded(values: Dict[str, str]) -> Tuple[Dict[str, str], List[str]]:
    """``values`` within :data:`MAX_RECORDED_CHARACTERS`, and the keys left out.

    The longest values are left out first, so the fewest keys are lost. A value is
    left out whole, never shortened: a shortened value would be recorded as if it
    were the stack's, and a consumer applying the stack again from the record would
    send it.
    """
    kept = {k: v for k, v in values.items() if len(v) <= MAX_RECORDED_VALUE}
    omitted = [k for k in values if k not in kept]
    total = sum(len(k) + len(v) for k, v in kept.items())
    for key in sorted(kept, key=lambda k: (-len(kept[k]), k)):
        if total <= MAX_RECORDED_CHARACTERS:
            break
        total -= len(key) + len(kept.pop(key))
        omitted.append(key)
    return kept, sorted(omitted)


def stack_parameters(
    stack_id: str, cloudformation: Any = None
) -> Optional[Dict[str, Any]]:
    """The stack's parameters, ``{"values": {key: value}, "noEcho": [key]}``.

    A NoEcho parameter is recorded by key only, since DescribeStacks never returns
    its value. ``None`` when the stack cannot be read (logged): the registration is
    then stored without them rather than refused, because the extension is
    installed either way.

    The values are bounded to :data:`MAX_RECORDED_CHARACTERS`, so the host never
    refuses the registration for its size. A value left out is named, by key, in an
    ``"omitted"`` list (present only when one was): it is not in ``values``, so a
    consumer that applies the stack again from this record must refuse rather than
    let the template's default stand in for it.

    The client is the contract's (:func:`idp_common.cfn.custom_resource.client`),
    whose short timeouts make an unreachable CloudFormation a prompt, logged
    omission rather than a hang that leaves the stack waiting on this resource.
    A Terraform bridge stack id names no CloudFormation stack and is not read at
    all, because the account may deny every ``cloudformation:`` action there.
    """
    from idp_common.cfn import custom_resource

    if stack_id.endswith(custom_resource.TERRAFORM_STACK_ID_SUFFIX):
        return None
    try:
        if cloudformation is None:
            cloudformation = custom_resource.client(
                "cloudformation", custom_resource.region_of({"StackId": stack_id})
            )
        stacks = cloudformation.describe_stacks(StackName=stack_id).get("Stacks") or []
    except Exception as exc:  # noqa: BLE001 - recorded as unknown, never fatal
        logger.warning(
            "Could not read this stack's parameters (%s); the registration is "
            "stored without them",
            type(exc).__name__,
        )
        return None
    if not stacks:
        return None
    values: Dict[str, str] = {}
    withheld: List[str] = []
    for parameter in stacks[0].get("Parameters") or []:
        key = parameter.get("ParameterKey")
        if not isinstance(key, str):
            continue
        value = parameter.get("ParameterValue")
        if value == NO_ECHO:
            withheld.append(key)
        else:
            values[key] = "" if value is None else str(value)
    values, omitted = _bounded(values)
    record: Dict[str, Any] = {"values": values, "noEcho": sorted(withheld)}
    if omitted:
        logger.warning(
            "This stack's parameters exceed what a registration records; %d value(s) "
            "are recorded by key only, as omitted: %s",
            len(omitted),
            ", ".join(omitted),
        )
        record["omitted"] = omitted
    return record


def artifact(
    *,
    stack_id: str,
    bucket: str,
    prefix: str,
    version: str,
    cloudformation: Any = None,
) -> Dict[str, Any]:
    """The ``artifact`` field of a registration.

    Under the Terraform bridge (a ``StackId`` ending ``/terraform``) the stack id
    names no CloudFormation stack, so nothing is read from CloudFormation: the
    record says ``"deployer": "terraform"`` and carries no parameters, which live
    in the extension's Terraform root configuration instead. A CloudFormation
    install records ``"deployer": "cloudformation"``.
    """
    from idp_common.cfn.custom_resource import TERRAFORM_STACK_ID_SUFFIX

    terraform = stack_id.endswith(TERRAFORM_STACK_ID_SUFFIX)
    record: Dict[str, Any] = {
        "bucket": bucket,
        "prefix": prefix.rstrip("/"),
        "version": version,
        "deployer": "terraform" if terraform else "cloudformation",
    }
    if terraform:
        return record
    parameters = stack_parameters(stack_id, cloudformation)
    if parameters is not None:
        record["parameters"] = parameters
    return record
