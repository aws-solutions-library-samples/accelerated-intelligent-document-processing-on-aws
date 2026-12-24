"""Command line: translate a packaged CloudFormation template to a module tree."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sys
import zipfile
from pathlib import Path
from typing import Any, Callable

from . import completeness, extension, mapper_registry, moved, safety, suppressions
from . import plugin as plugins
from .assets import deterministic_zip
from .aws_mappers import HYBRID_TYPES
from .aws_mappers_messaging import generates_secret_value
from .awscc_schema import AwsccSchema, awscc_type_name
from .expand import expand, load_template, offline_placeholders
from .hclfmt import format_hcl
from .static_files import bridge_tf, label_tf, versions_tf
from .translate import (
    ENI_RELEASE_SLEEP,
    EXTENSION_STACK_NAME_MAX_LENGTH,
    LIFECYCLE_OVERRIDES,
    MODES,
    STABLE_CUSTOM_OUTPUTS,
    TAGS_VAR,
    TranslationError,
    Translator,
    report_json,
)

BRIDGE_SRC = Path(__file__).resolve().parents[2] / "bridge" / "index.py"
VENDORED_SCHEMA = Path(__file__).resolve().parents[1] / "schemas" / "awscc.json"
# (main template relative to the repository root, variant) pairs the translator
# must handle. A variant is produced by the SDK's own template transformer, the
# same one `idp-cli publish --headless/--govcloud` uses.
TEMPLATE_VARIANTS = (
    ("template.yaml", None),
    ("template.yaml", "headless"),
    ("template.yaml", "govcloud"),
)


#: Where the in-tree feature-platform extensions live, relative to the repository
#: root. An extension is a directory there holding ``feature.yaml``.
EXTENSIONS_DIR = "feature-platform"


def extension_templates(repo: Path) -> list[str]:
    """Every in-tree extension's template, relative to the repository root, the
    set ``--extension`` must translate (``tests/test_extension.py``).
    Derived from ``feature.yaml``, so a new extension is covered unlisted."""
    root = repo / EXTENSIONS_DIR
    return sorted(
        f"{EXTENSIONS_DIR}/{manifest.parent.name}/template.yaml"
        for manifest in root.glob("*/feature.yaml")
        if (manifest.parent / "template.yaml").is_file()
    )


def apply_variant(template: Path, variant: str | None, workdir: Path) -> Path:
    """Write the variant of a main template into workdir and return its path."""
    if variant is None:
        return template
    import yaml

    from idp_sdk import IDPClient  # noqa: PLC0415 - only the variants need it

    # The transformers read packaged templates, which use long-form intrinsics;
    # a source template uses short tags (!Ref, !Equals), so write it long-form.
    long_form = workdir / "template-long-form.yaml"
    long_form.write_text(yaml.safe_dump(load_template(template), sort_keys=False))
    out = workdir / f"template-{variant}.yaml"
    publish = IDPClient().publish
    if variant == "headless":
        result = publish.transform_template_headless(str(long_form), str(out))
    elif variant == "govcloud":
        # The gate validates the Terraform; CloudFormation's own lint of the
        # transformed template is the CloudFormation gate's job.
        result = publish.transform_template_govcloud(
            str(long_form), str(out), lint_region=None
        )
    else:
        raise TranslationError(f"unknown variant {variant!r}")
    ok = result.success
    if not ok:
        raise TranslationError(f"the {variant} transform failed for {template}")
    return out


def cfn_types_in_tree(
    template: Path, variant: str | None = None, is_extension: bool = False
) -> set[str]:
    """Every resource type in a template and its nested templates (offline)."""
    import tempfile

    root = template.resolve().parent
    loader = local_loader(root)
    types: set[str] = set()
    with tempfile.TemporaryDirectory() as tmp:
        source = apply_variant(template, variant, Path(tmp))
        loaded = load_template(source)
        if is_extension:
            loaded = extension.prepare(loaded)
        pending = [expand(offline_placeholders(loaded))]
    while pending:
        t = pending.pop()
        for res in t.get("Resources", {}).values():
            types.add(res["Type"])
            if res["Type"] == "AWS::CloudFormation::Stack":
                url = (res.get("Properties") or {}).get("TemplateURL")
                if isinstance(url, str):
                    pending.append(loader(url))
    return types


#: A published nested-template URL, path style. The region is optional: in
#: us-east-1 the publisher writes the global endpoint, ``https://s3.amazonaws.com``,
#: which names none.
S3_URL = re.compile(
    r"https://s3(?:[.-]([a-z0-9-]+))?\.amazonaws\.com[^/]*/([^/]+)/(.+)$"
)
#: The region the global endpoint serves.
S3_GLOBAL_ENDPOINT_REGION = "us-east-1"


def s3_loader(cache: Path) -> Callable[[str], dict[str, Any]]:
    """Fetch a nested template by its published S3 URL, then expand it."""

    def load(url: str) -> dict[str, Any]:
        import boto3

        m = S3_URL.match(url)
        if not m:
            raise TranslationError(f"cannot read nested TemplateURL {url}")
        region, bucket, key = m.groups()
        region = region or S3_GLOBAL_ENDPOINT_REGION
        target = cache / key.replace("/", "_")
        if not target.exists():
            cache.mkdir(parents=True, exist_ok=True)
            s3 = boto3.client("s3", region_name=region)
            s3.download_file(bucket, key, str(target))
        return expand(load_template(target))

    return load


def local_loader(root: Path) -> Callable[[str], dict[str, Any]]:
    """Resolve a nested stack's local TemplateURL to its source template.

    In the source templates a nested stack is
    ``./<dir>/.aws-sam/packaged.yaml``; its source is ``<dir>/template.yaml``.
    """

    def load(url: str) -> dict[str, Any]:
        rel = url.removeprefix("./")
        if not rel.endswith("/.aws-sam/packaged.yaml"):
            raise TranslationError(f"cannot resolve nested TemplateURL {url} offline")
        source = root / rel.removesuffix("/.aws-sam/packaged.yaml") / "template.yaml"
        if not source.exists():
            raise TranslationError(f"nested template {source} not found")
        return expand(offline_placeholders(load_template(source)))

    return load


def write_module(
    tr: Translator, out: Path, files: dict[str, str], rendered: bool = False
) -> None:
    files["versions.tf"] = versions_tf(
        (tr.schema.version or "1.0.0") if tree_uses_awscc(tr) else None,
        uses_random=tree_generates_secret_value(tr),
    )
    if tr.custom_tokens:
        files["bridge.tf"] = bridge_tf(
            tr.permissions_boundary_variable(),
            kms_key=tr.bridge_kms_key(),
            access_log_bucket=tr.bridge_access_log_bucket(),
            vpc=tr.bridge_vpc_config(),
            eni_release=(
                f"time_sleep.{ENI_RELEASE_SLEEP}" if tr.bridge_eni_holds() else None
            ),
            access_log_optional=tr.bridge_access_log_optional(),
        )
    out.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        # Laid out as `terraform fmt` would leave it, so a module vendored into a
        # repository with a formatting gate passes `terraform fmt -check`.
        (out / name).write_text(format_hcl(text) if name.endswith(".tf") else text)
    if tr.custom_tokens:
        # Source alongside for reading; the function deploys the zip.
        (out / "bridge").mkdir(exist_ok=True)
        shutil.copy(BRIDGE_SRC, out / "bridge" / "index.py")
        tr.assets["zips/cfn_bridge.zip"] = deterministic_zip(
            {"index.py": BRIDGE_SRC.read_bytes()}
        )
    for rel, data in tr.assets.items():
        (out / rel).parent.mkdir(parents=True, exist_ok=True)
        (out / rel).write_bytes(data)
    (out / "translation-report.json").write_text(report_json(tr))
    for name, child in tr.children.items():
        child_files = child.last_render if rendered else child.render()
        write_module(child, out / "modules" / name, child_files, rendered)


def tree_uses_awscc(tr: Translator) -> bool:
    """Whether this module or any module under it has an awscc resource."""
    return any(p.kind == "awscc" for p in tr.plans.values()) or any(
        tree_uses_awscc(child) for child in tr.children.values()
    )


def tree_generates_secret_value(tr: Translator) -> bool:
    """Whether this module or any module under it generates a secret's value,
    and so needs the ``hashicorp/random`` provider."""
    return any(generates_secret_value(p) for p in tr.plans.values()) or any(
        tree_generates_secret_value(child) for child in tr.children.values()
    )


def tree_adoptions(
    tr: Translator, prefix: str = "", kinds: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    """The ``adoptions`` of ``idp-terraform.json``: for every resource an earlier
    release wrote as awscc and this one writes as hashicorp/aws, the old address
    and each new address with the import id it needs (``mapper_registry``).
    Addresses are from the root module, without instance keys, as in
    ``resources``. idp-cli carries a counted module's key over from the state it
    reads; a resource's own key comes from ``instanceKind``, how this module keys
    the new resource (:func:`moved.instance_kinds`: ``count``, ``for_each`` or
    ``single``), because the old resource's key is that of an earlier release,
    which may have had no ``count`` where this one has (or the reverse).

    Must be called on a rendered tree; a target this tree did not write as a
    resource block fails the translation, since its key could not be known."""
    if kinds is None:
        kinds = tree_instance_kinds(tr)

    def target(address: str, template: str) -> dict[str, Any]:
        full = prefix + address
        kind = kinds.get(full)
        if kind is None:
            raise TranslationError(
                f"adoption target {full} is not a resource block this module "
                "writes, so the instance key an upgrade imports it at is unknown"
            )
        return {"address": full, "importId": template, "instanceKind": kind}

    out: list[dict[str, Any]] = []
    for plan in tr.plans.values():
        if plan.kind == "module":
            out.extend(
                tree_adoptions(
                    tr.children[plan.name], f"{prefix}module.{plan.name}.", kinds
                )
            )
            continue
        if not mapper_registry.needs_adoption(tr, plan):
            continue
        targets = mapper_registry.adoption_targets(tr, plan)
        exact = f"{prefix}{awscc_type_name(plan.cfn_type)}.{plan.name}"
        out.append(
            {
                "logicalId": plan.logical_id,
                "cfnType": plan.cfn_type,
                "from": exact,
                "to": [target(address, template) for address, template in targets],
            }
        )
        for pattern, fallback in mapper_registry.fallback_adoption_targets(tr, plan):
            out.append(
                {
                    "logicalId": plan.logical_id,
                    "cfnType": plan.cfn_type,
                    "fallbackFor": exact,
                    "fromPattern": re.escape(prefix) + pattern,
                    "to": [target(address, template) for address, template in fallback],
                }
            )
    return out


def tree_adopted_awscc(tr: Translator) -> list[str]:
    """The awscc address of every resource an earlier release wrote as awscc and
    this one adopts as hashicorp/aws, from the root module and without instance
    keys: the ``from`` of each exact :func:`tree_adoptions` entry (a fallback
    entry matches by pattern, which a ``removed`` block cannot name). The module
    forgets each one, so a root configuration that upgrades without the adoption
    keeps the resource instead of destroying it."""
    return [e["from"] for e in tree_adoptions(tr) if "from" in e]


def tree_claimed(tr: Translator, prefix: str = "") -> list[str]:
    """Addresses of every resource a plug-in wrote as a module block."""
    out = [prefix + p.address for p in tr.plans.values() if p.kind == "plugin"]
    for name, child in tr.children.items():
        out.extend(tree_claimed(child, f"{prefix}module.{name}."))
    return out


def tree_children(tr: Translator) -> list[Translator]:
    """Every nested module's translator, depth first."""
    out = []
    for child in tr.children.values():
        out.append(child)
        out.extend(tree_children(child))
    return out


