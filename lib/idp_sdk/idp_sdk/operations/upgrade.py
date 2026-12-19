# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""In-place upgrade checks: ``client.upgrade``.

``client.upgrade.check`` runs the pre-flight of :mod:`idp_sdk._core.upgrade` against a
deployed stack and the template about to be deployed, and returns the plan: what the
update will do to the previous release's functions, and every reason it would be
refused. ``client.stack.deploy`` does not call it; ``idp-cli deploy`` does, before it
updates an existing stack. ``client.upgrade.restore_shims`` removes the upgrade shim
from functions a failed rollback left it on. See ``docs/deployment.md`` (Updating an
Existing Stack).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

import boto3
from botocore.config import Config

#: The pre-flight reads one tag set per function of the stack, in parallel, and
#: Lambda throttles ListTags well below that rate (measured on a stack of 129
#: functions with botocore's default retries); adaptive retries wait it out.
_RETRIES = Config(retries={"max_attempts": 10, "mode": "adaptive"})


class UpgradeOperation:
    """Pre-flight and recovery for an in-place upgrade."""

    def __init__(self, client):
        self._client = client

    def _clients(self):
        region = self._client._region
        return (
            boto3.client("cloudformation", region_name=region, config=_RETRIES),
            boto3.client("lambda", region_name=region, config=_RETRIES),
            boto3.client("s3", region_name=region, config=_RETRIES),
        )

    def check(
        self,
        stack_name: Optional[str] = None,
        template_path: Optional[str] = None,
        template_url: Optional[str] = None,
    ):
        """The upgrade plan for ``stack_name`` and the given template.

        Without a template only the stack-side checks run (its state, its release,
        any function still carrying the shim). Returns an
        :class:`idp_sdk._core.upgrade.UpgradePlan`; ``plan.ok`` is False when the
        update would be refused, and ``plan.lines()`` explains each finding.
        """
        from idp_sdk._core import upgrade

        name = self._client._require_stack(stack_name)
        cfn, lam, s3 = self._clients()
        ddb = boto3.client(
            "dynamodb", region_name=self._client._region, config=_RETRIES
        )
        facts = None
        notes: List[str] = []
        text = upgrade.read_template(s3, template_path, template_url)
        if text is not None:
            facts = upgrade.template_facts(text, name)
            notes = upgrade.add_nested_tables(
                facts, lambda url: upgrade.read_template(s3, None, url) or ""
            )
        plan = upgrade.check(cfn, lam, name, facts, ddb=ddb)
        plan.notes.extend(notes)
        return plan

    def shimmed_functions(self, stack_name: Optional[str] = None) -> List[Any]:
        """The functions of the stack's tree that carry the upgrade shim now."""
        from idp_sdk._core import upgrade

        name = self._client._require_stack(stack_name)
        cfn, lam, _ = self._clients()
        return upgrade.shimmed_functions(cfn, lam, name)

    def restore_shims(self, stack_name: Optional[str] = None) -> List[Dict[str, Any]]:
        """Remove the upgrade shim from every function of the tree that carries it."""
        from idp_sdk._core import upgrade

        name = self._client._require_stack(stack_name)
        cfn, lam, _ = self._clients()
        return upgrade.restore_shims(cfn, lam, name)
