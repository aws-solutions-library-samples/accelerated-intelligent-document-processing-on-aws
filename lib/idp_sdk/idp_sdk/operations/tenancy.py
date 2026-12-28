# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Tenant isolation operations: declarations, access policies, audit and live check.

The declarations and every rule applied to them live in
``idp_common.config.tenants``; this namespace only reaches a stack's tables and
calls those functions, so the CLI, the API and the SDK refuse exactly the same
things.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Mapping, Optional, Sequence

from idp_sdk.exceptions import (
    IDPConfigurationError,
    IDPResourceNotFoundError,
    IDPStackError,
    IDPValidationError,
)
from idp_sdk.models.tenancy import (
    TenantAccessPoint,
    TenantApplyResult,
    TenantAuditFinding,
    TenantAuditResult,
    TenantInfo,
    TenantListResult,
    TenantPlanAction,
    TenantPlanItem,
    TenantPolicyDeployResult,
    TenantPolicyResult,
    TenantUserGrant,
    TenantVerifyResult,
)

logger = logging.getLogger(__name__)

# CloudFormation's limit on an inline TemplateBody.
TEMPLATE_BODY_LIMIT = 51_200
_ACCESS_POINT_OUTPUT = re.compile(r"^Tenant (\S+) (upload|read) access point( alias)?$")


def access_points_from_outputs(
    outputs: Sequence[Mapping[str, Any]],
) -> List[TenantAccessPoint]:
    """The per-tenant access points an access point stack's outputs describe.

    Matched on the descriptions ``generate_policies`` writes, so an output the
    template does not produce is ignored rather than misread.
    """
    found: Dict[tuple, Dict[str, str]] = {}
    for output in outputs:
        match = _ACCESS_POINT_OUTPUT.match(str(output.get("Description") or ""))
        if not match:
            continue
        tenant, direction, alias = match.groups()
        entry = found.setdefault((tenant, direction), {})
        entry["alias" if alias else "arn"] = str(output.get("OutputValue") or "")
    return [
        TenantAccessPoint(
            tenant_id=tenant, direction=direction, arn=v["arn"], alias=v.get("alias")
        )
        for (tenant, direction), v in sorted(found.items())
        if v.get("arn")
    ]


ISOLATION_PARAMETER = "TenantIsolationMode"
UNKNOWN_MODE = "Unknown"
# Bounded sample of the tracking table for the document check. The audit is a
# spot check, not a census, and a full scan of a busy table is the wrong cost for a
# command an operator runs interactively.
DEFAULT_DOCUMENT_SAMPLE = 500


def _to_info(entry: Mapping[str, Any]) -> TenantInfo:
    return TenantInfo(
        tenant_id=entry["tenantId"],
        prefixes=list(entry.get("prefixes") or []),
        profile_pattern=entry.get("profilePattern") or "",
        granted_by=list(entry.get("grantedBy") or []),
        description=entry.get("description"),
        created_at=entry.get("createdAt"),
        created_by=entry.get("createdBy"),
        updated_at=entry.get("updatedAt"),
        updated_by=entry.get("updatedBy"),
    )


def _comparable(entry: Mapping[str, Any]) -> tuple:
    return (
        tuple(sorted(entry.get("prefixes") or [])),
        entry.get("profilePattern") or "",
        tuple(sorted(entry.get("grantedBy") or [])),
        entry.get("description") or None,
    )


