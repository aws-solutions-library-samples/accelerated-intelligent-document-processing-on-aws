# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Only the REST dispatcher, and named backend callers, may invoke an API resolver.

The API resolvers take their caller from the invocation event. On the REST route
that is sound: API Gateway's Cognito authorizer verifies the ID token before the
dispatcher runs, and the dispatcher builds the event from the verified claims. A
principal invoking a resolver directly builds the whole event itself, so the only
control on that path is who holds ``lambda:InvokeFunction`` on the function.

This module holds that set to a stated list, for every role the deployment
creates. Everything is derived from the templates at test time:

* **The resolvers** are the functions the dispatcher's field map
  (``HttpApiFieldFunctionMapParam``) routes to, each placeholder followed through
  the parent stack's parameter wiring, nested-stack outputs and fixed function
  names to the resource it names.
* **The grants** are every ``lambda:InvokeFunction`` statement (and every SAM
  ``LambdaInvokePolicy``) in the parent template, each nested stack it deploys and
  each separately deployed feature stack. Each resource is turned into a pattern
  over deployed function names and matched against a model of each resolver's
  name. The stack name is treated as unknown: a pattern with a literal prefix
  (``GENAIIDP-*``) is tried against a stack whose name begins with it, because a
  deployment may be called anything.
* **A role is denied every resolver** when it holds a ``Deny`` on
  ``lambda:InvokeFunction`` for functions tagged ``idp:api-resolver=true``, and
  every resolver is asserted to carry that tag. That is how the roles whose grants
  are written as name or tag patterns (the pipeline's ``GENAIIDP-*`` decision-model
  and prompt hooks, the pipeline-hook dispatcher) are kept off the resolvers. A
  Deny that leaves logical ids out (``StringNotEquals`` on the logical-id tag) is
  credited with denying every resolver but those, and an unconditioned ``Deny``
  naming a resolver removes it from what the role reaches; the upgrade neutraliser
  uses both, so that it reaches the old copy of the one resolver it must probe and
  no live resolver.

