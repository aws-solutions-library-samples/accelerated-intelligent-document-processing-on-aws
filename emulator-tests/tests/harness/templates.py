# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The checkout's templates, with only the function packaging substituted.

:func:`substitute` turns the root template and every stack it deploys into documents
the emulator can create. A container-image function becomes a zip function that holds
the forwarder (``harness/forwarder.py``); its other properties stay as the template
wrote them, except its memory size. Everything replaced is listed in
:attr:`Substituted.substitutions`, which the verdict prints.
"""

from __future__ import annotations

import datetime
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

EMULATOR = Path(__file__).resolve().parents[2]
REPO = EMULATOR.parent
#: What a run reports. Git ignores the checkout's ``scratch/``.
WORK = REPO / "scratch" / "emulator-tests"
#: What a later run uses again, such as the browser and a stack ``KEEP=1`` left.
SHARED = EMULATOR / "scratch"
sys.path[:0] = [
    str(REPO / path) for path in ("scripts", "lib/idp_sdk", "terraform/translator")
]

import image_inventory  # noqa: E402
from idp_tf.expand import expand  # noqa: E402

from idp_sdk._core import image_bootstrap_inline, image_publish  # noqa: E402

from . import conditions  # noqa: E402

PUBLIC_PREFIX = "idp"
#: As a publish has it: the grants on artifacts need the version in the key.
ARTIFACT_PREFIX = f"{PUBLIC_PREFIX}/{(REPO / 'VERSION').read_text().strip()}"
FORWARDER_KEY = f"{ARTIFACT_PREFIX}/forwarder.zip"
#: The emulator admits runs by the memory their functions ask for. A forwarder needs
#: little, and at the templates' own sizes a few handlers waiting for the fake model
#: would leave no room for the call that answers them.
FORWARDER_MEMORY_MB = 256
#: An image digest no registry holds. Only a container task still names one.
NO_IMAGE = "sha256:" + "0" * 64
_DIGEST_TOKEN = re.compile(r"<IMAGE_DIGEST:[^>]+>")
#: Condition keys the emulator has no value for, on calls the handlers make.
CONDITION_KEYS_UNKNOWN = {
    "aws:ResourceTag/idp:api-resolver",
    "cloudwatch:namespace",
    # Not in AWS's published list of Lambda condition keys either.
    "lambda:FunctionName",
}
#: Resource types the emulator refuses a template for. The one that names this type is
#: created only with the web application firewall on.
TYPES_UNKNOWN = {"AWS::WAFv2::LoggingConfiguration"}
NO_FUNCTION_URL = "https://function-url.invalid/"
_HASH_TOKEN = re.compile(r"<[A-Za-z0-9_]*HASH_TOKEN>")


@dataclass(frozen=True)
class Function:
    """A function the forwarder stands in for, and where its real code is."""

    member: str  # "<template>#<logical id>"
    source: str
    handler: str
    recipe: str


@dataclass
class Substituted:
    templates: dict[str, dict[str, Any]] = field(default_factory=dict)
    functions: dict[str, Function] = field(default_factory=dict)
    #: What the templates name besides code, by the S3 key it is uploaded to.
    files: dict[str, bytes] = field(default_factory=dict)
    substitutions: list[str] = field(default_factory=list)


def template_key(template: str) -> str:
    return f"{ARTIFACT_PREFIX}/templates/{template.replace('/', '-')}.json"


def _trimmed(sub: Any) -> Any:
    """An ``Fn::Sub`` argument without white space inside its ``${ }``.

    The main dashboard has a line break before one closing brace. CloudFormation ignores
    it, and the emulator gives the whole text no value.
    """
    if isinstance(sub, str):
        return re.sub(r"\$\{\s*([^}]*?)\s*\}", r"${\1}", sub)
    return [_trimmed(sub[0]), *sub[1:]]


def _long_form(value: Any) -> Any:
    """``value`` with each short intrinsic (``!Sub``) in the form JSON can carry."""
    if isinstance(value, datetime.date):
        return value.isoformat()  # YAML reads a policy's version, 2012-10-17, so.
    if isinstance(value, list):
        return [_long_form(item) for item in value]
    if not isinstance(value, dict):
        return value
    if len(value) == 1:
        ((tag, argument),) = value.items()
        if isinstance(tag, str) and tag.startswith("!"):
            name = tag[1:]
            if name == "GetAtt" and isinstance(argument, str):
                argument = argument.split(".", 1)
            if name == "Sub":
                argument = _trimmed(argument)
            key = name if name in ("Ref", "Condition") else f"Fn::{name}"
            return {key: _long_form(argument)}
    return {key: _long_form(item) for key, item in value.items()}


def _without_function_urls(value: Any, urls: set[str]) -> Any:
    """``value`` with the address of each function URL in ``urls`` made a constant.

    The emulator records an ``AWS::Lambda::Url`` without creating it, so nothing gives it
    an address. The constant is one no name server answers for.
    """
    if isinstance(value, list):
        return [_without_function_urls(item, urls) for item in value]
    if isinstance(value, str):
        for name in urls:
            value = value.replace(f"${{{name}.FunctionUrl}}", NO_FUNCTION_URL)
        return value
    if not isinstance(value, dict):
        return value
    target = value.get("Fn::GetAtt")
    if target and target[0] in urls and target[1] == "FunctionUrl":
        return NO_FUNCTION_URL
    return {key: _without_function_urls(item, urls) for key, item in value.items()}


def _fill_tokens(text: str, bucket: str, tokens: dict[str, str]) -> str:
    """``text`` with the publish tokens filled, as ``idp-cli publish`` fills them."""
    values = {
        "<VERSION>": (REPO / "VERSION").read_text().strip(),
        "<BUILD_DATE_TIME>": "2026-01-01 00:00:00",
        "<ARTIFACT_BUCKET_TOKEN>": bucket,
        "<ARTIFACT_PREFIX_TOKEN>": ARTIFACT_PREFIX,
        "<PUBLIC_ARTIFACTS_BUCKET_TOKEN>": bucket,
        "<PUBLIC_ARTIFACTS_PREFIX_TOKEN>": PUBLIC_PREFIX,
        # No image is published, so the image bootstrap has nothing to copy.
        "<IMAGES_MANIFEST_KEY_TOKEN>": "",
        "<IMAGES_MANIFEST_SHA256_TOKEN>": "",
        **tokens,
    }
    if image_bootstrap_inline.PLACEHOLDER in text:
        values[image_bootstrap_inline.PLACEHOLDER] = image_bootstrap_inline.yaml_scalar(
            image_bootstrap_inline.build_inline_code(REPO)
        )
    for token, value in values.items():
        text = text.replace(token, value)
    return _HASH_TOKEN.sub("emulator", text)


def _forward(body: dict[str, Any], member: str, bucket: str) -> None:
    """Point one function at the forwarder, in place."""
    properties = body["Properties"]
    for name in ("PackageType", "ImageUri", "ImageConfig", "SnapStart"):
        properties.pop(name, None)
    properties["Runtime"] = "python3.12"
    properties["Handler"] = "index.handler"
    properties["MemorySize"] = FORWARDER_MEMORY_MB
    if body["Type"] == "AWS::Lambda::Function":
        properties["Code"] = {"S3Bucket": bucket, "S3Key": FORWARDER_KEY}
    else:
        properties["CodeUri"] = {"Bucket": bucket, "Key": FORWARDER_KEY}
    environment = properties.setdefault("Environment", {})
    environment.setdefault("Variables", {})["IDP_EMULATOR_FUNCTION"] = member


def _without_conditions(value: Any, keys: set[str]) -> Any:
    """Policy statements in ``value`` as they apply when nothing knows ``keys``.

    The emulator refuses a call when a statement's condition names a key it has no value
    for, an Allow and a Deny alike. In AWS those keys have a value, so an Allow keeps
    everything but the condition, and a Deny, which is there for other calls, goes.
    """
    if isinstance(value, dict):
        condition = value.get("Condition")
        if value.get("Effect") in ("Allow", "Deny") and isinstance(condition, dict):
            named = {key for test in condition.values() for key in test}
            if named and named <= keys:
                if value["Effect"] == "Deny":
                    return None
                value = {name: v for name, v in value.items() if name != "Condition"}
        changed = {k: _without_conditions(v, keys) for k, v in value.items()}
        return {k: v for k, v in changed.items() if v is not None or value[k] is None}
    if isinstance(value, list):
        kept = [(item, _without_conditions(item, keys)) for item in value]
        return [new for old, new in kept if new is not None or old is None]
    return value


def _work_around(body: dict[str, Any]) -> str | None:
    """Change one resource the emulator handles wrongly; says what was changed.

    Each entry is a defect of the pinned emulator, not of the template. Remove it when a
    raised version no longer needs it.
    """
    properties = body.get("Properties") or {}
    if body.get("Type") == "AWS::SQS::QueuePolicy":
        # The check a queue mapping gets has no transport to look at.
        document = properties["PolicyDocument"]
        kept = _without_conditions(document["Statement"], {"aws:SecureTransport"})
        if kept != document["Statement"]:
            # A policy with no statement is refused, so an empty one keeps an inert one.
            document["Statement"] = kept or [
                {
                    "Effect": "Deny",
                    "Principal": {"AWS": {"Fn::Sub": "${AWS::AccountId}"}},
                    "Action": "sqs:RemovePermission",
                    "Resource": "*",
                }
            ]
            return "the statement denying plain HTTP removed"
    if body.get("Type") == "AWS::DynamoDB::Table":
        # Each of these is a second call, which the emulator makes only after it has waited
        # two seconds for the table. Without them all the tables come up together, and that
        # is what keeps the deployment inside the 90 seconds the emulator allows it.
        changed = False
        for setting in ("TimeToLiveSpecification", "PointInTimeRecoverySpecification"):
            changed = properties.pop(setting, None) is not None or changed
        if changed:
            return "item expiry and point-in-time recovery removed"
    if body.get("Type") == "AWS::Glue::Database":
        # The emulator settles a resource's name before it has the attribute this one is
        # made of, and generates another. The attribute is the stack's name in lower case,
        # and the name of this run's stack is that already.
        named = properties["DatabaseInput"]
        name = json.dumps(named["Name"])
        named["Name"] = json.loads(
            name.replace("${GetLowercaseG2.Lowercase}", "${AWS::StackName}")
        )
        if json.dumps(named["Name"]) != name:
            return "named after the stack directly"
    if body.get("Type") == "AWS::StepFunctions::StateMachine":
        # CloudFormation converts a parameter's text to the boolean this setting is; the
        # emulator does not.
        tracing = properties.get("TracingConfiguration") or {}
        if isinstance(tracing.get("Enabled"), dict):
            tracing["Enabled"] = True
            return "tracing given as a boolean"
    return None


def _with_first_wait(text: str) -> bytes:
    """The workflow in ``text``, with a wait of one second before its first state.

    Without it a caller of StartExecution is held until the workflow ends, so one queue
    message holds back the next as the workflow limit should.
    """
    # Not parsed, because a definition has ${ } where a number goes.
    first = re.search(r'"StartAt":\s*"([^"]+)"', text)
    states = re.search(r'"States":\s*\{', text)
    assert first and states and first.end() < states.start(), text[:200]
    wait = json.dumps({"Type": "Wait", "Seconds": 1, "Next": first[1]})
    return (
        text[: first.start()]
        + '"StartAt": "EmulatorWait"'
        + text[first.end() : states.end()]
        + f'"EmulatorWait": {wait},'
        + text[states.end() :]
    ).encode()


def _substitute_one(
    template: str, bucket: str, tokens: dict[str, str], out: Substituted
) -> None:
    text = (REPO / template).read_text(encoding="utf-8")
    records = {
        record.logical_id: record
        for record in image_inventory.functions_in(
            template, image_inventory.load_template(template)
        )
    }
    text = _fill_tokens(text, bucket, tokens)
    text = _DIGEST_TOKEN.sub(NO_IMAGE, text)
    image_publish.refuse_unresolved_tokens(text, template)
    document = _long_form(image_inventory.load_text(text))
    directory = (REPO / template).parent
    urls = {
        logical_id
        for logical_id, body in document["Resources"].items()
        if body.get("Type") == "AWS::Lambda::Url"
    }
    if urls:
        document = _without_function_urls(document, urls)
        out.substitutions += [
            f"{template}#{logical_id}: its address made {NO_FUNCTION_URL}"
            for logical_id in sorted(urls)
        ]

    for logical_id, body in document["Resources"].items():
        kind = body.get("Type")
        properties = body.get("Properties") or {}
        record = records.get(logical_id)
        if record is not None:
            source = record.source or ""
            if record.packaging == "inline":
                # The emulator's own SDK lacks calls this code makes, so it runs on the
                # host like the others, from the text the template carries.
                inline = WORK / "inline" / logical_id
                inline.mkdir(parents=True, exist_ok=True)
                (inline / "index.py").write_text(properties["Code"]["ZipFile"])
                source = str(inline)
            _forward(body, record.member, bucket)
            out.functions[record.member] = Function(
                member=record.member,
                source=source,
                handler=(record.command or ("index.handler",))[0],
                recipe=record.recipe or "python",
            )
            out.substitutions.append(
                f"{record.member}: {record.packaging} code replaced by a forwarder"
            )
        elif kind == "AWS::CloudFormation::Stack":
            nested = re.sub(
                r"^\./(.+)/\.aws-sam/packaged\.ya?ml$",
                r"\1/template.yaml",
                properties["TemplateURL"],
            )
            key = template_key(nested)
            properties["TemplateURL"] = f"https://{bucket}.s3.amazonaws.com/{key}"
        elif kind == "Custom::IdpUpgradeNeutraliser":
            # It disables the previous release's zip functions, and tells them from this
            # release's images by the package type. Every forwarder is a zip function.
            properties["Targets"] = []
            out.substitutions.append(
                f"{template}#{logical_id}: no function to neutralise, because the "
                "forwarders look like the previous release's functions"
            )
        elif kind == "AWS::Serverless::StateMachine" and isinstance(
            properties.get("DefinitionUri"), str
        ):
            definition = (directory / properties["DefinitionUri"]).resolve()
            key = f"{ARTIFACT_PREFIX}/files/{definition.relative_to(REPO)}"
            out.files[key] = _with_first_wait(definition.read_text())
            properties["DefinitionUri"] = {"Bucket": bucket, "Key": key}
            out.substitutions.append(
                f"{template}#{logical_id}: waits a second first, because the emulator "
                "runs a workflow inside StartExecution until its first wait"
            )
    out.templates[template] = document


def substitute(
    bucket: str, tokens: dict[str, str], parameters: dict[str, str]
) -> Substituted:
    """Every template of the root stack, ready for the emulator.

    ``tokens`` fills the publish tokens that depend on what the run uploads: the
    configuration and sample file lists, and the web UI bundle's key. ``parameters``
    are the root stack's, with the pseudo parameters its conditions read.
    """
    out = Substituted()
    for template in image_inventory.root_stack_templates():
        _substitute_one(template, bucket, tokens, out)
    root = image_inventory.ROOT_TEMPLATE
    if conditions.count_nodes(out.templates[root]) > conditions.MAX_NODES:
        out.templates[root] = conditions.resolve(out.templates[root], parameters)
        out.substitutions.append(
            f"{root}: conditions resolved for the run's parameters, because the "
            f"emulator reads at most {conditions.MAX_NODES} nodes"
        )
    for template, document in out.templates.items():
        # The emulator has a SAM transform of its own, which leaves out some of the
        # grants AWS's makes. This is AWS's, as a library.
        expanded = expand(document)
        out.templates[template] = _for_emulator(template, expanded, out)
    return out


def _for_emulator(
    template: str, document: dict[str, Any], out: Substituted
) -> dict[str, Any]:
    """``document``, plain CloudFormation, without what the emulator gets wrong."""
    resources = _without_conditions(document["Resources"], CONDITION_KEYS_UNKNOWN)
    if resources != document["Resources"]:
        out.substitutions.append(
            f"{template}: IAM conditions on {', '.join(sorted(CONDITION_KEYS_UNKNOWN))} "
            "removed, because the emulator has no value for them"
        )
    for logical_id, body in list(resources.items()):
        if body["Type"] in TYPES_UNKNOWN:
            del resources[logical_id]
            out.substitutions.append(
                f"{template}#{logical_id}: removed, because the emulator does not know "
                f"the type {body['Type']}"
            )
            continue
        change = _work_around(body)
        if change:
            out.substitutions.append(f"{template}#{logical_id}: {change}")
    return {**document, "Resources": resources}


def render(document: dict[str, Any]) -> str:
    return json.dumps(document, separators=(",", ":"))
