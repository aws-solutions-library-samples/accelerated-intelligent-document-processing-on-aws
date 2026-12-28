# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Offline tests for ``scripts/terraform_check.py``, the ``make terraform-check`` gate.

Nothing here downloads anything: the fetcher is replaced, and ``init``/``validate``
are played by a stub executable. What is pinned is the part a green gate cannot
show on its own: that an archive whose hash disagrees with the committed lock is
refused, that a validation error fails the gate while warnings do not, and that
the pins in the lock still fall inside the ranges the generated module declares.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import re
import sys
import zipfile
from pathlib import Path

import pytest
from packaging.specifiers import SpecifierSet
from packaging.version import Version

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "terraform_check.py"
STATIC_FILES = REPO_ROOT / "terraform" / "translator" / "idp_tf" / "static_files.py"
MAKEFILE = REPO_ROOT / "Makefile"


def _load():
    spec = importlib.util.spec_from_file_location("_terraform_check_under_test", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    # Registered before it runs: its dataclasses resolve their own module through
    # sys.modules while the class body executes.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


tc = _load()


def _zip_with(name: str, payload: bytes) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr(name, payload)
    return buffer.getvalue()


def _fake_release(monkeypatch, tmp_path, *, published=None, served=None, locked=None):
    """Point the installer at an in-memory release of ``terraform@9.9.9``."""
    archive = _zip_with("terraform", b"#!/bin/sh\necho fake\n")
    digest = hashlib.sha256(archive).hexdigest()
    plat = "linux_amd64"
    lock = tmp_path / "lock.json"
    lock.write_text(
        json.dumps({"binaries": {"terraform@9.9.9": {plat: locked or digest}}})
    )
    monkeypatch.setattr(tc, "LOCK_FILE", lock)
    sums = f"{published or digest}  terraform_9.9.9_{plat}.zip\n".encode()
    fetched: list[str] = []

    def fetch(url: str) -> bytes:
        fetched.append(url)
        if url.endswith("_SHA256SUMS"):
            return sums
        return served if served is not None else archive

    monkeypatch.setattr(tc, "_fetch", fetch)
    return tc.Binary("terraform", "9.9.9"), plat, fetched


@pytest.mark.unit
def test_binary_specs_parse_and_bad_ones_are_refused() -> None:
    assert tc.Binary.parse("tofu@1.7.10") == tc.Binary("tofu", "1.7.10")
    for bad in ("terraform", "terraform@", "pulumi@3.0.0", "@1.0"):
        with pytest.raises(tc.GateError):
            tc.Binary.parse(bad)


@pytest.mark.unit
def test_install_verifies_and_then_reuses_the_cache(monkeypatch, tmp_path) -> None:
    binary, plat, fetched = _fake_release(monkeypatch, tmp_path)
    exe = tc.install(binary, tmp_path / "cache", plat)
    assert exe.read_bytes() == b"#!/bin/sh\necho fake\n"
    assert exe.stat().st_mode & 0o111
    count = len(fetched)
    assert tc.install(binary, tmp_path / "cache", plat) == exe
    assert len(fetched) == count, "a verified cached binary was downloaded again"


@pytest.mark.unit
def test_a_tampered_cached_binary_is_reinstalled(monkeypatch, tmp_path) -> None:
    binary, plat, fetched = _fake_release(monkeypatch, tmp_path)
    exe = tc.install(binary, tmp_path / "cache", plat)
    exe.write_bytes(b"something else")
    count = len(fetched)
    tc.install(binary, tmp_path / "cache", plat)
    assert exe.read_bytes() == b"#!/bin/sh\necho fake\n"
    assert len(fetched) > count


@pytest.mark.unit
def test_a_cache_entry_cannot_vouch_for_itself(monkeypatch, tmp_path) -> None:
    """A replaced binary with a matching digest file beside it is still refused.

    The cache used to hold the binary's own digest, so anything able to swap the
    binary could rewrite the digest too. Verification is against the committed
    lock now, through the archive kept beside the binary.
    """
    binary, plat, fetched = _fake_release(monkeypatch, tmp_path)
    exe = tc.install(binary, tmp_path / "cache", plat)
    exe.write_bytes(b"something else")
    (exe.parent / "terraform.sha256").write_text(
        hashlib.sha256(b"something else").hexdigest() + "\n"
    )
    count = len(fetched)
    tc.install(binary, tmp_path / "cache", plat)
    assert exe.read_bytes() == b"#!/bin/sh\necho fake\n"
    assert len(fetched) > count


@pytest.mark.unit
def test_a_cached_archive_that_no_longer_matches_the_lock_is_refetched(
    monkeypatch, tmp_path
) -> None:
    binary, plat, fetched = _fake_release(monkeypatch, tmp_path)
    exe = tc.install(binary, tmp_path / "cache", plat)
    archive = exe.parent / f"terraform_9.9.9_{plat}.zip"
    assert archive.is_file(), "the verified archive is not kept in the cache"
    archive.write_bytes(_zip_with("terraform", b"#!/bin/sh\necho fake\n") + b"x")
    count = len(fetched)
    tc.install(binary, tmp_path / "cache", plat)
    assert len(fetched) > count


@pytest.mark.unit
def test_every_template_variant_is_translated_and_validated(
    monkeypatch, tmp_path
) -> None:
    """The gate validates headless and govcloud too, not only the standard module.

    A govcloud translation once carried a ``depends_on`` naming a resource its
    emitter never wrote. It translated cleanly and only ``validate`` saw it.
    """
    translated: list[tuple[str, str | None]] = []
    translated_extensions: list[str] = []
    checked: list[tuple[str, str]] = []

    def fake_translate(out, template="template.yaml", variant=None, extension=False):
        out.mkdir(parents=True)
        if extension:
            translated_extensions.append(template)
        else:
            translated.append((template, variant))

    def fake_check(binary, module, work, cache, plat, providers, variant):
        checked.append((str(binary), variant))
        return tc.Result(
            binary,
            variant,
            ok=True,
            workdir=work / f"{binary}-{variant}",
            exe=tmp_path / "tool",
        )

    formatted: list[tuple[str, str]] = []

    def fake_fmt(binary, exe, label, directory):
        formatted.append((str(binary), label))
        return True

    planned: list[tuple[str, tuple[str, ...]]] = []
    plan_passes = {"value": True}

    def fake_plan_cases(module, probe, extension=False):
        if extension:
            return [tc.PlanCase("defaults", {})]
        names = ["defaults", "every_toggle_inverted"] + (["probe"] if probe else [])
        return [tc.PlanCase(n, {}) for n in names]

    partitions: dict[str, str] = {}

    def fake_plan_one(exe, workdir, cases, pseudo):
        planned.append((workdir.name, tuple(c.name for c in cases)))
        partitions[workdir.name] = pseudo[0]
        return plan_passes["value"], ""

    monkeypatch.setattr(tc, "translate", fake_translate)
    monkeypatch.setattr(tc, "check_one", fake_check)
    monkeypatch.setattr(tc, "cli_samples", lambda manifest, out: None)
    monkeypatch.setattr(tc, "install", lambda *_: tmp_path / "tool")
    monkeypatch.setattr(tc, "fmt_check", fake_fmt)
    monkeypatch.setattr(tc, "current_platform", lambda: "linux_amd64")
    monkeypatch.setattr(tc, "plan_cases", fake_plan_cases)
    monkeypatch.setattr(tc, "plan_one", fake_plan_one)
    args = tc.argparse.Namespace(
        binaries="terraform@1.7.5 tofu@1.10.10",
        providers="",
        cache_dir=str(tmp_path / "cache"),
        plan_jobs=2,
    )
    assert tc.run(args) == 0
    variants = tc.template_variants()
    assert {v for _, v in variants} >= {None, "headless", "govcloud"}
    assert translated == variants
    # Every in-tree extension too, as an extension.
    extensions = tc.extension_templates()
    assert "feature-platform/sample-feature/template.yaml" in extensions
    assert translated_extensions == extensions
    variant_labels = [tc.variant_label(t, v) for t, v in variants]
    extension_labels = [tc.extension_label(t) for t in extensions]
    labels = variant_labels + extension_labels
    binaries = ("terraform@1.7.5", "tofu@1.10.10")
    assert checked == [(b, label) for b in binaries for label in labels]
    # Every binary checks the layout of every module and every idp-cli root file.
    targets = labels + [f"idp-cli {name}" for name in tc.CLI_SAMPLE_DIRS]
    assert formatted == [(b, label) for b in binaries for label in targets]
    # Every variant is planned with the Terraform binary, the probe only on the
    # standard one, and nothing is planned with OpenTofu; every extension is
    # planned under its own cases.
    assert sorted(planned) == sorted(
        [
            (
                f"terraform@1.7.5-{label}",
                ("defaults", "every_toggle_inverted")
                + (("probe",) if label == labels[0] else ()),
            )
            for label in variant_labels
        ]
        + [(f"terraform@1.7.5-{label}", ("defaults",)) for label in extension_labels]
    )

    # The govcloud variant is planned in its own partition.
    assert partitions["terraform@1.7.5-template.yaml[govcloud]"] == "aws-us-gov"
    assert partitions["terraform@1.7.5-template.yaml[standard]"] == "aws"

    # A plan that fails fails the gate.
    plan_passes["value"] = False
    assert tc.run(args) == 1
    plan_passes["value"] = True

    # A file any binary would rewrite fails the gate.
    monkeypatch.setattr(tc, "fmt_check", lambda b, e, label, d: "tofu" not in str(b))
    assert tc.run(args) == 1


@pytest.mark.unit
def test_the_translator_subprocess_imports_first_party_code_from_this_checkout() -> (
    None
):
    roots = tc.first_party_env()["PYTHONPATH"].split(tc.os.pathsep)
    assert str(REPO_ROOT / "lib" / "idp_sdk") in roots


@pytest.mark.unit
def test_published_sums_disagreeing_with_the_lock_are_refused(
    monkeypatch, tmp_path
) -> None:
    binary, plat, _ = _fake_release(monkeypatch, tmp_path, published="0" * 64)
    with pytest.raises(tc.GateError, match="committed lock"):
        tc.install(binary, tmp_path / "cache", plat)


@pytest.mark.unit
def test_an_archive_matching_neither_hash_is_refused(monkeypatch, tmp_path) -> None:
    binary, plat, _ = _fake_release(monkeypatch, tmp_path, served=b"not the archive")
    with pytest.raises(tc.GateError, match="Refusing to install"):
        tc.install(binary, tmp_path / "cache", plat)
    assert not (
        tmp_path / "cache" / "bin" / "terraform" / "9.9.9" / plat / "terraform"
    ).exists()


@pytest.mark.unit
def test_a_platform_with_no_committed_hash_is_refused(monkeypatch, tmp_path) -> None:
    binary, _, _ = _fake_release(monkeypatch, tmp_path)
    with pytest.raises(tc.GateError, match="no committed checksum"):
        tc.install(binary, tmp_path / "cache", "darwin_arm64")


@pytest.mark.unit
def test_non_https_downloads_are_refused() -> None:
    with pytest.raises(tc.GateError, match="non-HTTPS"):
        tc._fetch("http://releases.hashicorp.com/terraform/")


def _stub_tool(tmp_path: Path, report: dict, validate_rc: int) -> Path:
    exe = tmp_path / "stub-terraform"
    exe.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = init ]; then echo initialised; exit 0; fi\n'
        f"cat <<'JSON'\n{json.dumps(report)}\nJSON\n"
        f"exit {validate_rc}\n"
    )
    exe.chmod(0o755)
    return exe