def resource_keys(tr: Translator) -> set[tuple[str, str]]:
    keys = {(p.cfn_type, p.logical_id) for p in tr.plans.values()}
    for child in tr.children.values():
        keys |= resource_keys(child)
    return keys


def collect_errors(tr: Translator) -> list[str]:
    errors = list(tr.errors)
    for name, child in tr.children.items():
        errors.extend(f"{name}/{e}" for e in collect_errors(child))
    return errors


HEADER = re.compile(
    r'^(?:resource "([a-z0-9_]+)" "([a-z0-9_]+)"|module "([a-z0-9_]+)") \{', re.M
)
#: Version 2 adds statefulAddresses, resources, moves and customOutputEdges;
#: every version-1 key is unchanged. Version 3 adds ``inlinePolicies`` to each
#: IAM role's resource entry, and labels inline policies by name.
#: Version 4 adds ``adoptions``, the awscc resources an upgrade adopts as
#: hashicorp/aws ones (:func:`tree_adoptions`).
#: Version 5 adds ``forgottenAddresses``, the renamed custom resources the
#: module forgets rather than moves (:func:`moved.plan_forgets`). Within version
#: 5, each adoption target gained ``instanceKind`` (:func:`tree_adoptions`), an
#: optional key no reader requires a version for.
MANIFEST_FORMAT_VERSION = 5


