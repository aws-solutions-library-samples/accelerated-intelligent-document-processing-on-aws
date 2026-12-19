# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Every VPC endpoint parameter is either deployed by the helpers or deprecated.

``scripts/vpc-endpoints.yaml`` declares one ``Create<Service>Endpoint`` parameter per
interface endpoint a PRIVATE deployment can need. Two helpers carry a *copy* of that
list — ``scripts/deploy-vpc-endpoints.py``'s ``REQUIRED_ENDPOINTS`` (which creates them)
and ``scripts/check-vpc-endpoints.sh``'s ``ENDPOINTS`` (which reports on them) — and
each deliberately omits the two retired AppSync parameters.

Nothing compared any of the three. A new endpoint parameter added to the template was
simply not deployed by the helper, and the failure surfaced at deploy time as a PRIVATE
stack missing an endpoint rather than as a red gate. This closes that by **deriving**
the universe from the template and requiring every member to be accounted for:

* named by both helpers, or
* deprecated — ``DEPRECATED`` in its ``Description`` **and** ``Default: "false"``.

The second arm is why there is no authored exclusion list here. "These two are retired"
is a fact the template already states in a machine-readable way, so it is computed
rather than asserted, and a third retirement needs no edit to this file. A parameter
that is neither deployed nor marked deprecated fails, in both directions: an
undeployed live parameter, and a deprecated one a helper still names.

