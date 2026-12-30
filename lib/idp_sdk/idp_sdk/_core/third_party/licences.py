# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""How a declared licence is classified for the notice.

The notice prints every licence exactly as the component declares it. This
module adds three things on top, none of which replaces the declared string:

* :func:`families` sorts a declared string into licence families by keyword, so
  the notice can say which components need their source published. A string that
  names no known family is ``unrecognised``, and an empty one is ``not declared``;
  both make the component a blocker, listed in the notice's own section, never
  dropped.
* :data:`ELECTIONS` records the licence this project elects for a component that
  offers a choice. An election is applied only while the declared string still
  offers the elected licence; otherwise the notice says the election was not
  applied and treats the component as if no choice had been made.
* :func:`identify_text` names a licence from its text, for a component that ships
  a licence file but declares nothing in metadata (a release archive's
  ``LICENSE.txt``, a ``/licenses/`` directory). The notice labels such a result
  as identified from the text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

NOT_DECLARED = "not declared"
UNRECOGNISED = "unrecognised"

#: ``(pattern over the upper-cased string, family)``, first match per family.
FAMILY_RULES: tuple[tuple[str, str], ...] = (
    (r"\bAGPL|AFFERO", "AGPL"),
    (r"\bLGPL|LESSER GENERAL|LIBRARY GENERAL", "LGPL"),
    (r"(?<![AL])\bGPL|(?<!LESSER )(?<!LIBRARY )GENERAL PUBLIC LICEN", "GPL"),
    (r"\bMPL|MOZILLA PUBLIC", "MPL"),
    (r"ECLIPSE DISTRIBUTION|\bEDL\b", "EDL"),
    (r"\bEPL|ECLIPSE PUBLIC", "EPL"),
    (r"\bCDDL|COMMON DEVELOPMENT AND DISTRIBUTION", "CDDL"),
    (r"\bEUPL|EUROPEAN UNION PUBLIC", "EUPL"),
    (r"\bSSPL|SERVER SIDE PUBLIC", "SSPL"),
    (r"\bBUSL|BUSINESS SOURCE", "BUSL"),
    (r"APACHE|\bASL\b", "Apache"),
    (r"\bMIT\b|\bEXPAT\b|\bX11\b|MIT-|MITNFA", "MIT"),
    (r"\bBSD|0BSD", "BSD"),
    (r"\bISC\b", "ISC"),
    (r"\bPSF|PYTHON SOFTWARE FOUNDATION|PYTHON-2\.0", "PSF"),
    (r"\bZLIB\b|\bZPL\b|ZOPE PUBLIC", "Zlib/ZPL"),
    (r"\bOFL\b|OPEN FONT", "OFL"),
    (r"\bUNLICENSE\b|\bCC0|PUBLIC DOMAIN|PUBLIC-DOMAIN", "Public domain"),
    (r"\bCC-BY|CREATIVE COMMONS", "Creative Commons"),
    (r"\bHPND\b|HISTORICAL PERMISSION", "HPND"),
    (r"ARTISTIC", "Artistic"),
    (r"\bBSL-1\.0|BOOST SOFTWARE", "BSL-1.0"),
    (
        r"\bIJG\b|LIBPNG|\bCURL\b|OPENSSL|SSLEAY|UNICODE|NCSA|BZIP2|INDIANA|"
        r"\bW3C\b|\bWTFPL\b|BITSTREAM|DEJAVU|\bFTL\b|FREETYPE|\bSGI\b|\bTCL\b|"
        r"\bOLDAP|\bGFDL|FREE DOCUMENTATION|\bMIT-0\b|PIL\b|\bFSF|\bLIBTIFF\b|"
        r"LICENSEREF-AGG",
        "Other",
    ),
)


#: Values that state that no licence is granted (npm's ``UNLICENSED``), which are
#: treated as no licence at all, so the component is a blocker.
NO_LICENCE_GRANTED = re.compile(
    r"^\s*(?:SEE LICENSE IN\s+\S+\s*)?UNLICENSED\s*$|^\s*NONE\s*$"
)


