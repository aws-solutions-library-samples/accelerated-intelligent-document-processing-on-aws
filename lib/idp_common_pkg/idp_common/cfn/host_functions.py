# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Find and invoke the feature platform host's install-time functions.

An extension's ``RegisterFeature`` custom resource calls three functions of the host
stack (``feature-platform/main-stack-extensions``): ``registerFeature`` /
``unregisterFeature``, ``registerFeatureHooks`` / ``unregisterFeatureHooks`` and
``applyFeatureConfigPreset`` / ``removeFeatureConfigPreset``. Extension templates
used to take their ARNs from the host's exports with ``Fn::ImportValue``. While any
stack imports an export, CloudFormation cannot change its value, and the release
that turned these functions into container images changes the value of all three,
so an imported export would block the host's own upgrade.

So an extension resolves the functions when its handler runs, and imports none of
them:

1. the fixed name ``<MainStackName>-fp-<function>``, which the host gives these
   functions from this release on (the export is then built from that name and
   cannot change again without a new name);
2. otherwise, an older host's export, ``<MainStackName>-<Export>``, read with
   ``ListExports``, which takes no import lock.

The fixed name is tried by invoking it: ``ResourceNotFoundException`` means the host
predates the fixed names. :meth:`HostFunctions.shared` keeps one resolver per host and
Lambda client for the life of the execution environment, and an answer taken from the
export is dropped again when its function stops being reachable (the host's upgrade
deletes it). The
extension's role needs ``lambda:InvokeFunction`` on the fixed names of the functions
it calls, and only those, and on an older host's generated names (``function:<MainStackName>-*``, narrowed by the
functions' ``aws:cloudformation:logical-id`` tag and by the
``aws:cloudformation:stack-name`` tag of the host's ``FeaturePlatformStack``), plus
``cloudformation:ListExports`` (which supports no resource-level scoping).

This module uses only the standard library and boto3.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Optional

import boto3
from botocore.exceptions import ClientError

LOG = logging.getLogger(__name__)

#: ``<function> -> the export an older host publishes its ARN under``.
HOST_FUNCTIONS: Dict[str, str] = {
    "register-feature": "RegisterFeatureFunctionArn",
    "register-feature-hooks": "RegisterFeatureHooksFunctionArn",
    "apply-feature-config-preset": "ApplyFeatureConfigPresetFunctionArn",
}

#: The prefix between the host stack's name and the function, in the fixed names.
FIXED_NAME_INFIX = "-fp-"


_SHARED: Dict[Any, "HostFunctions"] = {}
#: What invoking a cached ARN of an older host's function answers once that
#: function is gone.
_STALE_CODES = frozenset({"ResourceNotFoundException", "AccessDeniedException"})


class HostFunctionMissing(RuntimeError):
    """The host has neither the fixed-name function nor the export."""


def fixed_name(main_stack_name: str, function: str) -> str:
    """``<MainStackName>-fp-<function>``, the name this release's host gives it."""
    if function not in HOST_FUNCTIONS:
        raise ValueError(f"unknown host function {function!r}")
    return f"{main_stack_name}{FIXED_NAME_INFIX}{function}"


def export_name(main_stack_name: str, function: str) -> str:
    """The export an older host publishes the function's ARN under."""
    if function not in HOST_FUNCTIONS:
        raise ValueError(f"unknown host function {function!r}")
    return f"{main_stack_name}-{HOST_FUNCTIONS[function]}"


def _code(error: ClientError) -> str:
    return str(error.response.get("Error", {}).get("Code", ""))


