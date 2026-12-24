# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A model-validated fake of the Lambda, CloudFormation and S3 calls the neutraliser makes.

Every call is checked against botocore's service model for the operation, so a
misspelt parameter or a wrong type fails here as it would against the real API. The
fake keeps the state those calls change: each function's handler, layers, code hash
and tags; the published layer versions; the stacks' resources; the bucket objects.

``Lambda.invoke`` runs the handler the function is configured with, in this process:
for a shimmed function that is the real shim module, loaded from the zip the
neutraliser published, so the probe and the Delete paths of the shim are the real
ones. The "old release's" handler is a module this file registers
(``old_release_handler``), which records every event it receives.
"""

from __future__ import annotations

import importlib.util
import io
import json
import sys
import threading
import types
import zipfile
from typing import Any, Dict, List, Optional

import botocore.session
import pytest
from botocore.exceptions import ClientError, ParamValidationError
from botocore.validate import ParamValidator

ACCOUNT = "123456789012"
REGION = "us-east-1"
ROOT = "idpstack"
ROOT_ID = f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/{ROOT}/0f0e0d0c"  # arn-partition-ok: a test fixture
PATTERN_ID = f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/{ROOT}-PATTERNSTACK-ABC/1a2b"  # arn-partition-ok: a test fixture
OTHER_ID = f"arn:aws:cloudformation:{REGION}:{ACCOUNT}:stack/{ROOT}x/9f9f"  # arn-partition-ok: a test fixture

_SESSION = botocore.session.get_session()
_MODELS: Dict[str, Any] = {}


def _validate(service: str, operation: str, params: Dict[str, Any]) -> None:
    if service not in _MODELS:
        _MODELS[service] = _SESSION.get_service_model(service)
    shape = _MODELS[service].operation_model(operation).input_shape
    report = ParamValidator().validate(params, shape)
    if report.has_errors():
        raise ParamValidationError(report=report.generate_report())


def _error(code: str, message: str = "") -> ClientError:
    return ClientError({"Error": {"Code": code, "Message": message or code}}, "op")


class _Paginator:
    def __init__(self, pages):
        self._pages = pages

    def paginate(self, **kwargs):
        return self._pages(**kwargs)


# --- the old release's handler -----------------------------------------------------

OLD_EVENTS: List[Any] = []


def _old_handler(event, context):
    OLD_EVENTS.append(event)
    return {"old": True}


_old = types.ModuleType("old_release_handler")
_old.handler = _old_handler
sys.modules["old_release_handler"] = _old
sys.modules["old_release_pkg"] = types.ModuleType("old_release_pkg")
_sub = types.ModuleType("old_release_pkg.sub_mod")
_sub.lambda_handler = _old_handler
sys.modules["old_release_pkg.sub_mod"] = _sub


# --- Lambda ---------------------------------------------------------------------------


class Lambda:
    def __init__(self) -> None:
        self.functions: Dict[str, Dict[str, Any]] = {}
        self.tags: Dict[str, Dict[str, str]] = {}
        self.layers: Dict[str, Dict[int, bytes]] = {}
        self.signing: Dict[str, str] = {}
        self.calls: List[tuple] = []
        #: name -> number of update calls to leave "Failed" / to raise on
        self.fail_update: Dict[str, int] = {}
        self.conflict_once: set = set()
        self.probe_error: set = set()
        self._layer_version = 0
        self._modules: Dict[int, types.ModuleType] = {}
        #: every layer version ever published, kept after its deletion (a function
        #: that uses a deleted version keeps it)
        self.published: Dict[int, bytes] = {}
        self.tmp: Any = None
        self._lock = threading.Lock()

    # helpers for tests
    def add(
        self,
        name: str,
        stack_id: str,
        logical_id: str,
        *,
        package: str = "Zip",
        handler: str = "old_release_handler.handler",
        runtime: str = "python3.12",
        layers: Optional[List[str]] = None,
    ) -> None:
        arn = f"arn:aws:lambda:{REGION}:{ACCOUNT}:function:{name}"  # arn-partition-ok: a test fixture
        config: Dict[str, Any] = {
            "FunctionName": name,
            "FunctionArn": arn,
            "PackageType": package,
            "CodeSha256": f"sha-{name}",
            "CodeSize": 1000 + len(name),
            "LastUpdateStatus": "Successful",
        }
        if package == "Zip":
            config.update(Handler=handler, Runtime=runtime)
            config["Layers"] = [{"Arn": a, "CodeSize": 1} for a in layers or []]
        self.functions[name] = config
        self.tags[arn] = {
            "aws:cloudformation:stack-id": stack_id,
            "aws:cloudformation:logical-id": logical_id,
        }

    def handler_of(self, name: str) -> str:
        return str(self.functions[name].get("Handler"))

    def layers_of(self, name: str) -> List[str]:
        return [layer["Arn"] for layer in self.functions[name].get("Layers") or []]

    def _record(self, operation: str, params: Dict[str, Any]) -> None:
        _validate("lambda", operation, params)
        self.calls.append((operation, params))

    def _function(self, name: str) -> Dict[str, Any]:
        if name not in self.functions:
            raise _error("ResourceNotFoundException")
        return self.functions[name]

    # the API
    def get_paginator(self, operation: str) -> _Paginator:
        if operation == "list_functions":

            def pages(**kwargs):
                self._record("ListFunctions", kwargs)
                configs = [dict(c) for c in self.functions.values()]
                for start in range(0, len(configs), 2):
                    yield {"Functions": configs[start : start + 2]}

            return _Paginator(pages)
        if operation == "list_layer_versions":

            def layer_pages(**kwargs):
                self._record("ListLayerVersions", kwargs)
                versions = self.layers.get(kwargs["LayerName"], {})
                yield {"LayerVersions": [{"Version": v} for v in sorted(versions)]}

            return _Paginator(layer_pages)
        raise AssertionError(f"unexpected paginator {operation}")

    def list_tags(self, **kwargs):
        self._record("ListTags", kwargs)
        return {"Tags": dict(self.tags.get(kwargs["Resource"], {}))}

    def get_function_configuration(self, **kwargs):
        self._record("GetFunctionConfiguration", kwargs)
        return json.loads(json.dumps(self._function(kwargs["FunctionName"])))

    def get_function_code_signing_config(self, **kwargs):
        self._record("GetFunctionCodeSigningConfig", kwargs)
        name = kwargs["FunctionName"]
        if name in self.signing:
            return {"CodeSigningConfigArn": f"csc-{name}", "FunctionName": name}
        return {"FunctionName": name}

    def get_code_signing_config(self, **kwargs):
        self._record("GetCodeSigningConfig", kwargs)
        name = kwargs["CodeSigningConfigArn"][len("csc-") :]
        return {
            "CodeSigningConfig": {
                "CodeSigningPolicies": {
                    "UntrustedArtifactOnDeployment": self.signing[name]
                }
            }
        }

    def update_function_configuration(self, **kwargs):
        self._record("UpdateFunctionConfiguration", kwargs)
        name = kwargs["FunctionName"]
        config = self._function(name)
        if name in self.conflict_once:
            self.conflict_once.discard(name)
            raise _error("ResourceConflictException", "update in progress")
        if self.fail_update.get(name):
            self.fail_update[name] -= 1
            config["LastUpdateStatus"] = "Failed"
            config["LastUpdateStatusReason"] = "simulated"
            return dict(config)
        if "Handler" in kwargs:
            config["Handler"] = kwargs["Handler"]
        if "Layers" in kwargs:
            config["Layers"] = [{"Arn": a, "CodeSize": 1} for a in kwargs["Layers"]]
        config["LastUpdateStatus"] = "Successful"
        return dict(config)

    def publish_layer_version(self, **kwargs):
        self._record("PublishLayerVersion", kwargs)
        self._layer_version += 1
        version = self._layer_version
        self.layers.setdefault(kwargs["LayerName"], {})[version] = kwargs["Content"][
            "ZipFile"
        ]
        self.published[version] = kwargs["Content"]["ZipFile"]
        arn = f"arn:aws:lambda:{REGION}:{ACCOUNT}:layer:{kwargs['LayerName']}"  # arn-partition-ok: a test fixture
        return {
            "LayerArn": arn,
            "LayerVersionArn": f"{arn}:{version}",
            "Version": version,
        }

    def delete_layer_version(self, **kwargs):
        self._record("DeleteLayerVersion", kwargs)
        self.layers.get(kwargs["LayerName"], {}).pop(kwargs["VersionNumber"], None)

    def _shim_module(self, version: int) -> types.ModuleType:
        """The shim exactly as published in layer ``version``, loaded from its zip."""
        with self._lock:
            return self._load_shim(version)

    def _load_shim(self, version: int) -> types.ModuleType:
        if version not in self._modules:
            archive = zipfile.ZipFile(io.BytesIO(self.published[version]))
            root = self.tmp / f"layer-{version}"
            archive.extractall(root)
            spec = importlib.util.spec_from_file_location(
                f"idp_upgrade_shim_v{version}", root / "python" / "idp_upgrade_shim.py"
            )
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            self._modules[version] = module
        return self._modules[version]

    def invoke(self, **kwargs):
        self._record("Invoke", kwargs)
        config = self._function(kwargs["FunctionName"])
        event = json.loads(kwargs.get("Payload") or b"{}")
        handler = config.get("Handler") or ""
        try:
            if handler.startswith("idp_upgrade_shim."):
                layer = [
                    a
                    for a in self.layers_of(config["FunctionName"])
                    if "-idp-upgrade-shim:" in a
                ][-1]
                module = self._shim_module(int(layer.rsplit(":", 1)[1]))
                result = getattr(module, handler.split(".", 1)[1])(event, None)
            else:
                module_name, _, fn = handler.rpartition(".")
                result = getattr(sys.modules[module_name.replace("/", ".")], fn)(
                    event, None
                )
            if kwargs["FunctionName"] in self.probe_error:
                raise RuntimeError("simulated probe failure")
            return {
                "StatusCode": 200,
                "Payload": io.BytesIO(json.dumps(result).encode()),
            }
        except Exception as error:  # noqa: BLE001 - a function error, as Lambda reports it
            return {
                "StatusCode": 200,
                "FunctionError": "Unhandled",
                "Payload": io.BytesIO(
                    json.dumps({"errorMessage": str(error)}).encode()
                ),
            }


# --- CloudFormation and S3 -------------------------------------------------------------


class CloudFormation:
    def __init__(self) -> None:
        self.stacks: Dict[str, List[Dict[str, Any]]] = {}
        self.calls: List[tuple] = []

    def get_paginator(self, operation: str) -> _Paginator:
        assert operation == "list_stack_resources", operation

        def pages(**kwargs):
            _validate("cloudformation", "ListStackResources", kwargs)
            self.calls.append(("ListStackResources", kwargs))
            resources = self.stacks[kwargs["StackName"]]
            for start in range(0, len(resources), 3):
                yield {"StackResourceSummaries": resources[start : start + 3]}

        return _Paginator(pages)


class S3:
    def __init__(self) -> None:
        self.buckets: Dict[str, List[Dict[str, str]]] = {}
        self.calls: List[tuple] = []

    def get_paginator(self, operation: str) -> _Paginator:
        assert operation == "list_object_versions", operation

        def pages(**kwargs):
            _validate("s3", "ListObjectVersions", kwargs)
            bucket = kwargs["Bucket"]
            if bucket not in self.buckets:
                raise _error("NoSuchBucket")
            items = self.buckets[bucket]
            yield {
                "Versions": [i for i in items if i["kind"] == "version"],
                "DeleteMarkers": [i for i in items if i["kind"] == "marker"],
            }

        return _Paginator(pages)

    def delete_objects(self, **kwargs):
        _validate("s3", "DeleteObjects", kwargs)
        self.calls.append(("DeleteObjects", kwargs))
        gone = {(o["Key"], o["VersionId"]) for o in kwargs["Delete"]["Objects"]}
        bucket = kwargs["Bucket"]
        self.buckets[bucket] = [
            i for i in self.buckets[bucket] if (i["Key"], i["VersionId"]) not in gone
        ]
        return {}


class Logs:
    """CloudWatch Logs: the log groups that exist, DeleteLogGroup and
    DescribeLogGroups (by prefix, ``page_size`` groups a page)."""

    def __init__(self) -> None:
        self.groups: set = set()
        self.calls: List[tuple] = []
        #: group name -> the error DeleteLogGroup raises for it
        self.errors: Dict[str, Exception] = {}
        #: the error every DescribeLogGroups raises, if any
        self.describe_error: Optional[Exception] = None
        self.page_size = 50

    def describe_log_groups(self, **kwargs):
        _validate("logs", "DescribeLogGroups", kwargs)
        self.calls.append(("DescribeLogGroups", kwargs))
        if self.describe_error is not None:
            raise self.describe_error
        prefix = kwargs.get("logGroupNamePrefix", "")
        names = sorted(g for g in self.groups if g.startswith(prefix))
        start = int(kwargs.get("nextToken") or 0)
        page = names[start : start + self.page_size]
        out: Dict[str, Any] = {"logGroups": [{"logGroupName": n} for n in page]}
        if start + self.page_size < len(names):
            out["nextToken"] = str(start + self.page_size)
        return out

    def delete_log_group(self, **kwargs):
        _validate("logs", "DeleteLogGroup", kwargs)
        self.calls.append(("DeleteLogGroup", kwargs))
        name = kwargs["logGroupName"]
        if name in self.errors:
            raise self.errors[name]
        if name not in self.groups:
            raise _error("ResourceNotFoundException")
        self.groups.discard(name)
        return {}


class SNS:
    def __init__(self) -> None:
        self.published: List[Dict[str, Any]] = []

    def publish(self, **kwargs):
        _validate("sns", "Publish", kwargs)
        self.published.append(kwargs)
        return {"MessageId": "m-1"}


def summary(
    logical_id: str, resource_type: str, physical: str, status: str = "UPDATE_COMPLETE"
):
    return {
        "LogicalResourceId": logical_id,
        "PhysicalResourceId": physical,
        "ResourceType": resource_type,
        "ResourceStatus": status,
    }


class World:
    """One stack tree with the previous release's functions, mid-upgrade."""

    def __init__(self, tmp_path) -> None:
        self.lam = Lambda()
        self.lam.tmp = tmp_path
        self.cfn = CloudFormation()
        self.s3 = S3()
        self.sns = SNS()
        self.logs = Logs()
        self.cfn.stacks[ROOT_ID] = [
            summary("PATTERNSTACK", "AWS::CloudFormation::Stack", PATTERN_ID),
            # The previous release's build projects, removed by this one and still
            # present until cleanup.
            summary(
                "UICodeBuildProject", "AWS::CodeBuild::Project", f"{ROOT}-webui-build"
            ),
            summary(
                "UpdateConfigurationFunction",
                "AWS::Lambda::Function",
                f"{ROOT}-UpdateConfigurationFunction-NEW",
            ),
            summary(
                "EngineArtifactBucket",
                "AWS::S3::Bucket",
                "idpstack-engineartifactbucket-abc",
            ),
            summary(
                "GoneStack", "AWS::CloudFormation::Stack", OTHER_ID, "DELETE_COMPLETE"
            ),
        ]
        self.cfn.stacks[PATTERN_ID] = [
            summary(
                "BDAOCRProjectFunction",
                "AWS::Lambda::Function",
                f"{ROOT}-PATTERNSTACK-BDAOCRProjectF-NEW",
            ),
            summary(
                "DockerBuildProject",
                "AWS::CodeBuild::Project",
                f"{ROOT}-PATTERNSTACK-ABC-docker-build",
            ),
            # A generated name, <logical id>-<random>, that no role can be scoped to.
            summary(
                "GeneratedBuildProject",
                "AWS::CodeBuild::Project",
                "GeneratedBuildProject-AbCdEf123456",
            ),
        ]
        # CodeBuild's own groups: this stack's older projects', and other stacks'.
        self.logs.groups = {
            f"/aws/codebuild/{ROOT}-webui-build",
            f"/aws/codebuild/{ROOT}-PATTERNSTACK-ABC-docker-build",
            "/aws/codebuild/GeneratedBuildProject-AbCdEf123456",
            f"/aws/codebuild/{ROOT}x-webui-build",
            "/aws/codebuild/unrelated-webui-build",
        }
        self.s3.buckets["idpstack-engineartifactbucket-abc"] = [
            {"Key": "dmn-engine/a.jar", "VersionId": "null", "kind": "version"},
            {"Key": "dmn-engine/b.jar", "VersionId": "v2", "kind": "marker"},
        ]
        lam = self.lam
        # The previous release's functions, replaced by images under the same ids.
        lam.add(
            f"{ROOT}-UpdateConfigurationFunction-OLD",
            ROOT_ID,
            "UpdateConfigurationFunction",
            layers=[
                f"arn:aws:lambda:{REGION}:{ACCOUNT}:layer:{ROOT}-idp-common-base:3"
            ],
        )  # arn-partition-ok: a test fixture
        lam.add(
            f"{ROOT}-UpdateConfigurationFunction-NEW",
            ROOT_ID,
            "UpdateConfigurationFunction",
            package="Image",
        )
        lam.add(
            f"{ROOT}-PATTERNSTACK-BDAOCRProjectF-OLD",
            PATTERN_ID,
            "BDAOCRProjectFunction",
            handler="old_release_pkg/sub_mod.lambda_handler",
            layers=[
                "arn:aws:lambda:us-east-1:753240598075:layer:LambdaAdapterLayerArm64:25",
                f"arn:aws:lambda:{REGION}:{ACCOUNT}:layer:{ROOT}-idp-common-base:3",
            ],
        )  # arn-partition-ok: a test fixture
        lam.add(
            f"{ROOT}-PATTERNSTACK-BDAOCRProjectF-NEW",
            PATTERN_ID,
            "BDAOCRProjectFunction",
            package="Image",
        )
        # A function removed by the release, still present until cleanup.
        lam.add(f"{ROOT}-StartUICodeBuild-OLD", ROOT_ID, "StartUICodeBuild")
        # A zip function this release still declares, and is not a target.
        lam.add(f"{ROOT}-ImageBootstrapFunction-X", ROOT_ID, "ImageBootstrapFunction")
        # A runtime function that backs no custom resource.
        lam.add(f"{ROOT}-QueueSender-OLD", ROOT_ID, "QueueSender")
        # Another stack whose name starts with this one's, with a target's logical id.
        lam.add(
            f"{ROOT}x-UpdateConfigurationFunction-Z",
            OTHER_ID,
            "UpdateConfigurationFunction",
        )
        # A function of another stack whose name this stack's prefix does not reach.
        lam.add(
            "unrelated-UpdateConfigurationFunction",
            OTHER_ID,
            "UpdateConfigurationFunction",
        )
        self.targets = [
            "UpdateConfigurationFunction",
            "PATTERNSTACK/BDAOCRProjectFunction",
            "StartUICodeBuild",
        ]
        self.old = [
            f"{ROOT}-UpdateConfigurationFunction-OLD",
            f"{ROOT}-PATTERNSTACK-BDAOCRProjectF-OLD",
            f"{ROOT}-StartUICodeBuild-OLD",
        ]
        self.before = json.loads(json.dumps(lam.functions))

    def properties(self, **extra) -> Dict[str, Any]:
        props = {
            "ServiceToken": "arn:aws:lambda:us-east-1:123456789012:function:neutraliser",  # arn-partition-ok: a test fixture
            "Targets": list(self.targets),
            "PassDeleteLogicalIds": ["CodeBuildRun"],
            "LegacyCleanup": ["EngineArtifactBucket"],
            "LegacyBuildProjects": [
                "UICodeBuildProject",
                "PATTERNSTACK/DockerBuildProject",
            ],
            "UnscopedBuildProjects": ["PATTERNSTACK/GeneratedBuildProject"],
            "ReleaseVersion": "0.7.0",
            "AlertsTopicArn": f"arn:aws:sns:{REGION}:{ACCOUNT}:alerts",  # arn-partition-ok: a test fixture
        }
        props.update(extra)
        return props


@pytest.fixture
def world(tmp_path, monkeypatch):
    import index

    w = World(tmp_path)
    clients = {"cloudformation": w.cfn, "lambda": w.lam, "s3": w.s3, "sns": w.sns}
    monkeypatch.setattr(index, "aws", lambda service, region: clients[service])
    monkeypatch.setattr(index, "_logs_client", lambda request: w.logs)
    monkeypatch.setattr(index, "WORKERS", 4)
    monkeypatch.setattr(index.time, "sleep", lambda _s: None)
    OLD_EVENTS.clear()
    return w