Templates outside the deployment (``scripts/sdlc/cfn``, the CI and test stacks) are
not read, and nothing here constrains a principal the deployment does not create.
"""

from __future__ import annotations

import functools
import json
import re
from typing import Any, Dict, Iterator, List, Optional, Set, Tuple

import gate_premises
import pytest
import test_analytics_role_grants as role_grants

pytestmark = pytest.mark.unit

REPO = gate_premises.REPO_ROOT
PARENT = "template.yaml"
API_STACK = "APIRESOLVERSTACK"
NESTED = "nested/api-resolvers/template.yaml"
DISPATCHER = (NESTED, "HttpApiDispatcherFunction")
FIELD_MAP = "HttpApiFieldFunctionMapParam"

RESOLVER_TAG = "idp:api-resolver"
RESOLVER_TAG_VALUE = "true"

FUNCTION_TYPES = ("AWS::Serverless::Function", "AWS::Lambda::Function")

#: The concrete stand-in for the deployment's own stack name.
STACK = "STACKNAME"

Resolver = Tuple[str, str]  # (template, logical id)

#: Every role or function that may invoke an API resolver, and exactly which.
#: The dispatcher is the REST route; each other entry is a backend caller that
#: passes no ``identity`` (or forwards the one it was itself invoked with by the
#: dispatcher), which the resolver treats as a service-to-service call.
RESOLVER_INVOKERS: Dict[Resolver, Dict[str, Any]] = {
    DISPATCHER: {
        "reaches": "*",
        "reason": "The REST API's dispatcher: it routes every operation in its field map",
    },
    (PARENT, "AgentCoreMCPHandlerFunction"): {
        "reaches": {(NESTED, "ReprocessDocumentResolverFunction")},
        "reason": "The MCP reprocess tool, which passes the signed-in caller it acts "
        "for as actingCaller and no identity",
    },
    (NESTED, "ReviewQueuesResolverFunction"): {
        "reaches": {(NESTED, "ReprocessDocumentResolverFunction")},
        "reason": "A review queue send-back reprocesses the document, after the "
        "review queue service has authorised the reviewer",
    },
    (NESTED, "DeleteTestsResolverFunction"): {
        "reaches": {(NESTED, "DeleteDocumentResolverFunction")},
        "reason": "Deleting a test run deletes its documents, forwarding the identity "
        "the dispatcher invoked it with",
    },
    (NESTED, "AbortTestRunsResolverFunction"): {
        "reaches": {(NESTED, "AbortWorkflowResolverFunction")},
        "reason": "Aborting a test run stops its documents, forwarding the identity "
        "the dispatcher invoked it with",
    },
    (NESTED, "TestSetResolverFunction"): {
        "reaches": {(NESTED, "TestRunnerFunction")},
        "reason": "Starting a test run from a test set invokes the runner with no identity",
    },
    (NESTED, "CopyToBaselineResolverFunction"): {
        "reaches": {(NESTED, "CopyToBaselineResolverFunction")},
        "reason": "Re-invokes itself asynchronously to copy in the background",
    },
    (PARENT, "McpCredentialManagerFunction"): {
        "reaches": {(PARENT, "McpCredentialManagerFunction")},
        "reason": "Re-invokes itself asynchronously for the credential sweep",
    },
}


# --------------------------------------------------------------------------- #
# templates
# --------------------------------------------------------------------------- #
@functools.lru_cache(maxsize=1)
def _nested_sources() -> Dict[str, str]:
    return gate_premises.nested_stack_sources()


@functools.lru_cache(maxsize=1)
def _templates() -> Tuple[str, ...]:
    """The parent, every nested stack it deploys, and every feature stack."""
    found = [PARENT, *sorted(set(_nested_sources().values()))]
    for path in gate_premises.tracked_files():
        if re.fullmatch(r"feature-platform/[^/]+/template\.ya?ml", path):
            if path not in found:
                found.append(path)
    return tuple(found)


def _resources(template: str) -> Dict[str, Any]:
    return role_grants._load(template).get("Resources") or {}


def _stack_of(template: str) -> str:
    """The deployed stack name a template's own resources are named under."""
    if template == PARENT:
        return STACK
    for logical_id, source in _nested_sources().items():
        if source == template:
            return f"{STACK}-{logical_id}-1ABCD2EFGH3"
    # A separately deployed feature stack: its name is the operator's choice.
    return f"FEATURESTACK-{template.split('/')[1]}"


def _parent_wiring(template: str) -> Dict[str, Any]:
    """``{parameter: parent expression}`` for a nested stack template."""
    for logical_id, source in _nested_sources().items():
        if source == template:
            props = _resources(PARENT)[logical_id].get("Properties") or {}
            return props.get("Parameters") or {}
    return {}


def _nested_logical_id(template: str) -> Optional[str]:
    for logical_id, source in _nested_sources().items():
        if source == template:
            return logical_id
    return None


# --------------------------------------------------------------------------- #
# rendering an expression to a pattern over function names
# --------------------------------------------------------------------------- #
_STACK_PARAMS = ("StackName", "MainStackName")


def _name_of_function(template: str, logical_id: str) -> str:
    """The deployed name of a function in ``template``, as a literal string."""
    props = _resources(template)[logical_id].get("Properties") or {}
    fixed = props.get("FunctionName")
    if fixed is not None:
        return _name_pattern(template, fixed, literal=True)
    return f"{_stack_of(template)}-{logical_id}-4IJKL5MNOP6"


def _sub(template: str, text: str, variables: Dict[str, Any], literal: bool) -> str:
    def replace(match: "re.Match[str]") -> str:
        name = match.group(1)
        if name in variables:
            return _name_pattern(template, variables[name], literal)
        return _placeholder(template, name, literal)

    return re.sub(r"\$\{([^}]+)\}", replace, text)