class HostFunctions:
    """Resolves and invokes the host's functions for one host stack."""

    def __init__(
        self,
        main_stack_name: str,
        lambda_client: Any = None,
        cloudformation_client: Any = None,
    ):
        if not main_stack_name:
            raise ValueError("main_stack_name is empty")
        self.main_stack_name = main_stack_name
        self._lambda = lambda_client
        self._cfn = cloudformation_client
        self._resolved: Dict[str, str] = {}
        self._exports: Optional[Dict[str, str]] = None

    @classmethod
    def shared(cls, main_stack_name: str, lambda_client: Any = None) -> "HostFunctions":
        """One resolver per host stack and Lambda client, so a resolution is reused."""
        key = (main_stack_name, id(lambda_client))
        found = _SHARED.get(key)
        if found is None or found._lambda is not lambda_client:
            found = cls(main_stack_name, lambda_client=lambda_client)
            _SHARED[key] = found
        return found

    @property
    def lambda_client(self) -> Any:
        if self._lambda is None:
            self._lambda = boto3.client("lambda")
        return self._lambda

    @property
    def cloudformation_client(self) -> Any:
        if self._cfn is None:
            self._cfn = boto3.client("cloudformation")
        return self._cfn

    def _export_value(self, name: str) -> Optional[str]:
        if self._exports is None:
            exports: Dict[str, str] = {}
            paginator = self.cloudformation_client.get_paginator("list_exports")
            for page in paginator.paginate():
                for export in page.get("Exports") or []:
                    exports[str(export.get("Name"))] = str(export.get("Value"))
            self._exports = exports
        return self._exports.get(name)

    def _from_export(self, function: str) -> str:
        name = export_name(self.main_stack_name, function)
        value = self._export_value(name)
        if not value:
            raise HostFunctionMissing(
                f"the host stack {self.main_stack_name} has no "
                f"{fixed_name(self.main_stack_name, function)} function and no "
                f"{name} export; is the feature platform enabled on it, and does it "
                "have a configuration table (registerFeatureHooks and "
                "applyFeatureConfigPreset need one)?"
            )
        LOG.info("host function %s resolved from the export %s", function, name)
        return value

    def resolve(self, function: str) -> str:
        """The name or ARN to invoke: the fixed name until it is known to be missing."""
        return self._resolved.get(function) or fixed_name(
            self.main_stack_name, function
        )

    def _call(self, target: str, body: bytes) -> Dict[str, Any]:
        return self.lambda_client.invoke(
            FunctionName=target, InvocationType="RequestResponse", Payload=body
        )

    def invoke(self, function: str, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Invoke ``function`` synchronously; the raw ``Invoke`` response.

        A cached answer is dropped when it stops existing, which is what the host's
        upgrade does to an older host's function after an extension resolved it from
        the export: the fixed name is tried again, then the export.
        """
        body = json.dumps(payload).encode("utf-8")
        fixed = fixed_name(self.main_stack_name, function)
        cached = self._resolved.get(function)
        if cached and cached != fixed:
            try:
                return self._call(cached, body)
            except ClientError as error:
                # Gone, or refused: the grant on an older host's names is conditioned
                # on tags, which a deleted function no longer has. Either way the
                # fixed name and the export are tried again, and a real refusal
                # surfaces from those.
                if _code(error) not in _STALE_CODES:
                    raise
                LOG.info(
                    "%s is no longer reachable; resolving %s again", cached, function
                )
                self._resolved.pop(function, None)
                self._exports = None
        try:
            response = self._call(fixed, body)
        except ClientError as error:
            if _code(error) != "ResourceNotFoundException":
                raise
            LOG.info("%s does not exist; the host predates the fixed names", fixed)
            self._resolved[function] = self._from_export(function)
            return self._call(self._resolved[function], body)
        self._resolved[function] = fixed
        return response

    def invoke_resolver(
        self,
        function: str,
        field_name: str,
        arguments: Dict[str, Any],
        identity: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Invoke a host resolver with the resolver event shape it parses.

        ``{info: {fieldName}, arguments, identity}``; raises on a function error,
        and returns the decoded result.
        """
        payload = {
            "info": {"fieldName": field_name},
            "arguments": arguments,
            "identity": identity
            or {"username": "feature-install", "groups": ["Admin"]},
        }
        response = self.invoke(function, payload)
        raw = response["Payload"].read().decode("utf-8")
        if response.get("FunctionError"):
            raise RuntimeError(f"{field_name} resolver failed: {raw}")
        return json.loads(raw) if raw else {}
