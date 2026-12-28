"""Hand-written CloudFormation -> hashicorp/aws mappings: compute family.

Lambda aliases, versions, layer versions, function URLs and asynchronous
invocation settings, Step Functions state machines, and the EC2 instance,
launch template and security group.

See ``aws_mappers`` for the spec format and ``mapper_registry`` for the
adoption contract every type here must meet: each type was ``awscc`` in earlier
releases, so each mapper says which import id keeps a deployment's existing
resource, and the argument a provider forces a replacement on is either matched
by the configuration or kept with ``ignore_changes`` (and the reason).
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from . import hcl
from .aws_mappers import (
    Lifecycle,
    SpecMapper,
    default_name,
    generated_name_lifecycle,
    render_spec,
    translator_lifecycle,
)
from .translate import NO_VALUE, TranslationError, is_intrinsic, may_be_novalue

if TYPE_CHECKING:
    from .aws_mappers import Spec
    from .translate import Plan, Translator


def _lifecycle_lines(life: Lifecycle, create_before_destroy: bool = False) -> list[str]:
    """``Lifecycle.lines()`` plus ``create_before_destroy``, in one block."""
    lines = life.lines()
    if not create_before_destroy:
        return lines
    if not lines:
        return [hcl.block("lifecycle", ["create_before_destroy = true"]).rstrip()]
    block = lines[-1]
    head, rest = block.split("\n", 1)
    return lines[:-1] + [head + "\n  create_before_destroy = true\n" + rest]


def _literal_object(value: Any, allowed: set[str], where: str) -> dict[str, Any]:
    """A sub-property read key by key: a literal object with no other keys,
    which would otherwise be dropped without a word."""
    if is_intrinsic(value) or not isinstance(value, dict):
        raise TranslationError(f"{where}: {value!r} must be a literal object")
    extra = set(value) - allowed
    if extra:
        raise TranslationError(f"{where}: unmapped property {sorted(extra)}")
    return value


class ComputeMapper(SpecMapper):
    """``SpecMapper`` with two hooks: :meth:`props_for` rewrites the properties
    before rendering, :meth:`extra_lines` adds arguments the spec cannot express,
    and ``create_before_destroy`` orders a replacement as CloudFormation does."""

    create_before_destroy: bool = False

    def props_for(self, tr: Translator, plan: Plan) -> dict[str, Any]:
        return dict(plan.props)

    def extra_lines(
        self, tr: Translator, plan: Plan, props: dict[str, Any]
    ) -> tuple[list[str], dict[str, Any]]:
        """(argument lines, properties left for the spec)."""
        return [], props

    def emit(self, tr: Translator, plan: Plan, res: dict[str, Any]) -> str:
        props = self.props_for(tr, plan)
        extra, props = self.extra_lines(tr, plan, props)
        lines = render_spec(tr, self.spec, props, plan.logical_id) + extra
        life = Lifecycle()
        if self.required_name:
            cfn_prop, tf_attr, limit = self.required_name
            if cfn_prop not in plan.props:
                lines.insert(0, f"{tf_attr} = {default_name(plan.logical_id, limit)}")
                generated_name_lifecycle(tr, plan, tf_attr, life)
        # After rendering: the references the expressions made decide depends_on.
        head, tail = tr.meta_lines(plan, res)
        if self.ignore_changes:
            life.ignore(self.ignore_changes, self.ignore_reason)
        keys = translator_lifecycle(tr, plan, self.spec, head, life)
        return keys + hcl.block(
            f'resource "{self.tf_type}" "{plan.name}"',
            head
            + lines
            + tail
            + _lifecycle_lines(life, getattr(self, "create_before_destroy", False)),
        )


# ------------------------------------------------------------- Lambda alias
#: ``aws_lambda_alias`` imports as ``<function name>/<alias name>``; both force a
#: new alias, and both are what the awscc alias held. The provider treats a
#: function name and its ARN as the same ``function_name``.
LAMBDA_ALIAS = ComputeMapper(
    tf_type="aws_lambda_alias",
    # CloudFormation's Ref and GetAtt AliasArn are the alias ARN.
    ref_attr="arn",
    attrs={"AliasArn": "arn"},
    spec={
        "FunctionName": ("attr", "function_name"),
        "FunctionVersion": ("attr", "function_version"),
        "Name": ("attr", "name"),
        "Description": ("attr", "description"),
    },
    import_id="{function_name}/{name}",
)


# ----------------------------------------------------------- Lambda version
class LambdaVersionMapper:
    """``AWS::Lambda::Version`` has no hashicorp/aws resource: a version is
    published by ``aws_lambda_function`` itself (``publish = true``), whose
    ``version`` and ``qualified_arn`` are the latest published version.

    The CloudFormation resource becomes a ``terraform_data`` that carries those
    two values (and the template's description, for the reader), so ``Ref``
    (the version ARN) and ``GetAtt Version`` (the number) resolve through an
    address of this resource's own, as dependants expect.

    **This needs the function to publish.** The function mapper
    (``aws_mappers.LambdaMapper``) must emit ``publish = true`` on a function a
    version names; see :func:`published_functions`. CloudFormation publishes
    when the version resource is replaced, which the template makes happen when
    its description changes (the engine's build hash and the tracing setting);
    the provider publishes on every change to the function's code or
    configuration, which includes both. Without ``publish`` the function's
    ``version`` stays the last version an earlier release published, and an
    alias on it would never move to new code.

    **Upgrade.** The ``awscc_lambda_version`` an earlier release created is
    forgotten, not imported (``adoptions`` is empty): there is no resource to
    import it into. The version stays in Lambda, the imported alias keeps
    pointing at it, and the provider reads the function's latest published
    version (that one) into ``version``, so the first plan leaves the alias
    where it is unless the function's code or configuration changes too.
    """

    tf_type = "terraform_data"
    ref_attr = "output.arn"

    def getatt(self, attr: str) -> Any:
        if attr != "Version":
            raise TranslationError(f"AWS::Lambda::Version: unmapped GetAtt {attr}")
        return "output.version"

    def plan(self, tr: Translator, plan: Plan) -> None:
        return None

    def adoptions(self, tr: Translator, plan: Plan) -> list[tuple[str, str]]:
        # hashicorp/aws has no version resource; see the class docstring.
        return []

    @staticmethod
    def function(tr: Translator, plan: Plan) -> Plan:
        target = plan.props.get("FunctionName")
        fn = (
            tr.plans.get(target["Ref"])
            if isinstance(target, dict) and set(target) == {"Ref"}
            else None
        )
        if fn is None or fn.cfn_type != "AWS::Lambda::Function" or fn.kind != "aws":
            raise TranslationError(
                f"{plan.logical_id}: FunctionName must be a Ref to a function in "
                "the same template (the version is that function's publish)"
            )
        if fn.condition != plan.condition:
            raise TranslationError(
                f"{plan.logical_id}: the version and {fn.logical_id} must have the "
                "same condition"
            )
        return fn

    def emit(self, tr: Translator, plan: Plan, res: dict[str, Any]) -> str:
        props = dict(plan.props)
        fn = self.function(tr, plan)
        props.pop("FunctionName")
        description = props.pop("Description", None)
        if props:
            raise TranslationError(f"{plan.logical_id}: unmapped {sorted(props)}")
        emitted = tr.emitted.get(fn.logical_id)
        if emitted is not None and "publish = true" not in emitted:
            raise TranslationError(
                f"{plan.logical_id}: {fn.logical_id} is emitted without publish = "
                "true, so no version would ever be published for it and the "
                "version's number would stay the last one an earlier release "
                "published"
            )
        idx = "[count.index]" if plan.condition else ""
        source = f"aws_lambda_function.{fn.name}{idx}"
        tr._refs.add(fn.logical_id)
        items = [
            ("arn", f"{source}.qualified_arn"),
            ("version", f"{source}.version"),
        ]
        if description is not None:
            items.append(("description", tr.expr(description)))
        head, tail = tr.meta_lines(plan, res)
        return hcl.block(
            f'resource "terraform_data" "{plan.name}"',
            head
            + [
                "# The function publishes the version (publish = true); this "
                "carries its number and ARN.",
                f"input = {hcl.obj(items)}",
            ]
            + tail,
        )


def published_functions(tr: Translator) -> set[str]:
    """Logical ids of the functions an ``AWS::Lambda::Version`` here names, which
    the function mapper must emit with ``publish = true``."""
    return {
        LambdaVersionMapper.function(tr, p).logical_id
        for p in tr.plans.values()
        if p.cfn_type == "AWS::Lambda::Version" and p.kind == "aws"
    }


# ------------------------------------------------------ Lambda layer version
class LayerVersionMapper(ComputeMapper):
    """A layer version is immutable: every property is create-only, and a change
    to any of them publishes a new version, as CloudFormation does.

    ``create_before_destroy``: CloudFormation creates the new version, updates
    the functions to it, and deletes the old one afterwards; Terraform's default
    order would delete first. No template sets a Retain policy on a layer, so
    the old version is deleted (``skip_destroy`` stays unset), as CloudFormation
    deletes it.

    **Upgrade from awscc: not adopted** (``not_adopted``). An imported version
    cannot know the S3 location it was published from (Lambda does not return
    it), and measured on an upgrade from 0.6.18 the plan then neither replaced it
    nor published the new release's content: every function moved to the new
    release's code over the previous release's ``idp_common``, and the queue
    processor failed to import, leaving each new document QUEUED. So the old
    ``awscc_lambda_layer_version`` stays in state and is destroyed through awscc,
    and the module publishes new versions, which is also what CloudFormation
    does on every release upgrade (the publisher's key
    ``<prefix>/<VERSION>/layers/<name>-<hash>.zip`` differs between releases).
    Nothing is lost: a version holds no state, and the functions take the new
    ARNs in place.
    """

    create_before_destroy = True
    not_adopted = (
        "an imported layer version never republishes its content, so the new "
        "release's functions would run over the previous release's library"
    )


LAMBDA_LAYER_VERSION = LayerVersionMapper(
    tf_type="aws_lambda_layer_version",
    # Ref (and GetAtt LayerVersionArn) is the ARN with the version number.
    ref_attr="arn",
    attrs={"LayerVersionArn": "arn"},
    required_name=("LayerName", "layer_name", 140),
    spec={
        "LayerName": ("attr", "layer_name"),
        "Description": ("attr", "description"),
        "CompatibleRuntimes": ("attr", "compatible_runtimes"),
        "CompatibleArchitectures": ("attr", "compatible_architectures"),
        "LicenseInfo": ("attr", "license_info"),
        "Content": (
            "flatten",
            {
                "S3Bucket": ("attr", "s3_bucket"),
                "S3Key": ("attr", "s3_key"),
                "S3ObjectVersion": ("attr", "s3_object_version"),
            },
        ),
    },
)


# ------------------------------------------------------------- Function URL
LAMBDA_URL = ComputeMapper(
    tf_type="aws_lambda_function_url",
    # CloudFormation documents no Ref for a URL; its identifier is the
    # function's ARN, which GetAtt FunctionArn also returns.
    ref_attr="function_arn",
    attrs={"FunctionArn": "function_arn", "FunctionUrl": "function_url"},
    spec={
        # CloudFormation takes a function name or ARN here; so does the provider.
        "TargetFunctionArn": ("attr", "function_name"),
        "Qualifier": ("attr", "qualifier"),
        "AuthType": ("attr", "authorization_type"),
        "InvokeMode": ("attr", "invoke_mode"),
        "Cors": (
            "block",
            "cors",
            {
                "AllowCredentials": ("attr", "allow_credentials"),
                "AllowHeaders": ("attr", "allow_headers"),
                "AllowMethods": ("attr", "allow_methods"),
                "AllowOrigins": ("attr", "allow_origins"),
                "ExposeHeaders": ("attr", "expose_headers"),
                "MaxAge": ("attr", "max_age"),
            },
        ),
    },
    # The provider's id is the function name (``<name>/<qualifier>`` with a
    # qualifier, which no template sets), and its importer reads the name from
    # it. ``target_function_arn`` holds what the template passed, the name.
    import_id="{target_function_arn}",
)


# ------------------------------------------------------ Event invoke config
def _destination(value: Any) -> bool:
    """Whether an OnFailure/OnSuccess object names a destination."""
    if value is None or value == NO_VALUE:
        return False
    if isinstance(value, dict) and not is_intrinsic(value):
        dest = value.get("Destination")
        return dest is not None and dest != NO_VALUE
    return True


class EventInvokeConfigMapper(ComputeMapper):
    """Asynchronous invocation settings of a function.

    ``translate.UPDATED_BY_REPLACEMENT`` replaces the awscc resource on any
    settings change, because Cloud Control's update validation refuses the
    empty destination objects Lambda returns (#2183). That does not apply here
    and is deliberately not carried over: the provider calls
    ``UpdateFunctionEventInvokeConfig`` directly and reads Lambda's empty
    destinations back as none, so the settings update in place.

    A ``DestinationConfig`` that names no destination (SAM writes ``{}``) is
    left out: Lambda stores it as no destination, and the provider reads it
    back as no ``destination_config`` block, so writing an empty block would
    show a change on every plan.
    """

    def props_for(self, tr: Translator, plan: Plan) -> dict[str, Any]:
        props = dict(plan.props)
        dc = props.get("DestinationConfig")
        if dc is None:
            return props
        dc = _literal_object(
            dc, {"OnFailure", "OnSuccess"}, f"{plan.logical_id}.DestinationConfig"
        )
        kept = {k: v for k, v in dc.items() if _destination(v)}
        for k, v in kept.items():
            _literal_object(
                v, {"Destination"}, f"{plan.logical_id}.DestinationConfig.{k}"
            )
            if may_be_novalue(v["Destination"]):
                raise TranslationError(
                    f"{plan.logical_id}.DestinationConfig.{k}: a conditional "
                    "destination is not supported"
                )
        if kept:
            props["DestinationConfig"] = kept
        else:
            props.pop("DestinationConfig")
        return props


LAMBDA_EVENT_INVOKE_CONFIG = EventInvokeConfigMapper(
    tf_type="aws_lambda_function_event_invoke_config",
    ref_attr="id",
    attrs={},
    spec={
        "FunctionName": ("attr", "function_name"),
        "Qualifier": ("attr", "qualifier"),
        "MaximumEventAgeInSeconds": ("attr", "maximum_event_age_in_seconds"),
        "MaximumRetryAttempts": ("attr", "maximum_retry_attempts"),
        "DestinationConfig": (
            "block",
            "destination_config",
            {
                "OnFailure": (
                    "block",
                    "on_failure",
                    {"Destination": ("attr", "destination")},
                ),
                "OnSuccess": (
                    "block",
                    "on_success",
                    {"Destination": ("attr", "destination")},
                ),
            },
        ),
    },
    # The provider's importer splits ``<function>:<qualifier>`` (the id it
    # writes itself when a qualifier is set); Qualifier is required here.
    import_id="{function_name}:{qualifier}",
)


# ------------------------------------------------------- Step Functions
#: Substitution keys the definition template can name: an HCL identifier
#: without dashes, so ``${Key}`` reads as a variable and not an expression.
SUBSTITUTION_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

#: The repository holding this translator. An offline translation reads the
#: checkout's own templates (``expand.offline_placeholders``), whose definition
#: files are paths in this checkout.
REPO_ROOT = Path(__file__).resolve().parents[3]


def _fetch_s3_object(bucket: str, key: str, version: str | None) -> bytes:
    """A published definition, read when the module is generated. The
    publisher translates the template it has just packaged, with the
    credentials that uploaded the object (as nested templates are fetched)."""
    import boto3

    kwargs: dict[str, Any] = {"Bucket": bucket, "Key": key}
    if version:
        kwargs["VersionId"] = version
    return boto3.client("s3").get_object(**kwargs)["Body"].read()


#: How a published definition object is read: (bucket, key, version) -> bytes.
#: Replaceable for tests.
read_definition_object: Callable[[str, str, str | None], bytes] = _fetch_s3_object
_DEFINITION_CACHE: dict[tuple[str, str, str | None], str] = {}


def _source_dirs(tr: Translator) -> list[str]:
    """Directories, relative to the repository, of the nested templates from
    the root down to ``tr`` (offline: ``./<dir>/.aws-sam/packaged.yaml``)."""
    dirs: list[str] = []
    child = tr
    while child.parent is not None:
        parent = child.parent
        for plan in parent.plans.values():
            if plan.kind == "module" and parent.children.get(plan.name) is child:
                url = str(plan.props.get("TemplateURL", ""))
                rel = url.removeprefix("./")
                if not rel.endswith("/.aws-sam/packaged.yaml"):
                    raise TranslationError(
                        f"cannot locate nested template {url} offline"
                    )
                dirs.insert(0, rel.removesuffix("/.aws-sam/packaged.yaml"))
                break
        else:
            raise TranslationError("nested module has no TemplateURL in its parent")
        child = parent
    return dirs


def _definition_from_s3(tr: Translator, plan: Plan, loc: Any) -> tuple[str, str]:
    """(definition text, ``s3://`` URI) of a DefinitionS3Location."""
    from .expand import OFFLINE_BUCKET

    where = f"{plan.logical_id}.DefinitionS3Location"
    loc = _literal_object(loc, {"Bucket", "Key", "Version"}, where)
    bucket, key, version = loc.get("Bucket"), loc.get("Key"), loc.get("Version")
    if not all(isinstance(v, str) for v in (bucket, key)) or not (
        version is None or isinstance(version, str)
    ):
        raise TranslationError(f"{where}: Bucket, Key and Version must be literal")
    uri = f"s3://{bucket}/{key}"
    if bucket == OFFLINE_BUCKET:
        path = REPO_ROOT.joinpath(*_source_dirs(tr), key)
        if not path.is_file():
            raise TranslationError(f"{where}: {path} not found")
        return path.read_text(), uri
    cache_key = (bucket, key, version)
    if cache_key not in _DEFINITION_CACHE:
        _DEFINITION_CACHE[cache_key] = read_definition_object(
            bucket, key, version
        ).decode("utf-8")
    return _DEFINITION_CACHE[cache_key], uri


def split_substitutions(text: str, keys: set[str]) -> list[tuple[str, str]]:
    """The definition as ``("text", literal)`` and ``("sub", key)`` parts:
    CloudFormation replaces each ``${key}`` the substitutions name and leaves
    any other ``${...}`` as it is."""
    if not keys:
        return [("text", text)] if text else []
    pattern = re.compile(
        r"\$\{(" + "|".join(re.escape(k) for k in sorted(keys, key=len)[::-1]) + r")\}"
    )
    parts: list[tuple[str, str]] = []
    pos = 0
    for m in pattern.finditer(text):
        if m.start() > pos:
            parts.append(("text", text[pos : m.start()]))
        parts.append(("sub", m.group(1)))
        pos = m.end()
    if pos < len(text):
        parts.append(("text", text[pos:]))
    return parts


_QUOTED_ESCAPES = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def render_template(
    parts: list[tuple[str, str]], sub: Callable[[str], str], quoted: bool
) -> str:
    """HCL template text whose value is ``parts`` with each substitution
    rendered by ``sub`` (an interpolation, ``${...}``).

    The template's own syntax is ``${`` and ``%{``. Rather than rely on the
    ``$${``/``%%{`` escapes, whose reading next to another ``$`` is easy to get
    wrong, a literal ``$`` followed by ``{`` or ``$`` and a literal ``%``
    followed by ``{`` are written as the interpolations ``${"$"}`` and
    ``${"%"}``. Every other character is itself (in a quoted string, with the
    quoted-string escapes), so the result never holds a literal ``$`` or ``%``
    that could begin anything. ``quoted`` is for a quoted HCL string; without it
    the text is for ``templatefile``, where backslashes are literal.
    """
    out: list[str] = []
    nxt = ""  # first character of what follows, as written
    for kind, value in reversed(parts):
        if kind == "sub":
            piece = sub(value)
            out.append(piece)
            nxt = piece[:1]
            continue
        chars: list[str] = []
        for c in reversed(value):
            if c == "$" and nxt in ("{", "$"):
                w = '${"$"}'
            elif c == "%" and nxt == "{":
                w = '${"%"}'
            elif quoted:
                w = _QUOTED_ESCAPES.get(c, c)
            else:
                w = c
            chars.append(w)
            nxt = w[:1]
        out.append("".join(reversed(chars)))
    return "".join(reversed(out))


class StateMachineMapper:
    """``aws_sfn_state_machine`` takes the definition itself; it has no S3
    location and no substitutions. The translator applies both, as
    CloudFormation does when it creates the state machine:

    * ``DefinitionS3Location`` is read when the module is generated (offline,
      from this checkout; published, from the artifact bucket) and written into
      the module as ``statemachines/<name>.asl.tftpl``, rendered with
      ``templatefile``. ``Definition`` (an object) and ``DefinitionString``
      are written inline.
    * Each ``${key}`` ``DefinitionSubstitutions`` names becomes an
      interpolation of the value's Terraform expression, so a substitution may
      be any value the template can produce (a function ARN unknown until
      apply, a variable). Every other ``${...}`` stays literal, as
      CloudFormation leaves it. A number or boolean is rendered as text, as
      CloudFormation renders it.

    The definition is sent exactly as the file has it, with only the
    substitutions replaced, which is the string CloudFormation sends; Step
    Functions stores it as given, so the read-back matches and a re-plan is
    empty.

    ``LoggingConfiguration`` and ``TracingConfiguration`` are written with
    CloudFormation's defaults (logging off, tracing off) when the template
    leaves them out, so what the provider reads back from the service always
    matches the configuration.

    Upgrade: imported by ARN (``{arn}``). ``name`` and ``type`` force a new
    state machine; the template sets ``StateMachineName``, and the
    ``StateMachineType`` default (``STANDARD``) is the provider's, so both match
    what the awscc resource created. Everything else updates in place.
    """

    tf_type = "aws_sfn_state_machine"
    ref_attr = "arn"
    import_id = "{arn}"
    spec: Spec = {
        "StateMachineName": ("attr", "name"),
        "StateMachineType": ("attr", "type"),
        "RoleArn": ("role_arn", "role_arn"),
        "Tags": ("tags", "tags"),
        "TracingConfiguration": (
            "block",
            "tracing_configuration",
            {"Enabled": ("attr", "enabled")},
        ),
    }
    #: When the template leaves them unset (CloudFormation's defaults).
    DEFAULT_BLOCKS = {
        "LoggingConfiguration": hcl.block(
            "logging_configuration",
            ['level = "OFF"', "include_execution_data = false"],
        ).rstrip(),
        "TracingConfiguration": hcl.block(
            "tracing_configuration", ["enabled = false"]
        ).rstrip(),
    }

    def getatt(self, attr: str) -> Any:
        return {"Arn": "arn", "Name": "name"}[attr]

    def plan(self, tr: Translator, plan: Plan) -> None:
        return None

    def _logging(self, tr: Translator, plan: Plan, value: Any) -> str:
        where = f"{plan.logical_id}.LoggingConfiguration"
        value = _literal_object(
            value, {"Destinations", "IncludeExecutionData", "Level"}, where
        )
        body = []
        if "Level" in value:
            body.append(f"level = {tr.expr(value['Level'])}")
        if "IncludeExecutionData" in value:
            body.append(
                f"include_execution_data = {tr.expr(value['IncludeExecutionData'])}"
            )
        dests = value.get("Destinations")
        if dests is not None:
            if is_intrinsic(dests) or not isinstance(dests, list) or len(dests) > 1:
                raise TranslationError(
                    f"{where}.Destinations: one literal destination at most"
                )
            for d in dests:
                d = _literal_object(d, {"CloudWatchLogsLogGroup"}, where)
                group = _literal_object(
                    d["CloudWatchLogsLogGroup"], {"LogGroupArn"}, where
                )
                # CloudFormation's log group ARN (GetAtt Arn) ends in ":*", which
                # is the form the provider requires here.
                body.append(f"log_destination = {tr.expr(group['LogGroupArn'])}")
        return hcl.block("logging_configuration", body).rstrip()

    def _definition(self, tr: Translator, plan: Plan, props: dict[str, Any]) -> str:
        where = plan.logical_id
        sources = [
            k
            for k in ("DefinitionS3Location", "Definition", "DefinitionString")
            if k in props
        ]
        if len(sources) != 1:
            raise TranslationError(
                f"{where}: exactly one of DefinitionS3Location, Definition and "
                f"DefinitionString, not {sources}"
            )
        subs = props.pop("DefinitionSubstitutions", None) or {}
        if is_intrinsic(subs) or not isinstance(subs, dict):
            raise TranslationError(f"{where}.DefinitionSubstitutions must be literal")
        for k, v in subs.items():
            if not SUBSTITUTION_KEY.match(k):
                raise TranslationError(
                    f"{where}.DefinitionSubstitutions: key {k!r} is not supported"
                )
            if may_be_novalue(v):
                raise TranslationError(
                    f"{where}.DefinitionSubstitutions.{k}: AWS::NoValue is not "
                    "supported"
                )
        exprs = {k: tr.expr(v) for k, v in subs.items()}
        source = sources[0]
        value = props.pop(source)
        if source == "DefinitionS3Location":
            text, uri = _definition_from_s3(tr, plan, value)
            parts = split_substitutions(text, set(subs))
            body = render_template(parts, lambda k: "${" + k + "}", quoted=False)
            rel = f"statemachines/{plan.name}.asl.tftpl"
            tr.assets[rel] = body.encode("utf-8")
            variables = hcl.obj([(k, exprs[k]) for k in subs])
            return (
                f"# definition: {uri}, read when the module was generated, with "
                "DefinitionSubstitutions applied\n"
                f'definition = templatefile("${{path.module}}/{rel}", {variables})'
            )
        if source == "Definition":
            import json

            if (
                is_intrinsic(value)
                or not isinstance(value, dict)
                or _has_intrinsic(value)
            ):
                raise TranslationError(f"{where}.Definition must be a literal object")
            text = json.dumps(value, separators=(",", ":"))
        else:
            # SAM writes an inline Definition as Fn::Join of literal lines; that
            # is literal text too.
            joined = value.get("Fn::Join") if isinstance(value, dict) else None
            if (
                isinstance(joined, list)
                and len(value) == 1
                and len(joined) == 2
                and isinstance(joined[0], str)
                and isinstance(joined[1], list)
                and all(isinstance(line, str) for line in joined[1])
            ):
                value = joined[0].join(joined[1])
            if not isinstance(value, str):
                raise TranslationError(f"{where}.DefinitionString must be literal")
            text = value
        parts = split_substitutions(text, set(subs))
        rendered = render_template(parts, lambda k: "${" + exprs[k] + "}", quoted=True)
        return f'definition = "{rendered}"'

    def emit(self, tr: Translator, plan: Plan, res: dict[str, Any]) -> str:
        props = dict(plan.props)
        lines = [self._definition(tr, plan, props)]
        logging = props.pop("LoggingConfiguration", None)
        if logging is not None:
            lines.append(self._logging(tr, plan, logging))
        else:
            lines.append(self.DEFAULT_BLOCKS["LoggingConfiguration"])
        if "TracingConfiguration" not in props:
            lines.append(self.DEFAULT_BLOCKS["TracingConfiguration"])
        lines += render_spec(tr, self.spec, props, plan.logical_id)
        life = Lifecycle()
        if "StateMachineName" not in plan.props:
            lines.insert(0, f"name = {default_name(plan.logical_id, 80)}")
            generated_name_lifecycle(tr, plan, "name", life)
        head, tail = tr.meta_lines(plan, res)
        keys = translator_lifecycle(tr, plan, self.spec, head, life)
        return keys + hcl.block(
            f'resource "{self.tf_type}" "{plan.name}"',
            head + lines + tail + life.lines(),
        )


def _has_intrinsic(v: Any) -> bool:
    if is_intrinsic(v):
        return True
    if isinstance(v, dict):
        return any(_has_intrinsic(x) for x in v.values())
    if isinstance(v, list):
        return any(_has_intrinsic(x) for x in v)
    return False


# -------------------------------------------------------- EC2 security group
class SecurityGroupMapper(ComputeMapper):
    """``aws_security_group`` with its rules inline.

    Egress: CloudFormation keeps EC2's default allow-all egress rule when the
    template lists no egress rule, and replaces it with the listed rules when
    it lists some. The provider always removes the default rule, so with no
    ``SecurityGroupEgress`` the default rule is written out explicitly.

    ``description`` and ``vpc_id`` force a new group, and the template sets
    both (``GroupDescription`` is required). ``name`` forces one too: unset in
    the template, CloudFormation generates a name, and the translator writes
    ``<stack>-<LogicalId>-<hash>`` instead, kept for the group's lifetime
    (``generated_name_lifecycle``), so an adopted group keeps the name Cloud
    Control gave it.
    """

    EGRESS_KEYS = {"CidrIp", "Description", "FromPort", "ToPort", "IpProtocol"}
    ALLOW_ALL_EGRESS = hcl.block(
        "egress",
        [
            # EC2's default rule, which has no description.
            'protocol = "-1"',
            "from_port = 0",
            "to_port = 0",
            'cidr_blocks = ["0.0.0.0/0"]',
        ],
    ).rstrip()

    def extra_lines(
        self, tr: Translator, plan: Plan, props: dict[str, Any]
    ) -> tuple[list[str], dict[str, Any]]:
        props = dict(props)
        rules = props.pop("SecurityGroupEgress", None)
        where = f"{plan.logical_id}.SecurityGroupEgress"
        if rules is None or rules == []:
            return [self.ALLOW_ALL_EGRESS], props
        if is_intrinsic(rules) or not isinstance(rules, list):
            raise TranslationError(f"{where}: must be a literal list")
        lines = []
        for i, rule in enumerate(rules):
            # Inline rules are an attribute in blocks mode, which takes no
            # dynamic block, so a conditional rule is refused.
            rule = _literal_object(rule, self.EGRESS_KEYS, f"{where}[{i}]")
            body = [f"protocol = {tr.expr(rule['IpProtocol'])}"]
            protocol = str(rule["IpProtocol"])
            body.append(f"from_port = {tr.expr(rule.get('FromPort', 0))}")
            body.append(f"to_port = {tr.expr(rule.get('ToPort', 0))}")
            if protocol not in ("-1", "all") and not (
                "FromPort" in rule and "ToPort" in rule
            ):
                raise TranslationError(f"{where}[{i}]: FromPort and ToPort required")
            if "CidrIp" in rule:
                body.append(f"cidr_blocks = [{tr.expr(rule['CidrIp'])}]")
            else:
                raise TranslationError(f"{where}[{i}]: a CidrIp destination required")
            if "Description" in rule:
                body.append(f"description = {tr.expr(rule['Description'])}")
            lines.append(hcl.block("egress", body).rstrip())
        return lines, props


EC2_SECURITY_GROUP = SecurityGroupMapper(
    tf_type="aws_security_group",
    # Ref on a VPC security group, and GetAtt GroupId, are the group id.
    ref_attr="id",
    attrs={"GroupId": "id", "VpcId": "vpc_id"},
    required_name=("GroupName", "name", 255),
    spec={
        "GroupName": ("attr", "name"),
        "GroupDescription": ("attr", "description"),
        "VpcId": ("attr", "vpc_id"),
        "Tags": ("tags", "tags"),
    },
    import_id="{group_id}",
)


# ------------------------------------------------------- EC2 launch template
#: LaunchTemplateData, flattened into the resource as the provider has it.
LAUNCH_TEMPLATE_DATA: Spec = {
    "ImageId": ("attr", "image_id"),
    "InstanceType": ("attr", "instance_type"),
    "SecurityGroupIds": ("attr", "vpc_security_group_ids"),
    "IamInstanceProfile": (
        "block",
        "iam_instance_profile",
        {"Arn": ("attr", "arn"), "Name": ("attr", "name")},
    ),
    "BlockDeviceMappings": (
        "blocks",
        "block_device_mappings",
        {
            "DeviceName": ("attr", "device_name"),
            "Ebs": (
                "block",
                "ebs",
                {
                    # The provider types these two as strings; Terraform
                    # converts the template's booleans to "true"/"false", the
                    # form it reads back.
                    "DeleteOnTermination": ("attr", "delete_on_termination"),
                    "Encrypted": ("attr", "encrypted"),
                    "KmsKeyId": ("attr", "kms_key_id"),
                    "VolumeSize": ("attr", "volume_size"),
                    "VolumeType": ("attr", "volume_type"),
                },
            ),
        },
    ),
    "MetadataOptions": (
        "block",
        "metadata_options",
        {"HttpTokens": ("attr", "http_tokens")},
    ),
    "Monitoring": ("block", "monitoring", {"Enabled": ("attr", "enabled")}),
}

#: ``aws_launch_template`` writes every change to the template data as a new
#: version, as CloudFormation does; only ``name`` forces a new template.
#: ``update_default_version`` is left unset (the default version does not
#: move): the template's instance names ``LatestVersionNumber`` rather than the
#: default, and setting it would put a difference on every adopted template.
EC2_LAUNCH_TEMPLATE = ComputeMapper(
    tf_type="aws_launch_template",
    # Ref and GetAtt LaunchTemplateId are the template id.
    ref_attr="id",
    attrs={
        "LaunchTemplateId": "id",
        "LatestVersionNumber": "latest_version",
        "DefaultVersionNumber": "default_version",
    },
    required_name=("LaunchTemplateName", "name", 128),
    spec={
        "LaunchTemplateName": ("attr", "name"),
        "LaunchTemplateData": ("flatten", LAUNCH_TEMPLATE_DATA),
    },
    import_id="{launch_template_id}",
)


# --------------------------------------------------------------- EC2 instance
#: Everything the template sets on the instance; the AMI, type, profile,
#: security groups, volumes and metadata options come from the launch template.
#: An adopted instance plans no replacement: ``launch_template`` (id and
#: version) and ``subnet_id`` are the values it was launched with, and the
#: arguments that force a new instance and are not written here (``ami``,
#: ``instance_type``, ``user_data``, the volumes) are optional and computed,
#: so the values the import reads stand. A later change to the launch template
#: makes a new ``latest_version`` and so a new instance, which is
#: CloudFormation's behaviour (``LaunchTemplate`` is create-only).
EC2_INSTANCE = ComputeMapper(
    tf_type="aws_instance",
    ref_attr="id",
    attrs={
        "InstanceId": "id",
        "PrivateIp": "private_ip",
        "PublicIp": "public_ip",
        "PrivateDnsName": "private_dns",
        "PublicDnsName": "public_dns",
        "AvailabilityZone": "availability_zone",
    },
    spec={
        "SubnetId": ("attr", "subnet_id"),
        "Tags": ("tags", "tags"),
        "LaunchTemplate": (
            "block",
            "launch_template",
            {
                "LaunchTemplateId": ("attr", "id"),
                "LaunchTemplateName": ("attr", "name"),
                "Version": ("attr", "version"),
            },
        ),
    },
    import_id="{instance_id}",
)


# ------------------------------------------------------------------- ECS
# Neither ECS type is in the vendored awscc schema, so no release ever wrote one
# as awscc and no deployment holds one to adopt: ``needs_adoption`` is false for
# both, and neither mapper declares an import id.

#: ``aws_ecs_cluster``. ``name`` forces a new cluster, as ``ClusterName`` is
#: create-only; unset in the template, the translator generates one
#: (``<stack>-<LogicalId>-<hash>``) as CloudFormation generates one.
ECS_CLUSTER = ComputeMapper(
    tf_type="aws_ecs_cluster",
    # CloudFormation's Ref is the cluster name; GetAtt Arn is its ARN.
    ref_attr="name",
    attrs={"Arn": "arn"},
    required_name=("ClusterName", "name", 255),
    spec={
        "ClusterName": ("attr", "name"),
        "ClusterSettings": (
            "blocks",
            "setting",
            {"Name": ("attr", "name"), "Value": ("attr", "value")},
        ),
        "Tags": ("tags", "tags"),
    },
)


#: A container definition's CloudFormation keys, the ECS API's JSON names for
#: them, and how the value is read: ``value`` is any value (an intrinsic
#: included), ``bool`` and ``int`` are coerced from a literal string the way
#: CloudFormation coerces them (the API's JSON types them, and the provider
#: decodes them strictly), ``environment`` is a list of ``{Name, Value}``, and
#: ``log`` is a ``LogConfiguration``.
CONTAINER_KEYS: dict[str, tuple[str, str]] = {
    "Name": ("name", "value"),
    "Image": ("image", "value"),
    "Essential": ("essential", "bool"),
    "ReadonlyRootFilesystem": ("readonlyRootFilesystem", "bool"),
    "StopTimeout": ("stopTimeout", "int"),
    "Command": ("command", "value"),
    "EntryPoint": ("entryPoint", "value"),
    "WorkingDirectory": ("workingDirectory", "value"),
    "User": ("user", "value"),
    "Environment": ("environment", "environment"),
    "LogConfiguration": ("logConfiguration", "log"),
}
#: ``LogConfiguration``'s keys. ``Options`` is a map whose keys are the log
#: driver's own (``awslogs-group``) and are kept verbatim.
LOG_CONFIGURATION_KEYS = {"LogDriver": "logDriver", "Options": "options"}


def _branches(value: Any, convert: Callable[[Any], Any]) -> Any:
    """``convert`` applied to a value, or to each branch of an ``Fn::If`` on one;
    ``AWS::NoValue`` is kept, so the translator leaves the entry out."""
    if value == NO_VALUE:
        return value
    if isinstance(value, dict) and set(value) == {"Fn::If"}:
        args = value["Fn::If"]
        if isinstance(args, list) and len(args) == 3:
            cond, a, b = args
            return {"Fn::If": [cond, _branches(a, convert), _branches(b, convert)]}
    return convert(value)


def _coerce(value: Any, kind: str, where: str) -> Any:
    if not isinstance(value, str):
        return value
    if kind == "bool" and value.lower() in ("true", "false"):
        return value.lower() == "true"
    if kind == "int" and re.fullmatch(r"-?[0-9]+", value):
        return int(value)
    raise TranslationError(f"{where}: {value!r} is not a {kind}")


def container_definitions(containers: Any, where: str) -> list[dict[str, Any]]:
    """``ContainerDefinitions`` with CloudFormation's keys renamed to the ECS
    API's (``Name`` -> ``name``, ``LogConfiguration.LogDriver`` ->
    ``logConfiguration.logDriver``), values left as they are so intrinsics still
    translate. A key not in :data:`CONTAINER_KEYS` fails the translation."""
    if is_intrinsic(containers) or not isinstance(containers, list) or not containers:
        raise TranslationError(f"{where}: must be a literal, non-empty list")
    out = []
    for i, container in enumerate(containers):
        here = f"{where}[{i}]"
        container = _literal_object(container, set(CONTAINER_KEYS), here)
        missing = {"Name", "Image"} - set(container)
        if missing:
            raise TranslationError(f"{here}: {sorted(missing)} required")
        converted: dict[str, Any] = {}
        for key, value in container.items():
            api_key, kind = CONTAINER_KEYS[key]
            at = f"{here}.{key}"
            if kind in ("bool", "int"):
                converted[api_key] = _branches(
                    value, lambda v, k=kind, a=at: _coerce(v, k, a)
                )
            elif kind == "environment":
                converted[api_key] = _environment(value, at)
            elif kind == "log":
                converted[api_key] = _branches(value, lambda v, a=at: _log(v, a))
            else:
                converted[api_key] = value
        out.append(converted)
    return out


def _environment(value: Any, where: str) -> list[Any]:
    if is_intrinsic(value) or not isinstance(value, list):
        raise TranslationError(f"{where}: must be a literal list")

    def item(v: Any, at: str) -> dict[str, Any]:
        v = _literal_object(v, {"Name", "Value"}, at)
        if "Name" not in v:
            raise TranslationError(f"{at}: Name required")
        return {("name" if k == "Name" else "value"): x for k, x in v.items()}

    return [
        _branches(v, lambda x, at=f"{where}[{i}]": item(x, at))
        for i, v in enumerate(value)
    ]


def _log(value: Any, where: str) -> dict[str, Any]:
    value = _literal_object(value, set(LOG_CONFIGURATION_KEYS), where)
    if "LogDriver" not in value:
        raise TranslationError(f"{where}: LogDriver required")
    return {LOG_CONFIGURATION_KEYS[k]: v for k, v in value.items()}


class TaskDefinitionMapper(ComputeMapper):
    """``aws_ecs_task_definition``, with ``ContainerDefinitions`` written as the
    ECS API's JSON (``container_definitions = jsonencode([...])``; see
    :func:`container_definitions`).

    A task definition is an immutable revision: every property but ``Tags`` is
    create-only (``schemas/create_only.json``), and the provider replaces the
    resource on any change, registering a new revision of the family and
    deregistering the old one, which is what CloudFormation does.
    ``create_before_destroy`` orders it as CloudFormation does, new revision
    first, so nothing that runs the task is left naming a deregistered one. A
    revision holds no state, so the type is not in ``safety.STATEFUL_TYPES``.
    """

    create_before_destroy = True

    def extra_lines(
        self, tr: Translator, plan: Plan, props: dict[str, Any]
    ) -> tuple[list[str], dict[str, Any]]:
        props = dict(props)
        containers = props.pop("ContainerDefinitions", None)
        if containers is None:
            raise TranslationError(f"{plan.logical_id}: ContainerDefinitions required")
        converted = container_definitions(
            containers, f"{plan.logical_id}.ContainerDefinitions"
        )
        body = tr.expr(converted, json_ctx=True)
        return [f"container_definitions = jsonencode({body})"], props


ECS_TASK_DEFINITION = TaskDefinitionMapper(
    tf_type="aws_ecs_task_definition",
    # CloudFormation's Ref and GetAtt TaskDefinitionArn are the revision's ARN.
    ref_attr="arn",
    attrs={"TaskDefinitionArn": "arn"},
    required_name=("Family", "family", 255),
    spec={
        "Family": ("attr", "family"),
        "RequiresCompatibilities": ("attr", "requires_compatibilities"),
        "NetworkMode": ("attr", "network_mode"),
        "Cpu": ("attr", "cpu"),
        "Memory": ("attr", "memory"),
        "RuntimePlatform": (
            "block",
            "runtime_platform",
            {
                "CpuArchitecture": ("attr", "cpu_architecture"),
                "OperatingSystemFamily": ("attr", "operating_system_family"),
            },
        ),
        "ExecutionRoleArn": ("role_arn", "execution_role_arn"),
        "TaskRoleArn": ("role_arn", "task_role_arn"),
        "EphemeralStorage": (
            "block",
            "ephemeral_storage",
            {"SizeInGiB": ("attr", "size_in_gib")},
        ),
        "Tags": ("tags", "tags"),
    },
)


MAPPERS: dict[str, Any] = {
    "AWS::ECS::Cluster": ECS_CLUSTER,
    "AWS::ECS::TaskDefinition": ECS_TASK_DEFINITION,
    "AWS::Lambda::Alias": LAMBDA_ALIAS,
    "AWS::Lambda::EventInvokeConfig": LAMBDA_EVENT_INVOKE_CONFIG,
    "AWS::Lambda::LayerVersion": LAMBDA_LAYER_VERSION,
    "AWS::Lambda::Url": LAMBDA_URL,
    "AWS::Lambda::Version": LambdaVersionMapper(),
    "AWS::StepFunctions::StateMachine": StateMachineMapper(),
    "AWS::EC2::Instance": EC2_INSTANCE,
    "AWS::EC2::LaunchTemplate": EC2_LAUNCH_TEMPLATE,
    "AWS::EC2::SecurityGroup": EC2_SECURITY_GROUP,
}