def _run_stub(monkeypatch, tmp_path, report: dict, validate_rc: int):
    exe = _stub_tool(tmp_path, report, validate_rc)
    monkeypatch.setattr(tc, "install", lambda *_: exe)
    module = tmp_path / "module"
    module.mkdir()
    (module / "main.tf").write_text("")
    return tc.check_one(
        tc.Binary("terraform", "9.9.9"),
        module,
        tmp_path,
        tmp_path / "cache",
        "linux_amd64",
        {"hashicorp/aws": "6.0.0"},
    )


@pytest.mark.unit
def test_warnings_alone_pass(monkeypatch, tmp_path) -> None:
    report = {
        "valid": True,
        "diagnostics": [{"severity": "warning", "summary": "Argument is deprecated"}],
    }
    result = _run_stub(monkeypatch, tmp_path, report, 0)
    assert result.ok and result.warnings == 1 and result.errors == 0


@pytest.mark.unit
def test_an_error_fails(monkeypatch, tmp_path) -> None:
    report = {
        "valid": False,
        "diagnostics": [{"severity": "error", "summary": "Unsupported argument"}],
    }
    result = _run_stub(monkeypatch, tmp_path, report, 1)
    assert not result.ok and result.errors == 1


@pytest.mark.unit
def test_an_error_fails_even_if_the_exit_code_says_otherwise(
    monkeypatch, tmp_path
) -> None:
    report = {
        "valid": True,
        "diagnostics": [{"severity": "error", "summary": "Unsupported argument"}],
    }
    assert not _run_stub(monkeypatch, tmp_path, report, 0).ok


