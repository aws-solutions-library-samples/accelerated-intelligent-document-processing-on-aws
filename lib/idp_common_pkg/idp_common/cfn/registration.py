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
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

#: What DescribeStacks returns in place of a NoEcho parameter's value.
NO_ECHO = "****"


def host_values(properties: Dict[str, Any]) -> List[str]:
    """The ``HostValues`` property of the custom resource, as a list of names."""
    value = (properties or {}).get("HostValues") or []
    return sorted({str(v) for v in value}) if isinstance(value, list) else []


def stack_parameters(
    stack_id: str, cloudformation: Any = None
) -> Optional[Dict[str, Any]]:
    """The stack's parameters, ``{"values": {key: value}, "noEcho": [key]}``.

    A NoEcho parameter is recorded by key only, since DescribeStacks never returns
    its value. ``None`` when the stack cannot be read (logged): the registration is
    then stored without them rather than refused, because the extension is
    installed either way.
    """
    if cloudformation is None:
        import boto3

        cloudformation = boto3.client("cloudformation")
    try:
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
    return {"values": values, "noEcho": sorted(withheld)}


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
