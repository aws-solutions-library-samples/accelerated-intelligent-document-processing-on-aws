#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Translate ``template.yaml`` to Terraform offline, then ``init`` and ``validate`` it.

This is the gate behind ``make terraform-check``. It answers one question: does
the module tree the translator in ``terraform/translator`` generates from the
**source** templates load and type-check under each pinned Terraform and OpenTofu
release, for every template variant the product publishes? It does so in three
steps:

1. Translate each entry of the translator's ``TEMPLATE_VARIANTS`` (the standard
   ``template.yaml``, and its ``headless`` and ``govcloud`` transforms, each with
   its nested templates read from source) into a temporary directory with
   ``idp_tf.cli --offline [--variant ...]``. No AWS call is made. A variant
   translating cleanly is not the same as it validating: a mapper that plans a
   dependency on a resource its emitter then omits only shows up here.
2. For each binary in ``--binaries`` (``terraform@1.7.5``, ``tofu@1.7.10``, ...),
   install it into a cache directory, verifying the archive against BOTH the
   release's published ``SHA256SUMS`` file and the hash committed in
   ``scripts/terraform_binaries.lock.json``.
3. Copy each variant's module into a fresh directory per binary and run
   ``init -backend=false`` then ``validate -json``. Errors fail the gate;
   warnings are counted and printed but do not.