def _placeholder(template: str, name: str, literal: bool) -> str:
    if name == "AWS::StackName":
        return _stack_of(template)
    if name in _STACK_PARAMS:
        return STACK
    if name.startswith("AWS::"):
        return "\x00"  # partition, region, account: not part of the function name
    resources = _resources(template)
    head = name.split(".", 1)[0]
    if name in resources or (head in resources and name == f"{head}.Arn"):
        target = resources[head]
        if target.get("Type") in FUNCTION_TYPES:
            return "function:" + _name_of_function(template, head)
        if target.get("Type") == "AWS::Lambda::Alias":
            function = (target.get("Properties") or {}).get("FunctionName")
            return _name_pattern(template, function, literal) + ":alias"
    parameters = role_grants._load(template).get("Parameters") or {}
    if name in parameters:
        if _nested_logical_id(template) is None:
            # A top-level stack's parameter: an ARN the operator supplies (a hook,
            # an error handler) names the one function the operator chose.
            return f"function:<operator-supplied {name}>"
        wiring = _parent_wiring(template)
        if name in wiring:
            return _name_pattern(PARENT, wiring[name], literal)
        return _name_pattern(template, parameters[name].get("Default", ""), literal)
    if literal:
        raise AssertionError(f"{template}: cannot resolve ${{{name}}} to a name")
    return "*"


def _name_pattern(template: str, node: Any, literal: bool = False) -> str:
    """An expression rendered with every reference resolved, ``*`` for unknown."""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(_name_pattern(template, v, literal) for v in node)
    if isinstance(node, dict):
        if "Ref" in node:
            return _placeholder(template, node["Ref"], literal)
        if "Fn::GetAtt" in node:
            target = node["Fn::GetAtt"]
            target = ".".join(target) if isinstance(target, list) else target
            if ".Outputs." in target:
                stack, output = target.split(".Outputs.", 1)
                source = _nested_sources().get(stack)
                if source:
                    outputs = role_grants._load(source).get("Outputs") or {}
                    if output in outputs:
                        return _name_pattern(source, outputs[output]["Value"], literal)
            return _placeholder(template, target, literal)
        if "Fn::If" in node:
            return _name_pattern(template, node["Fn::If"][1], literal)
        if "Fn::Sub" in node:
            sub = node["Fn::Sub"]
            if isinstance(sub, str):
                return _sub(template, sub, {}, literal)
            return _sub(template, sub[0], sub[1] if len(sub) > 1 else {}, literal)
        if "Fn::ImportValue" in node:
            return _import(template, node["Fn::ImportValue"], literal)
    if literal:
        raise AssertionError(f"{template}: cannot render {node!r}")
    return "*"


def _import(template: str, name_node: Any, literal: bool) -> str:
    """An ``Fn::ImportValue`` resolved to the output that exports that name."""
    wanted = _sub_text(name_node)
    for source in _templates():
        for output in (role_grants._load(source).get("Outputs") or {}).values():
            export = ((output or {}).get("Export") or {}).get("Name")
            if export is not None and _sub_text(export) == wanted:
                return _name_pattern(source, output["Value"], literal)
    if literal:
        raise AssertionError(f"{template}: no template exports {wanted}")
    return "*"


def _sub_text(node: Any) -> str:
    """An export name with the stack-name spelling normalised."""
    if isinstance(node, dict) and "Fn::Sub" in node:
        node = node["Fn::Sub"]
        node = node if isinstance(node, str) else node[0]
    text = str(node)
    for spelling in ("${AWS::StackName}", "${StackName}", "${MainStackName}"):
        text = text.replace(spelling, "${STACK}")
    return text


def _function_glob(resource: str) -> Optional[str]:
    """The function-name part of a rendered Lambda resource, or None if not one."""
    if resource.strip() in ("*", ""):
        return "*" if resource.strip() == "*" else None
    if "function:" not in resource:
        return None
    name = resource.split("function:")[-1]
    return name.split(":", 1)[0] if ":" in name else name


def _matches(glob: str, name: str) -> bool:
    """Can this glob, under SOME stack name, match this deployed name?"""
    regex = "".join(
        ".*" if c == "*" else "." if c == "?" else re.escape(c) for c in glob
    )
    if re.fullmatch(regex, name):
        return True
    # An unknown stack name: try one that begins with the glob's literal prefix.
    prefix = re.split(r"[*?]", glob, maxsplit=1)[0]
    if prefix and not prefix.startswith(STACK) and name.startswith(STACK):
        return bool(re.fullmatch(regex, prefix + name))
    return False