def _normalize_policy(value: Any) -> Any:
    """A policy document with order and single-element-list differences removed.

    S3 hands a stored policy back with its own spelling — a one-member principal
    list as a string, statements in any order — so a byte comparison would report
    drift on every access point.
    """
    if isinstance(value, dict):
        return {k: _normalize_policy(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        items = [_normalize_policy(v) for v in value]
        if len(items) == 1:
            return items[0]
        return sorted(items, key=lambda v: repr(v))
    return value


class TenancyOperation:
    """Tenant isolation: ``client.tenancy``."""

    def __init__(self, client):
        self._client = client

    # ----- plumbing --------------------------------------------------------

    def _boto(self, service: str):
        import boto3

        return boto3.client(service, region_name=self._client._region)

    def _resources(self, stack_name: str, logical_ids) -> Dict[str, str]:
        """From the host's Parameter Store contract when it publishes all of them,
        otherwise from the stack's resources (``stack_info.stack_resources``)."""
        from idp_sdk._core.stack_info import stack_resources

        return stack_resources(
            stack_name,
            self._client._region,
            logical_ids,
            cfn=self._boto("cloudformation"),
            ssm=self._boto("ssm"),
        )

    def _table(self, name: str):
        import boto3

        return boto3.resource("dynamodb", region_name=self._client._region).Table(name)

    def _config_table(self, stack_name: str):
        table = self._resources(stack_name, {"ConfigurationTable"}).get(
            "ConfigurationTable"
        )
        if not table:
            raise IDPResourceNotFoundError(
                f"ConfigurationTable not found in stack '{stack_name}'"
            )
        return self._table(table)

    def _stores(self, stack_name: str):
        from idp_common.config.prefix_mappings import PrefixMappingStore
        from idp_common.config.tenants import TenantStore

        table = self._config_table(stack_name)
        return TenantStore(table), PrefixMappingStore(table)

    def _stored_scopes(self, stack_name: str):
        """Every stored user scope on the stack, for the tenant-save check.

        Refuses rather than skips when the stack has no UsersTable: the check
        exists so that a tenant set cannot leave a user reaching two tenants, and a
        save that could not look is not one that passed.
        """
        from idp_common.config.tenants import stored_scopes

        users = self._resources(stack_name, {"UsersTable"}).get("UsersTable")
        if not users:
            raise IDPResourceNotFoundError(
                f"UsersTable not found in stack '{stack_name}', so existing user "
                f"scopes cannot be checked against the tenant set"
            )
        return stored_scopes(self._table(users))

    def _parameter(self, stack_name: str, key: str) -> Optional[str]:
        """From the host's Parameter Store contract when it publishes the
        parameter, otherwise from the stack (``stack_info.stack_parameter``)."""
        from idp_sdk._core.stack_info import stack_parameter

        return stack_parameter(
            stack_name,
            self._client._region,
            key,
            cfn=self._boto("cloudformation"),
            ssm=self._boto("ssm"),
        )

    def grant_source(self, stack_name: Optional[str] = None) -> str:
        """The stack's ``TenantGrantSource``: ``Manual``, ``IdpClaim`` or ``Api``.

        ``Manual`` for a stack that predates the parameter, which behaves that way.
        """
        name = self._client._require_stack(stack_name)
        return self._parameter(name, "TenantGrantSource") or "Manual"

    def set_user_tenant(
        self,
        email: str,
        tenant_id: Optional[str],
        *,
        stack_name: Optional[str] = None,
    ) -> TenantUserGrant:
        """Grant one user one tenant, or no tenant (``tenant_id=None``).

        For an entitlement system (SailPoint, a provisioning script) pushing grants
        with IAM credentials. Allowed only when the stack's ``TenantGrantSource``
        is ``Api``. Writes through the same code as the API's ``setUserTenant``:
        the user's scope becomes exactly the tenant's profile pattern, or the
        scope no profile matches. The user must already exist; an Admin is refused
        because the role is cross-tenant by design.
        """
        from idp_common.config.tenants import GRANT_NONE, GRANT_TENANT
        from idp_common.user_scope import SCOPE_SOURCE_API, apply_tenant_grant

        name = self._client._require_stack(stack_name)
        source = self.grant_source(name)
        if source != "Api":
            raise IDPValidationError(
                f"set_user_tenant is available only when TenantGrantSource is Api; "
                f"stack {name!r} uses {source}."
            )
        tenants, _ = self._stores(name)
        declared = tenants.list()
        if tenant_id:
            tenant = next((t for t in declared if t["tenantId"] == tenant_id), None)
            if tenant is None:
                raise IDPValidationError(f"Tenant {tenant_id!r} is not declared.")
            resolution = {"outcome": GRANT_TENANT, "tenant": tenant, "reason": None}
        else:
            resolution = {"outcome": GRANT_NONE, "tenant": None, "reason": None}
        found = self._resources(name, {"UsersTable"})
        if not found.get("UsersTable"):
            raise IDPResourceNotFoundError(f"UsersTable not found in stack '{name}'")
        outcome = apply_tenant_grant(
            self._table(found["UsersTable"]),
            email=email,
            resolution=resolution,
            source=SCOPE_SOURCE_API,
            create_missing=False,
        )
        if outcome["action"] == "missing":
            raise IDPResourceNotFoundError(f"No user with email {email!r}.")
        if outcome["action"] == "admin-unchanged":
            raise IDPValidationError(
                "Admin users are cross-tenant by design and are not granted a tenant."
            )
        return TenantUserGrant(
            email=email,
            user_id=outcome["userId"],
            tenant_id=outcome["tenant"],
            allowed_config_versions=list(outcome["allowedConfigVersions"] or []),
        )

    def isolation_mode(self, stack_name: Optional[str] = None) -> str:
        """The stack's ``TenantIsolationMode`` parameter, or ``Unknown``."""
        name = self._client._require_stack(stack_name)
        return self._parameter(name, ISOLATION_PARAMETER) or UNKNOWN_MODE

    def verify_email_domain(
        self, stack_name: Optional[str] = None, email_domain: Optional[str] = None
    ) -> str:
        """The domain ``verify`` creates its throwaway users in.

        ``email_domain`` if given; else the first domain in the stack's
        ``AllowedSignUpEmailDomain`` (the API refuses to create a user outside it);
        else ``example.com``.
        """
        if email_domain:
            return email_domain.strip().lstrip("@")
        name = self._client._require_stack(stack_name)
        allowed = [
            d.strip().lstrip("@").lower()
            for d in (self._parameter(name, "AllowedSignUpEmailDomain") or "").split(
                ","
            )
            if d.strip()
        ]
        return allowed[0] if allowed else "example.com"

    # ----- declarations ------------------------------------------------------

    def list(self, stack_name: Optional[str] = None) -> TenantListResult:
        name = self._client._require_stack(stack_name)
        tenants, _ = self._stores(name)
        entries = tenants.list()
        return TenantListResult(
            tenants=[_to_info(e) for e in entries],
            count=len(entries),
            isolation_mode=self.isolation_mode(name),
            grant_source=self.grant_source(name),
        )

    def put(
        self,
        tenant_id: str,
        prefixes: Sequence[str],
        profile_pattern: str,
        *,
        description: Optional[str] = None,
        granted_by: Optional[Sequence[str]] = None,
        stack_name: Optional[str] = None,
        actor: Optional[str] = None,
    ) -> TenantInfo:
        """Create or replace one declaration.

        ``granted_by`` lists the claim or entitlement values that grant this tenant
        when the stack's ``TenantGrantSource`` is ``IdpClaim`` or ``Api`` -- for
        example an Entra app-role value such as ``tenant.acme``.

        Refused (``IDPValidationError``) when the declaration is malformed, overlaps
        another tenant, would put an existing prefix mapping across a tenant
        boundary, or would leave an existing user scope reaching more than one
        tenant — the same checks the API's ``putTenant`` applies.
        """
        from idp_common.config.tenants import (
            TenantConflict,
            mappings_rejection_reason,
            stored_scopes_rejection_reason,
        )

        name = self._client._require_stack(stack_name)
        tenants, mappings = self._stores(name)
        existing_mappings = mappings.list()
        scopes = self._stored_scopes(name)
        try:
            stored = tenants.put(
                tenant_id,
                list(prefixes),
                profile_pattern,
                description=description,
                granted_by=list(granted_by or []),
                actor=actor or "idp-cli",
                validate_against=lambda t: (
                    mappings_rejection_reason(existing_mappings, t)
                    or stored_scopes_rejection_reason(scopes, t)
                ),
            )
        except ValueError as e:
            raise IDPValidationError(str(e)) from e
        except TenantConflict as e:
            raise IDPValidationError(str(e)) from e
        return _to_info(stored)

    def delete(self, tenant_id: str, stack_name: Optional[str] = None) -> bool:
        """Remove one declaration. Returns whether it existed."""
        name = self._client._require_stack(stack_name)
        tenants, _ = self._stores(name)
        return tenants.delete(tenant_id)

    def apply(
        self,
        declarations: Sequence[Mapping[str, Any]],
        *,
        prune: bool = False,
        dry_run: bool = True,
        stack_name: Optional[str] = None,
        actor: Optional[str] = None,
    ) -> TenantApplyResult:
        """Make the stack's tenants match ``declarations``.

        The whole plan is validated before anything is written — against the
        declarations as a set, and against the stack's existing prefix mappings and
        stored user scopes — so
        a file with one bad entry writes nothing. ``dry_run`` (the default) returns
        the plan without writing.
        """
        from idp_common.config.tenants import (
            mappings_rejection_reason,
            normalize_tenant,
            sort_tenants,
            stored_scopes_rejection_reason,
            tenant_rejection_reason,
        )

        name = self._client._require_stack(stack_name)
        store, mapping_store = self._stores(name)
        current = {t["tenantId"]: t for t in store.list()}
        wanted: Dict[str, Dict[str, Any]] = {}
        for raw in declarations:
            entry = normalize_tenant(
                {
                    "tenantId": raw.get("tenantId") or raw.get("tenant_id"),
                    "prefixes": raw.get("prefixes"),
                    "profilePattern": raw.get("profilePattern")
                    or raw.get("profile_pattern"),
                    "grantedBy": raw.get("grantedBy") or raw.get("granted_by"),
                    "description": raw.get("description"),
                }
            )
            if entry["tenantId"] in wanted:
                raise IDPValidationError(
                    f"Tenant {entry['tenantId']!r} is declared twice."
                )
            wanted[entry["tenantId"]] = entry

        final = dict(current) if not prune else {}
        final.update(wanted)
        final_set = sort_tenants(list(final.values()))

        plan: List[TenantPlanItem] = []
        for tid in sorted(set(current) | set(wanted)):
            before = current.get(tid)
            after = wanted.get(tid)
            if after is None:
                action = TenantPlanAction.DELETE if prune else TenantPlanAction.KEEP
            elif before is None:
                action = TenantPlanAction.CREATE
            elif _comparable(before) == _comparable(after):
                action = TenantPlanAction.UNCHANGED
            else:
                action = TenantPlanAction.UPDATE
            error = None
            if after is not None:
                error = tenant_rejection_reason(
                    after, [t for t in final_set if t["tenantId"] != tid]
                )
            plan.append(
                TenantPlanItem(
                    tenant_id=tid,
                    action=action,
                    before=_to_info(before) if before else None,
                    after=_to_info(after) if after else None,
                    error=error,
                )
            )
        set_error = mappings_rejection_reason(
            mapping_store.list(), final_set
        ) or stored_scopes_rejection_reason(self._stored_scopes(name), final_set)
        if set_error:
            plan.append(
                TenantPlanItem(
                    tenant_id="*", action=TenantPlanAction.KEEP, error=set_error
                )
            )

        result = TenantApplyResult(plan=plan, applied=False)
        if dry_run or any(item.error for item in plan):
            return result
        # Deletions first, so a prefix moving from one tenant to another is not
        # refused as an overlap with the tenant it is leaving.
        for item in plan:
            if item.action == TenantPlanAction.DELETE:
                store.delete(item.tenant_id)
        # Then the writes, in passes: a prefix moving between two tenants that are
        # both being updated is an overlap until the tenant losing it has been
        # written, whichever order they are visited in. The whole plan was
        # validated as a set above, so each pass must make progress; a pass that
        # makes none means the stack changed underneath this command.
        pending = [
            item.after
            for item in plan
            if item.action in (TenantPlanAction.CREATE, TenantPlanAction.UPDATE)
            and item.after
        ]
        while pending:
            failed: List[TenantInfo] = []
            last_error: Optional[IDPValidationError] = None
            for after in pending:
                try:
                    self.put(
                        after.tenant_id,
                        after.prefixes,
                        after.profile_pattern,
                        description=after.description,
                        granted_by=after.granted_by,
                        stack_name=name,
                        actor=actor,
                    )
                except IDPValidationError as e:
                    failed.append(after)
                    last_error = e
            if len(failed) == len(pending):
                raise IDPValidationError(
                    f"Applied part of the plan, then {len(failed)} tenant(s) could not "
                    f"be written: {last_error}. Re-run to see the remaining plan."
                )
            pending = failed
        result.applied = True
        return result

    # ----- access policies -----------------------------------------------------

    def _buckets(self, stack_name: str) -> Dict[str, str]:
        found = self._resources(stack_name, {"InputBucket", "OutputBucket"})
        if not found.get("InputBucket") or not found.get("OutputBucket"):
            raise IDPResourceNotFoundError(
                f"Input or Output bucket not found in stack '{stack_name}'"
            )
        return found

    def generate_policies(
        self, principals: Mapping[str, Any], stack_name: Optional[str] = None
    ) -> TenantPolicyResult:
        """A CloudFormation template of per-tenant S3 access points.

        ``principals`` maps tenant ID to ``{uploaders, consumers, kmsKeyArn}``.
        """
        import yaml

        from idp_sdk._core.tenancy_policies import (
            PrincipalsError,
            build_template,
            load_principals,
        )

        name = self._client._require_stack(stack_name)
        tenants, _ = self._stores(name)
        entries = tenants.list()
        if not entries:
            raise IDPConfigurationError(f"Stack '{name}' declares no tenants.")
        try:
            clean = load_principals(principals, [t["tenantId"] for t in entries])
        except PrincipalsError as e:
            raise IDPValidationError(str(e)) from e
        buckets = self._buckets(name)
        template, names, warnings = build_template(
            name, buckets["InputBucket"], buckets["OutputBucket"], entries, clean
        )
        warnings.append(
            "A role in this stack's account needs no S3 permission of its own: the "
            "access point policy is the grant. A role in another account needs an "
            "identity policy allowing s3:PutObject or s3:GetObject/s3:ListBucket on "
            "its own access point ARN. Every role needs kms:GenerateDataKey "
            "(uploaders) or kms:Decrypt (consumers) on the stack's "
            "CustomerManagedEncryptionKey, whose key policy must admit it. A "
            "principal granted access on the bucket itself, rather than through an "
            "access point, is not confined by these access points."
        )
        mode = self.isolation_mode(name)
        if mode != "Strict":
            warnings.append(
                f"The stack runs with TenantIsolationMode={mode}: its bucket policies do "
                f"not delegate to access points, so these grant nothing until it is "
                f"redeployed with Strict."
            )
        return TenantPolicyResult(
            template=yaml.safe_dump(template, sort_keys=False, width=100),
            access_points=names,
            warnings=warnings,
        )

    def deploy_policies(
        self,
        principals: Mapping[str, Any],
        stack_name: Optional[str] = None,
        *,
        access_point_stack: Optional[str] = None,
    ) -> TenantPolicyDeployResult:
        """Generate the per-tenant access point template and deploy it.

        Creates the access point stack, or updates it when it exists, and waits for
        it to finish. The access points are their own stack, never part of the IDP
        stack, so they can be reviewed, redeployed and removed independently.
        ``access_point_stack`` defaults to ``<stack>-tenant-access-points``.
        """
        from botocore.exceptions import ClientError, WaiterError

        name = self._client._require_stack(stack_name)
        generated = self.generate_policies(principals, stack_name=name)
        body = generated.template
        if len(body.encode("utf-8")) > TEMPLATE_BODY_LIMIT:
            raise IDPValidationError(
                f"The generated template is {len(body.encode('utf-8'))} bytes, over "
                f"CloudFormation's {TEMPLATE_BODY_LIMIT}-byte inline limit. Write it "
                f"with generate-policies --output, upload it to S3 and deploy it from "
                f"there."
            )
        target = access_point_stack or f"{name}-tenant-access-points"
        cfn = self._boto("cloudformation")
        # The stack is deployed with no parameters, which is right only while the
        # generated template declares none; validate_template is the runtime check.
        try:
            declared = cfn.validate_template(TemplateBody=body).get("Parameters") or []
        except ClientError as e:
            raise IDPValidationError(f"The generated template is invalid: {e}") from e
        if declared:
            raise IDPValidationError(
                "The generated template declares parameters "
                f"{[p.get('ParameterKey') for p in declared]}, but it is deployed "
                "with none."
            )
        try:
            cfn.describe_stacks(StackName=target)
            exists = True
        except ClientError as e:
            if "does not exist" not in str(e):
                raise IDPStackError(f"Could not read stack '{target}': {e}") from e
            exists = False

        try:
            if exists:
                cfn.update_stack(StackName=target, TemplateBody=body)
                operation, waiter = "updated", "stack_update_complete"
            else:
                cfn.create_stack(
                    StackName=target,
                    TemplateBody=body,
                    Tags=[{"Key": "idp:tenant-access-points-for", "Value": name}],
                )
                operation, waiter = "created", "stack_create_complete"
        except ClientError as e:
            if exists and "No updates are to be performed" in str(e):
                operation, waiter = "unchanged", None
            else:
                raise IDPStackError(f"Could not deploy stack '{target}': {e}") from e

        if waiter:
            try:
                cfn.get_waiter(waiter).wait(
                    StackName=target, WaiterConfig={"Delay": 10, "MaxAttempts": 90}
                )
            except WaiterError as e:
                raise IDPStackError(
                    f"Stack '{target}' did not finish: {self._stack_failure(cfn, target) or e}"
                ) from e

        outputs = cfn.describe_stacks(StackName=target)["Stacks"][0].get("Outputs", [])
        return TenantPolicyDeployResult(
            stack_name=target,
            operation=operation,
            access_points=access_points_from_outputs(outputs),
            warnings=generated.warnings,
        )

    @staticmethod
    def _stack_failure(cfn, stack: str) -> str:
        """The first failure CloudFormation recorded for ``stack``, or ``""``."""
        try:
            events = cfn.describe_stack_events(StackName=stack)["StackEvents"]
        except Exception:  # noqa: BLE001 - best effort, only enriches the error
            return ""
        for event in events:
            if event.get("ResourceStatus", "").endswith("FAILED"):
                return (
                    f"{event.get('LogicalResourceId')}: "
                    f"{event.get('ResourceStatusReason', event['ResourceStatus'])}"
                )
        return ""

    # ----- audit ---------------------------------------------------------------

    def audit(
        self,
        stack_name: Optional[str] = None,
        *,
        principals: Optional[Mapping[str, Any]] = None,
        document_sample: int = DEFAULT_DOCUMENT_SAMPLE,
    ) -> TenantAuditResult:
        """Read-only report of what weakens tenant isolation on a stack."""
        from idp_common.config.tenants import (
            mapping_rejection_reason,
            scope_rejection_reason,
            tenant_for_key,
            tenant_for_profile,
        )
        from idp_sdk._core.tenancy_policies import uncovered_tenant_prefixes

        name = self._client._require_stack(stack_name)
        tenant_store, mapping_store = self._stores(name)
        tenants = tenant_store.list()
        mappings = mapping_store.list()
        mode = self.isolation_mode(name)
        result = TenantAuditResult(isolation_mode=mode, tenant_count=len(tenants))
        add = result.findings.append

        if mode != "Strict":
            add(
                TenantAuditFinding(
                    kind="isolation-mode",
                    subject=name,
                    detail=(
                        f"TenantIsolationMode is {mode}: unscoped non-admin users see "
                        f"every document, and ingest does not refuse documents that "
                        f"cross a tenant boundary."
                    ),
                )
            )
        if not tenants:
            result.notes.append(
                "No tenants are declared; the boundary checks have nothing to compare."
            )
            return result

        for m in mappings:
            reason = mapping_rejection_reason(m["prefix"], m["configProfile"], tenants)
            if reason:
                add(
                    TenantAuditFinding(
                        kind="crossing-mapping", subject=m["prefix"], detail=reason
                    )
                )
        for tid, prefix, governing in uncovered_tenant_prefixes(mappings, tenants):
            add(
                TenantAuditFinding(
                    kind="uncovered-prefix",
                    subject=prefix,
                    detail=(
                        f"Tenant {tid!r} has no mapping of its own at {prefix!r}; "
                        + (
                            f"ancestor mapping {governing!r} governs documents there."
                            if governing
                            else "documents there process under the active profile."
                        )
                    ),
                )
            )

        self._audit_users(name, tenants, result, scope_rejection_reason)
        self._audit_documents(
            name, tenants, result, tenant_for_key, tenant_for_profile, document_sample
        )
        if principals is not None:
            self._audit_access_points(name, tenants, principals, result)
        return result

    def _audit_users(self, stack_name, tenants, result, scope_rejection_reason) -> None:
        from idp_common.user_scope import NO_TENANT_GRANTED

        external = self.grant_source(stack_name) in ("IdpClaim", "Api")
        patterns = {t["profilePattern"] for t in tenants}
        found = self._resources(stack_name, {"UsersTable", "UserPool"})
        if not found.get("UsersTable"):
            result.notes.append("No UsersTable on this stack; users were not examined.")
            return
        admins: set = set()
        if found.get("UserPool"):
            paginator = self._boto("cognito-idp").get_paginator("list_users_in_group")
            for page in paginator.paginate(
                UserPoolId=found["UserPool"], GroupName="Admin"
            ):
                for user in page.get("Users", []):
                    for attr in user.get("Attributes", []):
                        if attr.get("Name") == "email":
                            admins.add(attr.get("Value", "").lower())
        else:
            result.notes.append(
                "No user pool found; Admin membership taken from UsersTable persona only."
            )
        table = self._table(found["UsersTable"])
        kwargs: Dict[str, Any] = {
            "ProjectionExpression": "PK, email, persona, allowedConfigVersions",
        }
        admin_rows = 0
        while True:
            page = table.scan(**kwargs)
            for row in page.get("Items", []):
                # The host keys a user's row `PK = USER#<id>` and stores `userId`
                # unprefixed; `SUB#` pointer items carry no scope of their own.
                if not str(row.get("PK", "")).startswith("USER#"):
                    continue
                email = str(row.get("email") or "")
                if row.get("persona") == "Admin" or email.lower() in admins:
                    # Cross-tenant by design, so not a finding; counted below so
                    # the report says how many such accounts exist.
                    admin_rows += 1
                    continue
                scope = row.get("allowedConfigVersions")
                if not scope:
                    result.findings.append(
                        TenantAuditFinding(
                            kind="unscoped-user",
                            subject=email,
                            detail=(
                                f"{row.get('persona')} with no configuration scope: "
                                + (
                                    "sees no documents until a tenant is granted."
                                    if external
                                    else "sees every tenant's documents unless the "
                                    "stack is Strict."
                                )
                            ),
                        )
                    )
                    continue
                if list(scope) == [NO_TENANT_GRANTED]:
                    result.findings.append(
                        TenantAuditFinding(
                            kind="no-tenant-granted",
                            subject=email,
                            detail=(
                                f"{row.get('persona')} granted no tenant (none, or "
                                f"more than one, at the last grant): sees no documents."
                            ),
                        )
                    )
                    continue
                if external and not (len(scope) == 1 and scope[0] in patterns):
                    result.findings.append(
                        TenantAuditFinding(
                            kind="non-tenant-scope",
                            subject=email,
                            detail=(
                                f"Scope {list(scope)!r} is not one tenant's pattern, "
                                f"although tenants are granted externally; it was set "
                                f"before the grant source changed, and is replaced at "
                                f"the user's next grant."
                            ),
                        )
                    )
                    continue
                reason = scope_rejection_reason(scope, tenants)
                if reason:
                    result.findings.append(
                        TenantAuditFinding(
                            kind="cross-tenant-scope", subject=email, detail=reason
                        )
                    )
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        if admin_rows:
            result.notes.append(
                f"{admin_rows} Admin user(s) are cross-tenant by design and are not "
                f"checked here; a stored Admin scope is applied only to that Admin's "
                f"web uploads."
            )

    def _audit_documents(
        self, stack_name, tenants, result, tenant_for_key, tenant_for_profile, sample
    ) -> None:
        from boto3.dynamodb.conditions import Attr

        found = self._resources(stack_name, {"TrackingTable"})
        if not found.get("TrackingTable"):
            result.notes.append("No TrackingTable found; documents were not examined.")
            return
        table = self._table(found["TrackingTable"])
        kwargs: Dict[str, Any] = {
            # The document row itself (SK "none"). The same PK also holds one
            # history row per processing run, which repeats the profile, and a
            # deleted document leaves a row with no status; neither is a document.
            "FilterExpression": Attr("PK").begins_with("doc#") & Attr("SK").eq("none"),
            "ProjectionExpression": "PK, ConfigVersion, ObjectStatus, ConfigAssignmentError",
        }
        examined = 0
        while examined < sample:
            # filtered-scan-ok: a deliberately bounded spot check of `sample` documents, paginated on LastEvaluatedKey
            page = table.scan(**kwargs)
            for item in page.get("Items", []):
                if not item.get("ObjectStatus") or item.get("ConfigAssignmentError"):
                    # No status: not a live document. A refusal at ingest is the
                    # boundary working, and was never processed under any profile.
                    continue
                examined += 1
                key = str(item["PK"])[len("doc#") :]
                profile = item.get("ConfigVersion")
                kt = tenant_for_key(key, tenants)
                pt = tenant_for_profile(profile, tenants)
                if (kt or {}).get("tenantId") != (pt or {}).get("tenantId"):
                    result.findings.append(
                        TenantAuditFinding(
                            kind="cross-tenant-document",
                            subject=key,
                            detail=(
                                f"Key belongs to {(kt or {}).get('tenantId') or 'no tenant'} "
                                f"but was processed under {profile!r}, which belongs to "
                                f"{(pt or {}).get('tenantId') or 'no tenant'}."
                            ),
                        )
                    )
            if "LastEvaluatedKey" not in page:
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        result.notes.append(
            f"Examined {examined} tracked documents (sample bound {sample})."
        )

    def _audit_access_points(self, stack_name, tenants, principals, result) -> None:
        import json

        from idp_sdk._core.tenancy_policies import (
            PrincipalsError,
            access_point_policy,
            literal_arn,
            load_principals,
            planned_access_points,
        )

        try:
            clean = load_principals(principals, [t["tenantId"] for t in tenants])
        except PrincipalsError as e:
            raise IDPValidationError(str(e)) from e
        identity = self._boto("sts").get_caller_identity()
        account = identity["Account"]
        partition = identity["Arn"].split(":")[1]
        region = self._client._region or self._boto("s3control").meta.region_name
        s3control = self._boto("s3control")
        planned, _ = planned_access_points(stack_name, tenants, clean)
        for ap in planned:
            expected = access_point_policy(
                ap["name"],
                ap["prefixes"],
                ap["principals"],
                ap["direction"],
                literal_arn(ap["name"], partition, region, account),
                ap["kmsKeyArn"],
            )
            try:
                live = json.loads(
                    s3control.get_access_point_policy(
                        AccountId=account, Name=ap["name"]
                    )["Policy"]
                )
            except Exception as e:  # noqa: BLE001 - absent and unreadable are both findings
                code = (
                    getattr(e, "response", {})
                    .get("Error", {})
                    .get("Code", type(e).__name__)
                )
                result.findings.append(
                    TenantAuditFinding(
                        kind="access-point-missing",
                        subject=ap["name"],
                        detail=f"Could not read the access point policy ({code}).",
                    )
                )
                continue
            if _normalize_policy(live) != _normalize_policy(expected):
                result.findings.append(
                    TenantAuditFinding(
                        kind="access-point-drift",
                        subject=ap["name"],
                        detail=(
                            f"Tenant {ap['tenantId']!r} {ap['direction']} policy differs "
                            f"from what generate-policies produces for the current "
                            f"declarations and principals."
                        ),
                    )
                )

    # ----- live check ----------------------------------------------------------

    def verify(
        self,
        document: bytes,
        document_name: str = "tenancy-verify.pdf",
        *,
        stack_name: Optional[str] = None,
        tenant_ids: Optional[Sequence[str]] = None,
        timeout_seconds: int = 240,
        email_domain: Optional[str] = None,
    ) -> TenantVerifyResult:
        """Live cross-tenant check. Creates and removes throwaway users and documents.

        ``email_domain`` is the domain of the throwaway users' addresses. When
        omitted it is the first domain in the stack's ``AllowedSignUpEmailDomain``
        parameter, because the API refuses to create a user outside it, or
        ``example.com`` when that parameter is empty.

        See ``idp_sdk._core.tenancy_verify`` for exactly what is asserted.
        """
        from idp_sdk._core import ui_api
        from idp_sdk._core.tenancy_verify import run_verify

        name = self._client._require_stack(stack_name)
        tenant_store, mapping_store = self._stores(name)
        tenants = tenant_store.list()
        mappings = mapping_store.list()
        mode = self.isolation_mode(name)
        domain = self.verify_email_domain(name, email_domain)
        buckets = self._buckets(name)
        ctx = ui_api.resolve_ui_context(
            name, self._client._region, self._boto("cloudformation"), self._boto("ssm")
        )
        cognito = self._boto("cognito-idp")
        s3 = self._boto("s3")

        def make_admin(email: str, password: str) -> str:
            ui_api.create_cognito_user(cognito, ctx.user_pool, email, password, "Admin")
            return ui_api.id_token(cognito, ctx, email, password)

        def make_password(email: str, password: str) -> str:
            ui_api.set_password(cognito, ctx.user_pool, email, password)
            return ui_api.id_token(cognito, ctx, email, password)

        def delete_user(email: str) -> None:
            try:
                cognito.admin_delete_user(UserPoolId=ctx.user_pool, Username=email)
            except cognito.exceptions.UserNotFoundException:
                pass

        with ui_api.AdminAuthFlow(ctx, cognito):
            return run_verify(
                isolation_mode=mode,
                tenants=tenants,
                mappings=mappings,
                document=document,
                document_name=document_name,
                input_bucket=buckets["InputBucket"],
                api=lambda field, args, token: ui_api.call(
                    ctx.api_base, field, args, token
                ),
                make_admin=make_admin,
                make_password=make_password,
                delete_cognito_user=delete_user,
                s3=s3,
                tenant_ids=tenant_ids,
                timeout_seconds=timeout_seconds,
                email_domain=domain,
            )
