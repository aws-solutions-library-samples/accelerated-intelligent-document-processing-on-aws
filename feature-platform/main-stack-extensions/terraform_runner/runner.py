# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The extension Terraform runner: one ECS Fargate task per run.

Started by ``ExtensionTerraformFunction`` (``startExtensionTerraformRun``) with
three values, ``RUN_ID``, ``FEATURE_ID`` and ``ACTION`` (install, update or
uninstall); everything else comes from the task definition's environment, which
only the host's template sets. The task:

1. marks its run RUNNING, only if it is the run holding the extension's lock;
2. reads the extension's catalog entry and its published module itself, from
   where this host publishes extensions, and checks the module against its
   pointer's sha256 and its ``.sha256`` (``IDPClient.terraform.host_extension_module``),
   so it does not trust the function that started it for which module to apply;
3. writes the extension's root configuration with ``idp-feature-cli deploy
   --terraform``'s own code into a fresh directory, with the state in the host's
   state bucket (``use_lockfile``), and runs ``terraform init``, ``plan`` and
   ``apply``, refusing a plan that deletes or replaces a resource holding data;
   or, for an uninstall, ``terraform destroy`` with the module the install applied;
4. keeps the module zip it applied beside the state, so the next update plans
   against what that release protects and an uninstall destroys with it;
5. records SUCCEEDED or FAILED with a message, and releases the lock.

Terraform and its providers are in the image (the ``python-terraform`` recipe):
the binary at ``IDP_TERRAFORM_BIN`` and the provider mirror that
``TF_CLI_CONFIG_FILE`` names, so a run reaches no registry.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import os
import re
import sys
import tempfile
import time
import traceback
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

import boto3
from botocore.exceptions import ClientError

from idp_sdk import IDPClient

LOCK = "LOCK"
#: An install or update is applied at most this many times (see Run._apply).
APPLY_ATTEMPTS = 2
APPLY_RETRY_SECONDS = 30
#: The failure that is applied again: `terraform apply` itself exited non-zero.
#: A refused plan (one deleting a resource that holds data), a bad module or a
#: failed init is recorded at once.
APPLY_FAILED = re.compile(r"`\S+ apply [^`]*` failed with exit code")


def log(message: str) -> None:
    print(f"[runner] {message}", file=sys.stderr, flush=True)