# --------------------------------------------------------------------------- #
# the resolver set
# --------------------------------------------------------------------------- #
def _deployed_name_or_none(template: str, logical_id: str) -> Optional[str]:
    try:
        return _name_of_function(template, logical_id)
    except AssertionError:
        return None


def _resolve_function(template: str, node: Any) -> Resolver:
    """The (template, function) a field-map value names."""
    name = _name_pattern(template, node, literal=True)
    assert name.startswith("function:") or "function:" in name, (template, node, name)
    wanted = name.split("function:")[-1]
    hits = [
        (source, logical_id)
        for source in _templates()
        for logical_id, body in _resources(source).items()
        if body.get("Type") in FUNCTION_TYPES
        and _deployed_name_or_none(source, logical_id) == wanted
    ]
    assert len(hits) == 1, f"{node!r} resolves to {wanted!r}, matching {hits}"
    return hits[0]


@functools.lru_cache(maxsize=1)
def resolvers() -> Tuple[Resolver, ...]:
    """Every function the dispatcher's field map routes to."""
    value = _resources(NESTED)[FIELD_MAP]["Properties"]["Value"]["Fn::Sub"]
    body, variables = (value, {}) if isinstance(value, str) else (value[0], value[1])
    field_map = json.loads(body)
    found: Set[Resolver] = set()
    for placeholder in field_map.values():
        name = re.fullmatch(r"\$\{([^}]+)\}", placeholder).group(1)
        node = variables.get(name, {"Ref": name})
        found.add(_resolve_function(NESTED, node))
    return tuple(sorted(found))


# --------------------------------------------------------------------------- #
# the grants
# --------------------------------------------------------------------------- #
def _invokes(action: Any) -> bool:
    text = str(action)
    return text in ("*", "lambda:*") or text.lower().startswith("lambda:invoke")


def _walk(node: Any) -> Iterator[Dict[str, Any]]:
    """Every IAM statement (both arms of every ``Fn::If``) under ``node``."""
    if isinstance(node, dict):
        if "Fn::If" in node and isinstance(node["Fn::If"], list):
            for arm in node["Fn::If"][1:]:
                yield from _walk(arm)
            return
        if node.get("Effect") in ("Allow", "Deny") and "Action" in node:
            yield node
            return
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


def _holder_statements(template: str) -> Dict[str, List[Dict[str, Any]]]:
    """``{holder logical id: statements}``; a policy resource counts as its roles'."""
    sam = role_grants._sam_templates()
    out: Dict[str, List[Dict[str, Any]]] = {}
    for logical_id, body in _resources(template).items():
        props = body.get("Properties") or {}
        holders = [logical_id]
        if body.get("Type") in ("AWS::IAM::Policy", "AWS::IAM::ManagedPolicy"):
            roles = props.get("Roles") or []
            holders = [r["Ref"] for r in roles if isinstance(r, dict) and "Ref" in r]
            holders = holders or [logical_id]
        statements = list(_walk(props))
        for entry in (
            props.get("Policies") or []
            if isinstance(props.get("Policies"), list)
            else []
        ):
            if isinstance(entry, dict):
                for key, value in entry.items():
                    if key in sam:
                        definition = role_grants._substitute(
                            sam[key]["Definition"], value or {}
                        )
                        statements.extend(_walk(definition))
        for holder in holders:
            out.setdefault(holder, []).extend(statements)
    return out


#: The one key a resolver Deny may carve functions out of itself by. CloudFormation
#: puts it on every function it creates, so naming a logical id here leaves exactly
#: that function of the role's own tree (which its Allow already bounds) undenied.
LOGICAL_ID_TAG = "aws:ResourceTag/aws:cloudformation:logical-id"


