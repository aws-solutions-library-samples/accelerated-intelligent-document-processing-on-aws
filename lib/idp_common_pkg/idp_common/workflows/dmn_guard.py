# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Refuse a DMN model that could reach code, before it is stored.

DMN is data, but the standard lets a model name code: a function definition or business
knowledge model of kind Java or PMML, a FEEL ``external`` function, or an import of
something other than another DMN model of the same revision. Any of those, a DTD, or a
model larger than the bound is a finding, and a revision with a finding is refused.

The DMN engine applies the same rules again before it loads a model
(``nested/workflows/src/dmn_engine/.../ModelGuard.java``), so a model that reaches the
engine some other way is refused there too. Both are tested against the same malicious
fixtures.

Two findings here are not about code. The engine finds a model by the namespace and
name on its ``definitions`` element, so a model with no name (``NO_MODEL_NAME``) cannot
be evaluated, and two models of a revision that share both (``DUPLICATE_MODEL_NAME``)
cannot be told apart. The engine has no copy of these checks; a decision step on such a
model refers instead.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Optional

#: DMN 1.3, 1.4 and 1.5 model namespaces: the versions the engine reads.
DMN_NAMESPACES = frozenset(
    {
        "https://www.omg.org/spec/DMN/20191111/MODEL/",
        "https://www.omg.org/spec/DMN/20211108/MODEL/",
        "https://www.omg.org/spec/DMN/20230324/MODEL/",
    }
)

MAX_MODEL_CHARS = 512 * 1024
_FEEL_KINDS = frozenset({"", "FEEL", "F"})
#: The FEEL keyword that makes a function external (Java or PMML), in whatever form the
#: function body takes (an inline context or a name that refers to one). Matched only
#: outside string literals and comments, and refused there in any letter case.
_FEEL_EXTERNAL = re.compile(r"\bexternal\b", re.IGNORECASE)
#: ``expressionLanguage`` values that mean FEEL: empty (the default) or an OMG FEEL URI.
_FEEL_LANGUAGE = re.compile(
    r"^(|https?://www\.omg\.org/spec/(DMN/\d{8}/FEEL/?|FEEL/\d{8}/?))$"
)
#: Elements whose text is never evaluated, so prose there is not FEEL.
_NOT_EVALUATED = frozenset({"description", "textAnnotation", "annotationEntry"})


def feel_code(text: str) -> tuple[str, str]:
    """``text`` with its string literals and comments blanked, and a problem when the
    text cannot be read that way: an unterminated string or comment, or a backslash
    outside a string (FEEL has no escape outside one). The guard looks for keywords
    only in what is left, so a comment or a string cannot hide or fake one."""
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c == '"':
            j = i + 1
            while j < n and text[j] != '"':
                j += 2 if text[j] == "\\" else 1
            if j >= n:
                return "", "a string literal is not terminated"
            out.append(" ")
            i = j + 1
        elif text.startswith("//", i):
            j = text.find("\n", i)
            out.append(" ")
            i = n if j < 0 else j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            if j < 0:
                return "", "a comment is not terminated"
            out.append(" ")
            i = j + 2
        elif c == "\\":
            return "", "a backslash outside a string literal"
        else:
            out.append(c)
            i += 1
    return "".join(out), ""


def _feel_findings(name: str, text: str) -> list["Finding"]:
    code, problem = feel_code(text)
    if problem:
        return [
            Finding(
                name, "UNREADABLE_FEEL", f"a FEEL text cannot be checked: {problem}"
            )
        ]
    if _FEEL_EXTERNAL.search(code):
        return [
            Finding(
                name,
                "EXTERNAL_FUNCTION",
                "a FEEL expression declares an external function, which can call Java",
            )
        ]
    return []


@dataclass(frozen=True)
class Finding:
    model: str
    code: str
    detail: str

    @property
    def message(self) -> str:
        return f"DMN model {self.model!r}: {self.code}: {self.detail}"


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _namespace(tag: str) -> str:
    return tag[1:].split("}", 1)[0] if tag.startswith("{") else ""


def _parse(xml: str):
    # Imported here so a caller that never reads XML installs no parser (the ``dmn`` extra).
    from defusedxml import ElementTree as SafeET

    return SafeET.fromstring(
        xml, forbid_dtd=True, forbid_entities=True, forbid_external=True
    )


def model_namespace(xml: str) -> str:
    """A model's ``namespace`` attribute, or ``""`` when it cannot be read."""
    try:
        return _parse(xml).get("namespace", "")
    except Exception:  # noqa: BLE001 - an unreadable model is reported by check_model
        return ""


def model_identity(xml: str) -> Optional[tuple[str, str]]:
    """A model's ``(namespace, name)``, read from its ``definitions`` element, or
    ``None`` when it cannot be read. Either may be ``""`` when the attribute is absent.

    The engine finds the model to evaluate by these, never by the key a workflow or
    rule set stores the model under, so a caller that has a key sends these instead."""
    try:
        root = _parse(xml)
    except Exception:  # noqa: BLE001 - an unreadable model is reported by check_model
        return None
    return root.get("namespace", ""), root.get("name", "")