Scope: this is about the *parameter* list. Whether each endpoint's service name is
right, and whether the resources behind the two deprecated parameters still work, are
different questions — both deprecated parameters do still declare real
``AWS::EC2::VPCEndpoint`` resources behind a condition, so omitting them from the
helpers is correct rather than lossy: a caller whose old parameter file sets one to
"true" still gets the endpoint from CloudFormation.
"""

from __future__ import annotations

import ast
import os
import re
import stat
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

_REPO = Path(__file__).resolve().parents[2]
_TEMPLATE = _REPO / "scripts" / "vpc-endpoints.yaml"
_PY_HELPER = _REPO / "scripts" / "deploy-vpc-endpoints.py"
_SH_HELPER = _REPO / "scripts" / "check-vpc-endpoints.sh"

_PARAM_RE = re.compile(r"^  (Create\w*Endpoint):\s*$", re.MULTILINE)


def _declared_parameters() -> dict[str, str]:
    """Every ``Create*Endpoint`` parameter, mapped to its own YAML block.

    Read as text rather than through a YAML parser because the template uses
    CloudFormation short tags (``!Ref``, ``!Sub``, ``!Equals``) that ``yaml.safe_load``
    refuses, and the alternative — a custom loader — would be more machinery than a
    parameter-name scan needs.
    """
    text = _TEMPLATE.read_text(encoding="utf-8")
    matches = list(_PARAM_RE.finditer(text))
    assert matches, (
        f"no Create*Endpoint parameters found in {_TEMPLATE.name}; the scan is broken "
        "and every assertion below would pass vacuously"
    )
    # The last parameter's block ends at the next top-level section, not at the end of
    # the file. Running it to `len(text)` sweeps Conditions, Resources and Outputs into
    # that one parameter, and there are two `# DEPRECATED` comments down there on the
    # AppSync endpoint resources — so the last parameter satisfies half of
    # `_is_deprecated` for reasons that have nothing to do with it. Only its
    # `Default: "true"` keeps that from mattering today, which is the wrong thing to
    # depend on: appending a parameter that defaults to "false", or flipping this one's
    # default, would silently move it into the deprecated arm and out of the closure.
    tail = re.compile(r"^[A-Za-z]", re.MULTILINE)
    blocks: dict[str, str] = {}
    for i, m in enumerate(matches):
        if i + 1 < len(matches):
            end = matches[i + 1].start()
        else:
            section = tail.search(text, m.end())
            end = section.start() if section else len(text)
        blocks[m.group(1)] = text[m.start() : end]
    return blocks


def _is_deprecated(block: str) -> bool:
    """Both halves are required: the word, and an off-by-default value.

    ``DEPRECATED`` alone would let a live endpoint be dropped from the helpers by
    editing a description. ``Default: "false"`` alone is true of most of these
    parameters, since the helper turns them on explicitly.
    """
    return "DEPRECATED" in block and re.search(r'Default:\s*"false"', block) is not None


def _python_helper_keys() -> set[str]:
    """``REQUIRED_ENDPOINTS``' keys, parsed rather than imported.

    The module runs argument parsing and boto3 setup at import, so it is read as source
    — the same reason ``exemption_discovery`` reads source.
    """
    tree = ast.parse(_PY_HELPER.read_text(encoding="utf-8"), filename=str(_PY_HELPER))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Assign):
            continue
        if not any(
            isinstance(t, ast.Name) and t.id == "REQUIRED_ENDPOINTS"
            for t in node.targets
        ):
            continue
        assert isinstance(node.value, ast.Dict), "REQUIRED_ENDPOINTS is not a dict"
        return {
            k.value
            for k in node.value.keys
            if isinstance(k, ast.Constant) and isinstance(k.value, str)
        }
    raise AssertionError(f"REQUIRED_ENDPOINTS not found in {_PY_HELPER.name}")


def _shell_helper_keys() -> set[str]:
    """The ``ENDPOINTS`` associative-array keys in the shell reporter."""
    text = _SH_HELPER.read_text(encoding="utf-8")
    body = re.search(r"declare -A ENDPOINTS=\((.*?)\n\)", text, re.DOTALL)
    assert body, f"ENDPOINTS array not found in {_SH_HELPER.name}"
    keys = set(re.findall(r"\[(\w+)\]=", body.group(1)))
    assert keys, f"ENDPOINTS in {_SH_HELPER.name} parsed as empty"
    return keys


@pytest.mark.parametrize("parameter", sorted(_declared_parameters()))
def test_every_endpoint_parameter_is_deployed_or_deprecated(parameter: str) -> None:
    """Universe closure, one parameter at a time."""
    block = _declared_parameters()[parameter]
    in_python = parameter in _python_helper_keys()
    deprecated = _is_deprecated(block)

    if deprecated:
        assert not in_python, (
            f'{parameter} is marked DEPRECATED with Default "false" in '
            f"{_TEMPLATE.name}, but {_PY_HELPER.name} still lists it, so the helper "
            "would report it as 'missing — will create' for an endpoint nothing needs. "
            "Drop it from REQUIRED_ENDPOINTS, or un-deprecate the parameter."
        )
        return

    assert in_python, (
        f"{parameter} is declared in {_TEMPLATE.name} and is not deprecated, but "
        f"{_PY_HELPER.name}'s REQUIRED_ENDPOINTS does not name it — so the helper never "
        "creates it and nothing says so until a PRIVATE deployment fails at runtime. "
        "Add it with the service short name, or mark the parameter DEPRECATED with "
        'Default: "false" if it is retired.'
    )


def test_the_two_helpers_carry_the_same_list() -> None:
    """One list in two files must not drift; they are read by the same operator."""
    python_keys = _python_helper_keys()
    shell_keys = _shell_helper_keys()
    assert python_keys == shell_keys, (
        "scripts/deploy-vpc-endpoints.py and scripts/check-vpc-endpoints.sh disagree "
        "about which endpoint parameters exist, so the reporter and the deployer would "
        "give different answers for the same stack.\n"
        f"  only in deploy-vpc-endpoints.py: {sorted(python_keys - shell_keys)}\n"
        f"  only in check-vpc-endpoints.sh:  {sorted(shell_keys - python_keys)}"
    )


def test_the_deprecated_arm_is_not_vacuous() -> None:
    """A closure rule nothing exercises is a rule nobody has tested.

    If no parameter is deprecated, ``_is_deprecated`` could be broken — always
    returning False — and every case above would still pass on the other arm.
    """
    deprecated = sorted(
        name for name, block in _declared_parameters().items() if _is_deprecated(block)
    )
    assert deprecated, (
        'no Create*Endpoint parameter is marked DEPRECATED with Default "false", so '
        "the deprecation arm of this closure is untested. If the retired parameters "
        "were removed outright, delete that arm rather than leaving it unexercised."
    )


# --------------------------------------------------------------------------- #
# The image bootstrap's endpoints
# --------------------------------------------------------------------------- #
#
# With DeployInVPC the image bootstrap (ImageBootstrapFunction) is the first function
# a create or an update runs, and it runs in the VPC's private subnets. In a VPC with
# no NAT route every service it calls needs an endpoint before the stack exists, so
# both endpoint tools must create each one by default. The set is read from the
# bootstrap's own source rather than listed here, so a call added to it fails below
# until both tools create its endpoint. Gateway endpoints are created by the template
# when RouteTableIds is set.

_CREATE_SCRIPT = _REPO / "scripts" / "create_vpc_endpoints.sh"
_BOOTSTRAP_SOURCES = (
    _REPO / "lib" / "idp_sdk" / "idp_sdk" / "_core" / "image_bootstrap_handler.py",
    _REPO / "lib" / "idp_sdk" / "idp_sdk" / "_core" / "oci_ecr.py",
)
#: boto3 service name -> VPC endpoint suffix, where the two differ.
_ENDPOINT_OF = {"ecr": "ecr.api"}
_GATEWAY = {"s3", "dynamodb"}
#: Endpoints no function of this release calls: the images are built at publish, not
#: by a CodeBuild project in the stack, the bootstrap uses ECR's API rather than the
#: registry, and Lambda pulls each function's image outside the VPC.
RETIRED_ENDPOINTS = ("codebuild", "ecr.dkr")
_SERVICE_NAME = re.compile(
    r'ServiceName:\s*!Sub\s*"com\.amazonaws\.\$\{AWS::Region\}\.([a-z0-9.-]+)"'
)


def _bootstrap_endpoints() -> set[str]:
    """The endpoint of every service the bootstrap's source names in a client call."""
    services: set[str] = set()
    for path in _BOOTSTRAP_SOURCES:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not node.args:
                continue
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else getattr(func, "id", "")
            )
            first = node.args[0]
            if (
                name == "client"
                and isinstance(first, ast.Constant)
                and isinstance(first.value, str)
            ):
                services.add(first.value)
    return {_ENDPOINT_OF.get(s, s) for s in services}