def _resolver_deny(
    statements: List[Dict[str, Any]], template: str
) -> Optional[Set[str]]:
    """The logical ids a role's tag-conditioned resolver Deny leaves out, or ``None``
    when the role holds no such Deny.

    A Deny counts only when its conditions are the resolver tag and, optionally, a
    ``StringNotEquals`` on the logical-id tag. Any other condition narrows it in a way
    this module does not model, so it is not credited with denying anything."""
    for stmt in statements:
        if stmt.get("Effect") != "Deny":
            continue
        if not any(_invokes(a) for a in role_grants._as_list(stmt["Action"])):
            continue
        globs = [
            _function_glob(_name_pattern(template, r))
            for r in role_grants._as_list(stmt.get("Resource") or [])
        ]
        conditions = stmt.get("Condition") or {}
        equals = conditions.get("StringEquals") or {}
        not_equals = conditions.get("StringNotEquals") or {}
        if set(conditions) - {"StringEquals", "StringNotEquals"}:
            continue
        if set(equals) != {f"aws:ResourceTag/{RESOLVER_TAG}"}:
            continue
        if set(not_equals) - {LOGICAL_ID_TAG}:
            continue
        if "*" in globs and equals[f"aws:ResourceTag/{RESOLVER_TAG}"] == (
            RESOLVER_TAG_VALUE
        ):
            return set(role_grants._as_list(not_equals.get(LOGICAL_ID_TAG) or []))
    return None


def _denied_by_name(
    statements: List[Dict[str, Any]], template: str, names: Dict[Resolver, str]
) -> Set[Resolver]:
    """The resolvers an unconditioned ``Deny`` names.

    Unlike an Allow, a Deny is credited only where its name matches the resolver's
    deployed name exactly under this deployment's own stack name: a pattern that
    could match under some other stack name protects nothing here. Only the
    unqualified function ARN counts: ``function:<name>:*`` matches a version or
    alias and not an invocation of the function itself, so a Deny naming only that
    form denies nothing an unqualified invoke reaches."""
    denied: Set[Resolver] = set()
    for stmt in statements:
        if stmt.get("Effect") != "Deny" or stmt.get("Condition"):
            continue
        if not any(_invokes(a) for a in role_grants._as_list(stmt["Action"])):
            continue
        for resource in role_grants._as_list(stmt.get("Resource") or []):
            rendered = _name_pattern(template, resource)
            if ":" in rendered.split("function:")[-1]:
                continue
            glob = _function_glob(rendered)
            if glob is None:
                continue
            regex = "".join(
                ".*" if c == "*" else "." if c == "?" else re.escape(c) for c in glob
            )
            denied |= {r for r, name in names.items() if re.fullmatch(regex, name)}
    return denied


@functools.lru_cache(maxsize=1)
def grants() -> Dict[Resolver, Dict[str, Any]]:
    """``{holder: {"globs", "unconditioned", "reaches", "denied", "exempt",
    "name_denied", "effective"}}``.

    ``reaches`` is what the role's Allow statements match by name; ``effective`` is
    what is left of it after the role's resolver Deny (all of it when there is no
    Deny, only the logical ids the Deny leaves out when there is) and after any
    unconditioned Deny that names a resolver (``name_denied``)."""
    names = {r: _name_of_function(*r) for r in resolvers()}
    out: Dict[Resolver, Dict[str, Any]] = {}
    for template in _templates():
        for holder, statements in _holder_statements(template).items():
            globs, unconditioned = [], []
            for stmt in statements:
                if stmt.get("Effect") != "Allow":
                    continue
                if not any(_invokes(a) for a in role_grants._as_list(stmt["Action"])):
                    continue
                for resource in role_grants._as_list(stmt.get("Resource") or []):
                    glob = _function_glob(_name_pattern(template, resource))
                    if glob is not None:
                        globs.append(glob)
                        if not stmt.get("Condition"):
                            unconditioned.append(glob)
            if not globs:
                continue
            reaches = {
                r for r, name in names.items() if any(_matches(g, name) for g in globs)
            }
            exempt = _resolver_deny(statements, template)
            effective = (
                reaches if exempt is None else {r for r in reaches if r[1] in exempt}
            )
            name_denied = _denied_by_name(statements, template, names)
            effective = effective - name_denied
            out[(template, holder)] = {
                "globs": globs,
                "unconditioned": unconditioned,
                "reaches": reaches,
                "denied": exempt is not None,
                "exempt": exempt or set(),
                "name_denied": name_denied,
                "effective": effective,
            }
    return out