class ModelNotIdentified(ValueError):
    """The model under a key cannot be told to the engine. ``code`` is the guard's
    finding code (``NO_MODEL_NAME`` or ``DUPLICATE_MODEL_NAME``)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def engine_identity(models: Mapping[str, str], key: str) -> tuple[str, str]:
    """The ``(namespace, name)`` to send the engine for the model stored under ``key``.

    The engine finds a model by the namespace and name on its ``definitions`` element,
    which the key need not equal. A key that names no model, or a model that cannot be
    read, gives ``("", key)``, so the engine refuses it by that key. Raises
    ``ModelNotIdentified`` for a model with no definitions name, and for one whose
    namespace and name another key's model shares."""
    xml = models.get(key) if key else None
    identity = model_identity(xml) if isinstance(xml, str) else None
    if identity is None:
        return "", key
    if not identity[1].strip():
        raise ModelNotIdentified(
            "NO_MODEL_NAME", f"the model {key!r} has no definitions name"
        )
    # Every other key with the same identity, so the message names them all.
    others = sorted(
        other
        for other, text in models.items()
        if other != key and isinstance(text, str) and model_identity(text) == identity
    )
    if others:
        raise ModelNotIdentified(
            "DUPLICATE_MODEL_NAME",
            f"the model {key!r} has the same namespace and definitions name as "
            f"{', '.join(repr(o) for o in others)}",
        )
    return identity


def check_model(
    name: str, xml: str, revision_namespaces: frozenset[str]
) -> list[Finding]:
    """Every finding for one model, given the namespaces of every model in its revision."""
    from defusedxml import DefusedXmlException

    if not xml:
        return [Finding(name, "EMPTY_MODEL", "the model has no content")]
    if len(xml) > MAX_MODEL_CHARS:
        return [
            Finding(
                name,
                "MODEL_TOO_LARGE",
                f"the model is over {MAX_MODEL_CHARS} characters",
            )
        ]
    try:
        root = _parse(xml)
    except DefusedXmlException as error:
        return [Finding(name, "DTD_REFUSED", str(error) or type(error).__name__)]
    except Exception as error:  # noqa: BLE001 - any parse failure is a finding
        return [Finding(name, "NOT_XML", str(error))]
    if _local(root.tag) != "definitions" or _namespace(root.tag) not in DMN_NAMESPACES:
        return [Finding(name, "NOT_DMN", f"root element is {root.tag}")]

    findings: list[Finding] = []
    if not root.get("name", "").strip():
        # The engine finds a model by this name, so one without it cannot be evaluated.
        findings.append(
            Finding(
                name,
                "NO_MODEL_NAME",
                "the definitions element has no name, and the engine finds a model "
                "by that name",
            )
        )
    skipped = {
        id(inner)
        for element in root.iter()
        if _local(element.tag) in _NOT_EVALUATED
        for inner in element.iter()
    }
    for element in root.iter():
        local = _local(element.tag)
        if id(element) in skipped:
            continue
        language = element.get("expressionLanguage")
        if language is not None and not _FEEL_LANGUAGE.match(language):
            findings.append(
                Finding(
                    name,
                    "NON_FEEL_LANGUAGE",
                    f'{local} has expressionLanguage="{language[:200]}"; only FEEL is evaluated',
                )
            )
        # Every evaluated text is FEEL: literal expressions, decision table entries,
        # contexts, allowed values. Checking all of them, not one element name, leaves
        # no FEEL-bearing element the scan does not read.
        for part in (element.text, element.tail):
            if part and part.strip():
                findings.extend(_feel_findings(name, part))
        if local == "text" and len(element):
            # KIE reads a text element's whole content; markup inside it would split
            # one FEEL expression into parts no single scan sees whole.
            findings.append(
                Finding(name, "UNREADABLE_FEEL", "a FEEL text element holds markup")
            )
        if local in ("functionDefinition", "encapsulatedLogic"):
            kind = element.get("kind", "")
            if kind not in _FEEL_KINDS:
                findings.append(
                    Finding(
                        name,
                        "NON_FEEL_FUNCTION",
                        f'{local} has kind="{kind}"; only FEEL is evaluated',
                    )
                )
        elif local == "import":
            import_type = element.get("importType", "")
            namespace = element.get("namespace", "")
            if import_type not in DMN_NAMESPACES:
                findings.append(
                    Finding(
                        name,
                        "FOREIGN_IMPORT",
                        f'import of type "{import_type}" (only DMN models of the same revision)',
                    )
                )
            elif namespace not in revision_namespaces:
                findings.append(
                    Finding(
                        name,
                        "FOREIGN_IMPORT",
                        f'import of namespace "{namespace}", which no model in this revision declares',
                    )
                )
    return findings