def _template_resources() -> dict[str, tuple[str, str]]:
    """Endpoint suffix -> (resource block, condition) for every endpoint resource."""
    text = _TEMPLATE.read_text(encoding="utf-8")
    resources = text[text.index("\nResources:") :]
    found: dict[str, tuple[str, str]] = {}
    for block in re.split(r"\n(?=  [A-Za-z0-9]+:\n)", resources):
        match = _SERVICE_NAME.search(block)
        if not match:
            continue
        condition = re.search(r"^    Condition:\s*(\S+)", block, re.MULTILINE)
        found[match.group(1)] = (block, condition.group(1) if condition else "")
    return found


def _parameter_of_condition(condition: str) -> str:
    text = _TEMPLATE.read_text(encoding="utf-8")
    match = re.search(
        rf"^  {re.escape(condition)}:\s*!Equals\s*\[\s*!Ref\s+(\w+)\s*,",
        text,
        re.MULTILINE,
    )
    assert match, f"{condition} is not a Create*Endpoint condition in {_TEMPLATE.name}"
    return match.group(1)


def _bash_array(name: str) -> list[str]:
    text = _CREATE_SCRIPT.read_text(encoding="utf-8")
    match = re.search(rf"^{name}=\((.*?)^\)", text, re.MULTILINE | re.DOTALL)
    assert match, f"{name} not found in {_CREATE_SCRIPT.name}"
    values = re.findall(r'^\s*"([^"]+)"\s*$', match.group(1), re.MULTILINE)
    assert values, f"{name} in {_CREATE_SCRIPT.name} parsed as empty"
    return values


def _python_helper_map() -> dict[str, str]:
    tree = ast.parse(_PY_HELPER.read_text(encoding="utf-8"), filename=str(_PY_HELPER))
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "REQUIRED_ENDPOINTS"
            for t in node.targets
        ):
            assert isinstance(node.value, ast.Dict)
            return {
                k.value: v.value
                for k, v in zip(node.value.keys, node.value.values)
                if isinstance(k, ast.Constant)
                and isinstance(k.value, str)
                and isinstance(v, ast.Constant)
                and isinstance(v.value, str)
            }
    raise AssertionError(f"REQUIRED_ENDPOINTS not found in {_PY_HELPER.name}")