4. Run ``fmt -check -recursive -diff`` with each binary over every variant's
   module and over a sample of each root file ``idp-cli deploy --terraform``
   writes (``main.tf`` with and without an assumed role and tags,
   ``terraform.tfvars`` for every variable the standard module declares,
   ``backend.tf``, and the migration's ``adopt.tf``). A file the binary would
   rewrite fails the gate, so a user who vendors the module or commits the root
   directory into a repository that gates on ``terraform fmt`` is not handed a
   red check. The translator lays its output out in Python
   (``terraform/translator/idp_tf/hclfmt.py``), so translation needs no
   binary; this step is the authority that layout is checked against.

   Every in-tree feature-platform extension (``extension_templates`` in the
   translator: each ``feature-platform/*/`` holding ``feature.yaml``) is translated
   too, with ``--extension`` (``HostValueSource`` fixed to ``ssm``), and goes
   through the same steps 3 to 5 as a variant. Its plan reads each host value
   from an ``override_data`` with a sample of that value's shape
   (``PLAN_HOST_VALUE_SAMPLES``), and it is planned under its defaults and, where
   it has true/false parameters, with them inverted; an extension has no rule
   probe.
5. Plan every variant's module offline with each **Terraform** binary:
   ``terraform test`` over a generated ``.tftest.hcl`` whose runs are
   ``command = plan``, with ``mock_provider`` blocks for ``aws`` and ``time``
   (see "The offline plan" below). A run that errors fails the gate.

What it does NOT prove, stated so a green run is not over-read: nothing is
deployed, and no real provider plans anything, so no AWS-side validation (IAM
policy grammar, a property value the service rejects, quotas, cross-resource
ordering at apply time) happens here. ``validate`` checks HCL syntax, references,
types, and every attribute against the provider schemas. The translator's own
unit tests run in ``make test`` and are not repeated here.

**The offline plan.** ``validate`` evaluates the module with every input variable
unknown, so whatever depends on a value it never sees: a ``count`` or
``for_each`` that does not resolve to a valid number or collection, a mapping
lookup whose key a parameter selects and the mapping lacks, a type conversion of a
concrete value, a variable ``validation`` and the template's ``Rules`` (emitted as
``precondition`` blocks in ``rules.tf``). A plan evaluates those against concrete
values, so step 5 plans each module under three parameter sets built by
:func:`plan_cases`: the defaults; every ``"true"``/``"false"`` parameter the
module declares inverted at once, with the companion values the template's rules
then require (``PLAN_COMPANION_VALUES``); and, on the standard variant only, a
probe that sets ``DeployInVPC=true`` with no network and expects the template rule
``DeployInVPCRequiresParams`` to refuse it, so a run in which the rules are not
evaluated cannot pass. Two corners of the parameter space, not every combination;
the other enumerated parameters keep their defaults.

Why a mock plan and not ``terraform plan``: the module reads
``aws_caller_identity``, a data source the provider answers by calling AWS
during plan, so even ``plan -refresh=false``
with fake credentials and every ``skip_*`` provider setting stops at
``GetCallerIdentity``. Mock providers answer every data source without a call,
and leave a resource's computed attributes unknown, as a first plan against empty
state does. A data source's attributes get generated values instead (random
strings, zero, false, empty collections), except for ``aws_partition``,
``aws_region`` and ``aws_caller_identity``, which the mocks give realistic values
because the module indexes mappings and conditions by them: the partition and
region are per variant (``PLAN_PSEUDO_PARAMETERS``), so the govcloud variant is
planned in ``aws-us-gov``. The run is given no credentials, no ``TF_VAR_*``, and a
proxy on a closed local port, so a call that tried to leave the machine would fail
the run rather than reach AWS. What a mock skips is the real provider's own
plan-time logic (``CustomizeDiff``, plan modifiers, a value only AWS can supply).

Why Terraform only: OpenTofu's test framework fills a mocked resource's computed
attributes with **random** strings during plan as well as apply, with no option to
leave them unknown, and the AWS provider's validators and the module's own
expressions then reject values no real plan would hold: a random string where an
ARN, a Cognito user-pool id or a custom resource's JSON ``result`` is expected
(measured on the standard module under OpenTofu 1.10.10 when this step was
written: 65 errors with plain mocks, and 20 still after every computed ARN
attribute of every resource type was mocked to a well-formed ARN, from user-pool
ids and from ``jsondecode`` of a mocked Lambda invocation's ``result``). Making
those pass would mean per-resource mock values that no real plan holds, and a
false failure on every new resource type. OpenTofu still runs steps 3 and 4. It
is a fork of Terraform evaluating the same language, so most plan-time defects
show under both, but one that only OpenTofu's evaluator raises at plan time is not
checked here.

**Providers are pinned for the gate.** The generated ``versions.tf`` carries
ranges (``aws >= 6.0, < 7.0``), which is right for the module's users and wrong
for a blocking gate: a provider release would change the verdict with no code
change, the reason ``CFN_LINT_VERSION`` is pinned. So the gate writes an override
file, ``zz_gate_providers_override.tf``, holding exact versions. Terraform and
OpenTofu merge ``required_providers`` from an override file entry by entry, and
every nested module's own range must still be satisfied by the pinned version,
so the ranges are still exercised. ``awscc`` is pinned to the version of the
vendored schema the translator read (``terraform/translator/schemas/awscc.json``),
so ``validate`` checks the output against the same schema that produced it.

**Supply chain.** Downloads are HTTPS only, from the vendor's release host. An
archive is accepted only when its SHA256 equals the entry for it in the published
``SHA256SUMS`` *and* the entry committed in the lock file. The second check is what
makes this more than a corruption check: a release host that served a different
archive together with a matching ``SHA256SUMS`` would still be refused. The
archive is kept in the cache, and a binary reused from it is accepted only when
the cached archive still hashes to the committed lock entry and the binary is
byte-identical to that archive's member, so a cache entry cannot vouch for
itself. Nothing is piped to a shell. ``--update-lock`` is the maintainer step
that records hashes for a new version; it reads them from ``SHA256SUMS``, so a
version bump should be reviewed against the vendor's signed release.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import importlib.util
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
TRANSLATOR_DIR = REPO_ROOT / "terraform" / "translator"
VENDORED_SCHEMA = TRANSLATOR_DIR / "schemas" / "awscc.json"
LOCK_FILE = Path(__file__).resolve().with_name("terraform_binaries.lock.json")

#: Platforms recorded in the lock file: both CI runner architectures (GitHub's
#: ``ubuntu-latest`` is amd64, GitLab's fast_checks runners are arm64) and both
#: macOS architectures, for developers.
LOCKED_PLATFORMS = ("linux_amd64", "linux_arm64", "darwin_amd64", "darwin_arm64")

TOOLS = {
    "terraform": (
        "https://releases.hashicorp.com/terraform/{v}/",
        "terraform_{v}_{p}.zip",
        "terraform_{v}_SHA256SUMS",
    ),
    "tofu": (
        "https://github.com/opentofu/opentofu/releases/download/v{v}/",
        "tofu_{v}_{p}.zip",
        "tofu_{v}_SHA256SUMS",
    ),
}

OVERRIDE_FILE = "zz_gate_providers_override.tf"
DOWNLOAD_TIMEOUT_SECONDS = 120


class GateError(Exception):
    """A failure the gate reports by message rather than by traceback."""


@dataclass(frozen=True)
class Binary:
    tool: str
    version: str

    @classmethod
    def parse(cls, spec: str) -> Binary:
        tool, sep, version = spec.partition("@")
        if not sep or tool not in TOOLS or not version:
            raise GateError(
                f"bad binary spec {spec!r}: expected <tool>@<version> with tool "
                f"one of {sorted(TOOLS)}"
            )
        return cls(tool, version)

    def __str__(self) -> str:
        return f"{self.tool}@{self.version}"


def current_platform() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}
    if system not in ("linux", "darwin") or machine not in arch:
        raise GateError(f"unsupported platform {system}/{machine}")
    return f"{system}_{arch[machine]}"


def _fetch(url: str) -> bytes:
    if not url.startswith("https://"):
        raise GateError(f"refusing a non-HTTPS download: {url}")
    request = urllib.request.Request(url, headers={"User-Agent": "idp-terraform-check"})
    with urllib.request.urlopen(request, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:  # nosec B310 - https only, asserted above
        return response.read()


def published_sums(binary: Binary) -> dict[str, str]:
    """``{archive filename: sha256}`` from the release's published SHA256SUMS."""
    base, _, sums = TOOLS[binary.tool]
    text = _fetch(base.format(v=binary.version) + sums.format(v=binary.version))
    entries: dict[str, str] = {}
    for line in text.decode().splitlines():
        parts = line.split()
        if len(parts) == 2:
            entries[parts[1].lstrip("*")] = parts[0].lower()
    return entries


def load_lock() -> dict[str, dict[str, str]]:
    return json.loads(LOCK_FILE.read_text())["binaries"]


def locked_sha(binary: Binary, plat: str) -> str:
    entry = load_lock().get(str(binary), {})
    if plat not in entry:
        raise GateError(
            f"{binary} has no committed checksum for {plat} in {LOCK_FILE}. Run "
            f"`python3 scripts/terraform_check.py --update-lock {binary}` and review "
            "the recorded hashes against the vendor's signed release."
        )
    return entry[plat]


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _cached_binary_is_verified(
    exe: Path, archive: Path, member: str, expected: str
) -> bool:
    """The cached archive matches the committed lock, and ``exe`` is its member.

    Checked against the lock rather than a digest written into the cache, which
    anything able to replace the binary could also have rewritten.
    """
    if not (exe.is_file() and archive.is_file()):
        return False
    data = archive.read_bytes()
    if _sha256(data) != expected:
        return False
    with zipfile.ZipFile(archive) as zf:
        payload = zf.read(member)
    return _sha256(exe.read_bytes()) == _sha256(payload)


def install(binary: Binary, cache: Path, plat: str) -> Path:
    """Return the path of a verified ``binary``, installing it into ``cache``."""
    target_dir = cache / "bin" / binary.tool / binary.version / plat
    exe = target_dir / binary.tool
    expected = locked_sha(binary, plat)
    base, archive_name, _ = TOOLS[binary.tool]
    archive_name = archive_name.format(v=binary.version, p=plat)
    cached_archive = target_dir / archive_name
    if _cached_binary_is_verified(exe, cached_archive, binary.tool, expected):
        return exe
    if exe.is_file():
        print(
            f"  cached {binary} cannot be verified against the committed lock; "
            "reinstalling"
        )
    published = published_sums(binary).get(archive_name)
    if published != expected:
        raise GateError(
            f"{archive_name}: published SHA256SUMS says {published}, the committed "
            f"lock says {expected}. Refusing to install."
        )
    data = _fetch(base.format(v=binary.version) + archive_name)
    actual = _sha256(data)
    if actual != expected:
        raise GateError(
            f"{archive_name}: downloaded archive hashes to {actual}, expected "
            f"{expected}. Refusing to install."
        )

    target_dir.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(dir=target_dir))
    try:
        archive = staging / archive_name
        archive.write_bytes(data)
        with zipfile.ZipFile(archive) as zf:
            # Exactly one named member, written to a fixed path: no path from
            # inside the archive is ever joined onto the filesystem.
            payload = zf.read(binary.tool)
        staged_exe = staging / binary.tool
        staged_exe.write_bytes(payload)
        staged_exe.chmod(0o755)
        os.replace(staged_exe, exe)
        # Kept so a later run can re-verify the binary against the lock.
        os.replace(archive, cached_archive)
        (target_dir / f"{binary.tool}.sha256").unlink(missing_ok=True)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return exe


def update_lock(specs: list[str]) -> int:
    doc = json.loads(LOCK_FILE.read_text()) if LOCK_FILE.exists() else {}
    binaries = doc.setdefault("binaries", {})
    for spec in specs:
        binary = Binary.parse(spec)
        sums = published_sums(binary)
        _, archive_name, _ = TOOLS[binary.tool]
        entry = {}
        for plat in LOCKED_PLATFORMS:
            name = archive_name.format(v=binary.version, p=plat)
            if name not in sums:
                raise GateError(f"{name} is not in the published SHA256SUMS")
            entry[plat] = sums[name]
        binaries[str(binary)] = entry
        print(f"recorded {binary}")
    doc["binaries"] = dict(sorted(binaries.items()))
    LOCK_FILE.write_text(json.dumps(doc, indent=2) + "\n")
    return 0


def awscc_vendored_version() -> str:
    return json.loads(VENDORED_SCHEMA.read_text())["awscc_version"]


def override_tf(providers: dict[str, str]) -> str:
    lines = [
        "# Written by scripts/terraform_check.py: exact provider versions for the",
        "# offline gate. Not part of the generated module.",
        "terraform {",
        "  required_providers {",
    ]
    for source, version in sorted(providers.items()):
        name = source.rsplit("/", 1)[-1]
        lines.append(f'    {name} = {{\n      source  = "{source}"')
        lines.append(f'      version = "= {version}"\n    }}')
    lines += ["  }", "}", ""]
    return "\n".join(lines)


#: Import names of the translator's dependencies (terraform/translator/pyproject.toml).
#: In CI they arrive through the locked first-party install (moto's cloudformation
#: extra pulls cfn-lint, which pulls aws-sam-translator); checked up front so a
#: missing one is named instead of surfacing as a traceback from the translator.
TRANSLATOR_IMPORTS = ("samtranslator", "yaml")


def template_variants() -> list[tuple[str, str | None]]:
    """``TEMPLATE_VARIANTS`` from the translator, the list its own tests run.

    Read from the source rather than restated, so a variant added there is
    validated here without an edit.
    """
    if str(TRANSLATOR_DIR) not in sys.path:
        sys.path.insert(0, str(TRANSLATOR_DIR))
    from idp_tf.cli import TEMPLATE_VARIANTS  # noqa: PLC0415 - after the path

    return [(template, variant) for template, variant in TEMPLATE_VARIANTS]


def variant_label(template: str, variant: str | None) -> str:
    return f"{template}[{variant or 'standard'}]"


#: The label of an extension module: ``extension:<directory>``.
EXTENSION_LABEL_PREFIX = "extension:"


def extension_templates() -> list[str]:
    """Every in-tree extension template, from the translator's derivation."""
    sys.path.insert(0, str(TRANSLATOR_DIR))
    from idp_tf.cli import extension_templates as derive  # noqa: PLC0415

    found = derive(REPO_ROOT)
    if not found:
        raise GateError("no feature-platform extension found to translate")
    return found


def extension_label(template: str) -> str:
    return EXTENSION_LABEL_PREFIX + Path(template).parent.name


def first_party_env() -> dict[str, str]:
    """Environment for the translator: every ``lib/*`` root on ``PYTHONPATH``.

    A variant is produced by the SDK's template transformer, so ``idp_sdk`` must
    import from this checkout rather than whichever copy ``site-packages`` names.
    """
    roots = sorted(str(p.parent) for p in (REPO_ROOT / "lib").glob("*/pyproject.toml"))
    current = os.environ.get("PYTHONPATH", "")
    return {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(roots + ([current] if current else [])),
    }


def translate(
    out: Path,
    template: str = "template.yaml",
    variant: str | None = None,
    extension: bool = False,
) -> None:
    missing = [m for m in TRANSLATOR_IMPORTS if importlib.util.find_spec(m) is None]
    if missing:
        raise GateError(
            f"the translator's dependencies are not installed ({', '.join(missing)}). "
            "Run `make setup`, which installs them constrained to the lock."
        )
    command = [
        sys.executable,
        "-m",
        "idp_tf.cli",
        str(REPO_ROOT / template),
        "--offline",
        "--out",
        str(out),
    ]
    if extension:
        command.append("--extension")
    else:
        command += [
            "--label-template",
            str(REPO_ROOT / template),
            "--version",
            "0.0.0-offline",
        ]
    if variant:
        command += ["--variant", variant]
    result = subprocess.run(  # nosec B603 - fixed argv, no shell
        command,
        cwd=TRANSLATOR_DIR,
        env=first_party_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        sys.stdout.write(result.stdout)
        sys.stderr.write(result.stderr)
        label = (
            extension_label(template) if extension else variant_label(template, variant)
        )
        raise GateError(f"translation of {label} failed (exit {result.returncode})")
    last = result.stdout.strip().splitlines()[-1:] or [""]
    print(f"  {last[0]}")


def _format_diagnostic(diag: dict) -> str:
    where = ""
    rng = diag.get("range")
    if rng:
        where = f" ({rng.get('filename')}:{rng.get('start', {}).get('line')})"
    detail = (diag.get("detail") or "").strip().replace("\n", " ")
    text = f"{diag.get('severity', '?').upper()}: {diag.get('summary')}{where}"
    return f"{text}\n      {detail}" if detail else text


@dataclass
class Result:
    binary: Binary
    variant: str
    ok: bool
    install_s: float = 0.0
    init_s: float = 0.0
    validate_s: float = 0.0
    errors: int = 0
    warnings: int = 0
    #: The initialised working directory and binary, kept for the plan step.
    workdir: Path | None = None
    exe: Path | None = None
    #: "ok", "FAILED", or "n/a" when the binary is not plan-checked (see the
    #: module docstring) or its validate already failed.
    plan: str = "n/a"
    plan_s: float = 0.0


def check_one(
    binary: Binary,
    module: Path,
    work: Path,
    cache: Path,
    plat: str,
    providers: dict[str, str],
    variant: str = "template.yaml[standard]",
) -> Result:
    print(f"\n== {binary}: {variant}")
    result = Result(binary, variant, ok=False)
    started = time.monotonic()
    exe = install(binary, cache, plat)
    result.install_s = time.monotonic() - started

    workdir = work / f"{binary}-{module.name}".replace("@", "-")
    shutil.copytree(module, workdir)
    (workdir / OVERRIDE_FILE).write_text(override_tf(providers))
    plugin_cache = cache / "plugins"
    plugin_cache.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "TF_PLUGIN_CACHE_DIR": str(plugin_cache),
        # The working directory is fresh, so there is never a lock file to break,
        # and without this both tools re-download every provider on every run.
        "TF_PLUGIN_CACHE_MAY_BREAK_DEPENDENCY_LOCK_FILE": "true",
        "TF_IN_AUTOMATION": "1",
        "TF_INPUT": "0",
        "CHECKPOINT_DISABLE": "1",
    }
    env.pop("TF_CLI_ARGS", None)

    started = time.monotonic()
    init = subprocess.run(  # nosec B603 - fixed argv, no shell
        [str(exe), "init", "-backend=false", "-input=false", "-no-color"],
        cwd=workdir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    result.init_s = time.monotonic() - started
    if init.returncode != 0:
        sys.stdout.write(init.stdout)
        sys.stdout.write(init.stderr)
        print(f"  init FAILED (exit {init.returncode})")
        return result

    started = time.monotonic()
    validate = subprocess.run(  # nosec B603 - fixed argv, no shell
        [str(exe), "validate", "-json", "-no-color"],
        cwd=workdir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    result.validate_s = time.monotonic() - started
    try:
        report = json.loads(validate.stdout)
    except json.JSONDecodeError:
        sys.stdout.write(validate.stdout)
        sys.stdout.write(validate.stderr)
        print(f"  validate produced no JSON report (exit {validate.returncode})")
        return result

    diagnostics = report.get("diagnostics", [])
    result.errors = sum(d.get("severity") == "error" for d in diagnostics)
    result.warnings = sum(d.get("severity") == "warning" for d in diagnostics)
    for diag in diagnostics:
        if diag.get("severity") == "error":
            print("  " + _format_diagnostic(diag))
    if result.warnings:
        summaries: dict[str, int] = {}
        for diag in diagnostics:
            if diag.get("severity") == "warning":
                key = diag.get("summary") or "?"
                summaries[key] = summaries.get(key, 0) + 1
        for summary, count in sorted(summaries.items(), key=lambda kv: -kv[1]):
            print(f"  warning x{count}: {summary}")
    result.ok = (
        validate.returncode == 0 and result.errors == 0 and report.get("valid", False)
    )
    result.workdir, result.exe = workdir, exe
    print(
        f"  {'valid' if result.ok else 'INVALID'}: {result.errors} error(s), "
        f"{result.warnings} warning(s)"
    )
    return result


# --- The offline plan (step 5; see the module docstring) -----------------------

#: Tools step 5 does not run with. OpenTofu's test framework fills a mocked
#: resource's computed attributes with random strings at plan time, where
#: Terraform leaves them unknown, so a plan under OpenTofu fails on values no real
#: plan holds (module docstring). Registered in scripts/tests/gate_exemptions.json.
PLAN_EXCLUDED_TOOLS = ("tofu",)


def plan_checked(binary: Binary) -> bool:
    return binary.tool not in PLAN_EXCLUDED_TOOLS


PLAN_TESTS_DIR = "zz_gate_plan_tests"

#: Values for every variable a variant declares as required. A new required
#: parameter fails the gate by name until it has a sample here.
PLAN_REQUIRED_VALUES: dict[str, object] = {
    "stack_name": "idp-plan",
    "admin_email": "admin@example.com",
    # An extension's two required parameters.
    "main_stack_name": "idp-plan",
    "feature_bucket": "idp-plan-artifacts-us-east-1",
}

#: A value of each host value's shape, for the ``override_data`` an extension's
#: plan reads its ``aws_ssm_parameter`` data sources from. The mock provider's
#: generated strings would reach validators that want an ARN, a URL or an id. A
#: host value an extension reads with no sample here fails the gate by name.
_ACCOUNT = "123456789012"
PLAN_HOST_VALUE_SAMPLES: dict[str, str] = {
    "ApplicationWebUrl": "https://d111111abcdef8.cloudfront.net",
    "ConfigurationBucketName": "idp-plan-configuration",
    "ConfigurationTableArn": f"arn:aws:dynamodb:us-east-1:{_ACCOUNT}:table/idp-plan-configuration",  # arn-partition-ok: plan fixture value, never deployed
    "ConfigurationTableName": "idp-plan-configuration",
    "CustomerManagedEncryptionKeyArn": f"arn:aws:kms:us-east-1:{_ACCOUNT}:key/11111111-2222-3333-4444-555555555555",  # arn-partition-ok: plan fixture value, never deployed
    "DiscoveryBucketName": "idp-plan-discovery",
    "EvaluationBaselineBucketName": "idp-plan-evaluation-baseline",
    "HostVersion": "0.7.0",
    "HttpApiFieldFunctionMapParameterName": "/idp-plan/http-api-field-function-map",
    "InputBucketName": "idp-plan-input",
    "LoggingBucketName": "idp-plan-logging",
    "OutputBucketName": "idp-plan-output",
    "ReportingBucketArn": "arn:aws:s3:::idp-plan-reporting",  # arn-partition-ok: plan fixture value, never deployed
    "ReportingBucketKmsKeyArn": f"arn:aws:kms:us-east-1:{_ACCOUNT}:key/66666666-7777-8888-9999-000000000000",  # arn-partition-ok: plan fixture value, never deployed
    "ReportingBucketName": "idp-plan-reporting",
    "TestSetBucketName": "idp-plan-test-sets",
    "TrackingIndexBackfillStateMachineArn": f"arn:aws:states:us-east-1:{_ACCOUNT}:stateMachine:idp-plan-GSIBackfill",  # arn-partition-ok: plan fixture value, never deployed
    "TrackingTableArn": f"arn:aws:dynamodb:us-east-1:{_ACCOUNT}:table/idp-plan-tracking",  # arn-partition-ok: plan fixture value, never deployed
    "TrackingTableName": "idp-plan-tracking",
    "UserPoolClientId": "1example23456789example0123",
    "UserPoolId": "us-east-1_EXAMPLE12",
    "UsersTableArn": f"arn:aws:dynamodb:us-east-1:{_ACCOUNT}:table/idp-plan-users",  # arn-partition-ok: plan fixture value, never deployed
    "UsersTableName": "idp-plan-users",
    "WebUIBucketName": "idp-plan-webui",
    "WorkingBucketName": "idp-plan-working",
    "WorkflowsApiUrl": "https://a1b2c3d4e5.execute-api.us-east-1.amazonaws.com/prod",
    "WorkflowsIamApiUrl": "https://f6g7h8i9j0.execute-api.us-east-1.amazonaws.com/prod",
    "WorkflowsIamApiId": "f6g7h8i9j0",
    "WorkflowsTableName": "idp-plan-workflows",
    "CasesTableName": "idp-plan-cases",
    "PoliciesTableName": "idp-plan-policies",
}

_SSM_DATA = re.compile(
    r'data "aws_ssm_parameter" "(\w+)" \{\s*name\s*= "/idp/\$\{var\.main_stack_name\}/(\w+)"'
)


def host_value_overrides(module: Path) -> list[tuple[str, str]]:
    """``(data source label, sample value)`` for every host value ``module``
    reads (its ``ssm_parameters.tf``)."""
    path = module / "ssm_parameters.tf"
    found = _SSM_DATA.findall(path.read_text()) if path.is_file() else []
    missing = sorted({name for _, name in found if name not in PLAN_HOST_VALUE_SAMPLES})
    if missing:
        raise GateError(
            f"{module.name} reads host value(s) {', '.join(missing)} with no sample; "
            "add one to PLAN_HOST_VALUE_SAMPLES in scripts/terraform_check.py"
        )
    return [(label, PLAN_HOST_VALUE_SAMPLES[name]) for label, name in found]


#: What the template's rules require once the inverted case turns every
#: ``"true"``/``"false"`` parameter over: DeployInVPC needs a VPC, subnets and a
#: security group, EnableJobsApi an execute-api endpoint, DeployBastionHost a
#: subnet and group, EnableMLflow a tracking server, S3PresignedUrlViaVpcEndpoint
#: an S3 endpoint. Set only where the variant declares the variable. A new toggle
#: whose rule needs another value fails the inverted run with that rule's
#: message, which names what to add here.
PLAN_COMPANION_VALUES: dict[str, object] = {
    "vpc_id": "vpc-0123456789abcdef0",
    "private_subnet_ids": ["subnet-0123456789abcdef0", "subnet-0123456789abcdef1"],
    "lambda_subnet_ids": ["subnet-0123456789abcdef0", "subnet-0123456789abcdef1"],
    "lambda_security_group_id": "sg-0123456789abcdef0",
    "api_gateway_vpc_endpoint_id": "vpce-0123456789abcdef0",
    "bastion_host_subnet_id": "subnet-0123456789abcdef0",
    "bastion_host_security_group_id": "sg-0123456789abcdef1",
    "mlflow_tracking_uri": (
        "arn:aws:sagemaker:us-east-1:123456789012:"  # arn-partition-ok: plan fixture value, never deployed
        "mlflow-tracking-server/idp-plan"
    ),
    "s3_vpc_endpoint_id_override": "vpce-0123456789abcdef1",
    "s3_vpc_endpoint_dns_name_override": (
        "vpce-0123456789abcdef1-abcdefgh.s3.us-east-1.vpce.amazonaws.com"
    ),
}

#: The non-vacuity probe, run on the standard variant: DeployInVPC=true with no
#: network must be refused by the template rule DeployInVPCRequiresParams, so a
#: plan that did not evaluate the rules cannot pass.
PLAN_RULE_PROBE_VARIABLES: dict[str, object] = {"deploy_in_vpc": "true"}
PLAN_RULE_PROBE_EXPECTS = "terraform_data.cfn_rule_deploy_in_vpc_requires_params"

#: The partition and region the mocks report, per template variant. The module
#: reads its pseudo-parameters from ``aws_partition`` and ``aws_region`` and
#: indexes mappings and conditions by them, so the govcloud variant is planned in
#: its own partition: planned as commercial AWS, its GovCloud-only lookups and
#: branches would never be evaluated.
PLAN_PSEUDO_PARAMETERS: dict[str | None, tuple[str, str]] = {
    None: ("aws", "us-east-1"),
    "headless": ("aws", "us-east-1"),
    "govcloud": ("aws-us-gov", "us-gov-west-1"),
}


def plan_pseudo_parameters(variant: str | None) -> tuple[str, str]:
    if variant not in PLAN_PSEUDO_PARAMETERS:
        raise GateError(
            f"no partition and region for variant {variant!r}: add it to "
            "PLAN_PSEUDO_PARAMETERS in scripts/terraform_check.py"
        )
    return PLAN_PSEUDO_PARAMETERS[variant]


def mock_providers(partition: str, region: str) -> str:
    """The ``mock_provider`` blocks of the generated test file.

    The three data sources the root reads its pseudo-parameters from get
    realistic values. Every other data source gets generated values (random
    strings, zero, false, empty collections), and a resource's computed
    attributes stay unknown, as in a first plan against empty state.
    """
    return f"""\
mock_provider "aws" {{
  mock_data "aws_partition" {{
    defaults = {{
      partition  = "{partition}"
      dns_suffix = "amazonaws.com"
    }}
  }}
  mock_data "aws_region" {{
    defaults = {{
      name   = "{region}"
      region = "{region}"
    }}
  }}
  mock_data "aws_caller_identity" {{
    defaults = {{
      account_id = "123456789012"
    }}
  }}
}}

mock_provider "time" {{}}
"""


#: Where the plan's HTTP(S) traffic is sent: a closed port on the loopback
#: interface, so any request that tried to leave the machine fails the run.
PLAN_OFFLINE_PROXY = "http://127.0.0.1:9"
PLAN_TIMEOUT_SECONDS = 900

_VARIABLE_BLOCK = re.compile(r'^variable "(\w+)" \{\n(.*?)^\}', re.S | re.M)
_TOGGLE_VALIDATION = re.compile(r'contains\(\["(?:true", "false|false", "true)"\]')
_STRING_DEFAULT = re.compile(r'^  default\s+= "(true|false)"$', re.M)


def root_variables(module: Path) -> dict[str, str]:
    """``{name: body}`` of every ``variable`` block in the module's root."""
    found: dict[str, str] = {}
    for tf in sorted(module.glob("*.tf")):
        for name, body in _VARIABLE_BLOCK.findall(tf.read_text()):
            found[name] = body
    return found


def toggle_variables(module: Path) -> dict[str, str]:
    """``{name: current value}`` of every root variable restricted to true/false.

    Read from the generated ``validation`` the translator emits for a parameter
    whose ``AllowedValues`` are exactly those two, so a new toggle is inverted
    without an edit here.
    """
    toggles: dict[str, str] = {}
    for name, body in root_variables(module).items():
        if not _TOGGLE_VALIDATION.search(body):
            continue
        default = _STRING_DEFAULT.search(body)
        if default:
            toggles[name] = default.group(1)
        elif name in PLAN_REQUIRED_VALUES:
            toggles[name] = str(PLAN_REQUIRED_VALUES[name])
    return toggles


@dataclass(frozen=True)
class PlanCase:
    name: str
    variables: dict
    expect_failures: tuple[str, ...] = ()
    #: ``(data source label, insecure_value)`` overrides, for an extension's
    #: Parameter Store reads.
    data_overrides: tuple[tuple[str, str], ...] = ()


def _required_variables(module: Path) -> list[str]:
    manifest = json.loads((module / "idp-terraform.json").read_text())
    names = ["stack_name"] + [
        spec["variable"]
        for spec in manifest["parameters"].values()
        if spec.get("required")
    ]
    return sorted(set(names))


def plan_cases(module: Path, probe: bool, extension: bool = False) -> list[PlanCase]:
    """The parameter sets step 5 plans ``module`` under (module docstring)."""
    declared = root_variables(module)
    required: dict[str, object] = {}
    missing = []
    for name in _required_variables(module):
        if name in PLAN_REQUIRED_VALUES:
            required[name] = PLAN_REQUIRED_VALUES[name]
        else:
            missing.append(name)
    if missing:
        raise GateError(
            f"{module.name} declares required variable(s) {', '.join(missing)} with "
            "no sample value; add one to PLAN_REQUIRED_VALUES in "
            "scripts/terraform_check.py"
        )
    toggles = toggle_variables(module)
    if extension:
        overrides = tuple(host_value_overrides(module))
        if not overrides:
            raise GateError(
                f"{module.name} reads no host value from Parameter Store; is it an "
                "extension translated with --extension?"
            )
        ext_cases = [PlanCase("defaults", {})]
        if toggles:
            ext_cases.append(
                PlanCase(
                    "every_toggle_inverted",
                    {n: "false" if v == "true" else "true" for n, v in toggles.items()},
                )
            )
        return [
            PlanCase(c.name, {**required, **c.variables}, data_overrides=overrides)
            for c in ext_cases
        ]
    if not toggles:
        raise GateError(
            f"{module.name}: no true/false parameter found to invert, so the "
            "inverted plan would equal the default one; has the translator's "
            "validation for AllowedValues changed?"
        )
    inverted: dict[str, object] = {
        name: "false" if value == "true" else "true" for name, value in toggles.items()
    }
    inverted.update({k: v for k, v in PLAN_COMPANION_VALUES.items() if k in declared})
    cases = [
        PlanCase("defaults", {}),
        PlanCase("every_toggle_inverted", inverted),
    ]
    if probe:
        kind, name = PLAN_RULE_PROBE_EXPECTS.split(".", 1)
        rules = "".join(p.read_text() for p in sorted(module.glob("*.tf")))
        if f'resource "{kind}" "{name}"' not in rules:
            raise GateError(
                f"{module.name} no longer declares {PLAN_RULE_PROBE_EXPECTS}, the "
                "rule the plan's non-vacuity probe expects to fail; point "
                "PLAN_RULE_PROBE_* in scripts/terraform_check.py at another rule"
            )
        absent = [k for k in PLAN_RULE_PROBE_VARIABLES if k not in declared]
        if absent:
            raise GateError(
                f"{module.name} does not declare {', '.join(absent)}, which the "
                "plan's non-vacuity probe sets"
            )
        cases.append(
            PlanCase(
                "rule_probe_deploy_in_vpc_without_network",
                dict(PLAN_RULE_PROBE_VARIABLES),
                (PLAN_RULE_PROBE_EXPECTS,),
            )
        )
    return [
        PlanCase(c.name, {**required, **c.variables}, c.expect_failures) for c in cases
    ]


def _hcl_value(value: object) -> str:
    # Strings and lists of strings only, for which JSON is valid HCL.
    return json.dumps(value)


def render_plan_tests(
    cases: list[PlanCase], pseudo: tuple[str, str] = PLAN_PSEUDO_PARAMETERS[None]
) -> str:
    """A ``.tftest.hcl`` holding one ``command = plan`` run per case, with the
    mocks reporting the ``(partition, region)`` in ``pseudo``."""
    out = [
        "# Written by scripts/terraform_check.py: the offline plan of make",
        "# terraform-check. Not part of the generated module.",
        mock_providers(*pseudo),
    ]
    for case in cases:
        out.append(f'run "{case.name}" {{')
        out.append("  command = plan")
        out.append("  variables {")
        width = max((len(k) for k in case.variables), default=0)
        for key, value in sorted(case.variables.items()):
            out.append(f"    {key:<{width}} = {_hcl_value(value)}")
        out.append("  }")
        if case.expect_failures:
            out.append(f"  expect_failures = [{', '.join(case.expect_failures)}]")
        for label, value in case.data_overrides:
            out.append("  override_data {")
            out.append(f"    target = data.aws_ssm_parameter.{label}")
            out.append(f"    values = {{ insecure_value = {_hcl_value(value)} }}")
            out.append("  }")
        out.append("}")
        out.append("")
    return "\n".join(out)


def plan_env() -> dict[str, str]:
    """No credentials, no AWS configuration, and no route off the machine.

    ``TF_VAR_*`` is dropped too: an exported one would override the cases'
    variables, so the "defaults" run would plan whatever the shell had set.
    """
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("AWS_", "TF_CLI_ARGS", "TF_VAR_"))
        and k.lower() not in ("http_proxy", "https_proxy", "all_proxy", "no_proxy")
    }
    env.update(
        {
            "AWS_CONFIG_FILE": os.devnull,
            "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
            "AWS_EC2_METADATA_DISABLED": "true",
            "HTTP_PROXY": PLAN_OFFLINE_PROXY,
            "HTTPS_PROXY": PLAN_OFFLINE_PROXY,
            "ALL_PROXY": PLAN_OFFLINE_PROXY,
            "TF_IN_AUTOMATION": "1",
            "TF_INPUT": "0",
            "CHECKPOINT_DISABLE": "1",
        }
    )
    return env


_TEST_SUMMARY = re.compile(r"(\d+) passed, (\d+) failed")


def _error_blocks(text: str) -> list[str]:
    """The ``Error:`` diagnostics of a ``terraform test`` transcript, warnings dropped."""
    blocks: list[list[str]] = []
    inside = False
    for line in text.splitlines():
        if line.startswith("Error: "):
            blocks.append([])
            inside = True
        elif (
            line.startswith(("Warning: ", "  run ", "(and "))
            or ".tftest.hcl... " in line
        ):
            inside = False
        if inside:
            blocks[-1].append(line)
    return ["\n".join(b).rstrip() for b in blocks]


def plan_one(
    exe: Path,
    workdir: Path,
    cases: list[PlanCase],
    pseudo: tuple[str, str] = PLAN_PSEUDO_PARAMETERS[None],
) -> tuple[bool, str]:
    """Run ``terraform test`` over ``cases`` in an initialised ``workdir``.

    Returns ``(passed, report)``. Passed only when the binary exits 0 *and*
    reports every case as passed, so a run it skipped or never collected cannot
    read as green.
    """
    tests = workdir / PLAN_TESTS_DIR
    tests.mkdir(exist_ok=True)
    (tests / "plan.tftest.hcl").write_text(render_plan_tests(cases, pseudo))
    try:
        result = subprocess.run(  # nosec B603 - fixed argv, no shell
            [str(exe), "test", f"-test-directory={PLAN_TESTS_DIR}", "-no-color"],
            cwd=workdir,
            env=plan_env(),
            capture_output=True,
            text=True,
            check=False,
            timeout=PLAN_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        return False, f"    timed out after {PLAN_TIMEOUT_SECONDS}s"
    text = result.stdout + result.stderr
    runs = [line.strip() for line in text.splitlines() if line.startswith('  run "')]
    summary = _TEST_SUMMARY.findall(text)
    passed = (
        result.returncode == 0
        and bool(summary)
        and summary[-1] == (str(len(cases)), "0")
    )
    lines = [f"    {r}" for r in runs]
    if not passed:
        lines += ["    " + b.replace("\n", "\n    ") for b in _error_blocks(text)]
        if not summary:
            lines.append(text[-3000:])
        lines.append(
            f"    exit {result.returncode}; expected {len(cases)} passed, 0 failed, "
            f"got {', '.join('/'.join(s) for s in summary) or 'no summary'}"
        )
    return passed, "\n".join(lines)


CLI_SAMPLE_DIRS = ("root-minimal", "root-full", "migration")


def write_cli_samples(manifest_path: Path, out: Path) -> None:
    """Write the root files ``idp-cli`` renders into ``out``, one directory each.

    Rendered by the SDK functions ``idp-cli`` itself calls, from the parameters
    of a translated module's ``idp-terraform.json``, so a new parameter (and so a
    longer variable name to align against) is covered without an edit here. Run
    in a subprocess with this checkout's ``lib/*`` roots first on ``PYTHONPATH``
    (see :func:`cli_samples`), which is why the imports are local.
    """
    # By module name: these are the private functions `idp-cli` itself calls,
    # and the public client has no entry point that renders a root file alone.
    deploy = importlib.import_module("idp_sdk._core.terraform_deploy")
    migrate = importlib.import_module("idp_sdk._core.terraform_migrate")

    for module in (deploy, migrate):
        if REPO_ROOT not in Path(module.__file__).resolve().parents:
            raise GateError(f"{module.__name__} imported from {module.__file__}")
    manifest = json.loads(manifest_path.read_text())
    specs = deploy.variable_specs(manifest)
    sample = {"Number": "1", "CommaDelimitedList": "a,b", "List<String>": "a,b"}
    values: dict = {"stack_name": "idp-sample"}
    for spec in manifest["parameters"].values():
        cfn_type = str(spec.get("type", "String"))
        values[spec["variable"]] = deploy._convert(
            spec["variable"],
            cfn_type,
            sample.get(cfn_type, "a,b" if "List" in cfn_type else "x"),
        )
    url = "https://example.com/idp-terraform-0.0.0.zip"
    tags = {"team": "idp", "cost-center": "1234"}
    minimal = {"stack_name": values["stack_name"]}
    sensitive = next((n for n, s in specs.items() if s.get("sensitive")), None)
    if sensitive:
        minimal[sensitive] = values[sensitive]
    files = {
        "root-minimal": {
            "main.tf": deploy.render_main_tf("us-east-1", url, minimal, specs),
            "terraform.tfvars": deploy.render_tfvars(minimal),
        },
        "root-full": {
            "main.tf": deploy.render_main_tf(
                "us-east-1",
                url,
                values,
                specs,
                "arn:aws:iam::111122223333:role/idp-deployer",  # arn-partition-ok: sample value, only formatted by fmt -check, never deployed
                tags=tags,
            ),
            "terraform.tfvars": deploy.render_tfvars(
                {**values, deploy.TAGS_VARIABLE: tags}
            ),
            "backend.tf": deploy.render_backend_tf(
                {
                    "bucket": "idp-sample-state",
                    "key": "idp-sample/terraform.tfstate",
                    "region": "us-east-1",
                    "dynamodb_table": "idp-sample-lock",
                }
            ),
        },
        "migration": {
            migrate.ADOPT_FILE: migrate.render_adopt_tf(
                migrate.MigrationPlan(
                    resources=[
                        migrate.PlannedResource(
                            old_address=f"aws_s3_bucket.{name}",
                            old_type="aws_s3_bucket",
                            kind="bucket",
                            verdict="adopt",
                            evidence="sample",
                            note="",
                            new_address=f"module.idp.aws_s3_bucket.{name}",
                            import_id=f"idp-sample-{name}",
                        )
                        for name in ("input", "output_long_name")
                    ],
                    parameters={},
                    warnings=[],
                    pool_id=None,
                    admin_username=None,
                    tracking_table=None,
                    configuration_table=None,
                    upload_rules=[],
                    adopted_buckets=[],
                )
            )
        },
    }
    for directory, rendered in files.items():
        (out / directory).mkdir(parents=True)
        for name, text in rendered.items():
            (out / directory / name).write_text(text)


def cli_samples(manifest_path: Path, out: Path) -> None:
    result = subprocess.run(  # nosec B603 - fixed argv, no shell
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "--write-cli-samples",
            str(manifest_path),
            str(out),
        ],
        env=first_party_env(),
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        sys.stdout.write(result.stdout)
        sys.stderr.write(result.stderr)
        raise GateError(
            f"rendering the idp-cli root files failed (exit {result.returncode})"
        )
    written = sorted(p.relative_to(out) for p in out.rglob("*") if p.is_file())
    print(f"  rendered idp-cli root files: {', '.join(map(str, written))}")


def fmt_check(binary: Binary, exe: Path, label: str, directory: Path) -> bool:
    """``fmt -check -recursive -diff`` over ``directory``; True when nothing would change.

    ``fmt`` exits 0 over a directory holding nothing it reads, so an empty target
    (a translation or a render that wrote nowhere) is refused rather than passed.
    """
    if not any(directory.rglob("*.tf")) and not any(directory.rglob("*.tfvars")):
        raise GateError(f"fmt -check: {label} holds no .tf or .tfvars file")
    env = {
        **os.environ,
        "TF_IN_AUTOMATION": "1",
        "TF_INPUT": "0",
        "CHECKPOINT_DISABLE": "1",
    }
    env.pop("TF_CLI_ARGS", None)
    env.pop("TF_CLI_ARGS_fmt", None)
    result = subprocess.run(  # nosec B603 - fixed argv, no shell
        [str(exe), "fmt", "-check", "-recursive", "-diff", "-no-color", "."],
        cwd=directory,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    if result.returncode == 0:
        print(f"  {binary} fmt -check: {label} ok")
        return True
    sys.stdout.write(result.stdout)
    sys.stdout.write(result.stderr)
    print(f"  {binary} fmt -check: {label} FAILED (exit {result.returncode})")
    return False


def gate_providers(overrides: list[str]) -> dict[str, str]:
    """Exact provider pins: the lock file's, ``awscc`` from the vendored schema.

    ``overrides`` (``<ns>/<name>=<version>``) replace individual entries, for
    trying a provider bump locally before recording it in the lock file.
    """
    providers = dict(json.loads(LOCK_FILE.read_text()).get("providers", {}))
    providers["hashicorp/awscc"] = awscc_vendored_version()
    for spec in overrides:
        source, sep, version = spec.partition("=")
        if not sep or source.count("/") != 1 or not version:
            raise GateError(
                f"bad provider pin {spec!r}: expected <ns>/<name>=<version>"
            )
        providers[source] = version
    return providers


def run(args: argparse.Namespace) -> int:
    binaries = [Binary.parse(s) for s in args.binaries.split()]
    if not binaries:
        raise GateError("no binaries given")
    providers = gate_providers(args.providers.split())
    cache = Path(args.cache_dir).expanduser().resolve()
    plat = current_platform()
    print(f"terraform-check: {', '.join(map(str, binaries))} on {plat}")
    print(f"  providers: {', '.join(f'{k}={v}' for k, v in sorted(providers.items()))}")
    print(f"  cache: {cache}")

    variants = template_variants()
    print(f"  variants: {', '.join(variant_label(t, v) for t, v in variants)}")

    results: list[Result] = []
    fmt_failed: list[str] = []
    with tempfile.TemporaryDirectory(prefix="idp-terraform-check-") as tmp:
        modules: list[tuple[str, Path]] = []
        for template, variant in variants:
            label = variant_label(template, variant)
            module = Path(tmp) / f"module-{Path(template).stem}-{variant or 'standard'}"
            started = time.monotonic()
            translate(module, template, variant)
            print(f"  translated {label} in {time.monotonic() - started:.1f}s")
            modules.append((label, module))
        variant_count = len(modules)
        for template in extension_templates():
            label = extension_label(template)
            module = Path(tmp) / f"module-{label.replace(':', '-')}"
            started = time.monotonic()
            translate(module, template, extension=True)
            print(f"  translated {label} in {time.monotonic() - started:.1f}s")
            modules.append((label, module))
        print(f"  extensions: {len(modules) - variant_count}")
        samples = Path(tmp) / "idp-cli-root-files"
        cli_samples(modules[0][1] / "idp-terraform.json", samples)
        fmt_targets = modules + [
            (f"idp-cli {name}", samples / name) for name in CLI_SAMPLE_DIRS
        ]
        for binary in binaries:
            for label, module in modules:
                results.append(
                    check_one(binary, module, Path(tmp), cache, plat, providers, label)
                )
            exe = install(binary, cache, plat)
            print(f"\n== {binary}: fmt -check")
            for label, directory in fmt_targets:
                if not fmt_check(binary, exe, label, directory):
                    fmt_failed.append(f"{binary} fmt on {label}")

        run_plans(
            results,
            dict(modules),
            variant_label("template.yaml", None),
            args.plan_jobs,
            {
                **{variant_label(t, v): plan_pseudo_parameters(v) for t, v in variants},
                **{
                    label: PLAN_PSEUDO_PARAMETERS[None]
                    for label, _ in modules
                    if label.startswith(EXTENSION_LABEL_PREFIX)
                },
            },
        )

    print(
        "\nbinary             variant                     install   init  validate"
        "  errors  warnings     plan  result"
    )
    for r in results:
        plan = f"{r.plan_s:.0f}s" if r.plan == "ok" else r.plan
        print(
            f"{str(r.binary):<18} {r.variant:<26} {r.install_s:7.1f}s "
            f"{r.init_s:5.1f}s {r.validate_s:8.1f}s {r.errors:7d} {r.warnings:9d} "
            f"{plan:>8}  {'ok' if r.ok and r.plan != 'FAILED' else 'FAILED'}"
        )
    failed = [
        f"{r.binary} on {r.variant}" for r in results if not r.ok or r.plan == "FAILED"
    ] + fmt_failed
    if failed:
        print(f"\nterraform-check FAILED for {', '.join(failed)}")
        return 1
    planned = sorted({str(r.binary) for r in results if r.plan == "ok"})
    print(
        "\nterraform-check: every binary initialised and validated every variant's "
        "module, and found it and every idp-cli root file fmt-clean; "
        + (
            f"{', '.join(planned)} planned every variant offline"
            if planned
            else "NO module was planned offline (no Terraform binary was given)"
        )
    )
    return 0


def run_plans(
    results: list[Result],
    modules: dict[str, Path],
    standard: str,
    jobs: int,
    pseudo: dict[str, tuple[str, str]],
) -> None:
    """Step 5 over every validated module of a plan-checked binary, ``jobs`` at once.

    Each ``terraform test`` process is close to single-threaded (measured: CPU
    time within 10% of wall time), so running them side by side is what keeps the
    step's wall time near one module's plans rather than the sum. ``pseudo`` maps
    each variant label to the partition and region its mocks report.
    """
    pending = [r for r in results if r.ok and plan_checked(r.binary)]
    skipped = sorted({str(r.binary) for r in results if not plan_checked(r.binary)})
    if skipped:
        print(
            f"\n== offline plan: not run for {', '.join(skipped)} (OpenTofu's mocks "
            "fill computed attributes with random values at plan time; see "
            "scripts/terraform_check.py)"
        )
    if not any(plan_checked(r.binary) for r in results):
        print(
            "\n== offline plan: SKIPPED, not a pass: --binaries names no Terraform "
            "release, so no module was planned"
        )
    if not pending:
        return
    cases = {
        label: plan_cases(
            modules[label],
            label == standard,
            extension=label.startswith(EXTENSION_LABEL_PREFIX),
        )
        for label in modules
    }
    for label, these in cases.items():
        print(
            f"\n== offline plan cases for {label}: {', '.join(c.name for c in these)}"
        )

    def one(r: Result) -> tuple[Result, bool, str, float]:
        assert r.workdir is not None and r.exe is not None
        started = time.monotonic()
        passed, report = plan_one(r.exe, r.workdir, cases[r.variant], pseudo[r.variant])
        return r, passed, report, time.monotonic() - started

    started = time.monotonic()
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        for r, passed, report, seconds in pool.map(one, pending):
            r.plan, r.plan_s = ("ok" if passed else "FAILED"), seconds
            print(f"\n== {r.binary}: offline plan of {r.variant} ({seconds:.0f}s)")
            print(report)
            print(f"  plan {'ok' if passed else 'FAILED'}")
    print(
        f"\n== offline plan: {len(pending)} module(s), {jobs} at a time, in "
        f"{time.monotonic() - started:.0f}s"
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--binaries",
        default="",
        help="space-separated <tool>@<version> list (tool: terraform or tofu)",
    )
    parser.add_argument(
        "--providers",
        default="",
        help="space-separated <ns>/<name>=<version> pins overriding the lock file's, "
        "for trying a provider bump locally",
    )
    parser.add_argument(
        "--cache-dir",
        default="~/.cache/idp-terraform-check",
        help="where verified binaries and the provider plugin cache live",
    )
    parser.add_argument(
        "--plan-jobs",
        type=int,
        default=4,
        help="how many offline plans (one per binary and variant) run at once",
    )
    parser.add_argument(
        "--update-lock",
        nargs="+",
        metavar="TOOL@VERSION",
        help="record published checksums for these binaries in the lock file, "
        "then exit",
    )
    parser.add_argument(
        "--write-cli-samples",
        nargs=2,
        metavar=("MANIFEST", "OUT"),
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args(argv)
    try:
        if args.write_cli_samples:
            write_cli_samples(*map(Path, args.write_cli_samples))
            return 0
        if args.update_lock:
            return update_lock(args.update_lock)
        return run(args)
    except GateError as exc:
        print(f"terraform-check: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