@pytest.mark.unit
def test_unparseable_validate_output_fails(monkeypatch, tmp_path) -> None:
    exe = tmp_path / "stub-terraform"
    exe.write_text("#!/bin/sh\necho not json\n")
    exe.chmod(0o755)
    monkeypatch.setattr(tc, "install", lambda *_: exe)
    module = tmp_path / "module"
    module.mkdir()
    result = tc.check_one(
        tc.Binary("terraform", "9.9.9"), module, tmp_path, tmp_path / "c", "x", {}
    )
    assert not result.ok


@pytest.mark.unit
def test_the_override_pins_every_provider_exactly() -> None:
    providers = tc.gate_providers([])
    text = tc.override_tf(providers)
    assert providers["hashicorp/awscc"] == tc.awscc_vendored_version()
    for source, version in providers.items():
        assert f'source  = "{source}"' in text
        assert f'version = "= {version}"' in text
    assert tc.gate_providers(["hashicorp/aws=6.1.0"])["hashicorp/aws"] == "6.1.0"
    with pytest.raises(tc.GateError):
        tc.gate_providers(["aws=6.1.0"])


def _versions_tf_ranges() -> dict[str, SpecifierSet]:
    """``{provider source: range}`` from the generated ``versions.tf`` template,
    from the ``awscc`` block a module generated in a comparison mode declares
    (``static_files.AWSCC_BLOCK``), which the binary tests still plan, and from
    the ``random`` block of a module that generates a secret's value
    (``static_files.RANDOM_BLOCK``)."""
    text = STATIC_FILES.read_text()
    block = "\n".join(
        text[
            text.index(f"{name} = ") : text.index(
                '"""\n', text.index(f"{name} = ") + 20
            )
        ]
        for name in ("VERSIONS_TF", "AWSCC_BLOCK", "RANDOM_BLOCK")
    )
    # Line by line rather than one pattern spanning lines: each version line
    # belongs to the source line before it, with only comments between.
    ranges = {}
    source = None
    for line in block.splitlines():
        line = line.strip()
        found = re.match(r'source\s*=\s*"([^"]+)"', line)
        if found:
            source = found.group(1)
            continue
        found = re.match(r'version\s*=\s*"([^"]+)"', line)
        if found and source:
            ranges[source] = found.group(1)
            source = None
        elif line and not line.startswith("#"):
            source = None
    return {
        s: SpecifierSet(v.replace("AWSCC_VERSION", tc.awscc_vendored_version()))
        for s, v in ranges.items()
    }