def check_models(models: Mapping[str, str]) -> list[Finding]:
    """Every finding across one revision's models."""
    namespaces = frozenset(model_namespace(xml) for xml in models.values()) - {""}
    findings: list[Finding] = []
    for name, xml in models.items():
        findings.extend(check_model(name, xml, namespaces))
    # The engine is addressed by a model's namespace and definitions name, not by its
    # key, so two keys whose models share both would address one model.
    for name, other in duplicate_identities(models).items():
        findings.append(
            Finding(
                name,
                "DUPLICATE_MODEL_NAME",
                f"the model has the same namespace and definitions name as {other!r}",
            )
        )
    return findings


def duplicate_identities(models: Mapping[str, str]) -> dict[str, str]:
    """Each key whose model shares its ``(namespace, name)`` with an earlier key's
    model, mapped to that earlier key. Unreadable and nameless models are left out:
    ``check_model`` reports those."""
    first: dict[tuple[str, str], str] = {}
    duplicates: dict[str, str] = {}
    for key, xml in models.items():
        identity = model_identity(xml) if isinstance(xml, str) else None
        if identity is None or not identity[1].strip():
            continue
        if identity in first:
            duplicates[key] = first[identity]
        else:
            first[identity] = key
    return duplicates


def decision_names(xml: str) -> list[str]:
    """The names of a model's decisions, in document order; empty when it cannot be read."""
    try:
        root = _parse(xml)
    except Exception:  # noqa: BLE001 - check_model reports why
        return []
    return [
        element.get("name", "")
        for element in root.iter()
        if _local(element.tag) == "decision" and element.get("name")
    ]


def _href_id(href: str) -> tuple[str, str]:
    """``(namespace, id)`` of a requirement's ``href``: ``#id`` in the same model, or
    ``<namespace>#id`` in an imported one."""
    namespace, _, element_id = href.partition("#")
    return namespace, element_id


def _type_ref(element) -> str:
    for child in element:
        if _local(child.tag) == "variable":
            return child.get("typeRef", "")
    return ""


def describe_models(models: Mapping[str, str]) -> dict[str, dict]:
    """What a decision step can bind to in each model, read from the XML and never
    evaluated: every decision with its output type and the input data it needs.

    ``inputs`` are the input data a decision requires directly or through the decisions
    it requires, in first-use order: the names a decision step's ``inputs`` object is
    keyed by. An input or decision of an imported model (``<namespace>#id``) is looked
    up among ``models`` by namespace, and an input found there carries ``model``, the
    name of the model that declares it. ``typeRef`` is the decision's variable type, or
    its decision table's output type when the table has one output; ``outputs`` lists a
    table's outputs when it has several. A model that is over the size bound or cannot
    be read is described with no decisions; ``check_models`` reports why."""
    parsed: dict[str, object] = {}
    for name, xml in models.items():
        if not isinstance(xml, str) or not xml or len(xml) > MAX_MODEL_CHARS:
            continue
        try:
            parsed[name] = _parse(xml)
        except Exception:  # noqa: BLE001 - check_model reports why
            continue
    by_namespace = {
        root.get("namespace", ""): name  # type: ignore[attr-defined]
        for name, root in parsed.items()
    }
    elements: dict[tuple[str, str], tuple[str, object]] = {}
    for name, root in parsed.items():
        for element in root.iter():  # type: ignore[attr-defined]
            if _local(element.tag) in ("decision", "inputData") and element.get("id"):
                elements[(name, element.get("id"))] = (name, element)

    def needs(model: str, decision, seen: set) -> list[dict]:
        out: list[dict] = []
        for requirement in decision.iter():
            local = _local(requirement.tag)
            if local not in ("requiredInput", "requiredDecision"):
                continue
            namespace, element_id = _href_id(requirement.get("href", ""))
            owner = by_namespace.get(namespace, "") if namespace else model
            found = elements.get((owner, element_id))
            if found is None or (owner, element_id) in seen:
                continue
            seen.add((owner, element_id))
            target = found[1]
            if local == "requiredInput":
                entry = {
                    "name": target.get("name", ""),  # type: ignore[attr-defined]
                    "typeRef": _type_ref(target),
                }
                if owner != model:
                    entry["model"] = owner
                out.append(entry)
            else:
                out.extend(needs(owner, target, seen))
        return out

    described: dict[str, dict] = {}
    for name in models:
        root = parsed.get(name)
        decisions = []
        for element in root.iter() if root is not None else ():  # type: ignore[attr-defined]
            if _local(element.tag) != "decision" or not element.get("name"):
                continue
            outputs = [
                {"name": o.get("name", ""), "typeRef": o.get("typeRef", "")}
                for table in element
                if _local(table.tag) == "decisionTable"
                for o in table
                if _local(o.tag) == "output"
            ]
            type_ref = _type_ref(element) or (
                outputs[0]["typeRef"] if len(outputs) == 1 else ""
            )
            entry = {
                "name": element.get("name"),
                "typeRef": type_ref,
                "inputs": needs(name, element, {(name, element.get("id", ""))}),
            }
            if len(outputs) > 1:
                entry["outputs"] = outputs
            decisions.append(entry)
        described[name] = {"decisions": decisions}
    return described