# --------------------------------------------------------------------------- #
# tests
# --------------------------------------------------------------------------- #
def test_the_resolver_set_is_derived_and_spans_every_stack_it_lives_in():
    """Non-vacuity: an empty or one-stack derivation would make every check pass."""
    found = resolvers()
    templates = {template for template, _ in found}
    assert len(found) >= 30, found
    assert {PARENT, NESTED, "nested/workflows/template.yaml"} <= templates, templates
    assert any("feature-platform" in t for t in templates), templates
    assert (NESTED, "ReprocessDocumentResolverFunction") in found
    assert (PARENT, "McpCredentialManagerFunction") in found
    assert (NESTED, "CircuitBreakerResolverFunction") in found


def test_every_resolver_carries_the_resolver_tag():
    """What the tag-conditioned Deny relies on: a resolver without the tag is not
    covered by it, so a pattern grant would reach it."""
    untagged = []
    for template, logical_id in resolvers():
        tags = (_resources(template)[logical_id].get("Properties") or {}).get(
            "Tags"
        ) or {}
        if isinstance(tags, list):
            tags = {t.get("Key"): t.get("Value") for t in tags}
        if tags.get(RESOLVER_TAG) != RESOLVER_TAG_VALUE:
            untagged.append(f"{template}:{logical_id}")
    assert not untagged, (
        f'Tag these with {RESOLVER_TAG}: "{RESOLVER_TAG_VALUE}" (every function the '
        f"dispatcher's field map routes to): {untagged}"
    )


def test_only_the_listed_roles_can_invoke_a_resolver():
    unexpected = {}
    for holder, grant in grants().items():
        if not grant["effective"]:
            continue
        expected = RESOLVER_INVOKERS.get(holder, {}).get("reaches", set())
        if expected == "*":
            continue
        extra = grant["effective"] - expected
        if extra:
            unexpected[f"{holder[0]}:{holder[1]}"] = {
                "reaches": sorted(f"{t}:{lid}" for t, lid in extra),
                "through": grant["globs"],
            }
    assert not unexpected, (
        "These roles can invoke an API resolver, and a resolver takes its caller "
        "from the event. Name the functions the role actually invokes, add the "
        f"Deny on functions tagged {RESOLVER_TAG} if the grant must be a pattern, "
        "or add the role to RESOLVER_INVOKERS with its reason:\n"
        + json.dumps(unexpected, indent=2)
    )


@pytest.mark.parametrize("holder", sorted(RESOLVER_INVOKERS), ids=lambda h: h[1])
def test_each_listed_invoker_still_reaches_exactly_what_it_is_listed_for(holder):
    """Staleness, both directions: an entry whose role no longer invokes its
    resolver would pre-approve whatever next occupies it."""
    grant = grants().get(holder)
    assert grant is not None, f"{holder} holds no lambda:InvokeFunction grant any more"
    expected = RESOLVER_INVOKERS[holder]["reaches"]
    expected = set(resolvers()) if expected == "*" else expected
    assert grant["effective"] == expected, (
        sorted(grant["effective"] - expected),
        sorted(expected - grant["effective"]),
    )


def test_the_dispatcher_names_every_function_it_may_invoke():
    """No wildcard: the dispatcher's grant covers exactly the field map's functions
    (and any it reaches beyond them would be a function it was never meant to call)."""
    grant = grants()[DISPATCHER]
    assert not [g for g in grant["globs"] if "*" in g or "?" in g], grant["globs"]
    names = {_name_of_function(*r) for r in resolvers()}
    assert set(grant["globs"]) == names, (
        sorted(set(grant["globs"]) - names),
        sorted(names - set(grant["globs"])),
    )


def test_no_role_holds_an_invoke_grant_on_every_function_of_the_stack():
    """``function:${StackName}-*`` (and its spellings) reaches every function the
    deployment creates, resolvers included; it is the grant this module replaced.
    A grant narrowed by a condition (the pipeline-hook dispatcher's ``function:*``
    for functions tagged ``idp:feature-id``) is judged by the checks above instead."""
    whole_stack = []
    for holder, grant in grants().items():
        for glob in grant["unconditioned"]:
            stripped = glob.replace(STACK, "", 1) if glob.startswith(STACK) else None
            if glob == "*" or stripped in ("*", "-*"):
                whole_stack.append((holder, glob))
    assert not whole_stack, whole_stack