def _run_create_script(tmp_path: Path) -> subprocess.CompletedProcess[str]:
    """A default dry run with an offline ``aws`` stand-in on PATH and no endpoint yet."""
    stub = tmp_path / "aws"
    stub.write_text(
        '#!/bin/sh\ncase "$*" in\n  *describe-route-tables*) echo "rtb-1" ;;\nesac\n',
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    env = {"PATH": f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}"}
    return subprocess.run(
        ["bash", str(_CREATE_SCRIPT), "--vpc-id", "vpc-1", "--subnet-ids", "subnet-a",
         "--security-group-id", "sg-1", "--region", "r", "--dry-run"],
        capture_output=True, text=True, env=env, check=False,
    )  # fmt: skip


def test_the_bootstrap_scan_finds_its_calls() -> None:
    """Non-vacuity: a scan that found nothing would let every test below pass."""
    assert {
        "ecr.api",
        "cloudformation",
        "lambda",
        "s3",
        "kms",
    } <= _bootstrap_endpoints()


@pytest.mark.parametrize("endpoint", sorted(_bootstrap_endpoints()))
def test_the_template_creates_each_bootstrap_endpoint_by_default(endpoint: str) -> None:
    resources = _template_resources()
    assert endpoint in resources, (
        f"the image bootstrap calls {endpoint}, and {_TEMPLATE.name} declares no "
        "endpoint for it, so a stack in a VPC with no NAT route fails at "
        "ImageBootstrapPreflight or ImageBootstrap"
    )
    block, condition = resources[endpoint]
    if endpoint in _GATEWAY:
        assert (
            "VpcEndpointType: Gateway" in block
            and condition == "CreateGatewayEndpoints"
        )
        return
    parameter = _parameter_of_condition(condition)
    declared = _declared_parameters()[parameter]
    assert re.search(r'Default:\s*"true"', declared), (
        f'{parameter} must default to "true": the image bootstrap calls {endpoint} on '
        "every create and update"
    )
    assert _python_helper_map().get(parameter) == endpoint, (
        f"{_PY_HELPER.name}'s REQUIRED_ENDPOINTS must map {parameter} to {endpoint!r}"
    )


@pytest.mark.parametrize("endpoint", sorted(_bootstrap_endpoints()))
def test_the_create_script_creates_each_bootstrap_endpoint_by_default(
    endpoint: str,
) -> None:
    array = "GATEWAY_ENDPOINTS" if endpoint in _GATEWAY else "INTERFACE_ENDPOINTS"
    assert endpoint in _bash_array(array), (
        f"the image bootstrap calls {endpoint}, and {_CREATE_SCRIPT.name} does not create "
        f"it by default ({array}); that script is the one that can run before the stack "
        "exists"
    )


def test_a_default_create_script_run_creates_the_bootstrap_endpoints(tmp_path) -> None:
    result = _run_create_script(tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    created = re.findall(r"^CREATE \w+ +com\.amazonaws\.r\.(\S+)$", result.stdout, re.M)
    assert len(created) == len(set(created)), created
    assert _bootstrap_endpoints() <= set(created), (
        f"a default run did not create {sorted(_bootstrap_endpoints() - set(created))}"
    )
    assert not set(created) & set(RETIRED_ENDPOINTS), created


@pytest.mark.parametrize("endpoint", RETIRED_ENDPOINTS)
def test_no_tool_creates_a_retired_endpoint(endpoint: str) -> None:
    assert endpoint not in _template_resources(), f"{_TEMPLATE.name} creates {endpoint}"
    for array in ("GATEWAY_ENDPOINTS", "INTERFACE_ENDPOINTS"):
        assert endpoint not in _bash_array(array), (
            f"{_CREATE_SCRIPT.name} creates {endpoint}"
        )
    assert endpoint not in _python_helper_map().values()
    assert endpoint not in _bootstrap_endpoints(), (
        f"the image bootstrap calls {endpoint} again; take it out of RETIRED_ENDPOINTS"
    )


def test_a_create_script_run_with_a_failed_endpoint_exits_non_zero(tmp_path) -> None:
    """A real run whose ecr.api create fails: every other endpoint is still tried,
    and the run exits non-zero, so the endpoint is not first missed at deploy time."""
    stub = tmp_path / "aws"
    stub.write_text(
        '#!/bin/sh\ncase "$*" in\n'
        '  *describe-route-tables*) echo "rtb-1" ;;\n'
        "  *com.amazonaws.r.ecr.api*) exit 255 ;;\n"
        '  *create-vpc-endpoint*) echo "vpce-1" ;;\n'
        "esac\n",
        encoding="utf-8",
    )
    stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    env = {"PATH": f"{tmp_path}{os.pathsep}{os.environ.get('PATH', '')}"}
    result = subprocess.run(
        ["bash", str(_CREATE_SCRIPT), "--vpc-id", "vpc-1", "--subnet-ids", "subnet-a",
         "--security-group-id", "sg-1", "--region", "r"],
        capture_output=True, text=True, env=env, check=False,
    )  # fmt: skip
    assert result.returncode != 0, result.stdout
    assert "FAILED to create com.amazonaws.r.ecr.api" in result.stdout
    assert "1 failed" in result.stdout
    assert "CREATE interface com.amazonaws.r.glue" in result.stdout, result.stdout