def tree_resources(tr: Translator, stack: str = "", prefix: str = "") -> list[dict]:
    """One manifest entry per CloudFormation resource in the tree: its identity
    (nested-stack path, logical id, type) and every address it became.

    Two roles of one module whose policies derive the same label are refused:
    the manifest would keep one of the two names, and the next release would
    pair the policy by the wrong one."""
    out = []
    policy_owner: dict[str, str] = {}
    for lid, plan in tr.plans.items():
        text = tr.emitted.get(lid, "")
        addresses = []
        for rtype, rname, mname in HEADER.findall(text):
            addresses.append(
                prefix + (f"module.{mname}" if mname else f"{rtype}.{rname}")
            )
        if not addresses and not plan.virtual:
            continue
        entry: dict[str, Any] = {
            "stack": stack,
            "logicalId": lid,
            "cfnType": plan.cfn_type,
            "address": prefix + plan.address,
            "addresses": sorted(set(addresses)),
        }
        if plan.cfn_type == "AWS::IAM::Role":
            # The name each inline policy has, so the next release pairs the
            # policies by name (moved.plan_moves).
            policies = moved.inline_policy_names(text, prefix)
            for address in policies:
                if address in policy_owner:
                    raise TranslationError(
                        f"{policy_owner[address]} and {lid} both have an inline "
                        f"policy that becomes {address}; rename one"
                    )
                policy_owner[address] = lid
            if policies:
                entry["inlinePolicies"] = dict(sorted(policies.items()))
        out.append(entry)
        if plan.kind == "module":
            child_stack = f"{stack}/{lid}" if stack else lid
            out.extend(
                tree_resources(
                    tr.children[plan.name], child_stack, f"{prefix}module.{plan.name}."
                )
            )
    return out