def families(declared: str) -> list[str]:
    """The families a declared licence string names, in rule order."""
    text = (declared or "").upper()
    if not text.strip() or NO_LICENCE_GRANTED.match(text):
        return [NOT_DECLARED]
    found = [family for pattern, family in FAMILY_RULES if re.search(pattern, text)]
    return list(dict.fromkeys(found)) or [UNRECOGNISED]


#: The families whose licences ask the distributor to make source available.
SOURCE_FAMILIES = frozenset({"AGPL", "GPL", "LGPL", "MPL", "EPL", "CDDL", "EUPL"})


def needs_source(found: list[str]) -> bool:
    """Whether a component with these families needs its source published.

    A component whose licence is not determined is a blocker of its own (see
    ``notice.Entry.blockers``) rather than assumed either way here.
    """
    return bool(set(found) & SOURCE_FAMILIES)


#: The component kinds a distribution's package manager installed: their source is
#: the distribution's own source package, so a release publishes none for them.
DISTRIBUTION_KINDS = frozenset({"rpm", "deb"})


def source_published_class(kind: str, declared: str) -> bool:
    """Whether a release publishes the source of a component of ``kind`` declaring
    ``declared``, whatever licence it elects.

    Two classes: a language runtime that no package manager installed (CPython,
    the Java runtime), whatever its licence; and any other component no
    distribution package manager installed whose declared licence names a family
    that asks for source (:data:`SOURCE_FAMILIES`), counted before an election, so
    a dual licence such as ``MPL-2.0 OR Apache-2.0`` is in the class. They are the
    same two classes Live Meeting Assistant publishes the source of.
    """
    if kind in DISTRIBUTION_KINDS:
        return False
    return kind == "runtime" or needs_source(families(declared))


@dataclass(frozen=True)
class Election:
    #: Component kinds, separated by ``|``.
    kind: str
    #: The component's name, or ``re:<pattern>`` matched against the whole name.
    name: str
    elected: str
    #: A pattern the declared string must match for the election to apply.
    offered: str
    reason: str


#: The project's elections for components that offer a choice of licence.
ELECTIONS: tuple[Election, ...] = (
    Election(
        "npm",
        "dompurify",
        "Apache-2.0",
        r"\bApache-2\.0\b",
        "DOMPurify is offered under the Mozilla Public License 2.0 or the Apache License "
        "2.0; the GenAI IDP Accelerator uses it under the Apache License 2.0.",
    ),
    Election(
        "npm",
        "jszip",
        "MIT",
        r"\bMIT\b",
        "JSZip is offered under the MIT License or the GNU General Public License 3.0 or "
        "later; the GenAI IDP Accelerator uses it under the MIT License.",
    ),
    Election(
        "native-library|python",
        r"re:(?i)(?:lib)?freetype.*",
        "FTL",
        r"\bFTL\b|FREETYPE PROJECT",
        "FreeType is offered under the FreeType License or the GNU General Public License "
        "2.0 or later; the GenAI IDP Accelerator uses it under the FreeType License.",
    ),
    Election(
        "native-library|python",
        r"re:(?i)(?:lib)?zstd.*",
        "BSD-3-Clause",
        r"\bBSD",
        "zstd is offered under the BSD 3-Clause License or the GNU General Public License "
        "2.0; the GenAI IDP Accelerator uses it under the BSD 3-Clause License.",
    ),
    Election(
        "maven",
        "com.github.javaparser:javaparser-core",
        "Apache-2.0",
        r"APACHE",
        "JavaParser is offered under the GNU Lesser General Public License 3.0 or the "
        "Apache License 2.0; the GenAI IDP Accelerator uses it under the Apache License 2.0.",
    ),
)