@pytest.mark.unit
def test_every_pinned_provider_satisfies_the_generated_range() -> None:
    """A pin outside the module's own range makes ``init`` fail for the wrong reason."""
    ranges = _versions_tf_ranges()
    providers = tc.gate_providers([])
    assert set(providers) == set(ranges), (
        f"the gate pins {sorted(providers)} but versions.tf declares {sorted(ranges)}"
    )
    for source, version in providers.items():
        assert Version(version) in ranges[source], (
            f"{source}={version} is outside versions.tf's range {ranges[source]}"
        )


def _makefile_pin(name: str) -> str:
    match = re.search(rf"^{name}\s*:=\s*(\S+)", MAKEFILE.read_text(), re.MULTILINE)
    assert match, f"{name} is not declared in the Makefile"
    return match.group(1)


@pytest.mark.unit
def test_the_floor_pins_are_the_oldest_releases_supported() -> None:
    """The floor release tested is the oldest one each tool is supported on.

    For Terraform that is what the generated ``required_version = ">= 1.7.0"``
    admits. OpenTofu reads the same constraint but needs 1.10 for the
    ``removed { lifecycle { destroy = false } }`` blocks a renamed custom
    resource gets, which ``idp-cli`` enforces with ``OPENTOFU_MIN_VERSION`` in
    ``lib/idp_sdk/idp_sdk/_core/terraform_deploy.py``. A floor pin on a later
    minor than the supported one would stop testing that promise while the
    range, or the refusal, kept making it; one on an earlier minor would test a
    release that is refused.
    """
    match = re.search(r'required_version = ">= (\d+)\.(\d+)', STATIC_FILES.read_text())
    assert match, "versions.tf no longer declares a required_version floor"
    floor = match.groups()
    pin = _makefile_pin("TERRAFORM_FLOOR_VERSION")
    assert tuple(pin.split(".")[:2]) == floor, (
        f"TERRAFORM_FLOOR_VERSION={pin} is not on the {'.'.join(floor)} line "
        "that versions.tf's required_version admits as its floor"
    )
    sdk = (REPO_ROOT / "lib/idp_sdk/idp_sdk/_core/terraform_deploy.py").read_text()
    m = re.search(r"^OPENTOFU_MIN_VERSION = \((\d+), (\d+), (\d+)\)$", sdk, re.M)
    assert m, "terraform_deploy.py no longer declares OPENTOFU_MIN_VERSION"
    pin = _makefile_pin("OPENTOFU_FLOOR_VERSION")
    assert tuple(pin.split(".")[:2]) == m.groups()[:2], (
        f"OPENTOFU_FLOOR_VERSION={pin} is not on the {m.group(1)}.{m.group(2)} "
        "line that idp-cli's OPENTOFU_MIN_VERSION refuses below"
    )
    assert tuple(int(n) for n in pin.split(".")) >= tuple(int(n) for n in m.groups()), (
        f"OPENTOFU_FLOOR_VERSION={pin} is a release idp-cli refuses"
    )