def counted_modules(tr: Translator, path: tuple[str, ...] = ()) -> set[tuple]:
    """The module paths the tree calls with ``count``: a conditional stack, or a
    conditional resource a plug-in made a module call."""
    out: set[tuple] = set()
    for plan in tr.plans.values():
        if plan.kind == "plugin" and plan.condition:
            out.add((*path, plan.name))
        if plan.kind == "module":
            child = (*path, plan.name)
            if plan.condition:
                out.add(child)
            out |= counted_modules(tr.children[plan.name], child)
    return out


def tree_attachment_blocks(tr: Translator, prefix: str = "") -> dict[str, str]:
    """Every managed-policy attachment block of the tree
    (:func:`moved.attachment_blocks`), by its address from the root module."""
    out: dict[str, str] = {}
    for text in tr.emitted.values():
        out.update(moved.attachment_blocks(text, prefix))
    for name, child in tr.children.items():
        out.update(tree_attachment_blocks(child, f"{prefix}module.{name}."))
    return out


def tree_instance_kinds(tr: Translator, prefix: str = "") -> dict[str, str]:
    """How every resource of the tree is keyed (:func:`moved.instance_kinds`),
    by its address from the root module."""
    out: dict[str, str] = {}
    for text in tr.emitted.values():
        out.update(moved.instance_kinds(text, prefix))
    for name, child in tr.children.items():
        out.update(tree_instance_kinds(child, f"{prefix}module.{name}."))
    return out


def called_modules(tr: Translator, path: tuple[str, ...] = ()) -> set[tuple]:
    """Every module path the tree calls, with ``count`` or without: nested
    stacks, and resources a plug-in made module calls."""
    out: set[tuple] = set()
    for plan in tr.plans.values():
        if plan.kind == "plugin":
            out.add((*path, plan.name))
        if plan.kind == "module":
            child = (*path, plan.name)
            out.add(child)
            out |= called_modules(tr.children[plan.name], child)
    return out


