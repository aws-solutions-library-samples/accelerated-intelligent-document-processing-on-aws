# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Render the inventory as ``THIRD-PARTY-LICENSES.txt`` and ``third-party-inventory.json``.

The text is the attribution format Live Meeting Assistant uses, so the two projects'
notices read the same way (``src/ui/scripts/third-party-notices.mjs`` writes the web
UI's in it too): a header line naming what the file covers, then one entry per
component, separated by a line of 16 dashes::

    ** <name>; version <version> -- <address>
    <each copyright statement of its licence and notice files, or
     "No copyright statement was found for this project.">
    License: <the licence, the elected one for a choice>
    <notes: the election, where the source is published, where it was found>

    <the full text of each of its licence and notice files>

Operating system packages that are unmodified distribution packages get one entry
per distribution rather than one per package. The text is deterministic: the same
artifacts give the same bytes.

A component whose licence is not declared or not recognised, or that carries no
licence text, is a **blocker**: it is still listed, and :attr:`Notice.blockers`
gives it to the publisher, which reports it and, in strict mode, refuses to publish.
An AGPL component or a JavaScript package manager in an image is **refused**
(:attr:`Notice.refused`): the publisher refuses to publish whatever the mode.
"""

from __future__ import annotations

import dataclasses
import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from . import layers, licences
from .images import DEBIAN_SLIM_PATHS, Component, DistributionCheck

PRODUCT = "GenAI IDP Accelerator"
#: The accelerator's own address, for the first entry of the main publish's notices.
#: An extension's notices name the extension's own address, or none.
ACCELERATOR_ADDRESS = (
    "https://github.com/aws-solutions-library-samples/"
    "accelerated-intelligent-document-processing-on-aws"
)
#: The release's copy, beside its images, and the name in each image and UI bundle.
NOTICE_FILE = "THIRD-PARTY-LICENSES.txt"
INVENTORY_FILE = "third-party-inventory.json"
#: Where each image carries its own notice, the place LMA's images carry theirs.
IMAGE_NOTICE_PATH = layers.OWN_NOTICE
#: What each image carries about the sources the release publishes (written by the
#: image build, beside the notice).
IMAGE_SOURCES_PATH = "/usr/share/doc/idp/SOURCES.txt"
SOURCES_MANIFEST = "sources/SOURCES-MANIFEST.json"
INVENTORY_SCHEMA = 2
SEPARATOR = "-" * 16
NO_COPYRIGHT = "No copyright statement was found for this project."
NO_TEXT = "No licence text was found in the artifact."

#: The key of :attr:`Notice.sources_lists` that holds the web UI bundle's list of
#: the sources the release publishes for it (it has no image to carry one).
WEB_UI_SOURCES = "(web UI)"
#: A library a wheel bundles is named ``libavcodec.so.63.1.102 (in the
#: opencv_python wheel)``; a ``SOURCES.txt`` names it by its file stem.
_BUNDLED_LIBRARY = re.compile(r"^(lib[^.\s]+)\.so\b.* \(in the [^ ]+ wheel\)$")


def _source_needle(component: Component) -> "re.Pattern[str]":
    """How a ``SOURCES.txt`` names ``component``: Corretto for the Java runtime, a
    bundled library by its file stem, anything else by its name and version."""
    if component.kind == "runtime" and component.name.startswith("Java runtime"):
        return re.compile(r"\bCorretto\b", re.I)
    library = _BUNDLED_LIBRARY.match(component.name)
    if library:
        return re.compile(rf"\b{re.escape(library.group(1))}\b", re.I)
    if component.version:
        return re.compile(
            rf"(?<![\w.-]){re.escape(component.name)} {re.escape(component.version)}(?![\w.-])",
            re.I,
        )
    return re.compile(rf"(?<![\w.-]){re.escape(component.name)}(?![\w.-])", re.I)


KIND_ORDER = [
    "python",
    "npm",
    "maven",
    "java",
    "native-library",
    "copied-package",
    "binary",
    "go-module",
    "runtime",
    "licence-directory",
    "data",
    "other",
    "rpm",
    "deb",
]

#: Licences whose standard text carries no copyright line of the project that uses
#: it, so a component that declares one and ships no licence file is given a copy of
#: the standard text found elsewhere in the release (``pattern over the declared
#: string``, ``name the text is identified as``). An MIT or BSD text is not on this
#: list: its copyright line is the component's own and cannot be borrowed.
STANDARD_TEXT_LICENCES: tuple[tuple[str, str], ...] = (
    (r"\bLGPL[V-]?\s*2\.1|LESSER GENERAL PUBLIC LICENSE[^;|]*2\.1", "LGPL-2.1"),
    (r"\bLGPL[V-]?\s*3|LESSER GENERAL PUBLIC LICENSE[^;|]*\b3", "LGPL-3.0"),
    (r"(?<![AL])\bGPL[V-]?\s*3|(?<!LESSER )GENERAL PUBLIC LICENSE[^;|]*\b3", "GPL-3.0"),
    (r"(?<![AL])\bGPL[V-]?\s*2|(?<!LESSER )GENERAL PUBLIC LICENSE[^;|]*\b2", "GPL-2.0"),
    (r"APACHE[^;|]*2\.0", "Apache-2.0"),
    (r"(?:\bMPL|MOZILLA PUBLIC LICENSE)[^;|]*2\.0", "MPL-2.0"),
    (r"(?:\bEPL|ECLIPSE PUBLIC LICENSE)[^;|]*2\.0", "EPL-2.0"),
)
_TITLES = {
    "GPL-2.0": "GNU GENERAL PUBLIC LICENSE",
    "GPL-3.0": "GNU GENERAL PUBLIC LICENSE",
    "LGPL-2.1": "GNU LESSER GENERAL PUBLIC LICENSE",
    "LGPL-3.0": "GNU LESSER GENERAL PUBLIC LICENSE",
    "Apache-2.0": "APACHE LICENSE",
    "MPL-2.0": "MOZILLA PUBLIC LICENSE",
    "EPL-2.0": "ECLIPSE PUBLIC LICENSE",
}
#: Families whose components need no licence text (a public-domain dedication).
NO_TEXT_NEEDED = frozenset({"Public domain"})

#: A line that states a copyright (LMA's rule, ``third-party-notices.mjs``).
_STATEMENT = (
    re.compile(r"\bcopyright\s*(?:\(c\)|©)", re.I),
    re.compile(r"(?:\bcopyright\b|\(c\)|©)\s*(?:\(c\)\s*)?(?:\d{4})", re.I),
    re.compile(r"^Copyright\s+[A-Z0-9]"),
)
_LICENCE_CLAUSE = re.compile(
    r"copyright (?:notice|owner|holder|license|licence|and license|statement|law|"
    r"protection|interest|claim|rights)|\[yyyy\]|\{yyyy\}|<year>|name of copyright owner|"
    r"copyright \(c\) [<[{]",
    re.I,
)


def copyright_lines(texts: Iterable[str]) -> list[str]:
    """The copyright statements in licence and notice texts, each once, in order."""
    seen: set[str] = set()
    lines: list[str] = []
    for text in texts:
        for raw in text.splitlines():
            line = re.sub(r"^[\s#*/>-]+", "", raw).strip()
            if len(line) > 200 or _LICENCE_CLAUSE.search(line):
                continue
            if not any(rule.search(line) for rule in _STATEMENT):
                continue
            if line not in seen:
                seen.add(line)
                lines.append(line)
    return lines


@dataclass
class Entry:
    """A component as the notice presents it."""

    id: str
    component: Component
    families: list[str]
    election: dict[str, str] | None
    text_ids: list[str]

    @property
    def licence(self) -> str:
        if self.election and self.election["applied"] == "yes":
            return self.election["elected"]
        return self.component.declared

    @property
    def undetermined(self) -> bool:
        return bool(
            set(self.families) & {licences.NOT_DECLARED, licences.UNRECOGNISED}
        ) or ("not identified" in self.component.notes and not self.component.declared)

    @property
    def blockers(self) -> list[str]:
        """Why this component is a blocker; empty when it is not one."""
        reasons = []
        if self.undetermined:
            reasons.append("licence not determined")
        if not self.text_ids and not set(self.families) <= NO_TEXT_NEEDED:
            reasons.append("no licence text in the artifact")
        return reasons


@dataclass
class Notice:
    version: str
    images_total: int
    images_sha256: str
    web_ui_bundle: str
    entries: list[Entry]
    texts: dict[str, str]
    checks: list[DistributionCheck]
    unread: list[str]
    first_party: list[str]
    #: Paths of licence files byte-identical to the project's declared licence file.
    first_party_licence_files: list[str] = field(default_factory=list)
    #: Each claim: ``{"image", "path", "sha256", "declaredFile"}``.
    first_party_licence_claims: list[dict[str, str]] = field(default_factory=list)
    referred: list[Component] = field(default_factory=list)
    all_images: list[str] = field(default_factory=list)
    product: str = PRODUCT
    first_party_licence: str = "the MIT No Attribution licence (MIT-0), in the LICENSE file of the source repository"
    #: Where the first-party code is published; "" names no address.
    first_party_address: str = ""
    #: The image this notice is the notice of, for the copy inside an image.
    image_key: str = ""
    #: What an image may not hold, whatever the mode: ``[(image, what)]``.
    package_managers: list[tuple[str, str]] = field(default_factory=list)
    #: Each image's ``/usr/share/doc/idp/SOURCES.txt``: what the image says the
    #: release publishes the source of. Nothing is claimed for an image without one.
    sources_lists: dict[str, str] = field(default_factory=dict)

    def source_published(self, component: Component) -> bool:
        """Whether the release publishes ``component``'s source, as the list that
        backs the claim says: the ``SOURCES.txt`` of an image holding it, or the web
        UI's list (:data:`WEB_UI_SOURCES`) for a component of the bundle.

        Only for a component in the class whose source a release publishes
        (``licences.source_published_class``); nothing is claimed for an image or a
        bundle without a list.
        """
        if not licences.source_published_class(component.kind, component.declared):
            return False
        needle = _source_needle(component)
        lists = [self.sources_lists.get(image, "") for image in component.images]
        if component.web_ui:
            lists.append(self.sources_lists.get(WEB_UI_SOURCES, ""))
        return any(needle.search(text) for text in lists)

    @property
    def blockers(self) -> list[Entry]:
        return [e for e in self.entries if e.blockers]

    @property
    def refused(self) -> list[str]:
        """What no publish may ship: an AGPL component, a JavaScript package manager."""
        found = [
            f"{e.component.name} {e.component.version} is under {e.licence} (AGPL)"
            for e in self.entries
            if "AGPL" in licences.families(e.licence)
        ]
        # An operating system package referred to its distribution is in no entry,
        # and is refused all the same.
        found += [
            f"{c.name} {c.version} is under {c.declared} (AGPL)"
            for c in self.referred
            if "AGPL" in licences.families(c.declared)
        ]
        found += [f"{image}: {what}" for image, what in self.package_managers]
        return found

    @property
    def header(self) -> str:
        if self.image_key:
            covers = f"The {self.product} container image {self.image_key}"
        elif self.version:
            covers = f"The {self.product} release {self.version}"
        else:
            covers = f"The {self.product}"
        return f"{covers} includes the following third-party software/licensing:"

    # ------------------------------------------------------------------ text

    def text(self) -> str:
        blocks = [self._first_party()]
        blocks += [self._distribution(c) for c in self.checks if c.referable]
        blocks += [self._entry(e) for e in self.entries]
        return f"{self.header}\n\n" + f"\n\n{SEPARATOR}\n\n".join(blocks) + "\n"

    def _first_party(self) -> str:
        own = ", ".join(self.first_party)
        lines = [
            f"** {self.product}; version {self.version or 'as published'} -- "
            f"{self.first_party_address or 'no address recorded'}",
            f"The project's own code is licensed under {self.first_party_licence}, and is "
            "not listed below."
            + (
                f" Its own Python packages in this file's artifacts are: {own}."
                if own
                else ""
            )
            + (
                (
                    " Its licence file, byte-identical to the one in its source "
                    "repository, is at "
                    if len(self.first_party_licence_files) == 1
                    else " Copies of its licence file, byte-identical to the one in its "
                    "source repository, are at "
                )
                + ", ".join(self.first_party_licence_files)
                + " in this file's artifacts."
                if self.first_party_licence_files
                else ""
            ),
            "This file is generated by the publisher from the built artifacts themselves, "
            "not maintained by hand. Each licence below is the one the component declares "
            "in its metadata, or, where it declares none, the one its licence file states.",
        ]
        if not self.image_key and self.images_sha256:
            lines.append(
                f"It covers {self.images_total} container images (images.json SHA-256 "
                f"{self.images_sha256})"
                + (
                    f" and the web UI build {self.web_ui_bundle}"
                    if self.web_ui_bundle
                    else ""
                )
                + "."
            )
        return "\n".join(lines)

    def _distribution(self, check: DistributionCheck) -> str:
        manager = check.manager
        where = (
            "/usr/share/licenses and /usr/share/doc"
            if "rpm" in manager
            else "/usr/share/doc/<package>/copyright"
        )
        command = (
            "dnf download --source <package>"
            if "rpm" in manager
            else "apt-get source <package>"
        )
        images = "This image" if self.image_key else f"The image {check.image}"
        signed = (
            "each package's header carries a vendor signature (key ID "
            + ", ".join(check.signers or ["not recorded"])
            + "; read, not verified cryptographically)"
            if "rpm" in manager
            else "the image's apt sources accept only the Debian archive, signed with the "
            "Debian archive keyring"
        )
        return "\n".join(
            [
                f"** {check.distribution} packages; version as installed -- the image's "
                f"{manager} database",
                "Copyright: as each package's own copyright file states.",
                "License: as each package states, in the image's package database",
                f"{images} holds {check.packages} {check.distribution} packages, installed "
                f"by {manager}. When this file was generated, {signed}, {_compared(check)}, "
                "each package's licence and copyright files were in the image, and the "
                f"package manager was in the image. {_exceptions(check)} They are unmodified "
                "distribution packages: their "
                f"licence and copyright texts are in the image under {where}, and the source "
                f"of each is its distribution's source package at the installed version "
                f"({command}).",
            ]
        )

    def _entry(self, entry: Entry) -> str:
        component = entry.component
        texts = [self.texts[t] for t in entry.text_ids if t in self.texts]
        lines = [
            f"** {component.name}; version {component.version or 'not recorded'} -- "
            f"{_address(component)}"
        ]
        lines += copyright_lines(texts) or [NO_COPYRIGHT]
        lines.append(f"License: {_licence_line(entry)}")
        if entry.election and entry.election["applied"] == "yes":
            lines.append(entry.election["reason"])
        elif entry.election:
            lines.append(
                f"The election of {entry.election['elected']} was not applied: the declared "
                f"licence {component.declared!r} no longer offers it."
            )
        if self.source_published(component):
            lines.append(
                f"Its complete source is published with each release, as {IMAGE_SOURCES_PATH} "
                f"in the image describes ({SOURCES_MANIFEST} beside the release's images "
                "lists every file)."
                if component.images
                else "Its complete source is published with each release "
                f"({SOURCES_MANIFEST} beside the release's images lists every file)."
            )
        if not self.image_key and component.images:
            lines.append(
                f"In: {_image_list(sorted(component.listed_images), self.all_images)}"
            )
        if not self.image_key and component.web_ui:
            lines.append("In: the web UI bundle")
        lines.append(f"Found at: {component.evidence}")
        lines += [f"Note: {note}" for note in component.notes]
        lines.append("")
        lines.append("\n\n".join(t.rstrip() for t in texts) if texts else NO_TEXT)
        return "\n".join(lines)

    # ------------------------------------------------------------------ json

    def json(self) -> str:
        document: dict[str, Any] = {
            "schemaVersion": INVENTORY_SCHEMA,
            "product": self.product,
            "version": self.version,
            "generatedFrom": {
                "images": {
                    "count": self.images_total,
                    "imagesJsonSha256": self.images_sha256,
                },
                "webUiBundle": self.web_ui_bundle,
            },
            "firstPartyPackages": self.first_party,
            # Licence files claimed as the project's own: where each is, its
            # SHA-256, and the declared file whose bytes it matches exactly.
            "firstPartyLicenceFiles": self.first_party_licence_claims,
            "distributionChecks": [
                {
                    "image": c.image,
                    "distribution": c.distribution,
                    "packageManager": c.manager,
                    "packages": c.packages,
                    "filesChecked": c.files_checked,
                    "signingKeyIds": c.signers,
                    "passed": c.passed,
                    "referredToDistribution": c.referable,
                    "reasons": c.reasons,
                }
                for c in self.checks
            ],
            "components": [_component_json(e.component, e) for e in self.entries]
            + [_component_json(c, None) for c in self.referred],
            "blockers": [
                {
                    "id": e.id,
                    "name": e.component.name,
                    "version": e.component.version,
                    "reasons": e.blockers,
                }
                for e in self.blockers
            ],
            "refused": self.refused,
            "unread": self.unread,
        }
        return json.dumps(document, indent=1, sort_keys=True) + "\n"


def _component_json(component: Component, entry: Entry | None) -> dict[str, Any]:
    return {
        "id": entry.id if entry else None,
        "kind": component.kind,
        "name": component.name,
        "version": component.version,
        "licenceDeclared": component.declared,
        "licenceFrom": component.declared_from,
        "licenceFamilies": entry.families
        if entry
        else licences.families(component.declared),
        "election": entry.election if entry else None,
        "images": sorted(component.images),
        "imagesReferredToDistribution": sorted(component.referred_images),
        "distribution": component.distribution,
        "webUi": component.web_ui,
        "licenceTexts": entry.text_ids if entry else [],
        "evidence": component.evidence,
        "homepage": component.homepage,
        "notes": component.notes,
        "blockers": entry.blockers if entry else [],
    }


def _compared(check: DistributionCheck) -> str:
    """What the distribution check compared."""
    return (
        f"each of the {check.files_checked} files the package manager recorded a digest "
        "for and verifies was in the image with that digest"
    )


def _exceptions(check: DistributionCheck) -> str:
    """Every exception the distribution check makes, as one sentence."""
    roots = ", ".join(f"/{root.rstrip('/')}" for root in layers.UNHASHED_ROOTS)
    left_out = "configuration files" + (
        ", ghost files and files whose verify flags omit the digest"
        if "rpm" in check.manager
        else ""
    )
    text = (
        f"As the package manager's own verification does, the check leaves out "
        f"{left_out}; it does not compare files under {roots}, which hold the image's "
        "own code and language runtimes"
    )
    if "dpkg" in check.manager:
        slim = ", ".join(f"/{path.rstrip('/')}" for path in DEBIAN_SLIM_PATHS)
        text += f", nor files under {slim}, which a slim Debian image tells dpkg not to unpack"
    return text + "."


def _address(component: Component) -> str:
    if component.homepage:
        return component.homepage
    name, version = component.name, component.version
    if component.kind == "python":
        return f"https://pypi.org/project/{name}/{version}/"
    if component.kind == "npm":
        return f"https://www.npmjs.com/package/{name}/v/{version}"
    if component.kind == "maven" and ":" in name:
        group, artifact = name.split(":", 1)
        return f"https://central.sonatype.com/artifact/{group}/{artifact}/{version}"
    if component.kind == "go-module":
        return f"https://pkg.go.dev/{name}@{version}"
    return "no address recorded"


def _python_licence(declared: str) -> str:
    """The licence a Python distribution's metadata states, without the field names.

    ``images.dist_declared`` keeps every field verbatim (``License-Expression: MIT |
    Classifier: OSI Approved :: MIT License``), which the inventory records; the
    notice shows the most specific one, as the attribution format has it.
    """
    fields: dict[str, str] = {}
    for part in declared.split(" | "):
        name, _, value = part.partition(": ")
        if name in ("License-Expression", "License", "Classifier") and value:
            fields.setdefault(name, value)
    if not fields:
        return declared
    if "License-Expression" in fields:
        return fields["License-Expression"]
    if "License" in fields:
        return fields["License"]
    return fields["Classifier"].replace("OSI Approved :: ", "")


def _licence_line(entry: Entry) -> str:
    component = entry.component
    licence = entry.licence
    if component.kind == "python" and licence == component.declared:
        licence = _python_licence(licence)
    if not licence:
        return "NOT DECLARED (no licence metadata and no recognisable licence file in the artifact)"
    if component.declared_from == "text" and not (
        entry.election and entry.election["applied"] == "yes"
    ):
        return f"{licence} (named from the licence file the component carries; nothing is declared in metadata)"
    return licence


def _image_list(images: list[str], all_images: list[str]) -> str:
    total = len(all_images)
    if total and len(images) == total:
        return f"all {total} images"
    if total and len(images) > total // 2:
        present = set(images)
        missing = [image for image in all_images if image not in present]
        return f"{len(images)} of {total} images: all except {', '.join(missing)}"
    return f"{len(images)} of {total} images: " + ", ".join(images)


def _standard_texts(texts: dict[str, str]) -> dict[str, str]:
    """``{licence: digest}`` of a plain copy of each standard licence text present.

    A plain copy is one that opens with the licence's own title; among several,
    the one with the smallest digest is taken, so the choice is deterministic.
    """
    found: dict[str, str] = {}
    for digest in sorted(texts):
        text = texts[digest]
        name = licences.identify_text(text)
        head = re.sub(r"\s+", " ", text[:200]).strip().upper()
        if name and name not in found and head.startswith(_TITLES.get(name, "\0")):
            found[name] = digest
    return found


def build(
    *,
    version: str,
    components: Iterable[Component],
    texts: dict[str, str],
    checks: Iterable[DistributionCheck] = (),
    images: Iterable[str] = (),
    images_sha256: str = "",
    web_ui_bundle: str = "",
    unread: Iterable[str] = (),
    first_party: Iterable[str] = (),
    first_party_licence_files: Iterable[str] = (),
    first_party_licence_claims: Iterable[dict[str, str]] = (),
    product: str = PRODUCT,
    first_party_licence: str | None = None,
    first_party_address: str = "",
    image_key: str = "",
    package_managers: Iterable[tuple[str, str]] = (),
    sources_lists: dict[str, str] | None = None,
) -> Notice:
    """The notice for these components (see the module docstring)."""
    all_images = sorted(set(images))
    listed: list[Component] = []
    referred: list[Component] = []
    for original in sorted(components, key=_sort_key):
        # A copy, because building fills in what the notice adds (a standard licence
        # text) without touching the inventory it was given.
        component = dataclasses.replace(
            original, texts=set(original.texts), notes=list(original.notes)
        )
        if component.images and not component.listed_images and not component.web_ui:
            referred.append(component)
        else:
            listed.append(component)
    standard = _standard_texts(texts)
    entries: list[Entry] = []
    for number, component in enumerate(listed, 1):
        if not component.texts:
            for pattern, name in STANDARD_TEXT_LICENCES:
                if standard.get(name) and re.search(
                    pattern, component.declared.upper()
                ):
                    component.texts.add(standard[name])
                    component.notes.append(
                        f"carries no licence file of its own; the standard {name} text is reproduced"
                    )
                    break
        found = licences.families(component.declared)
        election = licences.election_for(component.kind, component.name)
        election_record = None
        if election:
            applied = licences.election_applies(election, component.declared)
            election_record = {
                "elected": election.elected,
                "applied": "yes" if applied else "no",
                "reason": election.reason,
            }
        ids = sorted(
            (d for d in component.texts if d in texts), key=lambda d: (texts[d], d)
        )
        entries.append(
            Entry(
                id=f"C{number:04d}",
                component=component,
                families=found,
                election=election_record,
                text_ids=ids,
            )
        )
    return Notice(
        version=version,
        images_total=len(all_images),
        images_sha256=images_sha256,
        web_ui_bundle=web_ui_bundle,
        entries=entries,
        texts=dict(texts),
        checks=sorted(checks, key=lambda c: c.image),
        unread=sorted(set(unread)),
        first_party=sorted(set(first_party)),
        first_party_licence_files=sorted(set(first_party_licence_files)),
        first_party_licence_claims=sorted(
            (dict(c) for c in first_party_licence_claims),
            key=lambda c: (c.get("image", ""), c.get("path", "")),
        ),
        referred=referred,
        all_images=all_images,
        product=product,
        image_key=image_key,
        first_party_address=first_party_address,
        package_managers=sorted(set(package_managers)),
        sources_lists=dict(sources_lists or {}),
        **({"first_party_licence": first_party_licence} if first_party_licence else {}),
    )


def _sort_key(component: Component) -> tuple[int, str, str, str]:
    kind = KIND_ORDER.index(component.kind) if component.kind in KIND_ORDER else 99
    return (kind, component.name.lower(), component.version, component.declared)