@pytest.mark.unit
def test_every_locked_binary_covers_every_locked_platform() -> None:
    lock = json.loads(tc.LOCK_FILE.read_text())["binaries"]
    assert lock, "the lock file records no binaries"
    for spec, entry in lock.items():
        tc.Binary.parse(spec)
        assert set(entry) == set(tc.LOCKED_PLATFORMS), spec
        for digest in entry.values():
            assert re.fullmatch(r"[0-9a-f]{64}", digest), (spec, digest)


@pytest.mark.unit
def test_the_lock_holds_exactly_the_keys_its_readers_know() -> None:
    """The gate reads ``binaries`` and ``providers``; the publish's runner image
    reads ``runner`` and ``providerArchives`` too (``idp_sdk._core.images.
    terraform_tools``). A key neither knows is a pin nothing enforces."""
    doc = json.loads(tc.LOCK_FILE.read_text())
    assert set(doc) == {
        "_comment",
        "providers",
        "runner",
        "providerArchives",
        "binaries",
    }
    assert set(doc["runner"]) == {"terraform"}
    runner = f"terraform@{doc['runner']['terraform']}"
    assert "linux_arm64" in doc["binaries"].get(runner, {}), runner
    assert set(doc["providerArchives"]) == {
        f"{source}@{version}" for source, version in doc["providers"].items()
    }
    for spec, entry in doc["providerArchives"].items():
        assert set(entry) == {"linux_arm64"}, spec
        assert re.fullmatch(r"[0-9a-f]{64}", entry["linux_arm64"]), spec