def election_for(kind: str, name: str) -> Election | None:
    for election in ELECTIONS:
        if kind not in election.kind.split("|"):
            continue
        if election.name.startswith("re:"):
            if re.fullmatch(election.name[3:], name):
                return election
        elif election.name == name:
            return election
    return None


def election_applies(election: Election, declared: str) -> bool:
    return bool(re.search(election.offered, declared or "", re.IGNORECASE))


#: ``(pattern, name)`` matched against a licence's title (its first 600 characters).
#: The earliest match wins, because a licence's body can name another licence (the
#: GPL-2.0 preamble mentions the Library GPL).
TITLE_RULES: tuple[tuple[str, str], ...] = (
    (r"BUSINESS SOURCE LICENSE", "BUSL-1.1"),
    (r"MOZILLA PUBLIC LICENSE,?\s+VERSION 2\.0", "MPL-2.0"),
    (r"MOZILLA PUBLIC LICENSE,?\s+VERSION 1\.1", "MPL-1.1"),
    (r"GNU AFFERO GENERAL PUBLIC LICENSE", "AGPL-3.0"),
    (r"GNU LESSER GENERAL PUBLIC LICENSE\s+VERSION 3", "LGPL-3.0"),
    (r"GNU LESSER GENERAL PUBLIC LICENSE\s+VERSION 2\.1", "LGPL-2.1"),
    (r"GNU LIBRARY GENERAL PUBLIC LICENSE", "LGPL-2.0"),
    (r"GNU GENERAL PUBLIC LICENSE(?: \(GPL\))?,?\s+VERSION 3", "GPL-3.0"),
    (r"GNU GENERAL PUBLIC LICENSE(?: \(GPL\))?,?\s+VERSION 2", "GPL-2.0"),
    (r"ECLIPSE PUBLIC LICENSE\s*-?\s*V(ERSION)?\s*2\.0", "EPL-2.0"),
    (r"APACHE LICENSE,?\s+VERSION 2\.0", "Apache-2.0"),
    (r"SIL OPEN FONT LICENSE", "OFL-1.1"),
    (r"THE FREETYPE PROJECT LICENSE", "FTL"),
    (r"UNICODE LICENSE V3", "Unicode-3.0"),
    (r"UNICODE, INC\. LICENSE AGREEMENT", "Unicode-DFS-2016"),
    (r"\bICU LICENSE\b", "ICU"),
    (r"BSD ZERO CLAUSE LICENSE|\b0BSD\b", "0BSD"),
    (r"CREATIVE COMMONS ATTRIBUTION 4\.0 INTERNATIONAL", "CC-BY-4.0"),
    (r"PNG REFERENCE LIBRARY LICENSE VERSION 2", "libpng-2.0"),
    (r"ANTI-GRAIN GEOMETRY - VERSION 2\.3", "LicenseRef-AGG-2.3"),
    (r"\"OLD MIT\" LICENSE", "MIT-Modern-Variant"),
)
#: ``(pattern, name)`` matched against the first 4,000 characters when no title matched.
WORDING_RULES: tuple[tuple[str, str], ...] = (
    (r"PYTHON SOFTWARE FOUNDATION LICENSE VERSION 2", "PSF-2.0"),
    (r"INDEPENDENT JPEG GROUP", "IJG"),
    (r"SAM LEFFLER.*PERMISSION TO USE, COPY, MODIFY, DISTRIBUTE, AND SELL", "libtiff"),
    (r"ALTERED SOURCE VERSIONS MUST BE PLAINLY MARKED", "Zlib"),
    (r"PERMISSION IS HEREBY GRANTED, FREE OF CHARGE", "MIT"),
    (r"REDISTRIBUTION AND USE IN SOURCE AND BINARY FORMS", "BSD-style"),
    (r"PERMISSION TO USE, COPY, MODIFY, AND(/OR)? DISTRIBUTE", "ISC-style"),
    (r"APACHE LICENSE,? (?:VERSION )?2\.0", "Apache-2.0"),
)