def _now() -> str:
    stamp = datetime.datetime.now(datetime.timezone.utc)
    return stamp.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class Run:
    def __init__(self, env: Dict[str, str], client: Any = None):
        self.env = env
        self.region = env.get("AWS_REGION") or env.get("AWS_DEFAULT_REGION") or ""
        self.terraform = (client or IDPClient(region=self.region)).terraform
        self.run_id = env["RUN_ID"]
        self.host = env["MAIN_STACK_NAME"]
        self.action = self.terraform.check_host_extension_action(env["ACTION"])
        self.names = self.terraform.host_extension_names(self.host, env["FEATURE_ID"])
        self.feature_id = env["FEATURE_ID"]
        self.state_bucket = env["STATE_BUCKET"]
        self.sleep = time.sleep
        self.s3 = boto3.client("s3", region_name=self.region)
        self.table = boto3.resource("dynamodb", region_name=self.region).Table(
            env["RUNS_TABLE"]
        )

    # ----------------------------------------------------------- bookkeeping
    def claim(self) -> None:
        """Start only as the run holding the lock, and only once."""
        lock = self.table.get_item(
            Key={"featureId": self.feature_id, "runId": LOCK}
        ).get("Item")
        if not lock or lock.get("holder") != self.run_id:
            raise RuntimeError(
                f"run {self.run_id} does not hold the lock of {self.feature_id}"
            )
        self.table.update_item(
            Key={"featureId": self.feature_id, "runId": self.run_id},
            UpdateExpression="SET #s = :running",
            ConditionExpression="#s = :pending",
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={":running": "RUNNING", ":pending": "PENDING"},
        )

    def finish(self, status: str, message: str) -> None:
        try:
            self.table.update_item(
                Key={"featureId": self.feature_id, "runId": self.run_id},
                UpdateExpression="SET #s = :s, finishedAt = :t, message = :m",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":s": status,
                    ":t": _now(),
                    ":m": message[:4000],
                },
            )
        finally:
            try:
                self.table.delete_item(
                    Key={"featureId": self.feature_id, "runId": LOCK},
                    ConditionExpression="holder = :r",
                    ExpressionAttributeValues={":r": self.run_id},
                )
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                    raise

    # ----------------------------------------------------------------- work
    def published_module(self) -> Any:
        body = self.s3.get_object(
            Bucket=self.env["CONFIGURATION_BUCKET"], Key=self.env["CATALOG_KEY"]
        )["Body"].read()
        entries = [
            e
            for e in (json.loads(body).get("features") or [])
            if isinstance(e, dict) and e.get("featureId") == self.feature_id
        ]
        if not entries:
            raise RuntimeError(f"{self.feature_id} is not in this host's catalog")
        module = self.terraform.host_extension_module(
            entries[0],
            artifact_bucket=self.env.get("ARTIFACT_BUCKET", ""),
            artifact_prefix=self.env.get("ARTIFACT_PREFIX", ""),
            s3_client=self.s3,
        )
        log(
            f"module {module.module_url} version {module.version} sha256 "
            f"{module.sha256} (matches its pointer and its .sha256)"
        )
        return module

    def installed_module(self) -> Tuple[Optional[bytes], Dict[str, str]]:
        """The module zip the runner last applied and the values it applied it
        with (the object's metadata), or ``(None, {})``."""
        key = self.names["installedModuleKey"]
        try:
            response = self.s3.get_object(Bucket=self.state_bucket, Key=key)
        except ClientError as exc:
            if exc.response["Error"]["Code"] in ("NoSuchKey", "404"):
                return None, {}
            raise
        data = response["Body"].read()
        metadata = response.get("Metadata") or {}
        if hashlib.sha256(data).hexdigest() != metadata.get("sha256"):
            raise RuntimeError(
                f"s3://{self.state_bucket}/{key} does not match its recorded sha256"
            )
        return data, metadata

    def _apply(self, module: Any, previous: Optional[bytes], common: Dict[str, Any]):
        """Apply the module, once more after a pause if the first apply fails.

        IAM is eventually consistent: a role the apply has just created, with
        the tag the runner may pass it by, can be refused to ``iam:PassRole`` for
        some seconds afterwards, and Terraform's provider does not retry that
        refusal. A second plan and apply does only what the first left undone,
        under the same guard against deleting a resource that holds data, so a
        failure that persists costs one more plan and is then recorded.
        """
        for attempt in range(1, APPLY_ATTEMPTS + 1):
            try:
                return self.terraform.host_extension_apply(
                    module, previous_module=previous, **common
                )
            except Exception as exc:  # noqa: BLE001 - re-raised on the last attempt
                if attempt == APPLY_ATTEMPTS or not APPLY_FAILED.search(str(exc)):
                    raise
                log(
                    f"apply failed ({exc}); applying once more in "
                    f"{APPLY_RETRY_SECONDS}s, since a role this apply created may "
                    "not be passable yet"
                )
                self.sleep(APPLY_RETRY_SECONDS)
        raise AssertionError("unreachable")

    def execute(self, work: Path) -> str:
        boundary = self.env.get("PERMISSIONS_BOUNDARY_ARN") or None
        common = {
            "host": self.host,
            "terraform_dir": str(work / self.names["stackName"]),
            "state_bucket": self.state_bucket,
            "state_kms_key_id": self.env.get("STATE_KMS_KEY_ARN") or None,
            "permissions_boundary_arn": boundary,
            "terraform_bin": self.env.get("IDP_TERRAFORM_BIN", "terraform"),
        }
        # The host value LoggingBucketName, for the module's bridge bucket; an
        # uninstall needs none.
        access_log_bucket = self.env.get("LOGGING_BUCKET_NAME") or None
        previous, applied = self.installed_module()
        if self.action == "uninstall":
            # Destroy with the module and values the install applied, even if
            # the catalog has moved on or no longer lists the extension. An
            # install that failed part way recorded none, so its state is
            # destroyed with the published module instead.
            if previous is None:
                module = self.published_module()
                previous = module.data
                applied = {"featurebucket": module.location.feature_bucket}
            kept = self.terraform.host_extension_destroy(
                previous,
                feature_id=self.feature_id,
                feature_bucket=applied.get("featurebucket"),
                # The emptied state and its lock file are deleted with this client.
                s3_client=self.s3,
                **common,
            )
            self.s3.delete_object(
                Bucket=self.state_bucket, Key=self.names["installedModuleKey"]
            )
            suffix = (
                f"; kept what the template retains: {', '.join(kept)}" if kept else ""
            )
            return f"Uninstalled {self.feature_id}{suffix}"
        # An update after an install that failed part way has no installed module
        # yet; it applies like an install, guarding what the new release protects.
        module = self.published_module()
        values = self._apply(
            module, previous, {**common, "access_log_bucket": access_log_bucket}
        )
        self.s3.put_object(
            Bucket=self.state_bucket,
            Key=self.names["installedModuleKey"],
            Body=module.data,
            Metadata={
                "sha256": module.sha256,
                "version": module.version,
                "featurebucket": values["FeatureBucket"],
            },
            ContentType="application/zip",
        )
        verb = "Installed" if self.action == "install" else "Updated"
        return f"{verb} {self.feature_id} {module.version}"


#: The log is read in the web UI, which shows no terminal colours.
NO_COLOR_COMMANDS = ("init", "plan", "apply", "destroy", "show", "output")


def main(env: Optional[Dict[str, str]] = None, client: Any = None) -> int:
    env = dict(os.environ if env is None else env)
    for command in NO_COLOR_COMMANDS:
        os.environ.setdefault(f"TF_CLI_ARGS_{command}", "-no-color")
    try:
        run = Run(env, client)
    except Exception as exc:  # noqa: BLE001 - nothing to record it in
        log(f"cannot start: {exc}")
        return 2
    log(f"run {run.run_id}: {run.action} {run.feature_id} as {run.names['stackName']}")
    try:
        run.claim()
    except Exception as exc:  # noqa: BLE001 - not this run's to record
        log(f"refused: {exc}")
        return 3
    try:
        with tempfile.TemporaryDirectory(prefix="idp-extension-") as work:
            message = run.execute(Path(work))
    except Exception as exc:  # noqa: BLE001 - recorded on the run
        traceback.print_exc()
        run.finish("FAILED", f"{type(exc).__name__}: {exc}")
        log(f"FAILED: {exc}")
        return 1
    run.finish("SUCCEEDED", message)
    log(f"SUCCEEDED: {message}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