def render_tree(tr: Translator) -> None:
    """Render every nested module (the root is rendered by the caller)."""
    for child in tr.children.values():
        child.render()
        render_tree(child)


def tree_checks(tr: Translator) -> tuple[list[str], list[str], list[safety.Edge]]:
    """The whole-tree checks: failures, declarations that matched nothing, and
    the custom-output edges to report.

    A declaration matching nothing is not a failure here, because a variant
    (headless, GovCloud) removes resources the standard template declares
    things about; ``tests/test_offline_templates.py`` fails on any for the
    standard template, which has every resource."""
    errors: list[str] = []
    stale_declarations: list[str] = []
    keys = resource_keys(tr)
    stale = set(LIFECYCLE_OVERRIDES) - keys
    if stale:
        stale_declarations.append(
            "LIFECYCLE_OVERRIDES names resources the template no longer has: "
            f"{sorted(stale)}"
        )
    missing_types = safety.unknown_create_only_types(tr)
    if missing_types:
        errors.append(
            f"{missing_types} not in schemas/create_only.json; run "
            "terraform/translator/scripts/refresh_create_only.py"
        )
    edges = safety.custom_output_edges(tr)
    for e in edges:
        if e.stateful and not e.handled:
            errors.append(
                "a stateful resource takes a custom resource's output as a "
                f"create-only property, so Terraform would replace it whenever "
                f"that custom resource is updated: {e.describe()}. Declare why the "
                "output is stable in STABLE_CUSTOM_OUTPUTS (translate.py), or "
                "change the template"
            )
    used = {(e.cfn_type, e.logical_id, e.prop.split("/", 1)[0]) for e in edges}
    stale_stable = sorted(set(STABLE_CUSTOM_OUTPUTS) - used)
    if stale_stable:
        stale_declarations.append(
            "STABLE_CUSTOM_OUTPUTS names properties no custom resource output "
            f"reaches: {stale_stable}"
        )
    missing, matched = completeness.check(tr)
    errors.extend(
        f"{m.describe()}. Map it, or declare it in completeness.NOT_APPLICABLE "
        "with a reason"
        for m in missing
    )
    unused = completeness.stale_declarations(matched)
    if unused:
        stale_declarations.append(
            f"completeness.NOT_APPLICABLE matches nothing: {unused}"
        )
    return errors, stale_declarations, edges


def load_manifest(source: str) -> dict:
    """A previous release's idp-terraform.json, from a path or an HTTPS URL.

    One that cannot be read, is not a JSON object, or holds a value the move
    generation cannot read (:func:`moved.manifest_errors`) is a
    :class:`TranslationError`."""
    try:
        if source.startswith("https://"):
            import urllib.request

            with urllib.request.urlopen(source, timeout=60) as resp:  # nosec B310 - https only
                data = json.loads(resp.read())
        else:
            data = json.loads(Path(source).read_text())
    except (OSError, ValueError) as exc:
        # OSError covers a missing file and urllib's URLError; ValueError a
        # file that is not JSON (JSONDecodeError) or not UTF-8.
        raise TranslationError(
            f"--previous-manifest {source}: cannot be read: {exc}"
        ) from exc
    if not isinstance(data, dict):
        raise TranslationError(
            f"--previous-manifest {source}: not an idp-terraform.json (a JSON "
            f"object), but a JSON {type(data).__name__}"
        )
    errors = moved.manifest_errors(data)
    if errors:
        raise TranslationError(
            f"--previous-manifest {source}: not an idp-terraform.json: "
            + "; ".join(errors)
        )
    return data