def test_the_pattern_grants_are_denied_the_resolvers():
    """The checks above treat a role holding the tag-conditioned Deny as reaching no
    resolver but those its Deny leaves out by logical id. Pin which roles hold it,
    so the Deny cannot quietly go missing from one
    of them while its pattern grant stays, and so the derivation is not vacuous."""
    denied = {f"{t}:{h}" for (t, h), g in grants().items() if g["denied"]}
    patterned = {
        f"{t}:{h}"
        for (t, h), g in grants().items()
        if g["reaches"] and RESOLVER_INVOKERS.get((t, h)) is None
    }
    assert patterned and patterned <= denied, sorted(patterned - denied)
    assert "patterns/unified/template.yaml:ExtractionFunction" in denied
    assert (
        "patterns/unified/template.yaml:PipelineHooksDispatcherFunctionRole" in denied
    )


def test_the_name_model_matches_the_way_a_wildcard_would():
    """The matcher itself: a whole-stack wildcard reaches a resolver, a prefixed
    one reaches it under a stack named for the prefix, an exact name reaches only
    its function. Without these the checks above could pass by matching nothing."""
    name = _name_of_function(NESTED, "ReprocessDocumentResolverFunction")
    assert _matches(f"{STACK}-*", name)
    assert _matches("GENAIIDP-*", name)
    assert _matches(name, name)
    assert not _matches(_name_of_function(NESTED, "UploadResolverFunction"), name)
    assert not _matches(f"{STACK}-*-CopyToBaseline*", name)


NEUTRALISER_TYPE = "Custom::IdpUpgradeNeutraliser"


def _getatt_logical_id(node: Any, where: str) -> str:
    assert isinstance(node, dict) and "Fn::GetAtt" in node, (
        f"{where}: expected an Fn::GetAtt, found {node!r}; teach _neutralisers this shape"
    )
    ref = node["Fn::GetAtt"]
    return ref.split(".")[0] if isinstance(ref, str) else ref[0]


def _neutralisers() -> List[Tuple[str, str, Set[Resolver]]]:
    """``(template, grant holder, {resolver targets})`` for every neutraliser.

    A target is ``<nested-stack path>/<logical id>`` (no path for the template's own
    stack); one whose function is an API resolver in this release is a resolver
    target. That is a stand-in for "its previous-release copy may carry the resolver
    tag", which is what the neutraliser's probe runs into; a function tagged in an old
    build and no longer a resolver would be missed, and none exists."""
    resolver_set = set(resolvers())
    found = []
    for template in _templates():
        for logical_id, body in _resources(template).items():
            if body.get("Type") != NEUTRALISER_TYPE:
                continue
            props = body.get("Properties") or {}
            where = f"{template}:{logical_id}"
            holder = _getatt_logical_id(
                props.get("ServiceToken"), f"{where} ServiceToken"
            )
            # The grant belongs to the function (SAM ``Policies``) or to the role
            # its ``Role`` names.
            role = (_resources(template)[holder].get("Properties") or {}).get("Role")
            if role is not None:
                holder = _getatt_logical_id(role, f"{template}:{holder} Role")
            hits: Set[Resolver] = set()
            for entry in props.get("Targets") or []:
                path, _, target = str(entry).rpartition("/")
                # A nested stack only an older release had (ALBHOSTINGSTACK) holds
                # no resolver of this release; a deeper path is one this module
                # cannot follow, so it fails rather than being skipped.
                assert "/" not in path, (
                    f"{where}: target {entry} names a nested-stack path this module "
                    "cannot resolve"
                )
                source = _nested_sources().get(path) if path else template
                if source and (source, target) in resolver_set:
                    hits.add((source, target))
            found.append((template, holder, hits))
    return found


SOURCE_RELEASES = "scripts/upgrade_source_releases.json"


