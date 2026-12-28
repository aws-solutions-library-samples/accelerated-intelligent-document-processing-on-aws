#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Static security scan of the CloudFormation templates and of the Terraform
generated from them, and a diff of the two.

This is ``make terraform-scan-diff``, which ``make terraform-check`` runs. It is
the third way the translation is checked, beside ``terraform validate`` (the
module is well formed) and the live parity tier (the deployed properties
match): a deployment can work and match on every property both sides have and
still be softer than CloudFormation, because a setting that hardened the
CloudFormation resource did not survive translation. A static scanner with
rules for both languages sees that as a finding on the Terraform side with no
counterpart on the CloudFormation side.

It runs one pinned scanner, ``checkov`` (``CHECKOV_VERSION`` in the Makefile),
over:

- the CloudFormation side: the source templates (main and every nested one,
  which carry the ``# checkov:skip`` comments the security review recorded) and
  the same templates SAM-expanded, so every function is a plain
  ``AWS::Lambda::Function`` as the translator sees it. A result from either
  counts; a skip in the source wins;
- the Terraform side: the module the translator generates offline from the
  standard ``template.yaml``. It carries a source skip as a Terraform
  ``#checkov:skip`` where ``terraform/translator/idp_tf/suppressions.py`` maps the
  rule exactly, so such a finding is skipped on both sides and is not counted
  here at all.

The same comparison is made for every in-tree feature-platform extension (each
``feature-platform/<dir>/template.yaml`` beside a ``feature.yaml``, derived by
``idp_tf.cli.extension_templates``, so a new extension is covered unlisted): its
template, and the same template prepared and SAM-expanded as ``--extension``
prepares it (``HostValueSource`` fixed to ``ssm``), against the module the
translator generates from it with ``--extension``, which is the module
``idp-feature-cli publish --terraform`` publishes. Each extension is compared on
its own, because its logical ids are its own, and its findings are named
``extension:<dir>/<resource>`` (and its Terraform-only findings counted by
``extension:<dir>/<resource type>``) in the same two baselines; the pinned
not-evaluated count of an extension is ``extensionNotEvaluatedCounts[<label>]``.
A translator-added finding is named after its extension too: the bridge follows
the template it is generated for, so an entry for the main module's bridge does
not answer for an extension's.

Each finding is reduced to (resource identity, check id). The identity is the
nested-stack path and logical id the translator's manifest records for every
Terraform address, so a bucket's ``aws_s3_bucket_versioning`` is the bucket.
A Terraform check is compared with its CloudFormation counterpart: the check
with the same id, or else the one CloudFormation check whose policy text is
identical (``checkov`` numbers some rules separately per framework, so the
IAM write-without-constraints rule is ``CKV_AWS_111`` for CloudFormation and
``CKV_AWS_290`` for Terraform). Then each failed Terraform check is one of:

- **equal**: the CloudFormation side fails or skips the same check on the same
  resource;
- **softer**: the CloudFormation side passes it. The gate fails;
- **translator-added**: the address has no CloudFormation identity (the
  custom-resource bridge, the label stack). The gate fails;
- **not evaluated on the CloudFormation side**: ``checkov`` evaluates
  CloudFormation conditions at the parameters' defaults and skips a resource
  whose condition is false there, while the Terraform side evaluates the
  resource. Computed per finding from the resource's ``Condition``; counted and
  pinned, so a new one fails;
- **no counterpart**: anything else. The gate fails.

- **terraform-only check**: the check has no CloudFormation counterpart, so
  nothing on the CloudFormation side can be compared with it.

Every finding the gate would fail on must have an entry, with its reason, in
``scripts/terraform_scan_baseline.json``; an entry that matches nothing fails
too, as does a change in the pinned count.

Findings on Terraform-only checks are ratcheted rather than compared, in
``scripts/terraform_scan_tf_only_baseline.json``: one entry per check id with
one reason (what the check is, and why it is accepted, what CloudFormation-side
setting covers it, or that it is a known gap), and a pinned count per
(check id, Terraform resource type). A check id with no entry fails, so does a
count above its pin, and so does a count below it (stale: lower the pin to the
number printed), as does a pinned pair that no longer occurs. So a change that
adds a Terraform-only finding fails here even though no CloudFormation result
exists to compare it with.

What it does not prove: a scanner sees what its rules look at. A guardrail
wired to an empty string, which started this, is invisible to every ``checkov``
rule; the translator's completeness check is what catches that one.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
TRANSLATOR_DIR = REPO_ROOT / "terraform" / "translator"
BASELINE = Path(__file__).resolve().with_name("terraform_scan_baseline.json")
TF_ONLY_BASELINE = (
    Path(__file__).resolve().with_name("terraform_scan_tf_only_baseline.json")
)
CHECK_ID = re.compile(r"\b(CKV2?_AWS_\d+)\b")
#: The label of the module generated from ``template.yaml``.
MAIN = "main"
#: The label of an extension's module: ``extension:<directory>``, as
#: ``scripts/terraform_check.py`` labels it.
EXTENSION_LABEL_PREFIX = "extension:"
NOT_EVALUATED = "not evaluated on the CloudFormation side"


@dataclass(frozen=True)
class Subject:
    """One CloudFormation template and the module generated from it."""

    label: str
    template: Path

    @property
    def extension(self) -> bool:
        return self.label != MAIN

    @property
    def slug(self) -> str:
        return self.label.replace(":", "-")


def subjects() -> list[Subject]:
    """The standard template, then every in-tree extension's template."""
    sys.path.insert(0, str(TRANSLATOR_DIR))
    from idp_tf.cli import extension_templates  # noqa: PLC0415

    found = extension_templates(REPO_ROOT)
    if not found:
        raise GateError("no feature-platform extension found to scan")
    return [Subject(MAIN, REPO_ROOT / "template.yaml")] + [
        Subject(EXTENSION_LABEL_PREFIX + Path(t).parent.name, REPO_ROOT / t)
        for t in found
    ]


class GateError(Exception):
    pass


# ------------------------------------------------------------------ checkov
def checkov_venv(version: str, cache: Path) -> Path:
    """The virtualenv ``checkov`` at ``version`` lives in, for this platform.

    Keyed by operating system, CPU architecture and Python version: CI runners of
    both architectures share one cache entry, and a virtualenv holds
    interpreter-specific binaries, so one built on another runner fails to start
    (``Exec format error``).
    """
    tag = (
        f"{platform.system().lower()}-{platform.machine().lower()}"
        f"-py{sys.version_info.major}{sys.version_info.minor}"
    )
    return cache.resolve() / f"checkov-{version}-{tag}"


def checkov_binary(version: str, cache: Path) -> Path:
    """``checkov`` at exactly ``version``, installed once into ``cache``.

    The path returned is absolute: CI passes the cache as a relative path
    (``.cache/idp-terraform-check`` on GitHub), and checkov is then run from
    other working directories, where a relative executable path names nothing.
    """
    venv = checkov_venv(version, cache)
    exe = venv / "bin" / "checkov"
    marker = venv / ".installed"
    if exe.is_file() and marker.is_file() and marker.read_text() == version:
        return exe
    if venv.exists():
        shutil.rmtree(venv)
    subprocess.run([sys.executable, "-m", "venv", str(venv)], check=True)  # nosec B603
    subprocess.run(  # nosec B603 - fixed argv, pinned version
        [
            str(venv / "bin" / "python"),
            "-m",
            "pip",
            "install",
            "--quiet",
            "--disable-pip-version-check",
            f"checkov=={version}",
        ],
        check=True,
    )
    marker.write_text(version)
    return exe


def checkov_command(exe: Path) -> list[str]:
    """How to start ``checkov``: the virtualenv's Python running its launcher.

    pip writes the launcher's ``#!`` line as the virtualenv's interpreter path,
    which under a CI checkout is longer than the 127 bytes older Linux kernels
    accept, so executing the launcher itself fails with ``Exec format error``.
    Executing the interpreter reads no ``#!`` line.
    """
    return [str(exe.parent / "python"), str(exe)]


def run_checkov(exe: Path, args: list[str], cwd: Path) -> list[dict]:
    env = {
        **os.environ,
        "BC_SKIP_MAPPING": "TRUE",
        "CHECKOV_RUN_SCA_PACKAGE_SCAN_V2": "",
    }
    proc = subprocess.run(  # nosec B603 - fixed argv
        [*checkov_command(exe), *args, "-o", "json", "--compact", "--skip-download"],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    # checkov exits 1 when it finds anything; only unparseable output is an error.
    try:
        data = json.loads(proc.stdout)
    except ValueError as e:
        raise GateError(
            f"checkov produced no JSON (rc={proc.returncode}): {proc.stderr[-2000:]}"
        ) from e
    return data if isinstance(data, list) else [data]


def check_policies(exe: Path, framework: str) -> dict[str, set[str]]:
    """``{AWS check id: {policy text}}`` from ``checkov --list``."""
    out = subprocess.run(  # nosec B603 - fixed argv
        [*checkov_command(exe), "--list", "--framework", framework],
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    return parse_check_list(out)


def parse_check_list(text: str) -> dict[str, set[str]]:
    """Parse the Markdown table ``checkov --list`` prints: ``| n | Id | Type |
    Entity | Policy | IaC | Link |``. A check appears once per entity."""
    policies: dict[str, set[str]] = {}
    for line in text.splitlines():
        cells = [c.strip() for c in line.split("|")]
        if len(cells) < 6 or not CHECK_ID.fullmatch(cells[2]):
            continue
        policies.setdefault(cells[2], set()).add(cells[5])
    return policies


def counterparts(cfn: dict[str, set[str]], tf: dict[str, set[str]]) -> dict[str, str]:
    """``{Terraform check id: CloudFormation check id}`` for every Terraform
    check with a CloudFormation counterpart: the same id, else the one
    CloudFormation check whose policy text is identical. Two candidates is no
    counterpart: the comparison would be a guess."""
    by_policy: dict[str, set[str]] = {}
    for cid, texts in cfn.items():
        for t in texts:
            by_policy.setdefault(_norm(t), set()).add(cid)
    out: dict[str, str] = {}
    for tid, texts in tf.items():
        if tid in cfn:
            out[tid] = tid
            continue
        found = set().union(*(by_policy.get(_norm(t), set()) for t in texts))
        if len(found) == 1:
            out[tid] = found.pop()
    return out


def _norm(policy: str) -> str:
    return " ".join(policy.lower().rstrip(".").split())


# --------------------------------------------------------------- translation
def _loaded(subject: Subject) -> dict:
    """The subject's template as the translator reads it: an extension's
    prepared as ``--extension`` prepares it."""
    sys.path.insert(0, str(TRANSLATOR_DIR))
    from idp_tf import extension
    from idp_tf.expand import load_template

    loaded = load_template(subject.template)
    return extension.prepare(loaded) if subject.extension else loaded


def translate(work: Path, subject: Subject | None = None):
    """Translate the subject's template offline (the standard one by default).
    Returns (module dir, tree)."""
    subject = subject or Subject(MAIN, REPO_ROOT / "template.yaml")
    sys.path.insert(0, str(TRANSLATOR_DIR))
    from idp_tf.awscc_schema import AwsccSchema
    from idp_tf.cli import VENDORED_SCHEMA, local_loader, main
    from idp_tf.expand import expand, offline_placeholders
    from idp_tf.translate import Translator

    out = work / subject.slug / "module"
    args = [str(subject.template), "--offline", "--out", str(out)]
    if subject.extension:
        args.append("--extension")
    if main(args) != 0:
        rel = subject.template.relative_to(REPO_ROOT)
        raise GateError(f"the translator failed on {rel}")
    template = expand(offline_placeholders(_loaded(subject)))
    tree = Translator(
        template,
        AwsccSchema(VENDORED_SCHEMA),
        nested_loader=local_loader(subject.template.parent),
    )
    return out, tree


def source_templates(
    work: Path, subject: Subject | None = None
) -> tuple[dict[str, str], Path]:
    """``{repo-relative source template: stack path}``, and a directory of the
    same templates SAM-expanded, one ``<stack path>.json`` each. The subject's
    own template is expanded as the translator reads it (an extension's
    prepared), its nested ones as they are."""
    subject = subject or Subject(MAIN, REPO_ROOT / "template.yaml")
    sys.path.insert(0, str(TRANSLATOR_DIR))
    from idp_tf.expand import expand, load_template, offline_placeholders

    expanded = work / subject.slug / "cfn-expanded"
    expanded.mkdir(parents=True)
    sources: dict[str, str] = {}

    def walk(path: Path, stack: str) -> None:
        sources[str(path.relative_to(REPO_ROOT))] = stack
        loaded = _loaded(subject) if path == subject.template else load_template(path)
        t = expand(offline_placeholders(loaded))
        (expanded / f"{stack.replace('/', '__') or '_root'}.json").write_text(
            json.dumps(t, default=str)
        )
        for lid, res in t.get("Resources", {}).items():
            if res["Type"] != "AWS::CloudFormation::Stack":
                continue
            url = res["Properties"]["TemplateURL"].removeprefix("./")
            child = (
                path.parent
                / url.removesuffix("/.aws-sam/packaged.yaml")
                / "template.yaml"
            )
            walk(child, f"{stack}/{lid}" if stack else lid)

    walk(subject.template, "")
    return sources, expanded


# ---------------------------------------------------------------- comparison
def _results(reports: list[dict], framework: str) -> list[tuple[str, dict]]:
    out = []
    for report in reports:
        if report.get("check_type") != framework:
            continue
        for kind in ("passed_checks", "failed_checks", "skipped_checks"):
            for r in report.get("results", {}).get(kind, []):
                out.append((kind.split("_")[0], r))
    return out


def cfn_status(
    source_reports: list[dict],
    expanded_reports: list[dict],
    sources: dict[str, str],
) -> dict[tuple[str, str, str], str]:
    """``{(stack, logical id, check): passed | failed | skipped}``."""
    rank = {"passed": 0, "failed": 1, "skipped": 2}
    status: dict[tuple[str, str, str], str] = {}

    def put(key, value):
        if key not in status or rank[value] > rank[status[key]]:
            status[key] = value

    for kind, r in _results(source_reports, "cloudformation"):
        stack = sources.get(r["file_path"].lstrip("/"))
        if stack is None:
            continue
        put((stack, r["resource"].split(".", 1)[1], r["check_id"]), kind)
    for kind, r in _results(expanded_reports, "cloudformation"):
        stem = Path(r["file_path"]).stem
        stack = "" if stem == "_root" else stem.replace("__", "/")
        put((stack, r["resource"].split(".", 1)[1], r["check_id"]), kind)
    return status


def tf_address(r: dict) -> str:
    """The module-qualified address of a Terraform finding, without instance keys."""
    address = r["resource"]
    if not address.startswith("module."):
        parts = Path(r["file_path"].lstrip("/")).parts
        prefix = ""
        i = 0
        while i + 1 < len(parts) and parts[i] == "modules":
            prefix += f"module.{parts[i + 1]}."
            i += 2
        address = prefix + address
    return re.sub(r"\[[^\]]*\]", "", address)


def classify(
    tf_reports: list[dict],
    status: dict[tuple[str, str, str], str],
    manifest: dict,
    conditional: set[tuple[str, str]],
    counterpart: dict[str, str],
) -> dict[str, list[dict]]:
    identity = {
        a: (e["stack"], e["logicalId"])
        for e in manifest["resources"]
        for a in e["addresses"]
    }
    out: dict[str, list[dict]] = {}
    for kind, r in _results(tf_reports, "terraform"):
        if kind != "failed":
            continue
        check = r["check_id"]
        address = tf_address(r)
        finding = {"check": check, "address": address, "name": r.get("check_name")}
        cfn_check = counterpart.get(check)
        if cfn_check is None:
            cls = "terraform-only check"
            finding["resourceType"] = _bare(address).split(".", 1)[0]
        elif address not in identity:
            cls = "translator-added"
            # The same generated file is emitted into every module that needs it.
            finding["resource"] = _bare(address)
        else:
            stack, lid = identity[address]
            finding["resource"] = f"{stack}/{lid}" if stack else lid
            if cfn_check != check:
                finding["cfnCheck"] = cfn_check
            cfn = status.get((stack, lid, cfn_check))
            if cfn in ("failed", "skipped"):
                cls = "equal"
            elif cfn == "passed":
                cls = "softer"
            elif (stack, lid) in conditional:
                cls = "not evaluated on the CloudFormation side"
            else:
                cls = "no counterpart"
        out.setdefault(cls, []).append(finding)
    return out


def qualify(classes: dict[str, list[dict]], label: str) -> dict[str, list[dict]]:
    """Name an extension's findings after its module, so they cannot collide with
    the main module's or another extension's: ``<label>/<resource>``, and a
    Terraform-only finding's ``<label>/<resource type>``. The main module's are
    left as they are.

    A translator-added finding is named after its module too, although the bridge
    it is on is the same generated file in every module: the bridge follows the
    template it is generated for (its VPC attachment, its bucket's access log
    destination, its key), so whether a check passes on it is a property of each
    module, and an entry on the bare address would also answer for the main
    module's bridge."""
    if label == MAIN:
        return classes
    for findings in classes.values():
        for f in findings:
            f["module"] = label
            f["address"] = f"{label}/{f['address']}"
            for key in ("resource", "resourceType"):
                if key in f:
                    f[key] = f"{label}/{f[key]}"
    return classes


def merge(into: dict[str, list[dict]], classes: dict[str, list[dict]]) -> None:
    for cls, findings in classes.items():
        into.setdefault(cls, []).extend(findings)


def _bare(address: str) -> str:
    """``module.a.module.b.aws_x.y`` -> ``aws_x.y``."""
    parts = address.split(".")
    return ".".join(parts[-2:])


def conditional_resources(tree) -> set[tuple[str, str]]:
    out: set[tuple[str, str]] = set()

    def walk(tr, stack: str) -> None:
        for lid, plan in tr.plans.items():
            if plan.condition:
                out.add((stack, lid))
            if plan.kind == "module":
                walk(tr.children[plan.name], f"{stack}/{lid}" if stack else lid)

    walk(tree, "")
    return out


GATED = ("softer", "translator-added", "no counterpart")


def verdict(classes: dict[str, list[dict]], baseline: dict, version: str) -> list[str]:
    """Failures: a gated finding with no baseline entry, an entry matching
    nothing, or a change in the pinned not-evaluated count."""
    problems = []
    if baseline.get("checkovVersion") != version:
        problems.append(
            f"the baseline was measured with checkov {baseline.get('checkovVersion')} "
            f"and the gate runs {version}; re-measure it with the pinned version"
        )
    entries = {(e["check"], e["resource"]): e for e in baseline.get("entries", [])}
    seen: set[tuple[str, str]] = set()
    for cls in GATED:
        for f in classes.get(cls, []):
            key = (f["check"], f["resource"])
            if key in entries:
                seen.add(key)
                continue
            problems.append(
                f"{cls}: {f['check']} ({f['name']}) fails on {f['address']} "
                f"[{f['resource']}]. Fix the translation, or add an entry with its "
                f"reason to {BASELINE.relative_to(REPO_ROOT)}"
            )
    for key in sorted(set(entries) - seen):
        problems.append(f"stale baseline entry, matches no finding: {key}")
    by_module = Counter(f.get("module", MAIN) for f in classes.get(NOT_EVALUATED, []))
    pinned = baseline.get("notEvaluatedCount")
    actual = by_module.pop(MAIN, 0)
    if pinned != actual:
        problems.append(
            f"findings on resources the CloudFormation scan skips (condition false "
            f"at the defaults): {actual}, pinned at {pinned} in the baseline. Read "
            "the new ones (printed above) and update notEvaluatedCount"
        )
    extension_pins = baseline.get("extensionNotEvaluatedCounts", {})
    for label in sorted(set(extension_pins) | set(by_module)):
        n, pin = by_module.get(label, 0), extension_pins.get(label)
        if pin != (n or None):
            problems.append(
                f"{label}: findings on resources the CloudFormation scan skips "
                f"(condition false at the defaults): {n}, pinned at {pin} in the "
                "baseline. Read the new ones (printed above) and update "
                "extensionNotEvaluatedCounts" + (" (remove the key)" if n == 0 else "")
            )
    return problems


def tf_only_verdict(findings: list[dict], baseline: dict, version: str) -> list[str]:
    """Failures of the Terraform-only ratchet: a check id with no entry or no
    reason, a (check id, resource type) count above its pin, below it (stale),
    or pinned and no longer occurring, and a baseline from another checkov."""
    name = TF_ONLY_BASELINE.name
    problems = []
    if baseline.get("checkovVersion") != version:
        problems.append(
            f"{name} was measured with checkov {baseline.get('checkovVersion')} "
            f"and the gate runs {version}; re-measure it with the pinned version"
        )
    actual = Counter((f["check"], f["resourceType"]) for f in findings)
    names = {f["check"]: f.get("name") for f in findings}
    checks = baseline.get("checks", {})
    for check in sorted({c for c, _ in actual} - set(checks)):
        types = {t: n for (c, t), n in sorted(actual.items()) if c == check}
        problems.append(
            f"new Terraform-only check {check} ({names[check]}) fails on {types}. "
            f"It has no CloudFormation counterpart to compare with: fix the "
            f"finding, or add an entry to {name} with a reason and these counts"
        )
    for check, entry in sorted(checks.items()):
        if not str(entry.get("reason", "")).strip():
            problems.append(f"{name}: {check} has no reason")
        pinned = entry.get("counts", {})
        for rtype in sorted(set(pinned) | {t for c, t in actual if c == check}):
            n, pin = actual.get((check, rtype), 0), pinned.get(rtype)
            if pin is None:
                problems.append(
                    f"Terraform-only {check} now fails on {n} {rtype}, which "
                    f"{name} does not pin. Fix it, or pin it with a reason"
                )
            elif n > pin:
                problems.append(
                    f"Terraform-only {check} fails on {n} {rtype}, pinned at {pin} "
                    f"in {name}: a new finding. Fix it, or raise the pin and say why"
                )
            elif n < pin:
                problems.append(
                    f"stale: Terraform-only {check} fails on {n} {rtype}, pinned "
                    f"at {pin} in {name}. Lower the pin to {n}"
                    + (" (remove the pair)" if n == 0 else "")
                )
    return problems


def scan_subject(
    exe: Path, tmp: Path, subject: Subject, counterpart: dict[str, str]
) -> dict[str, list[dict]]:
    """Translate one subject, scan both sides, and classify its Terraform
    findings (unqualified)."""
    module, tree = translate(tmp, subject)
    manifest = json.loads((module / "idp-terraform.json").read_text())
    sources, expanded = source_templates(tmp, subject)
    file_args = [a for s in sources for a in ("-f", s)]
    cfn_src = run_checkov(exe, [*file_args, "--framework", "cloudformation"], REPO_ROOT)
    cfn_exp = run_checkov(
        exe, ["-d", str(expanded), "--framework", "cloudformation"], expanded
    )
    tf = run_checkov(
        exe,
        [
            "-d",
            str(module),
            "--framework",
            "terraform",
            "--download-external-modules",
            "false",
        ],
        module,
    )
    status = cfn_status(cfn_src, cfn_exp, sources)
    return classify(tf, status, manifest, conditional_resources(tree), counterpart)


def run(args: argparse.Namespace) -> int:
    baseline = json.loads(BASELINE.read_text())
    tf_only_baseline = json.loads(TF_ONLY_BASELINE.read_text())
    exe = checkov_binary(args.checkov_version, args.cache_dir)
    counterpart = counterparts(
        check_policies(exe, "cloudformation"), check_policies(exe, "terraform")
    )
    classes: dict[str, list[dict]] = {}
    per_subject: dict[str, Counter] = {}
    with tempfile.TemporaryDirectory(prefix="idp-tf-scan-") as tmp:
        for subject in subjects():
            found = qualify(
                scan_subject(exe, Path(tmp), subject, counterpart), subject.label
            )
            per_subject[subject.label] = Counter({k: len(v) for k, v in found.items()})
            merge(classes, found)
    counts = Counter({k: len(v) for k, v in classes.items()})
    print(f"checkov {args.checkov_version}: failed Terraform checks by class:")
    for cls in (
        "equal",
        "softer",
        "translator-added",
        "no counterpart",
        NOT_EVALUATED,
        "terraform-only check",
    ):
        print(f"  {cls:45} {counts.get(cls, 0)}")
    print(f"  modules scanned: {len(per_subject)}")
    for label, found in per_subject.items():
        detail = ", ".join(f"{k} {n}" for k, n in sorted(found.items())) or "none"
        print(f"    {label}: {detail}")
    for f in classes.get(NOT_EVALUATED, []):
        print(f"  not evaluated: {f['check']} {f['address']}")
    if args.json:
        args.json.write_text(json.dumps(classes, indent=1, sort_keys=True) + "\n")
    tf_only = Counter(
        (f["check"], f["resourceType"]) for f in classes.get("terraform-only check", [])
    )
    for (check, rtype), n in sorted(tf_only.items()):
        print(f"  terraform-only: {check} {rtype} {n}")
    problems = verdict(classes, baseline, args.checkov_version)
    problems += tf_only_verdict(
        classes.get("terraform-only check", []),
        tf_only_baseline,
        args.checkov_version,
    )
    for p in problems:
        print(f"FAIL {p}")
    if problems:
        print(f"terraform-scan-diff: {len(problems)} problem(s)")
        return 1
    print(
        "terraform-scan-diff: no Terraform finding without a CloudFormation "
        "counterpart beyond the explained baseline, and every Terraform-only "
        "finding at its pinned count"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--checkov-version", required=True)
    ap.add_argument(
        "--cache-dir",
        type=Path,
        default=Path("~/.cache/idp-terraform-check").expanduser(),
    )
    ap.add_argument("--json", type=Path, help="write the classified findings here")
    args = ap.parse_args(argv)
    try:
        return run(args)
    except GateError as e:
        print(f"terraform-scan-diff: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