def read_previous_module(
    source: Path,
) -> tuple[dict[str, str], dict[tuple[str, ...], bool], dict[str, str]]:
    """The previous module's inline policy names, module calls and
    managed-policy attachment blocks (:func:`moved.module_policy_names`,
    :func:`moved.module_calls`, :func:`moved.module_attachment_blocks`). One
    that cannot be read as a module tree is a :class:`TranslationError`."""
    try:
        return (
            moved.module_policy_names(source),
            moved.module_calls(source),
            moved.module_attachment_blocks(source),
        )
    except (OSError, ValueError, zipfile.BadZipFile) as exc:
        # ValueError covers a .tf member that is not UTF-8 (UnicodeDecodeError).
        raise TranslationError(
            f"--previous-module {source}: cannot be read as a module directory "
            f"or zip: {exc}"
        ) from exc


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="idp-tf")
    ap.add_argument("template", type=Path, help="packaged CloudFormation template")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument(
        "--awscc-schema",
        type=Path,
        default=VENDORED_SCHEMA,
        help="awscc provider schema (default: the vendored subset)",
    )
    ap.add_argument("--mode", choices=list(MODES), default="aws")
    ap.add_argument(
        "--aws-types",
        default="",
        help="with --mode hybrid, also send these comma-separated CloudFormation "
        "types to their hashicorp/aws mappings (for checking one family of "
        "mappings while the rest stay awscc)",
    )
    ap.add_argument(
        "--label-template",
        type=Path,
        help="published main template whose Description labels the deployment",
    )
    ap.add_argument("--version", help="published version for the label stack")
    ap.add_argument(
        "--nested-cache",
        type=Path,
        help="fetch nested templates by TemplateURL from S3 into this directory",
    )
    ap.add_argument(
        "--offline",
        action="store_true",
        help="translate source templates from the checkout (the per-PR gate): "
        "local code paths become placeholders and nested stacks resolve locally",
    )
    ap.add_argument(
        "--variant",
        choices=["headless", "govcloud"],
        help="translate this variant of the main template (offline mode only); "
        "it is produced by the SDK's template transformer",
    )
    ap.add_argument(
        "--previous-manifest",
        help="the previous release's idp-terraform.json (a path or an HTTPS URL); "
        "moved blocks are generated for every resource whose address changed",
    )
    ap.add_argument(
        "--previous-module",
        type=Path,
        help="the previous release's module (its zip or a directory); read for "
        "its inline policy names when its manifest does not record them",
    )
    ap.add_argument(
        "--renames",
        type=Path,
        default=moved.RENAMES_FILE,
        help="rename table for identities that cannot be inferred "
        "(default: terraform/translator/renames.yaml)",
    )
    ap.add_argument(
        "--suppressions-source",
        type=Path,
        help="source template whose scanner suppressions are carried into the "
        "module, with its nested templates resolved as --offline resolves them "
        "(default with --offline: the template itself; otherwise none)",
    )
    ap.add_argument(
        "--survey",
        action="store_true",
        help="collect every failure and print them instead of stopping",
    )
    ap.add_argument(
        "--plugin",
        metavar="FILE_OR_MODULE",
        help="a Python plug-in (a .py file or an importable module name) that "
        "emits a module block for each CloudFormation type it claims; this RUNS "
        "the plug-in's code (see terraform/README.md)",
    )
    ap.add_argument(
        "--extension",
        action="store_true",
        help="translate a feature-platform extension template: HostValueSource is "
        "fixed to ssm, its Parameter Store references become data sources, its "
        "upgrade neutraliser is left out, and no label stack is written (see "
        "idp_tf/extension.py)",
    )
    args = ap.parse_args(argv)
    if args.extension and (args.label_template or args.variant):
        ap.error("--extension takes neither --label-template nor --variant")

    import tempfile

    variant_dir = tempfile.TemporaryDirectory()
    template_path = args.template
    if args.variant:
        if not args.offline:
            ap.error("--variant needs --offline; publish produces the variants itself")
        template_path = apply_variant(
            args.template, args.variant, Path(variant_dir.name)
        )
    source = load_template(template_path)
    if args.extension:
        try:
            source = extension.prepare(source)
        except extension.ExtensionError as exc:
            print(f"translation failed: {exc}", file=sys.stderr)
            return 1
    if args.offline:
        source = offline_placeholders(source)
        loader = local_loader(args.template.resolve().parent)
    elif args.nested_cache:
        loader = s3_loader(args.nested_cache)
    else:
        loader = None
    expanded = expand(source)
    plugin: plugins.Plugin | None = None
    try:
        try:
            # The rename table records the main template's history; an extension
            # module has no earlier Terraform release to move resources from.
            renames = {} if args.extension else moved.load_renames(args.renames)
        except ValueError as exc:
            raise TranslationError(str(exc)) from exc
        try:
            plugin = plugins.load(args.plugin) if args.plugin else None
        except plugins.PluginError as exc:
            raise TranslationError(str(exc)) from exc
        tr = Translator(
            expanded,
            AwsccSchema(args.awscc_schema),
            mode=args.mode,
            aws_mapped=(
                HYBRID_TYPES | {t for t in args.aws_types.split(",") if t}
                if args.aws_types
                else None
            ),
            survey=args.survey,
            nested_loader=loader,
            renames=renames,
            plugin=plugin,
        )
        tr.directory_readers = args.label_template is not None
        if args.extension:
            tr.stack_name_max_length = EXTENSION_STACK_NAME_MAX_LENGTH
            tr.extension = True
        suppression_source = args.suppressions_source or (
            args.template if args.offline else None
        )
        if suppression_source is not None:
            suppressions.attach(tr, suppressions.read_tree(suppression_source))
        files = tr.render()
        render_tree(tr)
        errors, stale_declarations, edges = tree_checks(tr)
        resources = tree_resources(tr)
        live = {a for e in resources for a in e["addresses"]}
        previous = (
            load_manifest(args.previous_manifest) if args.previous_manifest else {}
        )
        previous_policy_names = None
        previous_calls = None
        previous_attachments: dict[str, str] = {}
        if args.previous_module:
            previous_policy_names, previous_calls, previous_attachments = (
                read_previous_module(args.previous_module)
            )
        move = moved.plan_moves(previous, resources, renames, previous_policy_names)
        errors.extend(move.errors)
        # Managed-policy attachments the previous module keyed by position move
        # to their policy keys. Kept in the manifest's moves, so a deployment
        # that skips this release still follows them.
        rekeyed_attachments = moved.attachment_key_moves(
            previous_attachments,
            tree_attachment_blocks(tr),
            move.moves + [(m["from"], m["to"]) for m in previous.get("moves") or []],
        )
        errors.extend(rekeyed_attachments.errors)
        moves, dropped = moved.carry_history(
            previous, move.moves + rekeyed_attachments.moves, live
        )
        forget = moved.plan_forgets(previous, resources, renames, moves)
        errors.extend(forget.errors)
        # An extension module has no earlier release that used awscc, so no
        # extension state holds one of these addresses. A survey reports the
        # translation's failures and writes no module.
        adopted = [] if args.extension or args.survey else tree_adopted_awscc(tr)
        forgotten = forget.addresses + [a for a in adopted if a not in forget.addresses]
        errors.extend(moved.forget_conflicts(forgotten, moves))
        warnings = (
            move.warnings + rekeyed_attachments.warnings + dropped + forget.warnings
        )
        if args.survey:
            errors = collect_errors(tr) + errors
            for e in errors:
                print(e)
            for d in stale_declarations:
                print(f"stale declaration: {d}")
            print(f"{len(errors)} failure(s); {tr.report.resource_kinds}")
            return 1 if errors else 0
        if errors:
            raise TranslationError("\n".join(errors))
        # Derived from this tree on every release, so not kept in the manifest.
        rekeyed = moved.instance_key_moves(moves, tree_instance_kinds(tr))
        placed = moved.place_moves(
            moves + rekeyed, counted_modules(tr), previous_calls, called_modules(tr)
        )
        if placed.get(()):
            files["moved.tf"] = moved.moved_tf(placed[()])
        forgets = moved.place_forgets(forgotten, called_modules(tr))
        if forgets.get(()):
            files["removed.tf"] = moved.removed_tf(forgets[()])
        if args.label_template:
            if not args.version:
                ap.error("--label-template needs --version")
            desc = load_template(args.label_template)["Description"]
            files["label.tf"] = label_tf(desc, args.version, tr.label_parameters())
        if plugin is not None:
            try:
                plugin_files = plugin.files()
            except plugins.PluginError as exc:
                raise TranslationError(str(exc)) from exc
            clash = sorted(set(plugin_files) & set(tr.assets))
            if clash:
                raise TranslationError(
                    f"plug-in {plugin.name}: module_files() would overwrite {clash}"
                )
            tr.assets.update(plugin_files)
        write_module(tr, args.out, files, rendered=True)
        for path, block in placed.items():
            if path:
                where = args.out.joinpath(*[p for n in path for p in ("modules", n)])
                (where / "moved.tf").write_text(format_hcl(moved.moved_tf(block)))
        for path, addresses in forgets.items():
            if path:
                where = args.out.joinpath(*[p for n in path for p in ("modules", n)])
                (where / "removed.tf").write_text(
                    format_hcl(moved.removed_tf(addresses))
                )
        # A bare `removed` block destroys on Terraform; none may leave here,
        # whoever wrote it.
        bare = moved.tree_removed_errors(args.out)
        if bare:
            raise TranslationError("\n".join(bare))
        # Read by idp-cli: how CloudFormation parameter names map to variables,
        # which resources a delete keeps (CloudFormation DeletionPolicy), which a
        # plan may not delete or replace, and, for the next release's
        # translation, every resource's identity and the moves made so far.
        (args.out / "idp-terraform.json").write_text(
            json.dumps(
                {
                    "formatVersion": MANIFEST_FORMAT_VERSION,
                    "version": args.version,
                    "parameters": tr.parameter_map(),
                    # The module's tags input; idp-cli passes --tags to it, and
                    # refuses them for a module without one.
                    "tagsVariable": TAGS_VAR,
                    "retainedAddresses": tr.retained_addresses(),
                    "statefulAddresses": safety.stateful_addresses(tr),
                    "customOutputEdges": [
                        {
                            "address": e.address,
                            "cfnType": e.cfn_type,
                            "property": e.prop,
                            "sources": list(e.sources),
                            "stateful": e.stateful,
                            "handled": e.handled,
                        }
                        for e in edges
                    ],
                    "moves": [{"from": a, "to": b} for a, b in moves],
                    # Renamed custom resources the module forgets (a `removed`
                    # block with destroy = false); written again by every later
                    # release, and a plan deleting one is refused by idp-cli.
                    "forgottenAddresses": forget.addresses,
                    "adoptions": tree_adoptions(tr),
                    # Whether the module creates anything through awscc (and so
                    # needs that provider and the Cloud Control API); idp-cli
                    # writes the awscc provider block only when it does.
                    "usesAwscc": tree_uses_awscc(tr),
                    # A feature-platform extension module (--extension), which
                    # idp-feature-cli deploys beside a host; the main module has
                    # false.
                    "extension": bool(args.extension),
                    # The root variable an installer sets to the host's logging
                    # bucket (the host value LoggingBucketName) for the bridge
                    # bucket's access logs, or null when the module reads none.
                    "bridgeAccessLogBucketVariable": tr.bridge_access_log_variable(),
                    # The root module's outputs, by their CloudFormation names;
                    # idp-feature-cli passes them through its root configuration.
                    "outputs": sorted(tr.t.get("Outputs") or {}),
                    "resources": resources,
                },
                indent=2,
            )
            + "\n"
        )
    except TranslationError as exc:
        print(f"translation failed: {exc}", file=sys.stderr)
        return 1
    print(f"wrote {args.out} ({len(tr.children)} nested modules)")
    if plugin is not None:
        claimed = tree_claimed(tr)
        print(
            f"plug-in {plugin.name}: {len(claimed)} resource(s) written as module "
            f"blocks ({', '.join(sorted(plugin.claims))})"
        )
        if tr.custom_tokens or any(c.custom_tokens for c in tree_children(tr)):
            print(
                "warning: the custom-resource bridge (bridge.tf) is written by the "
                "translator, not translated from the template, and is not offered "
                "to the plug-in; its own resources are unchanged"
            )
    # The declaration registries describe the main template, whose own run reports
    # their staleness; against an extension every entry would read as stale.
    shown_stale = [] if args.extension else stale_declarations
    for w in tr.report.warnings + warnings + shown_stale:
        print(f"warning: {w}")
    if moves:
        print(f"{len(moves)} moved block(s)")
    if forget.addresses:
        print(f"{len(forget.addresses)} removed block(s)")
    for e in edges:
        print(f"custom-output edge: {e.describe()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
