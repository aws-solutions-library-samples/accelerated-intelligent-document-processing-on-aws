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

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Dict, List, Optional

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

#: The pre-flight reads one tag set per function of the stack, in parallel, and
#: Lambda throttles ListTags well below that rate (measured on a stack of 129
#: functions with botocore's default retries); adaptive retries wait it out.
_RETRIES = Config(retries={"max_attempts": 10, "mode": "adaptive"})

logger = logging.getLogger(__name__)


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

    # --- host values ----------------------------------------------------------------

    def _host_value_clients(self):
        region = self._client._region
        return (
            boto3.client("cloudformation", region_name=region, config=_RETRIES),
            boto3.client("ssm", region_name=region, config=_RETRIES),
            boto3.client("dynamodb", region_name=region, config=_RETRIES),
            boto3.client("s3", region_name=region, config=_RETRIES),
        )

    def _extensions(self, cfn, ssm, ddb, name: str):
        from idp_sdk._core import host_value_drift as drift

        region = self._client._region or cfn.meta.region_name
        self._cfn_clients = {region: cfn}
        rows = drift.registrations(ssm, ddb, name)
        return drift.load_extensions(self._cfn_for, rows, region)

    def _cfn_for(self, region: str):
        """A CloudFormation client in an extension stack's own Region, one each."""
        clients: Dict[str, Any] = self.__dict__.setdefault("_cfn_clients", {})
        if region not in clients:
            clients[region] = boto3.client(
                "cloudformation", region_name=region, config=_RETRIES
            )
        return clients[region]

    def _staging_bucket(self) -> str:
        from idp_sdk._core.stack import get_or_create_config_bucket

        region = self._client._region or boto3.session.Session().region_name
        return get_or_create_config_bucket(region)

    def _lazy_bucket(self):
        """The staging bucket, looked up (or created) the first time a template
        needs staging, and once only: a run that stages nothing needs no S3 access."""
        lock = threading.Lock()
        found: List[str] = []

        def bucket() -> str:
            with lock:
                if not found:
                    found.append(self._staging_bucket())
                return found[0]

        return bucket

    def host_values(
        self,
        stack_name: Optional[str] = None,
        template_path: Optional[str] = None,
        template_url: Optional[str] = None,
        parameters: Optional[Dict[str, str]] = None,
        rehearse: bool = True,
    ):
        """Which host values the update changes, and which installed extensions are
        left holding the old ones (:mod:`idp_sdk._core.host_value_drift`).

        Creates a change set of the update (``IncludeNestedStacks``) with the given
        ``parameters`` and every other parameter at its previous value, reads it, and
        deletes it. With ``rehearse``, each affected extension's re-apply is rehearsed
        with a change set of its own, which stages the extension's template in the
        ``idp-cli`` configuration bucket (creating the bucket if there is none) and
        deletes the staged copy again; no stack is changed. Returns a
        :class:`~idp_sdk._core.host_value_drift.HostValuePlan` whose ``before`` holds
        the values published now, for :meth:`reapply_extensions` after the update.
        A step that fails once ``before`` is taken leaves it in place and is reported
        in the plan, so the re-apply after the update still runs.
        """
        name = self._client._require_stack(stack_name)
        cfn, ssm, ddb, s3 = self._host_value_clients()
        plan, go_on = self._start(name, ssm, ddb)
        if not go_on:
            return plan
        try:
            return self._predict_from_change_set(
                plan,
                name,
                cfn,
                ssm,
                ddb,
                s3,
                template_path,
                template_url,
                parameters,
                rehearse,
            )
        except Exception as error:  # noqa: BLE001 - reported; the snapshot is kept
            return self._unfinished(plan, error)

    def _unfinished(self, plan, error: Exception):
        """A pre-flight that stopped after taking the snapshot: every value may
        change, nothing could be assessed, and the re-apply still compares values."""
        from idp_sdk._core import host_value_drift as drift

        plan.prediction.gaps.append(
            f"the pre-flight could not finish ({error}); which extensions this update "
            "affects is not known before it, and the re-apply after it compares the "
            "values before and after"
        )
        for value in plan.before or {}:
            plan.prediction.changes.setdefault(
                value,
                drift.ValueChange(
                    value, drift.MAY_CHANGE, "the pre-flight could not finish"
                ),
            )
        return plan

    def _predict_from_change_set(
        self,
        plan,
        name,
        cfn,
        ssm,
        ddb,
        s3,
        template_path,
        template_url,
        parameters,
        rehearse,
    ):
        from idp_sdk._core import host_value_drift as drift
        from idp_sdk._core import upgrade
        from idp_sdk._core.stack import StackDeployer

        # The template and parameters the update will submit.
        deployer = StackDeployer(region=self._client._region)
        if template_url:
            template = {"TemplateURL": template_url}
        else:
            text = upgrade.read_template(s3, template_path, None) or ""
            if len(text.encode("utf-8")) > drift.INLINE_TEMPLATE_LIMIT:
                template = {"TemplateURL": deployer._upload_template_to_s3(text, name)}
            else:
                template = {"TemplateBody": text}
        current = deployer._get_stack_parameters(name)
        declared = deployer._get_template_parameters(
            template_body=template.get("TemplateBody"),
            template_url=template.get("TemplateURL"),
        )
        params = drift.update_parameters(current, declared or None, parameters or {})
        try:
            change_set, stack_id, _ = drift.create_host_change_set(
                cfn, name, template, params
            )
        except (ClientError, BotoCoreError, RuntimeError) as error:
            plan.prediction.gaps.append(
                f"the change set of the update could not be created ({error}); every "
                "value is treated as one that may change"
            )
            for value in plan.before or {}:
                plan.prediction.changes[value] = drift.ValueChange(
                    value, drift.MAY_CHANGE, "the change set could not be read"
                )
            change_set = stack_id = None
        if change_set and stack_id:
            try:
                # The stack parameters this update gives a new value.
                changed = {
                    key: (drift.WILL_CHANGE, f"the stack parameter {key} changes")
                    for key, value in (parameters or {}).items()
                    if current.get(key) != value
                }
                drift.changes_from_change_set(
                    cfn,
                    change_set,
                    stack_id,
                    name,
                    incoming=changed,
                    _prediction=plan.prediction,
                )
            finally:
                drift.delete_change_set(cfn, change_set, stack_id)
        return self._assess(plan, cfn, ssm, ddb, s3, rehearse)

    def _assess(self, plan, cfn, ssm, ddb, s3, rehearse: bool):
        from idp_sdk._core import host_value_drift as drift

        extensions = self._extensions(cfn, ssm, ddb, plan.host)
        assessed = drift.assess(cfn, plan.host, plan.prediction, extensions)
        assessed.before = plan.before
        assessed.notes = plan.notes + assessed.notes
        if rehearse:
            ready = [
                a
                for a in assessed.affected
                if not a.problem and not a.extension.terraform
            ]
            if ready:
                bucket = self._lazy_bucket()
                pins = drift.versions(ssm, plan.host)
                staging_region = self._client._region or cfn.meta.region_name
                with ThreadPoolExecutor(min(4, len(ready))) as pool:
                    problems = list(
                        pool.map(
                            lambda a: drift.rehearse(
                                self._cfn_for(a.extension.region),
                                s3,
                                bucket,
                                staging_region,
                                a.extension,
                                pins,
                            ),
                            ready,
                        )
                    )
                for affected, problem in zip(ready, problems):
                    affected.problem = problem
        return assessed

    def _start(self, name: str, ssm, ddb):
        """The plan before any prediction: the values published now and whether
        there is anything to check. Returns ``(plan, go on)``."""
        from idp_sdk._core import host_value_drift as drift

        plan = drift.HostValuePlan(host=name)
        try:
            plan.before = drift.snapshot(ssm, name)
        except (ClientError, BotoCoreError) as error:
            plan.ran = False
            plan.notes.append(
                f"the host values of {name} cannot be read ({drift._error_text(error)}); "
                "the host-value pre-flight did not run"
            )
            return plan, False
        if not plan.before:
            plan.ran = False
            plan.notes.append(
                f"{name} publishes no host values (/idp/{name}/), so no extension "
                "reads them from Parameter Store"
            )
            return plan, False
        try:
            rows = drift.registrations(ssm, ddb, name)
        except (ClientError, BotoCoreError) as error:
            plan.ran = False
            plan.notes.append(
                f"the installed extensions of {name} cannot be listed "
                f"({drift._error_text(error)}); the host-value pre-flight did not run"
            )
            return plan, False
        if not rows:
            plan.notes.append(
                f"{name} has no installed extensions, so no host value is checked"
            )
            return plan, False
        return plan, True

    def lines_after_update(
        self, plan: Any, stack_name: Optional[str] = None, allow_stale: bool = False
    ) -> List[str]:
        """The pre-flight's report (``plan.lines()``) for printing after the update.

        The pre-flight read the host values before the update, and an update can
        create them (a Terraform host from before 0.7.0 publishes none until the
        apply that upgrades it). So when the pre-flight stopped because the host
        published none, the values are read again here and the note says what was
        true before the update and what is true after it, instead of repeating the
        earlier reading as current. A re-read that fails leaves a note that says
        only what was true before the update.
        """
        from idp_sdk._core import host_value_drift as drift

        lines = plan.lines(allow_stale=allow_stale)
        if plan.ran or plan.before != {}:
            return lines
        name = self._client._require_stack(stack_name)
        root = f"/idp/{name}/"
        try:
            _cfn, ssm, _ddb, _s3 = self._host_value_clients()
            now = drift.snapshot(ssm, name)
        except Exception as error:  # noqa: BLE001 - the update is done; say so
            note = (
                f"{name} published no host values ({root}) before this update, and "
                f"whether it publishes them now could not be read "
                f"({drift._error_text(error)})"
            )
        else:
            if now:
                note = (
                    f"{name} published no host values ({root}) before this update "
                    f"and publishes {len(now)} after it; no installed extension "
                    "was reading them from Parameter Store before the update"
                )
            else:
                note = (
                    f"{name} publishes no host values ({root}), before or after "
                    "this update, so no extension reads them from Parameter Store"
                )
        return [f"Note: {note}"] + [f"Note: {n}" for n in plan.notes[1:]]

    def host_values_from_terraform_plan(
        self,
        plan_json: Dict[str, Any],
        stack_name: Optional[str] = None,
        rehearse: bool = True,
    ):
        """The host-value pre-flight of a Terraform host update, from its saved plan
        (``terraform show -json``). See :meth:`host_values`."""
        from idp_sdk._core import host_value_drift as drift

        name = self._client._require_stack(stack_name)
        cfn, ssm, ddb, s3 = self._host_value_clients()
        plan, go_on = self._start(name, ssm, ddb)
        if not go_on:
            return plan
        try:
            plan.prediction = drift.changes_from_terraform_plan(plan_json, name)
            return self._assess(plan, cfn, ssm, ddb, s3, rehearse)
        except Exception as error:  # noqa: BLE001 - reported; the snapshot is kept
            return self._unfinished(plan, error)

    def reapply_extensions(
        self,
        stack_name: Optional[str] = None,
        plan: Any = None,
        extension_ids: Optional[List[str]] = None,
        host_value_source: Optional[str] = None,
        stale: bool = False,
        switch_to_ssm: bool = True,
    ) -> List[Any]:
        """Apply installed extensions again with the template each runs now, so that
        CloudFormation resolves their host values again.

        Which ones: with ``plan`` (from :meth:`host_values`, before the update), every
        extension reading Parameter Store that reads a value that differs between
        ``plan.before`` and now; with ``extension_ids``, those; with ``stale``, every
        one :meth:`stale_extensions` reports. Each is waited for. Returns one
        :class:`~idp_sdk._core.host_value_drift.ReapplyResult` per extension.

        With ``plan`` or ``stale``, and ``switch_to_ssm`` (the default), every
        extension still on ``HostValueSource=exports`` is also applied again with
        ``ssm`` when the host publishes the Parameter Store contract
        (``/idp/<host>/ContractVersion``), so that it stops importing the host's
        exports (issue #2883). With equal values that replaces nothing. A switch that
        cannot be done is reported as ``skipped``, not failed: the extension keeps
        reading the exports. ``extension_ids`` never switches one unless
        ``host_value_source`` says so.
        """
        from idp_sdk._core import host_value_drift as drift

        name = self._client._require_stack(stack_name)
        cfn, ssm, ddb, s3 = self._host_value_clients()
        extensions = self._extensions(cfn, ssm, ddb, name)
        chosen: List[Any] = []
        if extension_ids:
            wanted = set(extension_ids)
            unknown = sorted(wanted - {e.feature_id for e in extensions})
            if unknown:
                raise ValueError(
                    f"{name} has no installed extension {', '.join(unknown)}"
                )
            chosen = [
                (e, e.host_values or []) for e in extensions if e.feature_id in wanted
            ]
        elif plan is not None and plan.before is not None:
            changed = drift.changed_names(plan.before, drift.snapshot(ssm, name))
            for extension in extensions:
                if extension.source != drift.SOURCE_SSM and not extension.terraform:
                    continue
                known = extension.host_values
                read = sorted(set(changed if known is None else known) & changed)
                if read:
                    chosen.append((extension, read))
        elif stale:
            chosen = [
                (e, sorted(set(s) | set(u)))
                for e, s, u in drift.stale_extensions(ssm, name, extensions)
            ]
        switching: List[Any] = []
        after_update = plan is not None and plan.before is not None
        if switch_to_ssm and not extension_ids and (stale or after_update):
            candidates = drift.exports_extensions(extensions)
            try:
                publishes = bool(candidates) and drift.publishes_contract(ssm, name)
            except (ClientError, BotoCoreError) as error:
                # Not knowing leaves them on exports, which still works.
                logger.warning(
                    "whether %s publishes the Parameter Store contract cannot be "
                    "read (%s); extensions on HostValueSource=exports are left as "
                    "they are",
                    name,
                    drift._error_text(error),
                )
                publishes = False
            if publishes:
                switching = [(e, sorted(e.host_values or [])) for e in candidates]
        switch_ids = {e.feature_id for e, _ in switching}
        chosen = [c for c in chosen if c[0].feature_id not in switch_ids] + switching
        # The extensions the pre-flight found it cannot apply again: the update went
        # ahead only because --allow-stale-extensions left them stale, so they are
        # reported as left stale rather than attempted and failed.
        left_stale = {
            a.extension.feature_id: a.problem
            for a in (getattr(plan, "affected", None) or [])
            if a.problem
        }
        results = []
        bucket = self._lazy_bucket()
        pins = drift.versions(ssm, name) if chosen else {}
        # The staging bucket is in the host's Region, whatever the extension's.
        staging_region = self._client._region or cfn.meta.region_name
        for extension, names in chosen:
            if extension.feature_id in left_stale and not extension_ids:
                results.append(
                    drift.ReapplyResult(
                        extension.feature_id,
                        extension.stack_name,
                        "skipped",
                        "left with its current values: the pre-flight found it "
                        "cannot be applied again ("
                        + str(left_stale[extension.feature_id])
                        + ") and the update went ahead under allow_stale_extensions "
                        "(--allow-stale-extensions)",
                        names=names,
                    )
                )
                continue
            switch = extension.feature_id in switch_ids
            result = drift.reapply(
                self._cfn_for(extension.region),
                s3,
                bucket,
                staging_region,
                extension,
                names,
                source=drift.SOURCE_SSM if switch else host_value_source,
                pins=pins,
            )
            results.append(drift.as_switch_result(result, name) if switch else result)
        return results

    def stale_extensions(self, stack_name: Optional[str] = None) -> List[Any]:
        """``(extension, stale names, unknown names)`` for each installed extension
        that holds a host value other than the one the host publishes now."""
        from idp_sdk._core import host_value_drift as drift

        name = self._client._require_stack(stack_name)
        cfn, ssm, ddb, _ = self._host_value_clients()
        return drift.stale_extensions(ssm, name, self._extensions(cfn, ssm, ddb, name))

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