@pytest.mark.unit
def test_recording_a_binary_keeps_the_runner_keys(monkeypatch, tmp_path) -> None:
    lock = tmp_path / "lock.json"
    doc = json.loads(tc.LOCK_FILE.read_text())
    lock.write_text(json.dumps(doc))
    monkeypatch.setattr(tc, "LOCK_FILE", lock)
    sums = {
        f"terraform_9.9.9_{plat}.zip": f"{index:064x}"
        for index, plat in enumerate(tc.LOCKED_PLATFORMS)
    }
    monkeypatch.setattr(tc, "published_sums", lambda binary: sums)
    assert tc.update_lock(["terraform@9.9.9"]) == 0
    written = json.loads(lock.read_text())
    assert written["runner"] == doc["runner"]
    assert written["providerArchives"] == doc["providerArchives"]
    assert "terraform@9.9.9" in written["binaries"]


def _stub_fmt(tmp_path: Path, rc: int) -> Path:
    """A ``terraform`` that records its argv and exits ``rc`` for ``fmt``."""
    exe = tmp_path / "stub-fmt"
    exe.write_text(f'#!/bin/sh\necho "$@" > "{tmp_path}/argv"\nexit {rc}\n')
    exe.chmod(0o755)
    return exe


@pytest.mark.unit
@pytest.mark.parametrize(("rc", "clean"), [(0, True), (3, False), (2, False)])
def test_fmt_check_passes_only_when_the_binary_would_change_nothing(
    tmp_path, rc, clean
) -> None:
    target = tmp_path / "module"
    target.mkdir()
    (target / "main.tf").write_text("")
    exe = _stub_fmt(tmp_path, rc)
    assert tc.fmt_check(tc.Binary("terraform", "9.9.9"), exe, "m", target) is clean
    argv = (tmp_path / "argv").read_text().split()
    assert argv[0] == "fmt" and {"-check", "-recursive", "-diff"} <= set(argv)


@pytest.mark.unit
def test_fmt_check_refuses_a_directory_it_would_read_nothing_in(tmp_path) -> None:
    """``fmt`` exits 0 over a directory with no HCL in it; that is not a pass."""
    target = tmp_path / "empty"
    target.mkdir()
    (target / "README.md").write_text("x = 1\n")
    exe = _stub_fmt(tmp_path, 0)
    with pytest.raises(tc.GateError, match="no .tf or .tfvars"):
        tc.fmt_check(tc.Binary("terraform", "9.9.9"), exe, "empty", target)


@pytest.mark.unit
def test_the_idp_cli_root_file_samples_are_rendered(tmp_path) -> None:
    """The renderer the gate formats runs against the SDK's own functions, and
    writes every root file ``idp-cli`` can write."""
    manifest = tmp_path / "idp-terraform.json"
    manifest.write_text(
        json.dumps(
            {
                "parameters": {
                    "AdminEmail": {"variable": "admin_email", "type": "String"},
                    "MaxConcurrentWorkflows": {
                        "variable": "max_concurrent_workflows",
                        "type": "Number",
                    },
                    "Subnets": {"variable": "subnets", "type": "CommaDelimitedList"},
                    "Secret": {
                        "variable": "secret",
                        "type": "String",
                        "sensitive": True,
                    },
                }
            }
        )
    )
    out = tmp_path / "samples"
    tc.write_cli_samples(manifest, out)
    written = {str(p.relative_to(out)) for p in out.rglob("*") if p.is_file()}
    assert written == {
        "root-minimal/main.tf",
        "root-minimal/terraform.tfvars",
        "root-full/main.tf",
        "root-full/terraform.tfvars",
        "root-full/backend.tf",
        "migration/adopt.tf",
    }
    assert {d.name for d in out.iterdir()} == set(tc.CLI_SAMPLE_DIRS)
    full = (out / "root-full" / "terraform.tfvars").read_text()
    assert "max_concurrent_workflows" in full and "secret" in full