#: A section of a licence file that licenses only build scripts generated by or for
#: Autoconf (``config.guess``, ``config.sub``, ``install-sh``), under the GPL with
#: the Autoconf exception: such a script is not in the built library.
_AUTOCONF_SECTION = re.compile(r"CONFIGURATION SCRIPT GENERATED BY AUTOCONF")
_SECTION_RULE = re.compile(r"\n-{4,}\n")


def _without_build_script_sections(text: str) -> str:
    """``text`` without the sections that license only Autoconf build scripts.

    ICU's licence file, which the pypdfium2 wheel ships for the ICU built into its
    library, ends with the GPL of ``config.guess`` and ``config.sub`` under the
    Autoconf exception; those scripts are not in any binary, and their GPL wording
    ("either version 3 ... or (at your option)") would otherwise read as ICU
    offering a choice of the GPL.
    """
    sections = _SECTION_RULE.split(text or "")
    kept = [
        s
        for s in sections
        if not _AUTOCONF_SECTION.search(re.sub(r"\s+", " ", s).upper())
    ]
    return "\n----\n".join(kept) if kept else (text or "")


def identify_all(text: str) -> str:
    """Every licence a section of text names by title, for a library that offers several.

    The names are joined with `` OR `` when the text offers a choice (``dual``,
    ``at your option``, ``choose``) and with `` AND `` otherwise; a text that names
    no title is named by :func:`identify_text`. Sections that license only Autoconf
    build scripts are left out first (:func:`_without_build_script_sections`).
    """
    text = _without_build_script_sections(text)
    flat = re.sub(r"\s+", " ", text or "").upper()
    found = []
    for pattern, name in TITLE_RULES:
        match = re.search(pattern, flat)
        if match and name not in [n for _, n in found]:
            found.append((match.start(), name))
    names = [name for _, name in sorted(found)]
    if len(names) <= 1 or not re.search(r"DUAL|AT YOUR OPTION|\bCHOOSE\b|EITHER", flat):
        # A text that names other licences without offering a choice is named by
        # its own title: ICU's notice quotes licences of tools it does not ship.
        return _with_exceptions(
            identify_text(text) or (names[0] if names else ""), flat
        )
    return _with_exceptions(" OR ".join(names), flat)


def _with_exceptions(name: str, flat: str) -> str:
    """``name`` with the exception the text grants added to its GPL or Apache-2.0."""
    if name == "Apache-2.0" and "LLVM EXCEPTIONS TO THE APACHE 2.0 LICENSE" in flat:
        return "Apache-2.0 WITH LLVM-exception"
    if (
        "GPL-3.0" in name
        and "GCC-exception" not in name
        and "GCC RUNTIME LIBRARY EXCEPTION" in flat
    ):
        return name.replace("GPL-3.0", "GPL-3.0-or-later WITH GCC-exception-3.1", 1)
    return name


def identify_text(text: str) -> str:
    """The licence a text is, by its wording, or ``""`` when it is not recognised.

    The title (the first 600 characters) is read first, and the licence whose
    title appears earliest in it wins, then the first 4,000
    characters for wording that identifies a licence without a title (MIT, BSD).
    The classpath exception is added to GPL-2.0 when the text carries it.
    """
    flat = re.sub(r"\s+", " ", text or "").upper()
    name = ""
    earliest = len(flat) + 1
    for pattern, candidate in TITLE_RULES:
        match = re.search(pattern, flat[:600])
        if match and match.start() < earliest:
            name, earliest = candidate, match.start()
    if not name:
        for pattern, candidate in WORDING_RULES:
            if re.search(pattern, flat[:4000]):
                name = candidate
                break
    if name == "GPL-2.0" and re.search(r'CLASSPATH"? EXCEPTION', flat):
        return "GPL-2.0 WITH Classpath-exception-2.0"
    return _with_exceptions(name, flat)