def _old_copies_denied_by_name(
    template: str, holder: str, targets: Set[Resolver]
) -> List[str]:
    """Previous-release names of ``targets`` that one of ``holder``'s name Denies
    matches. The probe needs the old copy invocable, and a name Deny broad enough to
    reach it (a glob, or a rename back to the old name) would refuse the probe while
    every check on the current copy still passed. The old names are the ones each
    supported release's template gave the function, from the release snapshot."""
    if not targets:
        return []
    assert template == PARENT, (
        f"{template}: a feature stack's resolver target has no release snapshot here; "
        "teach this check where its previous-release names are recorded"
    )
    releases = json.loads((REPO / SOURCE_RELEASES).read_text())["releases"]
    old: Set[str] = set()
    for record in releases.values():
        functions = record.get("backingFunctions") or {}
        for _, logical_id in targets:
            function = functions.get(logical_id) or {}
            # Only a zip copy is an old copy the neutraliser probes; an image copy
            # (every one from 0.7.0) is the current function, updated in place.
            if function.get("package", "Zip") != "Zip":
                continue
            name = function.get("functionName")
            if name:
                name = name.replace("${AWS::StackName}", STACK)
                old.add(name.replace("${StackName}", STACK))
    assert old, f"non-vacuity: {SOURCE_RELEASES} names no old copy of {targets}"
    statements = _holder_statements(template).get(holder) or []
    hits = []
    for stmt in statements:
        if stmt.get("Effect") != "Deny" or stmt.get("Condition"):
            continue
        if not any(_invokes(a) for a in role_grants._as_list(stmt["Action"])):
            continue
        for resource in role_grants._as_list(stmt.get("Resource") or []):
            glob = _function_glob(_name_pattern(template, resource))
            if glob is None:
                continue
            regex = "".join(
                ".*" if c == "*" else "." if c == "?" else re.escape(c) for c in glob
            )
            hits += [f"{name} (by {glob})" for name in old if re.fullmatch(regex, name)]
    return sorted(hits)


def test_a_neutraliser_can_probe_the_old_copy_of_each_resolver_target():
    """The upgrade neutraliser invokes every previous-release function it shims, and
    its role carries the resolver Deny. A target that is also a resolver must be left
    out of that Deny by logical id, or the probe is refused and the upgrade of a stack
    whose old copy carries the tag rolls back. The Deny must leave out nothing else,
    and the current copy, which shares the logical id, must be denied by name, so the
    carve-out reaches only the old copy and no live resolver.

    The carve-out exists for stacks deployed from development builds made after the
    credential manager was tagged and before it became an image; no release's copy
    carries the tag. When no such stack remains, drop the carve-out and the name
    Deny together, and this test with them; issue #2783 tracks that."""
    found = _neutralisers()
    assert any(t == PARENT for t, _, _ in found), found
    problems: Dict[str, Dict[str, List[str]]] = {}
    for template, holder, targets in found:
        grant = grants().get((template, holder))
        assert grant is not None, f"{template}:{holder} holds no invoke grant"
        assert grant["denied"], f"{template}:{holder} lost its resolver Deny"
        wanted = {logical_id for _, logical_id in targets}
        mine = problems.setdefault(f"{template}:{holder}", {})
        if wanted - grant["exempt"]:
            mine["resolver targets not left out of the Deny"] = sorted(
                wanted - grant["exempt"]
            )
        if grant["exempt"] - wanted:
            mine["left out of the Deny but not a resolver target"] = sorted(
                grant["exempt"] - wanted
            )
        if targets - grant["name_denied"]:
            mine["current copies not denied by name"] = sorted(
                f"{t}:{lid}" for t, lid in targets - grant["name_denied"]
            )
        denied_old = _old_copies_denied_by_name(template, holder, targets)
        if denied_old:
            mine["previous-release copies a name Deny covers"] = denied_old
        if grant["effective"]:
            mine["live resolvers it can invoke"] = sorted(
                f"{t}:{lid}" for t, lid in grant["effective"]
            )
        if not mine:
            del problems[f"{template}:{holder}"]
    assert not problems, json.dumps(problems, indent=2)
    assert (PARENT, "McpCredentialManagerFunction") in next(
        hits for t, _, hits in found if t == PARENT
    ), "non-vacuity: the credential manager is the resolver target this covers"
