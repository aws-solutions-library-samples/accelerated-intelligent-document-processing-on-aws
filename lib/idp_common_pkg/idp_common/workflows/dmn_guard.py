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
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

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
    return findings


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
