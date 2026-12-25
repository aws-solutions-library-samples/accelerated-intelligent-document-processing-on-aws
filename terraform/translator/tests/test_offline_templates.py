"""The per-pull-request gate: every template variant translates offline.

A template change that uses a type, property or intrinsic the translator does
not handle fails here, on the pull request that introduces it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import NoReturn

import pytest
from idp_tf.cli import TEMPLATE_VARIANTS, main
from idp_tf.expand import load_template
from idp_tf.translate import NO_ECHO_CUSTOM_READS

#: Set by ``make terraform-binary-tests`` (a step of ``make terraform-check``, so
#: both CIs) once the gate has filled the cache. There a missing binary or provider
#: is a failure, not a skip: a skip would let these tests stop running unnoticed,
#: which is how they came to run in neither CI.
REQUIRE_TERRAFORM_CACHE = os.environ.get("IDP_REQUIRE_TERRAFORM_CACHE") == "1"


def _no_terraform(reason: str) -> NoReturn:
    """Skip for want of the binary cache, or fail where it is required."""
    if REQUIRE_TERRAFORM_CACHE:
        pytest.fail(f"IDP_REQUIRE_TERRAFORM_CACHE=1, but {reason}")
    pytest.skip(reason)


REPO = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize(("template", "variant"), TEMPLATE_VARIANTS)
def test_template_translates_offline_with_no_failures(
    template, variant, tmp_path, capsys
):
    args = [str(REPO / template), "--offline", "--survey", "--out", str(tmp_path)]
    if variant:
        args += ["--variant", variant]
    rc = main(args)
    out = capsys.readouterr().out
    assert rc == 0, out


@pytest.mark.parametrize("template", ["template.yaml"])
def test_generated_module_carries_the_parameter_map_and_retained_list(
    template, tmp_path
):
    out = tmp_path / "m"
    rc = main(
        [
            str(REPO / template),
            "--offline",
            "--out",
            str(out),
            "--label-template",
            str(REPO / template),
            "--version",
            "0.0.0",
        ]
    )
    assert rc == 0
    meta = json.loads((out / "idp-terraform.json").read_text())
    assert meta["parameters"]["AdminEmail"]["variable"] == "admin_email"
    assert meta["parameters"]["AdminEmail"]["required"] is True
    # idp-cli passes --tags only to a module that names its tags input.
    assert meta["tagsVariable"] == "tags"
    assert any(a.startswith("aws_s3_bucket.") for a in meta["retainedAddresses"])
    versions = (out / "versions.tf").read_text()
    assert "AWSCC_VERSION" not in versions
    variables = (out / "variables.tf").read_text()
    assert "length(var.stack_name) <= 25" in variables


def test_every_directory_reader_is_in_the_standard_template():
    """TERRAFORM_DIRECTORY_READERS names real functions; a rename fails here."""
    from idp_tf.translate import TERRAFORM_DIRECTORY_READERS

    types_by_lid = {}
    from idp_tf.expand import expand, load_template, offline_placeholders

    template = expand(offline_placeholders(load_template(REPO / "template.yaml")))
    for lid, res in template["Resources"].items():
        types_by_lid[lid] = res["Type"]
    for lid in TERRAFORM_DIRECTORY_READERS:
        assert types_by_lid.get(lid) == "AWS::Lambda::Function", lid


# ------------------------------------------------------------------ helpers
RESOURCE_BLOCK = re.compile(r'^(resource|data) "([a-z0-9_]+)" "([a-z0-9_]+)" \{', re.M)
MODULE_BLOCK = re.compile(r'^module "([a-z0-9_]+)" \{', re.M)
DEPENDS_ON = re.compile(r"^\s*depends_on\s+= \[(.*?)\]", re.M | re.S)


def _translate(out: Path, variant: str | None = None) -> Path:
    args = [
        str(REPO / "template.yaml"),
        "--offline",
        "--out",
        str(out),
        "--label-template",
        str(REPO / "template.yaml"),
        "--version",
        "0.0.0",
    ]
    if variant:
        args += ["--variant", variant]
    assert main(args) == 0
    return out


def _modules(root: Path) -> list[Path]:
    """The root module and every nested module directory under it."""
    return [root, *sorted(p for p in (root / "modules").glob("*") if p.is_dir())]


def _module_text(module: Path) -> str:
    return "\n".join(p.read_text() for p in sorted(module.glob("*.tf")))


@pytest.fixture(scope="module")
def standard_module(tmp_path_factory) -> Path:
    return _translate(tmp_path_factory.mktemp("std") / "m")


@pytest.fixture(scope="module")
def variant_trees(tmp_path_factory):
    """``get(variant)``: that variant's generated module, translated once per
    module (per xdist worker) and shared by every test that only reads it, rather
    than translated again for each. A test that changes the translation's inputs
    (a region, a monkeypatched table) or writes into the tree must call
    ``_translate`` itself."""
    cache: dict[str | None, Path] = {}

    def get(variant: str | None) -> Path:
        if variant not in cache:
            out = tmp_path_factory.mktemp(f"variant-{variant or 'standard'}") / "m"
            cache[variant] = _translate(out, variant)
        return cache[variant]

    return get


# ----------------------------------------------- dangling dependency (govcloud)
def _cached_terraform() -> tuple[Path, Path] | None:
    """A terraform binary and provider cache left by ``make terraform-check``."""
    cache = Path(
        os.environ.get("TERRAFORM_CHECK_CACHE", "~/.cache/idp-terraform-check")
    ).expanduser()
    # The oldest cached release, by version number (a string sort puts 1.7.5
    # after 1.17.1): the floor `required_version` admits, which is the release
    # the deployments still to be upgraded are most likely to be running.
    found = sorted(
        cache.glob("bin/terraform/*/*/terraform"),
        key=lambda p: tuple(int(n) for n in p.parents[1].name.split(".")),
    )
    plugins = cache / "plugins"
    if not found or not (plugins / "registry.terraform.io").is_dir():
        return None
    return found[0], plugins


@pytest.mark.parametrize("variant", [v for t, v in TEMPLATE_VARIANTS])
def test_every_depends_on_names_a_declared_resource(variant, variant_trees):
    """A planned dependency must name something the module actually declares.

    The GovCloud transform sets ``WebUIBucket.WebsiteConfiguration`` to
    ``AWS::NoValue``. The bucket mapper's emitter wrote nothing for it while its
    planner still added a dependency on the website configuration, so every
    dependant of the bucket named an undeclared resource. The translation
    succeeded; only ``terraform validate`` refused the module.
    """
    root = variant_trees(variant)
    dangling = []
    for module in _modules(root):
        text = _module_text(module)
        declared = {f"{t}.{n}" for kind, t, n in RESOURCE_BLOCK.findall(text)}
        declared |= {
            f"data.{t}.{n}"
            for kind, t, n in RESOURCE_BLOCK.findall(text)
            if kind == "data"
        }
        declared |= {f"module.{n}" for n in MODULE_BLOCK.findall(text)}
        for body in DEPENDS_ON.findall(text):
            for ref in re.findall(r"[a-z][a-z0-9_.]*", body):
                if ref not in declared:
                    dangling.append(f"{module.relative_to(root)}: {ref}")
    assert not dangling, sorted(set(dangling))[:20]


def test_the_govcloud_module_validates_when_terraform_is_cached(tmp_path):
    """Runs ``terraform validate`` offline on the GovCloud module.

    Uses the binary and provider cache ``make terraform-check`` leaves behind;
    with none present this is skipped, and ``make terraform-check`` (which
    validates every variant on every pinned binary) remains the gate.
    """
    cached = _cached_terraform()
    if cached is None:
        _no_terraform(
            "no cached terraform binary and providers; run `make terraform-check`"
        )
    exe, plugins = cached
    root = _translate(tmp_path / "m", "govcloud")
    gate = _load_gate()
    (root / gate.OVERRIDE_FILE).write_text(gate.override_tf(gate.gate_providers([])))
    env = {**os.environ, "TF_IN_AUTOMATION": "1", "CHECKPOINT_DISABLE": "1"}
    env.pop("TF_CLI_ARGS", None)
    init = subprocess.run(  # nosec B603 - fixed argv, no shell
        [
            str(exe),
            "init",
            "-backend=false",
            "-input=false",
            "-no-color",
            f"-plugin-dir={plugins}",
        ],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if init.returncode != 0:
        _no_terraform(
            f"offline init failed (provider cache incomplete?): {init.stderr}"
        )
    validate = subprocess.run(  # nosec B603 - fixed argv, no shell
        [str(exe), "validate", "-json", "-no-color"],
        cwd=root,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    report = json.loads(validate.stdout)
    errors = [d for d in report["diagnostics"] if d["severity"] == "error"]
    assert report["valid"] and not errors, errors[:5]


def _load_gate():
    import importlib.util

    script = REPO / "scripts" / "terraform_check.py"
    spec = importlib.util.spec_from_file_location("_terraform_check_gate", script)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# ------------------------------------------------------------------ IAM roles
def _attr(body: str, name: str, value: str) -> bool:
    """Whether ``body`` sets ``name = value`` on a line of its own. The written
    module is laid out by ``terraform fmt``'s rules, so the ``=`` may be padded
    to align with its neighbours."""
    return re.search(rf"^\s*{name}\s+= {re.escape(value)}$", body, re.M) is not None


ROLE_BLOCK = re.compile(
    r'^resource "aws_iam_role" "([a-z0-9_]+)" \{\n(.*?)\n\}\n', re.M | re.S
)
DEFAULT_NAME = re.compile(
    r'^\s*name\s+= "\$\{substr\("(?P<pair>[^"]+)", 0, (?P<n>\d+)\)\}-'
    r'\$\{substr\(md5\("(?P=pair)(?P<region>-\$\{local\.pseudo\.region\})?"\), 0, 8\)\}"$',
    re.M,
)
NESTED_STACK_NAME = re.compile(
    r'module "([a-z0-9_]+)" \{.*?\n\s*stack_name\s+= "([^"]+)"', re.S
)


def _module_stack_names(root: Path, stack: str) -> dict[Path, str]:
    """``{module dir: its var.stack_name}`` for a root deployed as ``stack``."""
    names = {root: stack}
    pending = [root]
    while pending:
        module = pending.pop()
        for child, expr in NESTED_STACK_NAME.findall((module / "main.tf").read_text()):
            child_dir = module / "modules" / child
            if child_dir.is_dir() or (root / "modules" / child).is_dir():
                child_dir = (
                    child_dir if child_dir.is_dir() else root / "modules" / child
                )
                names[child_dir] = expr.replace("${var.stack_name}", names[module])
                pending.append(child_dir)
    return names


RETAINED_NAME = re.compile(
    r'^\s*name\s+= "\$\{substr\("(?P<pair>[^"]+)", 0, (?P<n>\d+)\)\}-'
    r'\$\{substr\(md5\("(?P=pair)-\$\{local\.pseudo\.region\}"\), 0, 8\)\}-'
    r'\$\{time_static\.[a-z0-9_]+(?:\[0\])?\.unix\}"$',
    re.M,
)


#: The region names are evaluated for; any region gives the same prefix.
REGION = "us-west-2"


def _evaluate_name(body: str, stack: str) -> str | None:
    m = RETAINED_NAME.search(body)
    if m:
        pair = m["pair"].replace("${var.stack_name}", stack)
        digest = hashlib.md5(f"{pair}-{REGION}".encode()).hexdigest()[:8]  # nosec B324 - mirrors HCL md5()
        return f"{pair[: int(m['n'])]}-{digest}-1767225600"  # a 10-digit unix time
    m = DEFAULT_NAME.search(body)
    if m:
        pair = m["pair"].replace("${var.stack_name}", stack)
        hashed = f"{pair}-{REGION}" if m["region"] else pair
        digest = hashlib.md5(hashed.encode()).hexdigest()[:8]  # nosec B324 - mirrors HCL md5()
        return f"{pair[: int(m['n'])]}-{digest}"
    m = re.search(r'^\s*name\s+= "([^"$]*\$\{var\.stack_name\}[^"]*)"$', body, re.M)
    if m and "${" not in m[1].replace("${var.stack_name}", ""):
        return m[1].replace("${var.stack_name}", stack)
    return None


def test_every_role_is_named_after_the_stack_and_takes_the_boundary(standard_module):
    """A deploying role scoped to ``role/<stack prefix>*`` can manage every role.

    Left unnamed, the provider names a role ``terraform-<timestamp>``, which such
    a role may neither create nor pass. Each role must also carry the
    permissions boundary when ``PermissionsBoundaryArn`` is set, the bridge role
    the translator adds included.
    """
    stack = "idp-longest-stack-nam25"  # the variable's length limit is 25
    assert len(stack) <= 25
    names: dict[str, str] = {}
    problems = []
    for module, module_stack in _module_stack_names(standard_module, stack).items():
        text = _module_text(module)
        for label, body in ROLE_BLOCK.findall(text):
            where = f"{module.relative_to(standard_module)}:{label}"
            name = _evaluate_name(body, module_stack)
            if name is None:
                problems.append(f"{where}: name is not derived from the stack name")
                continue
            if not name.startswith(stack):
                problems.append(f"{where}: {name} does not start with {stack}")
            if len(name) > 64:
                problems.append(f"{where}: {name} is longer than IAM's 64")
            if name in names:
                problems.append(f"{where}: {name} is also {names[name]}")
            names[name] = where
            if not re.search(
                r"^\s*permissions_boundary\s+= .*var\.permissions_boundary_arn",
                body,
                re.M,
            ):
                problems.append(f"{where}: no permissions_boundary")
            if not _attr(body, "create_before_destroy", "true"):
                problems.append(f"{where}: a rename would delete before creating")
            generated = "md5(" in body or "time_static." in body
            if generated and not _attr(body, "ignore_changes", "[name, name_prefix]"):
                # A generated name is kept for the role's life: replacing a role
                # replaces the custom resources' dependants (see aws_mappers).
                problems.append(f"{where}: a generated name could be changed")
    assert names, "no aws_iam_role found"
    assert not problems, problems[:20]


def test_every_bridge_takes_the_stack_key_and_logs_to_the_logging_bucket(
    standard_module,
):
    """The bridge mirrors the template: its log group is encrypted with the key
    the template's log groups use, and its bucket's access logs go to the
    template's logging bucket. Nested templates have no logging bucket, so
    theirs arrive from the root through the translator's own variables, and
    the root's key needs its DependsOn on the stack-name check left out, or the
    bridge waits for a custom resource it has to run itself (a cycle that
    `terraform validate` reports)."""
    bridges = sorted(standard_module.rglob("bridge.tf"))
    assert len(bridges) > 1, bridges
    # The deployment key: the supplied CustomerManagedKmsKeyArn, else the key
    # the stack creates (#2016).
    root_key = (
        "(local.c_use_supplied_kms_key ? var.customer_managed_kms_key_arn : "
        "one(aws_kms_key.customer_managed_encryption_key[*].arn))"
    )
    for bridge in bridges:
        text = bridge.read_text()
        where = bridge.relative_to(standard_module)
        kms = re.search(r"^\s*kms_key_id\s*=\s*(\S.*?)\s*$", text, re.M)
        assert kms, f"{where}: the bridge log group is not encrypted"
        target = re.search(r"^\s*target_bucket\s*=\s*(\S+)$", text, re.M)
        assert target, f"{where}: the bridge bucket has no access logging"
        # The bridge bucket takes the same key as the bridge log group.
        bucket_key = re.search(r"^\s*kms_master_key_id\s*=\s*(\S.*?)\s*$", text, re.M)
        assert bucket_key, f"{where}: the bridge bucket is not encrypted with a key"
        assert bucket_key.group(1) == kms.group(1), where
        if bridge.parent == standard_module:
            assert kms.group(1) == root_key
            assert target.group(1) == "aws_s3_bucket.logging_bucket.id"
        else:
            assert kms.group(1).startswith("var."), (where, kms.group(1))
            assert target.group(1) == "var.cfn_bridge_access_log_bucket"
    main_tf = (standard_module / "main.tf").read_text()
    # The resource directory is in the bridge bucket, so a function that reads
    # it must be able to decrypt it.
    readers = re.findall(
        r'resource "aws_iam_role_policy" "\w+_tf_directory" \{(.*?)\n\}\n',
        main_tf,
        re.S,
    )
    assert readers
    for body in readers:
        assert '"kms:Decrypt"' in body and root_key in body, body
    for name in ("cfn_bridge_kms_key_arn", "cfn_bridge_access_log_bucket"):
        assert re.search(rf"^\s*{name}\s+= (?!null)", main_tf, re.M), name
    key = re.search(
        r'resource "aws_kms_key" "customer_managed_encryption_key" \{(.*?)\n\}\n',
        main_tf,
        re.S,
    )
    assert key and "is_stackname_length_ok" not in key.group(1)


_LOCAL_LINE = re.compile(r"^\s+(c_\w+)\s+= (.*)$", re.M)
_LOCAL_REF = re.compile(r"\blocal\.(c_\w+)\b")


def test_the_root_bridge_is_in_the_vpc_exactly_when_deploy_in_vpc_is_true(
    standard_module, tmp_path
):
    """#2737: Terraform evaluates the root bridge's ``vpc_config`` guard and its
    VPC access grant's ``for_each`` with ``deploy_in_vpc`` true and false: one
    block and the grant keyed by the policy's name when true, neither when false.
    The guard's conditions and the module's variables are copied out, and the
    partition is stubbed, so nothing reads AWS. Skipped without the binary cache
    ``make terraform-check`` leaves."""
    text = (standard_module / "bridge.tf").read_text()
    fn = text[text.index('resource "aws_lambda_function" "cfn_bridge" {') :]
    fn = fn[: fn.index("\n}\n")]
    guards = re.findall(r'dynamic "vpc_config" \{\s*for_each = (.*)$', fn, re.M)
    assert guards == ["(local.c_deploy_in_vpc) ? [1] : []"], guards
    assert "subnet_ids         = var.private_subnet_ids" in fn
    assert "security_group_ids = [var.lambda_security_group_id]" in fn
    grant = re.search(
        r'resource "aws_iam_role_policy_attachment" "cfn_bridge_vpc" \{\s*'
        r"for_each\s+= (.*)$",
        text,
        re.M,
    )
    assert grant, "the bridge role has no VPC access grant"
    cached = _cached_terraform()
    if cached is None:
        _no_terraform("no cached terraform binary; run `make terraform-check`")
    exe, _ = cached
    defined = dict(_LOCAL_LINE.findall((standard_module / "locals.tf").read_text()))
    wanted = {"pseudo": '{ partition = "aws" }'}
    todo = _LOCAL_REF.findall(guards[0] + grant.group(1))
    while todo:
        name = todo.pop()
        if name not in wanted:
            wanted[name] = defined[name]
            todo += _LOCAL_REF.findall(defined[name])
    (tmp_path / "variables.tf").write_text(
        (standard_module / "variables.tf").read_text()
    )
    (tmp_path / "locals.tf").write_text(
        "locals {\n" + "".join(f"  {k} = {v}\n" for k, v in wanted.items()) + "}\n"
    )
    env = {**os.environ, "TF_IN_AUTOMATION": "1", "CHECKPOINT_DISABLE": "1"}
    env.pop("TF_CLI_ARGS", None)
    subprocess.run(  # nosec B603 - fixed argv, no shell
        [str(exe), "init", "-backend=false", "-input=false", "-no-color"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        check=True,
    )
    query = f"jsonencode({{blocks = {guards[0]}, grants = keys({grant.group(1)})}})\n"

    def evaluate(deploy_in_vpc: str) -> dict:
        argv = [str(exe), "console", "-var", "stack_name=idp"]
        argv += ["-var", "admin_email=a@example.com"]
        argv += ["-var", f"deploy_in_vpc={deploy_in_vpc}"]
        run = subprocess.run(  # nosec B603 - fixed argv, no shell
            argv,
            cwd=tmp_path,
            env=env,
            input=query,
            capture_output=True,
            text=True,
            check=True,
        )
        return json.loads(json.loads(run.stdout.strip()))

    assert evaluate("true") == {
        "blocks": [1],
        "grants": ["AWSLambdaVPCAccessExecutionRole"],
    }
    assert evaluate("false") == {"blocks": [], "grants": []}


def test_translation_is_deterministic(standard_module, tmp_path):
    """Translating twice gives identical files, so a re-plan after the role
    rename is empty: nothing in a name depends on when it was generated."""
    again = _translate(tmp_path / "again")
    first = {
        p.relative_to(standard_module): p.read_bytes()
        for p in standard_module.rglob("*")
        if p.is_file()
    }
    second = {
        p.relative_to(again): p.read_bytes() for p in again.rglob("*") if p.is_file()
    }
    assert first.keys() == second.keys()
    differing = [str(k) for k in first if first[k] != second[k]]
    assert not differing, differing


def test_a_retained_role_keeps_its_name_and_cannot_collide_on_redeploy(
    standard_module,
):
    """A delete keeps a retained role, so its name carries a creation-time
    suffix (as a retained table's does) and later name changes are ignored
    rather than replacing a resource CloudFormation keeps."""
    meta = json.loads((standard_module / "idp-terraform.json").read_text())
    retained = [a for a in meta["retainedAddresses"] if ".aws_iam_role." in a]
    assert retained, "the template no longer retains a role; drop this test"
    for address in retained:
        *path, _, label = address.split(".")
        # module.<a>.module.<b>.aws_iam_role.<label> -> modules/<a>/modules/<b>
        module = standard_module
        for name in path[1::2]:
            module = module / "modules" / name
        bodies = dict(ROLE_BLOCK.findall(_module_text(module)))
        body = bodies[label]
        assert RETAINED_NAME.search(body), (address, body)
        assert _attr(body, "ignore_changes", "[name, name_prefix]"), address


def test_a_permission_granted_to_a_role_survives_the_role_being_replaced(
    standard_module,
):
    """Roles are replaced create-before-destroy, and Terraform applies that order
    to every dependant replaced with them. A Lambda permission whose principal is
    a role is replaced whenever the role is, so a fixed `statement_id` makes the
    new permission collide with the old one (409) while both exist. Measured on
    a live upgrade that renamed every role."""
    problems = []
    for module in _modules(standard_module):
        text = _module_text(module)
        for m in re.finditer(
            r'^resource "aws_lambda_permission" "(\w+)" \{\n(.*?)^\}', text, re.M | re.S
        ):
            body = m.group(2)
            if re.search(r"^\s*principal\s+= aws_iam_role\.", body, re.M) and re.search(
                r"^\s*statement_id\s+= ", body, re.M
            ):
                problems.append(f"{module.name}: {m.group(1)}")
    assert not problems, problems[:20]


def test_every_function_url_caller_keeps_both_invoke_actions(standard_module):
    """The Lambda guide requires lambda:InvokeFunctionUrl and lambda:InvokeFunction
    for an AWS_IAM function URL caller. scripts/tests/test_function_url_invoke_grants.py
    holds that in the templates; this holds it in the generated module, for every
    statement naming the function behind an aws_lambda_function_url."""
    checked = 0
    problems = []
    for module in _modules(standard_module):
        text = _module_text(module)
        targets = re.findall(
            r'^resource "aws_lambda_function_url" "\w+" \{\n'
            r"\s*function_name\s+= aws_lambda_function\.(\w+)\.function_name",
            text,
            re.M,
        )
        for target in targets:
            for m in re.finditer(
                r'"Action"\s+= (\[[^\]]*\]|"[^"]*")\n\s*"Resource"\s+= '
                rf"aws_lambda_function\.{target}\.arn\n",
                text,
            ):
                checked += 1
                actions = set(re.findall(r'"(lambda:[A-Za-z*]+)"', m.group(1)))
                if actions != {"lambda:InvokeFunction", "lambda:InvokeFunctionUrl"}:
                    problems.append(f"{module.name}: {target}: {sorted(actions)}")
    assert checked, "no function URL caller found in the generated module"
    assert not problems, problems


# ------------------------------------------------- partition independence
@pytest.mark.parametrize("variant", [None, "headless", "govcloud"])
def test_the_module_does_not_depend_on_the_region_sam_is_given(
    variant, tmp_path, monkeypatch
):
    """SAM is handed a fixed session region because it refuses to run without
    one. Nothing it emits may depend on which: a module built with a
    commercial region must be byte-identical to one built with a GovCloud
    region, or the GovCloud module carries commercial ARNs and policies."""
    import idp_tf.expand as expand

    built = {}
    for region in ("us-east-1", "us-gov-west-1"):
        monkeypatch.setattr(expand, "SAM_REGION", region)
        built[region] = _translate(tmp_path / region, variant)
    a, b = built["us-east-1"], built["us-gov-west-1"]
    files_a = sorted(p.relative_to(a) for p in a.rglob("*") if p.is_file())
    files_b = sorted(p.relative_to(b) for p in b.rglob("*") if p.is_file())
    assert files_a == files_b
    differing = [
        str(f) for f in files_a if (a / f).read_bytes() != (b / f).read_bytes()
    ]
    assert not differing, differing


_SOURCE_TEMPLATES = [
    REPO / "template.yaml",
    *sorted(REPO.glob("nested/*/template.yaml")),
    *sorted(REPO.glob("patterns/*/template.yaml")),
]
_PARTITION_SUFFIX = re.compile(r"\.amazonaws\.com(?!\.cn)\b")
_HCL_STRING = re.compile(r'"((?:[^"\\]|\\.)*)"')


@pytest.mark.parametrize("variant", [None, "headless", "govcloud"])
def test_the_generated_module_names_no_partition(variant, variant_trees):
    """The generated counterpart of `make check-arn-partitions`, which reads only
    the CloudFormation templates. No `arn:aws:` may appear at all; an
    `amazonaws.com` literal may appear only where the template author wrote that
    exact string (the per-partition Cognito principals, the content security
    policy), which the template gate already rules on."""
    authored = "\n".join(p.read_text() for p in _SOURCE_TEMPLATES)
    root = variant_trees(variant)
    problems = []
    for f in sorted(root.rglob("*.tf")):
        for n, line in enumerate(f.read_text().splitlines(), 1):
            where = f"{f.relative_to(root)}:{n}"
            if "arn:aws:" in line:
                problems.append(f"{where}: arn:aws: literal")
            for literal in _HCL_STRING.findall(line):
                if _PARTITION_SUFFIX.search(literal) and literal not in authored:
                    problems.append(f"{where}: {literal[:80]}")
    assert not problems, problems[:20]


def test_only_account_wide_names_carry_the_region(standard_module):
    """IAM role, policy and instance-profile names are unique across an account,
    so the same stack name in two regions would collide; the region joins their
    hash. Every other generated name is unique within a region, and adding the
    region there would rename, and so replace, a function or table on upgrade."""
    roles, others = 0, []
    for module in _modules(standard_module):
        text = _module_text(module)
        for m in re.finditer(
            r'^resource "(\w+)" "(\w+)" \{\n(.*?)^\}', text, re.M | re.S
        ):
            kind, label, body = m.groups()
            for line in re.findall(r"^\s*name\s+= .*md5\(.*$", body, re.M):
                regional = "local.pseudo.region" in line
                if kind in (
                    "aws_iam_role",
                    "aws_iam_policy",
                    "aws_iam_instance_profile",
                ):
                    roles += 1
                    assert regional, f"{module.name}:{label}"
                elif regional:
                    others.append(f"{module.name}:{kind}.{label}")
    assert roles, "no generated role names found"
    assert not others, others[:10]


# ------------------------------------------------------------- template Rules
def _template_rules() -> tuple[dict, dict]:
    from idp_tf.cli import load_template

    t = load_template(REPO / "template.yaml")
    return t["Parameters"], t["Rules"]


def test_every_template_rule_becomes_a_plan_time_refusal(standard_module):
    """Each of template.yaml's Rules is one terraform_data whose preconditions
    carry its assertions' descriptions, one each, in order."""
    from idp_tf import hcl

    _, rules = _template_rules()
    assert rules
    text = (standard_module / "rules.tf").read_text()
    blocks = re.findall(
        r'^resource "terraform_data" "(cfn_rule_\w+)" \{\n(.*?)\n\}\n',
        text,
        re.M | re.S,
    )
    assert [name for name, _ in blocks] == ["cfn_rule_" + hcl.snake(r) for r in rules]
    for (_, body), spec in zip(blocks, rules.values(), strict=True):
        messages = re.findall(r"error_message = (.*)", body)
        assert messages == [
            hcl.string(a["AssertDescription"]) for a in spec["Assertions"]
        ]


def test_the_nested_vpc_condition_input_is_known_at_plan(standard_module):
    """DeployInVPCRequiresParams refuses an empty VpcId when DeployInVPC holds,
    so the stacks whose conditions only ask whether VpcId is empty are given a
    known stand-in and a VPC created in the same apply can be planned."""
    main_tf = (standard_module / "main.tf").read_text()
    # The multi-document-discovery stack took VpcId only for its CodeBuild image
    # build, which is gone, so the pattern stack is the one left.
    for name in ("patternstack",):
        start = main_tf.index(f'module "{name}" {{')
        block = main_tf[start : main_tf.index("\n}\n", start)]
        assert _attr(block, "vpc_id__cond", '(local.c_deploy_in_vpc ? "present" : "")')
        assert _attr(block, "vpc_id", '(local.c_deploy_in_vpc ? var.vpc_id : "")')


#: A value other than the rule's literal for each rule parameter that carries an
#: ``AllowedPattern``, which a generated ``x-<name>`` would fail, so the plan would
#: refuse the variable instead of evaluating the rule.
RULE_PATTERN_SAMPLES = {
    "CognitoEmailSesIdentityArn": "arn:aws:ses:us-east-1:123456789012:identity/example.com",
    "CognitoEmailFromAddress": "idp@example.com",
    "FeaturePlatformSimulatorControlEndpoint": (
        "https://abc123def456.lambda-url.us-east-1.on.aws/"
    ),
    "FeaturePlatformSimulatorControlFunctionArn": (
        "arn:aws:lambda:us-east-1:123456789012:function:simulator-control"
    ),
}


def _pattern_sample(name: str, pattern: str, literal: str) -> str:
    assert name in RULE_PATTERN_SAMPLES, (
        f"{name} has an AllowedPattern and a rule reads it: add a value matching "
        f"{pattern!r} to RULE_PATTERN_SAMPLES"
    )
    sample = RULE_PATTERN_SAMPLES[name]
    assert re.fullmatch(pattern, sample) and sample != literal, (name, sample)
    return sample


def _rule_cases(params: dict, rules: dict) -> list[tuple[str, dict, set]]:
    """(label, parameter values, descriptions CloudFormation would refuse with)
    for the defaults, every rule active and satisfied, and each assertion
    violated with the rest of its rule satisfied. The refusals come from
    CloudFormation's semantics evaluated here, not from the translator."""

    def value(env, node):
        if isinstance(node, str):
            return node
        return env.get(node["Ref"], str(params[node["Ref"]].get("Default", "")))

    def holds(env, node):
        ((fn, arg),) = node.items()
        if fn == "Fn::Equals":
            return value(env, arg[0]) == value(env, arg[1])
        assert fn == "Fn::Not", f"extend this evaluator for {fn}"
        return not holds(env, arg[0])

    def assign(node, env, want=True):
        ((fn, arg),) = node.items()
        if fn == "Fn::Not":
            return assign(arg[0], env, not want)
        ref, lit = (arg[0], arg[1]) if isinstance(arg[1], str) else (arg[1], arg[0])
        p = ref["Ref"]
        allowed = params[p].get("AllowedValues")
        if want:
            env[p] = lit
        elif allowed:
            env[p] = next(a for a in allowed if a != lit)
        elif "AllowedPattern" in params[p]:
            env[p] = _pattern_sample(p, params[p]["AllowedPattern"], lit)
        else:
            env[p] = f"x-{p}"

    def refused(env):
        return {
            a["AssertDescription"]
            for spec in rules.values()
            if "RuleCondition" not in spec or holds(env, spec["RuleCondition"])
            for a in spec["Assertions"]
            if not holds(env, a["Assert"])
        }

    valid: dict = {}
    for spec in rules.values():
        if "RuleCondition" in spec:
            assign(spec["RuleCondition"], valid)
        for a in spec["Assertions"]:
            assign(a["Assert"], valid)
    cases = [("defaults", {}), ("every rule active and satisfied", dict(valid))]
    for name, spec in rules.items():
        for i, a in enumerate(spec["Assertions"]):
            env = dict(valid)
            assign(a["Assert"], env, want=False)
            cases.append((f"{name}[{i}]", env))
    return [(label, env, refused(env)) for label, env in cases]


def test_each_rule_refuses_its_combination_at_plan_when_terraform_is_cached(
    standard_module, tmp_path
):
    """Plans the generated root variables and rules with each case of
    ``_rule_cases`` and compares the refusals with CloudFormation's. Skipped
    without the binary cache ``make terraform-check`` leaves."""
    from idp_tf.translate import variable_name

    cached = _cached_terraform()
    if cached is None:
        _no_terraform(
            "no cached terraform binary and providers; run `make terraform-check`"
        )
    exe, _ = cached
    for name in ("variables.tf", "rules.tf"):
        (tmp_path / name).write_text((standard_module / name).read_text())
    env = {**os.environ, "TF_IN_AUTOMATION": "1", "CHECKPOINT_DISABLE": "1"}
    env.pop("TF_CLI_ARGS", None)
    subprocess.run(  # nosec B603 - fixed argv, no shell
        [str(exe), "init", "-backend=false", "-input=false", "-no-color"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        check=True,
    )
    params, rules = _template_rules()
    cases = _rule_cases(params, rules)
    assert sum(1 for _, _, want in cases if want) == sum(
        len(s["Assertions"]) for s in rules.values()
    )
    wrong = []
    for label, values, want in cases:
        argv = [str(exe), "plan", "-input=false", "-no-color", "-json"]
        values = {"AdminEmail": "a@example.com", **values}
        argv += ["-var", "stack_name=idp"]
        for p, v in values.items():
            argv += ["-var", f"{variable_name(p)}={v}"]
        run = subprocess.run(  # nosec B603 - fixed argv, no shell
            argv, cwd=tmp_path, env=env, capture_output=True, text=True, check=False
        )
        got, other = set(), []
        for line in run.stdout.splitlines():
            msg = json.loads(line)
            diag = msg.get("diagnostic", {})
            if msg.get("type") != "diagnostic" or diag["severity"] != "error":
                continue
            if diag["summary"] == "Resource precondition failed":
                got.add(diag["detail"])
            else:
                other.append(diag["summary"])
        if got != want or other or (run.returncode == 0) != (not want):
            wrong.append((label, run.returncode, sorted(got), sorted(want), other))
    assert not wrong, wrong


@pytest.mark.parametrize("variant", [v for t, v in TEMPLATE_VARIANTS])
def test_only_the_stage_destination_drops_the_log_group_arn_suffix(
    variant, variant_trees
):
    """#2006: in every published variant, an API Gateway stage's access-log
    destination names the log group's ARN as the provider reads it back, without
    CloudFormation's ``:*``, and every other use of a log group's ARN keeps the
    suffix (an IAM statement on a log group's streams needs it)."""
    root = variant_trees(variant)
    arn_use = re.compile(r"aws_cloudwatch_log_group\.[a-z0-9_]+(\[\*\])?\.arn")
    bare, suffixed = [], 0
    for module in _modules(root):
        for line in _module_text(module).splitlines():
            if not arn_use.search(line):
                continue
            if re.search(r"\.arn\)?\}:\*", line):
                suffixed += 1
            else:
                bare.append(line.strip())
    stages = [
        line.strip()
        for module in _modules(root)
        for block in re.split(r"\n(?=resource )", _module_text(module))
        if block.startswith('resource "aws_api_gateway_stage"')
        for line in block.splitlines()
        if "destination_arn" in line
    ]
    assert all(not s.endswith(':*"') for s in stages), stages
    assert bare == [s for s in stages if arn_use.search(s)], bare
    assert suffixed > 0


# ------------------------------------- security headers round trip (#1997)
def _security_header_members() -> list[str]:
    """Every member of ``security_headers_config`` in the vendored awscc schema."""
    schema = json.loads((REPO / "terraform/translator/schemas/awscc.json").read_text())
    (provider,) = [
        v
        for v in schema["provider_schemas"].values()
        if "awscc_cloudfront_response_headers_policy" in v["resource_schemas"]
    ]
    config = provider["resource_schemas"]["awscc_cloudfront_response_headers_policy"][
        "block"
    ]["attributes"]["response_headers_policy_config"]["nested_type"]["attributes"]
    return sorted(config["security_headers_config"]["nested_type"]["attributes"])


def _braced(text: str, opener: str) -> str:
    """The ``{...}`` object that ``opener`` (ending in ``{``) starts in ``text``."""
    # The written module pads `=` to align with its neighbours (terraform fmt).
    found = re.search(re.escape(opener).replace(r"\ =", r"\s+="), text)
    assert found, f"{opener!r} not found"
    start = found.end() - 1
    depth = 0
    for i, ch in enumerate(text[start:], start):
        depth += {"{": 1, "}": -1}.get(ch, 0)
        if depth == 0:
            return text[start : i + 1]
    raise AssertionError(f"unbalanced object after {opener!r}")


@pytest.mark.parametrize("variant", [v for t, v in TEMPLATE_VARIANTS])
def test_every_security_header_the_policy_can_carry_is_set(variant, variant_trees):
    """#1997: the template sets every ``SecurityHeadersConfig`` member, which on
    the awscc path kept an empty object (which Cloud Control refuses on update)
    out of state. The aws mapping must carry each of them as its block, so a
    deployment adopted from awscc keeps every header it had; the members are
    read from the vendored awscc schema, the registry's list of them."""
    members = _security_header_members()
    assert "xss_protection" in members, members
    blocks = [
        block
        for module in _modules(variant_trees(variant))
        for block in re.split(r"\n(?=resource |data |module )", _module_text(module))
        if block.startswith('resource "aws_cloudfront_response_headers_policy"')
    ]
    # Only the standard variant serves the UI through CloudFront (headless has
    # no UI, govcloud serves it through API Gateway).
    assert len(blocks) == (1 if variant is None else 0), len(blocks)
    for block in blocks:
        config = _braced(block, "security_headers_config {")
        unset = [m for m in members if not re.search(rf"^\s*{m} \{{", config, re.M)]
        assert not unset, unset
        # The header the template documents: X-XSS-Protection: 0. ModeBlock is
        # named because the provider always sends it, so a CloudFormation stack
        # stores the same policy (parity compares the two).
        xss = _braced(config, "xss_protection {")
        lines = xss[1:-1].strip().splitlines()
        assert sorted(re.sub(r"\s+=", " =", ln.strip()) for ln in lines) == [
            "mode_block = false",
            "override = true",
            "protection = false",
        ], xss


#: Resource and data-source types whose API is CloudFormation's (the
#: ``cloudformation:`` IAM namespace, Cloud Control included). A deployment where a
#: service control policy denies every ``cloudformation:`` action can create none
#: of them, so the module may hold only the label stack, and only behind its switch.
_CLOUDFORMATION_BACKED = re.compile(
    r'^(resource|data) "(awscc_[a-z0-9_]+|aws_cloudformation_[a-z_]+|'
    r'aws_cloudcontrolapi_[a-z_]+)" "([a-z0-9_]+)"',
    re.M,
)


@pytest.mark.parametrize("variant", [v for t, v in TEMPLATE_VARIANTS])
def test_nothing_but_the_switchable_label_needs_cloudformation(variant, variant_trees):
    """Every published variant deploys where ``cloudformation:*`` is denied, once
    the label is turned off: no awscc resource (Cloud Control's actions are in the
    ``cloudformation:`` namespace), no awscc provider requirement, no other
    CloudFormation-backed resource or data source, and the label stack is counted
    on ``enable_cfn_stack_label``. A template change that adds a type with no hand
    mapping fails the translation itself; this guards the generated tree, so a
    mapper or a static file that reintroduces a CloudFormation call fails here."""
    root = variant_trees(variant)
    found = []
    for module in _modules(root):
        text = _module_text(module)
        assert "hashicorp/awscc" not in text, module.relative_to(root)
        for kind, tf_type, name in _CLOUDFORMATION_BACKED.findall(text):
            found.append((str(module.relative_to(root)), kind, tf_type, name))
    assert found == [(".", "resource", "aws_cloudformation_stack", "tf_label")], found
    label = (root / "label.tf").read_text()
    block = label[label.index('resource "aws_cloudformation_stack" "tf_label"') :]
    assert block.split("\n", 2)[1].strip() == (
        "count = var.enable_cfn_stack_label ? 1 : 0"
    ), block[:200]
    manifest = json.loads((root / "idp-terraform.json").read_text())
    assert manifest["usesAwscc"] is False


@pytest.mark.parametrize("variant", [v for t, v in TEMPLATE_VARIANTS])
def test_the_label_resource_changes_when_its_settings_do(variant, variant_trees):
    """CloudFormation performs no update when only a stack's parameter values or
    outputs change, and the aws provider reports that as success, so the label
    stack's one resource must change whenever they do. Otherwise the label keeps
    its first apply's values, and ``idp-cli deploy --terraform`` reads them back as
    the deployment's settings and re-applies them (measured live: an update that
    changed ConfigurationPreset left the label on the old preset, and the next
    deploy without --parameters planned to restore it)."""
    label = (variant_trees(variant) / "label.tf").read_text()
    start = label.index("TerraformDeploymentLabel = {")
    resource = label[start : label.index("Outputs = local.cfn_label_outputs", start)]
    metadata = resource[resource.index("Metadata = {") :]
    hashed = re.findall(r"^\s*\w+\s*=\s*md5\(jsonencode\((.*)\)\)\s*$", metadata, re.M)
    assert len(hashed) == 1, metadata
    assert "local.cfn_label_parameter_values" in hashed[0], hashed
    assert "local.cfn_label_outputs" in hashed[0], hashed


@pytest.mark.parametrize("variant", [v for t, v in TEMPLATE_VARIANTS])
def test_the_module_owns_the_whole_oss_data_access_policy(variant, variant_trees):
    """The OpenSearch Serverless data access policy names the index custom
    resource's role and sets its description, and nothing in it is ignored but the
    generated name. The custom resource used to add its own session and write a
    description at run time, which the provider then planned to clear and the
    service refused ("No changes detected in policy or policy description"),
    failing every apply after the first update (measured live on the GovCloud
    module's second update, #3096)."""
    found = []
    for module in _modules(variant_trees(variant)):
        text = _module_text(module)
        marker = 'resource "aws_opensearchserverless_access_policy" '
        start = text.find(marker)
        while start >= 0:
            block = text[start : text.index("\n}\n", start)]
            if re.search(r'^\s*type\s+=\s+"data"$', block, re.M):
                found.append(block)
            start = text.find(marker, start + 1)
    if not found:
        pytest.skip(f"{variant or 'standard'} has no OSS data access policy")
    for block in found:
        assert re.search(r'^\s*description\s+=\s+"[^"]+"$', block, re.M), block
        assert "aws_iam_role.open_search_lambda_execution_role" in block, block
        ignored = re.search(r"ignore_changes = \[([^\]]*)\]", block)
        assert ignored is None or ignored.group(1).split(", ") == ["name"], block


@pytest.mark.parametrize("variant", [v for t, v in TEMPLATE_VARIANTS])
def test_one_writer_owns_the_clients_oauth_urls(variant, variant_trees):
    """In every variant that has the Cognito client, the client ignores later
    changes to its URL lists and ``WebUIClientOAuthUrlsG2`` runs in every hosting
    mode with the declared lists, so a second apply cannot revert the API Gateway
    Web UI's URLs (idp_tf/oauth_urls.py)."""
    text = (variant_trees(variant) / "main.tf").read_text()
    start = text.find('resource "aws_cognito_user_pool_client" "user_pool_client"')
    if start < 0:
        pytest.skip(f"{variant or 'standard'} has no Cognito client")
    client = text[start : text.index("\n}\n", start)]
    assert "ignore_changes = [generate_secret, callback_urls, logout_urls]" in client
    start = text.index(
        'resource "aws_lambda_invocation" "web_ui_client_o_auth_urls_g2"'
    )
    invocation = text[start : text.index("\n}\n", start)]
    assert (
        "count           = local.c_terraform_writes_o_auth_urls ? 1 : 0" in invocation
    )
    assert '"DeclaredOAuthUrls"' in invocation
    # The lifecycle entry also makes the client a stateful address, so a plan
    # that would replace it (and change the client id the UI is built with) is
    # refused.
    manifest = json.loads((variant_trees(variant) / "idp-terraform.json").read_text())
    assert (
        "aws_cognito_user_pool_client.user_pool_client" in manifest["statefulAddresses"]
    )


# ------------------------------------------- generated values in plan output
#: Types whose ``id`` is a generated secret value. Terraform prints a resource's
#: or data source's ``id`` in plan and apply output (``Read complete [id=...]``,
#: ``Creation complete [id=...]``) and never treats it as sensitive, so none of
#: these may appear in a generated module.
_TYPES_WHOSE_ID_IS_THE_VALUE = {
    ("data", "aws_secretsmanager_random_password"): "id is the generated password",
    ("resource", "random_string"): "id is result, and result is not sensitive",
    ("resource", "random_id"): "id is the generated value, base64url encoded",
}

#: Every data source type a generated module may read, and what its ``id`` is.
#: A data source is read on every plan and its id printed each time, so a new
#: type fails here until its id has been checked to hold no secret.
_DATA_SOURCE_IDS = {
    "aws_caller_identity": "the account id",
    "aws_partition": "the partition name",
    "aws_region": "the Region name",
    # NO_ECHO_CUSTOM_READS: the external OIDC client secret. Its value is
    # secret_string, which the provider marks sensitive.
    "aws_secretsmanager_secret_version": "<secret ARN>|<version stage>",
}

#: The only ``hashicorp/random`` resource a module may hold: its ``result`` is
#: sensitive and its ``id`` is the constant ``none``.
_RANDOM_RESOURCES = {"random_password"}

_BLOCK_HEADER = re.compile(
    r'^(resource|data|ephemeral) "([a-z0-9_]+)" "([a-z0-9_]+)"', re.M
)


def _block_headers(root: Path) -> list[tuple[str, str, str, str]]:
    """``(module, kind, type, name)`` of every block in the tree."""
    return [
        (str(module.relative_to(root)), kind, tf_type, name)
        for module in _modules(root)
        for kind, tf_type, name in _BLOCK_HEADER.findall(_module_text(module))
    ]


@pytest.mark.parametrize("variant", [v for t, v in TEMPLATE_VARIANTS])
def test_no_generated_secret_is_an_id_or_a_displayed_attribute(variant, variant_trees):
    """A generated secret value must never reach plan or apply output.

    Terraform prints every resource's and data source's ``id`` and masks only
    attributes the provider marks sensitive. The MCP caller signing secret's
    value came from ``aws_secretsmanager_random_password``, whose ``id`` is the
    value, so it was printed by every plan. This holds the module to types whose
    id is not a value, to data sources whose id has been checked, and to the one
    random resource whose result is sensitive, and checks that the generated
    secret reaches Secrets Manager only through that sensitive result."""
    root = variant_trees(variant)
    headers = _block_headers(root)
    found = [h for h in headers if (h[1], h[2]) in _TYPES_WHOSE_ID_IS_THE_VALUE]
    assert not found, found
    unchecked = sorted(
        {h[2] for h in headers if h[1] == "data"} - set(_DATA_SOURCE_IDS)
    )
    assert not unchecked, (
        f"data sources whose id has not been checked for a secret: {unchecked}; "
        "add each to _DATA_SOURCE_IDS with what its id is"
    )
    random = sorted({h[2] for h in headers if h[2].startswith("random_")})
    assert set(random) <= _RANDOM_RESOURCES, random
    # The generated value is used once: as the seeded version's secret_string,
    # which the aws provider marks sensitive.
    text = "\n".join(_module_text(m) for m in _modules(root))
    uses = re.findall(
        r"^\s*(\w+)\s*=\s*.*random_password\.\w+(?:\[0\])?\.result", text, re.M
    )
    assert uses == ["secret_string"] * len(uses), uses
    assert "nonsensitive(random_password" not in text
    if variant != "headless":
        assert uses, "the MCP caller signing secret's value is no longer generated"
        assert ("resource", "random_password") in {(h[1], h[2]) for h in headers}
    # A NoEcho custom resource's attribute is read from its source, never from the
    # invocation's result, which the bridge leaves without Data and which plan
    # output shows unmasked.
    no_echo = sorted({attr for (_, attr) in NO_ECHO_CUSTOM_READS})
    assert no_echo, "NO_ECHO_CUSTOM_READS is empty; the check below would match ''"
    from_result = re.findall(
        r"\.result\)\.Data\.(" + "|".join(map(re.escape, no_echo)) + r")\b", text
    )
    assert not from_result, from_result
    assert "nonsensitive(data.aws_secretsmanager_secret_version" not in text


def _handler_sources() -> dict[str, set[str]]:
    """``{custom type: {handler source directory}}`` over the main template,
    every nested template and every extension template, from each custom
    resource's ServiceToken function's
    ``Metadata.IdpImage.source``."""
    out: dict[str, set[str]] = {}
    paths = [
        REPO / "template.yaml",
        *sorted(REPO.glob("nested/*/template.yaml")),
        *sorted(REPO.glob("patterns/*/template.yaml")),
        *sorted(REPO.glob("feature-platform/*/template.yaml")),
    ]
    for path in paths:
        resources = load_template(path).get("Resources", {})
        for res in resources.values():
            kind = str(res.get("Type", ""))
            if not kind.startswith("Custom::"):
                continue
            token = (res.get("Properties") or {}).get("ServiceToken")
            if not (isinstance(token, dict) and "Fn::GetAtt" in token):
                continue
            target = token["Fn::GetAtt"]
            name = target[0] if isinstance(target, list) else target.split(".")[0]
            source = (
                (resources.get(name, {}).get("Metadata") or {})
                .get("IdpImage", {})
                .get("source")
            )
            if isinstance(source, str):
                out.setdefault(kind, set()).add(source)
    return out


_NO_ECHO_ANSWER = re.compile(r'no_echo\s*=\s*True|noEcho\s*=\s*True|"NoEcho":\s*True')


def test_every_custom_resource_that_answers_no_echo_is_read_from_its_source():
    """The bridge drops a NoEcho response's Data, so a custom resource type
    whose handler answers NoEcho must have its attributes in
    NO_ECHO_CUSTOM_READS, or a GetAtt of it reads nothing; and an entry there
    must name a type whose handler does answer NoEcho."""
    sources = _handler_sources()
    assert sources, "no custom resource handler found; the scan is broken"
    answering = set()
    for kind, dirs in sources.items():
        for d in dirs:
            code = "\n".join(
                p.read_text()
                for p in sorted((REPO / d).rglob("*.py"))
                if "test" not in p.name and "tests" not in p.parts
            )
            if _NO_ECHO_ANSWER.search(code):
                answering.add(kind)
    assert answering == {kind for (kind, _) in NO_ECHO_CUSTOM_READS}, answering


@pytest.mark.parametrize("variant", [v for t, v in TEMPLATE_VARIANTS])
def test_every_vpc_function_keeps_its_role_through_the_eni_release_wait(
    variant, variant_trees
):
    """Issue 3044: in the root module of every variant, each function with a
    ``vpc_config`` (the bridge included) depends on
    ``time_sleep.lambda_eni_release``, and that wait depends on the function's
    role and its managed-policy attachments, so a destroy deletes the function,
    waits, and only then deletes the role Lambda deletes the network interface
    with. A function outside the VPC does not wait, and no nested module has a
    wait: its roles go before the root's functions whatever it does."""
    root = variant_trees(variant)
    problems = []
    checked = 0
    for module in _modules(root)[1:]:
        if "lambda_eni_release" in _module_text(module):
            problems.append(f"{module.name}: a nested module has a wait")
    for module in _modules(root)[:1]:
        text = _module_text(module)
        blocks = re.split(r"\n(?=resource |data |module |output |variable )", text)
        sleep = next((b for b in blocks if b.startswith(_ENI_SLEEP_HEADER)), None)
        holds = (
            set(DEPENDS_ON.findall(sleep)[0].replace(",", " ").split())
            if sleep
            else set()
        )
        declared = {
            f"{t}.{n}"
            for kind, t, n in RESOURCE_BLOCK.findall(text)
            if kind == "resource"
        }
        for b in blocks:
            m = re.match(r'resource "aws_lambda_function" "([a-z0-9_]+)"', b)
            if not m:
                continue
            deps = " ".join(DEPENDS_ON.findall(b))
            waits = "time_sleep.lambda_eni_release" in deps
            if "vpc_config" not in b:
                if waits:
                    problems.append(f"{module.name}/{m.group(1)}: waits outside a VPC")
                continue
            checked += 1
            if not waits:
                problems.append(f"{module.name}/{m.group(1)}: does not wait")
            role = re.search(r"\brole\s+= (?:one\()?aws_iam_role\.([a-z0-9_]+)", b)
            if role is None:
                problems.append(f"{module.name}/{m.group(1)}: role not in module")
                continue
            for address in (
                f"aws_iam_role.{role.group(1)}",
                f"aws_iam_role_policy_attachment.{role.group(1)}",
                f"aws_iam_role_policy_attachment.{role.group(1)}_vpc",
            ):
                if address in declared and address not in holds:
                    problems.append(f"{module.name}: wait does not hold {address}")
    assert checked, "no VPC-attached function found"
    assert not problems, problems


_ENI_SLEEP_HEADER = 'resource "time_sleep" "lambda_eni_release"'