# ------------------------------------------------------------- extensions
def _extension_module(tmp_path: Path, names: list[str], toggle: bool = False) -> Path:
    module = tmp_path / "module-extension-x"
    module.mkdir()
    (module / "ssm_parameters.tf").write_text(
        "".join(
            f'data "aws_ssm_parameter" "ssm_idp_{n.lower()}" {{\n'
            f'  name = "/idp/${{var.main_stack_name}}/{n}"\n}}\n'
            for n in names
        )
    )
    toggle_var = (
        'variable "enable_x" {\n  type = string\n  default = "false"\n'
        '  validation {\n    condition = contains(["true", "false"], var.enable_x)\n'
        '    error_message = "x"\n  }\n}\n'
        if toggle
        else ""
    )
    (module / "variables.tf").write_text(
        'variable "stack_name" {\n  type = string\n}\n'
        'variable "main_stack_name" {\n  type = string\n}\n'
        'variable "feature_bucket" {\n  type = string\n}\n' + toggle_var
    )
    (module / "idp-terraform.json").write_text(
        json.dumps(
            {
                "parameters": {
                    "MainStackName": {"variable": "main_stack_name", "required": True},
                    "FeatureBucket": {"variable": "feature_bucket", "required": True},
                }
            }
        )
    )
    return module


@pytest.mark.unit
def test_an_extension_plan_reads_each_host_value_from_a_sample(tmp_path) -> None:
    module = _extension_module(
        tmp_path, ["UserPoolId", "CustomerManagedEncryptionKeyArn"]
    )
    [case] = tc.plan_cases(module, probe=False, extension=True)
    assert case.name == "defaults"
    assert case.variables["main_stack_name"] == "idp-plan"
    assert dict(case.data_overrides) == {
        "ssm_idp_userpoolid": tc.PLAN_HOST_VALUE_SAMPLES["UserPoolId"],
        "ssm_idp_customermanagedencryptionkeyarn": tc.PLAN_HOST_VALUE_SAMPLES[
            "CustomerManagedEncryptionKeyArn"
        ],
    }
    text = tc.render_plan_tests([case])
    assert "override_data {" in text
    assert "target = data.aws_ssm_parameter.ssm_idp_userpoolid" in text
    assert '"us-east-1_EXAMPLE12"' in text


@pytest.mark.unit
def test_an_extension_with_toggles_is_also_planned_inverted(tmp_path) -> None:
    module = _extension_module(tmp_path, ["UserPoolId"], toggle=True)
    cases = tc.plan_cases(module, probe=False, extension=True)
    assert [c.name for c in cases] == ["defaults", "every_toggle_inverted"]
    assert cases[1].variables["enable_x"] == "true"


@pytest.mark.unit
def test_a_host_value_with_no_sample_fails_by_name(tmp_path) -> None:
    module = _extension_module(tmp_path, ["UserPoolId", "SomethingNew"])
    with pytest.raises(tc.GateError, match="SomethingNew"):
        tc.plan_cases(module, probe=False, extension=True)


@pytest.mark.unit
def test_an_extension_module_reading_no_host_value_is_refused(tmp_path) -> None:
    """Non-vacuity: a module translated without --extension would read none."""
    module = _extension_module(tmp_path, [])
    with pytest.raises(tc.GateError, match="reads no host value"):
        tc.plan_cases(module, probe=False, extension=True)


@pytest.mark.unit
def test_every_host_value_has_a_sample() -> None:
    """The samples cover the contract, so a new extension reading any contract
    value is planned rather than refused."""
    sys.path.insert(0, str(REPO_ROOT / "lib" / "idp_feature_sdk"))
    from idp_feature_sdk.host_values import HOST_VALUE_NAMES

    assert set(HOST_VALUE_NAMES) == set(tc.PLAN_HOST_VALUE_SAMPLES)
