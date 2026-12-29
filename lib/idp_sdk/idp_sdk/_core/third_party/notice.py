# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Render the inventory as ``THIRD-PARTY-NOTICES.txt`` and ``third-party-inventory.json``.

:func:`build` combines the image inventory (:mod:`.images`) and the web UI
inventory (:mod:`.webui`) into one :class:`Notice`, assigning each component an
identifier (``C0001``) and each distinct licence text an identifier (``T0001``).
:meth:`Notice.text` and :meth:`Notice.json` are deterministic: the same artifacts
give the same bytes, so a re-publish with nothing changed uploads nothing.

What the text holds, in order: the elections the project makes for components
that offer a choice of licence; where the source code of each component whose
licence asks for it is published (the release's source bundle, through its
``source/index.json``, matched by :mod:`.source_index`); how the images' operating
system packages are described; every component with its licence as declared and
where it is; the blockers; every distinct licence and notice file the components
carry, in full; and anything the generator could not read.

A **blocker** is a listed component whose licence is not declared or not
recognised, that carries no licence text in the artifact, or whose licence asks
for its source when the source bundle has no archive for it. Blockers are never
left out of the notice: each is listed in section 4 and again in section 5, and
:attr:`Notice.blockers` gives them to the publisher, which reports them and, with
``IDP_THIRD_PARTY_NOTICE_STRICT=1``, refuses to publish.
"""

from __future__ import annotations

import dataclasses
import json
import re
from dataclasses import dataclass, field
from typing import Any, Iterable

from . import licences, source_index
from .images import Component, DistributionCheck
from .source_index import SourceEntry

PRODUCT = "GenAI Intelligent Document Processing Accelerator"
NOTICE_FILE = "THIRD-PARTY-NOTICES.txt"
INVENTORY_FILE = "third-party-inventory.json"
#: The notice's name inside the web UI bundle (``/third-party-notices.txt``).
UI_NOTICE_FILE = "third-party-notices.txt"
INVENTORY_SCHEMA = 1
WIDTH = 78

KIND_LABELS = {
    "python": "Python distributions",
    "npm": "npm packages in the web UI bundle",
    "maven": "Java libraries",
    "java": "Java archives without Maven metadata",
    "native-library": "Native libraries bundled inside Python wheels",
    "binary": "Executables and release archives",
    "runtime": "Language runtimes",
    "licence-directory": "Software documented under /licenses/ in an image",
    "other": "Other licence files found in the images",
    "go-module": "Go modules linked into programs",
    "data": "Data files (documents, images, fonts, datasets, models)",
    "identified": "Components identified by the release's source bundle",
    "rpm": "rpm packages",
    "deb": "Debian packages",
}
KIND_ORDER = list(KIND_LABELS)

#: Licences whose standard text carries no copyright line of the project that uses
#: it, so a component that declares one and ships no licence file is given a copy of
#: the standard text found elsewhere in the release (``pattern over the declared
#: string``, ``name the text is identified as``). An MIT or BSD text is not on this
#: list: its copyright line is the component's own and cannot be borrowed.
STANDARD_TEXT_LICENCES: tuple[tuple[str, str], ...] = (
    (r"APACHE[^;|]*2\.0", "Apache-2.0"),
    (r"(?:\bMPL|MOZILLA PUBLIC LICENSE)[^;|]*2\.0", "MPL-2.0"),
    (r"(?:\bEPL|ECLIPSE PUBLIC LICENSE)[^;|]*2\.0", "EPL-2.0"),
)
#: Families whose components need no licence text (a public-domain dedication).
NO_TEXT_NEEDED = frozenset({"Public domain"})


@dataclass
class Entry:
    """A component as the notice presents it."""

    id: str
    component: Component
    families: list[str]
    election: dict[str, str] | None
    source_required: bool
    text_ids: list[str]
    sources: list[SourceEntry] = field(default_factory=list)

    @property
    def images(self) -> list[str]:
        return sorted(self.component.listed_images)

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
        if self.source_required and not self.sources:
            reasons.append("source required, not in the source bundle")
        return reasons


@dataclass
class Notice:
    version: str
    images_total: int
    images_sha256: str
    web_ui_bundle: str
    entries: list[Entry]
    texts: list[tuple[str, str, str]]  # (id, sha256, text)
    checks: list[DistributionCheck]
    unread: list[str]
    first_party: list[str]
    referred: list[Component] = field(default_factory=list)
    all_images: list[str] = field(default_factory=list)
    product: str = PRODUCT
    first_party_licence: str = "the MIT No Attribution licence (MIT-0), in the LICENSE file of the source repository"
    #: Whether a source bundle index was read, and its entries no component matched.
    source_index_read: bool = False
    unmatched_sources: list[SourceEntry] = field(default_factory=list)

    @property
    def blockers(self) -> list[Entry]:
        return [e for e in self.entries if e.blockers]

    # ------------------------------------------------------------------ text

    def text(self) -> str:
        out: list[str] = []
        add = out.append
        add("THIRD-PARTY SOFTWARE NOTICES")
        add("")
        add(f"{self.product}, release {self.version}")
        add("")
        add(
            _wrap(
                "This file lists the third-party software that the container images "
                "and the web UI of this release contain, with the licence each "
                "component declares and the full text of every licence and notice file "
                "each one carries. The same file is published beside the release's "
                "images and with its web UI. It is generated by the publisher from the "
                "built artifacts themselves, not maintained by hand:"
            )
        )
        add("")
        add(f"  Container images: {self.images_total} images, images.json SHA-256")
        add(f"    {self.images_sha256 or 'not available'}")
        add(f"  Web UI build: {self.web_ui_bundle or 'not part of this notice'}")
        add("")
        add(
            _wrap(
                f"The project's own code is licensed under {self.first_party_licence} "
                "and is not listed."
                + (
                    " Its own Python packages in the images are: "
                    + ", ".join(self.first_party)
                    + "."
                    if self.first_party
                    else ""
                )
            )
        )
        add("")
        add(
            _wrap(
                "Each component's licence is printed exactly as the component declares "
                "it in its metadata. Where a component declares nothing and carries a "
                "licence file, the licence is named from that file and marked as such. "
                "NOT DECLARED means that no licence metadata and no recognisable "
                "licence file was found in the artifact."
            )
        )
        add("")
        add("Contents")
        for number, title in enumerate(self._sections(), 1):
            add(f"  {number}. {title}")
        add("")
        self._elections(add)
        self._source(add)
        self._distribution(add)
        self._components(add)
        self._blockers(add)
        self._texts(add)
        if self.unread:
            _heading(add, 7, "Items the generator could not read")
            for item in self.unread:
                add(_wrap(f"- {item}", indent="  "))
            add("")
        return "\n".join(out).rstrip() + "\n"

    def _sections(self) -> list[str]:
        titles = [
            "Licence elections",
            "Source code",
            "Operating system packages",
            "Components",
            "Blockers: components with a missing licence, licence text or source",
            "Licence texts",
        ]
        if self.unread:
            titles.append("Items the generator could not read")
        return titles

    def _elections(self, add) -> None:
        _heading(add, 1, "Licence elections")
        applied = [
            e for e in self.entries if e.election and e.election["applied"] == "yes"
        ]
        refused = [
            e for e in self.entries if e.election and e.election["applied"] != "yes"
        ]
        choice = [
            e
            for e in self.entries
            if not e.election and licences.offers_choice(e.component.declared)
        ]
        if not (applied or refused or choice):
            add("  No component in this file offers a choice of licence.")
        for entry in applied:
            add(
                _wrap(
                    f"- [{entry.id}] {_title(entry.component)}: declared as "
                    f"{entry.component.declared!r}. The project elects "
                    f"{entry.election['elected']} and redistributes the component under that "
                    "licence only.",
                    indent="  ",
                    subsequent="    ",
                )
            )
        for entry in refused:
            add(
                _wrap(
                    f"- [{entry.id}] {_title(entry.component)}: the project's election of "
                    f"{entry.election['elected']} was not applied, because the declared licence "
                    f"{entry.component.declared!r} no longer offers it. The component is "
                    "treated as if no election had been made.",
                    indent="  ",
                    subsequent="    ",
                )
            )
        if choice:
            add("")
            add(
                _wrap(
                    "These components offer a choice of licence and the project makes no "
                    "election for them; each is listed with every licence it offers, and "
                    "its source is published where any of them asks for it:",
                    indent="  ",
                )
            )
            for entry in choice:
                add(
                    _wrap(
                        f"- [{entry.id}] {_title(entry.component)}: {entry.component.declared}",
                        indent="    ",
                        subsequent="      ",
                    )
                )
        add("")

    def _source(self, add) -> None:
        _heading(add, 2, "Source code")
        required = [e for e in self.entries if e.source_required]
        add(
            _wrap(
                "The licences of the components below ask for their source code to be "
                "made available. This release publishes that source beside this file, "
                f"under {source_index.SOURCE_SUBPREFIX}/ of the same release prefix; "
                f"{source_index.SOURCE_SUBPREFIX}/{source_index.INDEX_NAME} lists every "
                "archive there with its SHA-256 and the upstream it was fetched from. "
                "Each entry gives the archive for that component. The source of "
                "operating system packages referred to their distribution is described "
                "in section 3.",
                indent="  ",
            )
        )
        add("")
        if not self.source_index_read:
            add(
                _wrap(
                    "No source bundle index was found for this release when this file "
                    "was generated, so no component below has an archive.",
                    indent="  ",
                )
            )
            add("")
        if not required:
            add("  No component in this file has a licence that asks for its source.")
        for entry in required:
            where = (
                "; ".join(source_index.describe(s) for s in entry.sources)
                if entry.sources
                else "NOT IN THE SOURCE BUNDLE"
            )
            add(
                _wrap(
                    f"- [{entry.id}] {_title(entry.component)}: {where}",
                    indent="    ",
                    subsequent="      ",
                )
            )
        if self.unmatched_sources:
            add("")
            add(
                _wrap(
                    "The source bundle also holds these archives, for components "
                    "this file does not name in the same way:",
                    indent="  ",
                )
            )
            for found in self.unmatched_sources:
                add(
                    _wrap(
                        f"- {found.name} {found.version} ({found.licence}): "
                        f"{source_index.describe(found)}",
                        indent="    ",
                        subsequent="      ",
                    )
                )
        add("")

    def _distribution(self, add) -> None:
        _heading(add, 3, "Operating system packages")
        passed = [c for c in self.checks if c.referable]
        failed = [c for c in self.checks if not c.passed]
        listed = [c for c in self.checks if c.passed and not c.referable]
        if not self.checks:
            add("  No image in this release contains operating system packages.")
        by_distribution: dict[str, list[DistributionCheck]] = {}
        for check in passed:
            by_distribution.setdefault(check.distribution, []).append(check)
        for distribution, checks in sorted(by_distribution.items()):
            managers = sorted({c.manager for c in checks})
            # A check's manager can be "rpm and dpkg"; test the joined text, never
            # list membership.
            joined = " and ".join(managers)
            signers = sorted({s for c in checks for s in c.signers})
            add(
                _wrap(
                    f"{distribution}: {_plural(len(checks), 'image')} "
                    f"({_image_list([c.image for c in checks], self.all_images)}) "
                    f"{'contains' if len(checks) == 1 else 'contain'} "
                    f"operating system packages from {distribution}, managed by "
                    f"{joined}.",
                    indent="  ",
                )
            )
            add("")
            evidence = (
                "every rpm package's header carries a vendor signature"
                + (f" made with key ID {', '.join(signers)}" if signers else "")
                + " (the key ID is read from the signature; this generator does not "
                "verify the signature cryptographically)"
                if "rpm" in joined
                else "the image's apt sources accept only the Debian archive, signed with "
                "the Debian archive keyring"
            )
            add(
                _wrap(
                    "When this file was generated, each of these images was checked: "
                    f"{evidence}; every file whose digest the package manager recorded still "
                    "has that digest (configuration files excepted, as the package manager's "
                    "own verification does); each package's licence and copyright files are "
                    "in the image; and the package manager is in the image. These packages "
                    "are unmodified distribution packages, so they are not listed one by one "
                    "here. The package manager inside the image lists them, each package's "
                    "licence and copyright information is in the image under "
                    + (
                        "/usr/share/licenses and /usr/share/doc"
                        if "rpm" in joined
                        else "/usr/share/doc/<package>/copyright"
                    )
                    + ", and the corresponding source code is available "
                    f"from {distribution}'s own source packages ("
                    + (
                        "dnf download --source <package> for rpm packages"
                        if "rpm" in joined
                        else ""
                    )
                    + ("; " if "rpm" in joined and "dpkg" in joined else "")
                    + (
                        "apt-get source <package> for Debian packages"
                        if "dpkg" in joined
                        else ""
                    )
                    + "). The machine-readable inventory published beside this file lists "
                    "every package with its version and declared licence.",
                    indent="  ",
                )
            )
            add("")
        by_listed: dict[str, list[DistributionCheck]] = {}
        for check in listed:
            by_listed.setdefault(check.distribution, []).append(check)
        for distribution, checks in sorted(by_listed.items()):
            add(
                _wrap(
                    f"{distribution}: {_plural(len(checks), 'image')} "
                    f"({_image_list([c.image for c in checks], self.all_images)}) "
                    f"{'contains' if len(checks) == 1 else 'contain'} operating system "
                    f"packages from {distribution}. They are unmodified distribution "
                    "packages, checked as above, but only Amazon Linux packages are "
                    "referred to their distribution here: these are listed in full in "
                    "section 4, each with its source in the release's source bundle "
                    "(section 2).",
                    indent="  ",
                )
            )
            add("")
        for check in failed:
            add(
                _wrap(
                    f"{check.image} ({check.distribution}): its operating system packages are "
                    "listed in full in section 4, with their source in section 2, "
                    "because this check did not pass:",
                    indent="  ",
                )
            )
            for reason in check.reasons:
                add(_wrap(f"- {reason}", indent="    ", subsequent="      "))
            add("")

    def _components(self, add) -> None:
        _heading(add, 4, "Components")
        grouped: dict[str, list[Entry]] = {}
        for entry in self.entries:
            grouped.setdefault(entry.component.kind, []).append(entry)
        for kind in sorted(
            grouped, key=lambda k: KIND_ORDER.index(k) if k in KIND_ORDER else 99
        ):
            add(f"  {KIND_LABELS.get(kind, kind)}")
            add("  " + "-" * len(KIND_LABELS.get(kind, kind)))
            add("")
            for entry in grouped[kind]:
                self._entry(add, entry)
        if not self.entries:
            add("  None.")
            add("")

    def _entry(self, add, entry: Entry) -> None:
        component = entry.component
        add(_wrap(f"[{entry.id}] {_title(component)}", indent="  "))
        add(
            _wrap(
                f"Licence: {_licence_line(component)}",
                indent="      ",
                subsequent="        ",
            )
        )
        if entry.election and entry.election["applied"] == "yes":
            add(
                _wrap(
                    f"Elected: {entry.election['elected']} (section 1)", indent="      "
                )
            )
        where = []
        if component.listed_images:
            where.append(_image_list(entry.images, self.all_images, count=True))
        if component.web_ui:
            where.append("the web UI bundle")
        add(_wrap(f"In: {'; '.join(where)}", indent="      ", subsequent="        "))
        if entry.text_ids:
            add(
                _wrap(
                    f"Licence text: {', '.join(entry.text_ids)}",
                    indent="      ",
                    subsequent="        ",
                )
            )
        else:
            add("      Licence text: none found in the artifact")
        if component.homepage:
            add(
                _wrap(
                    f"Home page: {component.homepage}",
                    indent="      ",
                    subsequent="        ",
                )
            )
        if entry.source_required:
            where = (
                "; ".join(source_index.describe(s) for s in entry.sources)
                if entry.sources
                else "required by the licence; NOT IN THE SOURCE BUNDLE"
            )
            add(_wrap(f"Source: {where}", indent="      ", subsequent="        "))
        add(
            _wrap(
                f"Found at: {component.evidence}",
                indent="      ",
                subsequent="        ",
            )
        )
        for note in component.notes:
            add(_wrap(f"Note: {note}", indent="      ", subsequent="        "))
        add("")

    def _blockers(self, add) -> None:
        _heading(
            add,
            5,
            "Blockers: components with a missing licence, licence text or source",
        )
        blockers = self.blockers
        if not blockers:
            add("  None.")
        else:
            add(
                _wrap(
                    "For each of these components something a notice needs could not be "
                    "found: the licence is not declared, or names no licence this "
                    "generator recognises, or the component could not be identified; or "
                    "the artifact carries no licence text for it; or its licence asks "
                    "for its source and the source bundle has no archive for it. Each is "
                    "also listed in section 4.",
                    indent="  ",
                )
            )
            add("")
            for entry in blockers:
                add(
                    _wrap(
                        f"- [{entry.id}] {_title(entry.component)}: "
                        f"{'; '.join(entry.blockers)}. Licence: "
                        f"{_licence_line(entry.component)}",
                        indent="  ",
                        subsequent="    ",
                    )
                )
        add("")

    def _texts(self, add) -> None:
        _heading(add, 6, "Licence texts")
        add(
            _wrap(
                "Every distinct licence, copyright and notice file the listed components "
                "carry (NOTICE files included), reproduced in full; a text is printed "
                "once when several components carry exactly the same bytes, and the "
                "components that carry it are named above it.",
                indent="  ",
            )
        )
        add("")
        users: dict[str, list[str]] = {}
        for entry in self.entries:
            for text_id in entry.text_ids:
                users.setdefault(text_id, []).append(entry.id)
        for text_id, _digest, text in self.texts:
            add("=" * WIDTH)
            add(_wrap(f"{text_id}, carried by {', '.join(users.get(text_id, []))}"))
            add("=" * WIDTH)
            add(text.rstrip())
            add("")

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
                "sourceIndexRead": self.source_index_read,
            },
            "firstPartyPackages": self.first_party,
            "distributionChecks": [
                {
                    "image": c.image,
                    "distribution": c.distribution,
                    "packageManager": c.manager,
                    "packages": c.packages,
                    "filesChecked": c.files_checked,
                    "signingKeyIds": c.signers,
                    "passed": c.passed,
                    "reasons": c.reasons,
                }
                for c in self.checks
            ],
            "components": [_component_json(e.component, e) for e in self.entries]
            + [_component_json(c, None) for c in self.referred],
            "licenceTexts": [{"id": i, "sha256": d} for i, d, _ in self.texts],
            "blockers": [
                {
                    "id": e.id,
                    "name": e.component.name,
                    "version": e.component.version,
                    "reasons": e.blockers,
                }
                for e in self.blockers
            ],
            "sourceArchivesMatchingNoComponent": [
                source_index.as_json(s) for s in self.unmatched_sources
            ],
            "unread": self.unread,
        }
        return json.dumps(document, indent=1, sort_keys=True) + "\n"


def _component_json(component: Component, entry: Entry | None) -> dict[str, Any]:
    families = licences.families(component.declared)
    return {
        "id": entry.id if entry else None,
        "kind": component.kind,
        "name": component.name,
        "version": component.version,
        "licenceDeclared": component.declared,
        "licenceFrom": component.declared_from,
        "licenceFamilies": entry.families if entry else families,
        "election": entry.election if entry else None,
        "sourceRequired": entry.source_required if entry else False,
        "source": [source_index.as_json(s) for s in entry.sources] if entry else [],
        "blockers": entry.blockers if entry else [],
        "images": sorted(component.images),
        "imagesReferredToDistribution": sorted(component.referred_images),
        "distribution": component.distribution,
        "webUi": component.web_ui,
        "licenceTexts": entry.text_ids if entry else [],
        "evidence": component.evidence,
        "homepage": component.homepage,
        "notes": component.notes,
    }


def _plural(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")


def _heading(add, number: int, title: str) -> None:
    add("-" * WIDTH)
    add(f"{number}. {title}")
    add("-" * WIDTH)
    add("")


def _title(component: Component) -> str:
    return f"{component.name} {component.version}".strip()


def _licence_line(component: Component) -> str:
    if not component.declared:
        return "NOT DECLARED (no licence metadata and no recognisable licence file in the artifact)"
    if component.declared_from == "text":
        return f"{component.declared} (named from the licence file the component carries; nothing is declared in metadata)"
    if component.declared_from == "source-index":
        return f"{component.declared} (as the release's source bundle index records it; nothing is declared in metadata)"
    return component.declared


def _image_list(images: list[str], all_images: list[str], count: bool = False) -> str:
    """``images`` named, or as the complement when that is shorter."""
    images = sorted(images)
    total = len(all_images)
    prefix = f"{len(images)} of {total} images: " if count else ""
    if total and len(images) == total:
        return f"all {total} images"
    if total and len(images) > total // 2:
        present = set(images)
        missing = [image for image in all_images if image not in present]
        return f"{prefix}all except {', '.join(missing)}"
    return prefix + ", ".join(images)


def _wrap(text: str, indent: str = "", subsequent: str | None = None) -> str:
    import textwrap

    return textwrap.fill(
        text,
        width=WIDTH,
        initial_indent=indent,
        subsequent_indent=subsequent if subsequent is not None else indent,
        break_long_words=False,
        break_on_hyphens=False,
    )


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
    sources: list[SourceEntry] | None = None,
    product: str = PRODUCT,
    first_party_licence: str | None = None,
) -> Notice:
    """The notice for these components (see the module docstring)."""
    all_images = sorted(set(images))
    listed: list[Component] = []
    referred: list[Component] = []
    for original in sorted(components, key=_sort_key):
        # A copy, because building fills in what the notice adds (a standard
        # licence text, a licence the source index records) without touching the
        # inventory it was given.
        component = dataclasses.replace(
            original, texts=set(original.texts), notes=list(original.notes)
        )
        if component.images and not component.listed_images and not component.web_ui:
            referred.append(component)
        else:
            listed.append(component)
    entries: list[Entry] = []
    text_ids: dict[str, str] = {}
    ordered_texts: list[tuple[str, str, str]] = []
    standard = _standard_texts(texts)
    found_sources, unmatched_first = source_index.pointers(listed, list(sources or []))
    unmatched = unmatched_first
    # An index entry no component matches is a component the bundle identified that
    # this file would otherwise not name: listed, with the licence the index records.
    extra = [
        Component(
            "identified",
            entry.name,
            entry.version,
            entry.licence,
            declared_from="source-index",
            evidence="the release's source bundle index; found at "
            + ", ".join(f"/{p}" for p in entry.found_at[:5]),
            images=set(entry.images),
            notes=[
                "identified by the release's source bundle, not by package metadata"
            ],
        )
        for entry in unmatched_first
        if not entry.archives
    ]
    if extra:
        listed = sorted(listed + extra, key=_sort_key)
        found_sources, unmatched = source_index.pointers(listed, list(sources or []))
    for number, component in enumerate(listed, 1):
        matched = found_sources.get(id(component), [])
        if not component.declared:
            # Only a value that names a licence: an index may hold a pointer instead
            # ("see debian/copyright in the source package").
            licensed = [
                m
                for m in matched
                if m.licence
                and not set(licences.families(m.licence))
                & {licences.NOT_DECLARED, licences.UNRECOGNISED}
            ]
            if licensed:
                component.declared = licensed[0].licence
                component.declared_from = "source-index"
        matched = [m for m in matched if m.archives]
        if not component.texts:
            for pattern, name in STANDARD_TEXT_LICENCES:
                if standard.get(name) and re.search(
                    pattern, component.declared.upper()
                ):
                    component.texts.add(standard[name])
                    note = (
                        f"carries no licence file of its own; the standard {name} text "
                        "is reproduced"
                    )
                    if note not in component.notes:
                        component.notes.append(note)
                    break
        found = licences.families(component.declared)
        election = licences.election_for(component.kind, component.name)
        election_record = None
        effective = found
        if election:
            applied = licences.election_applies(election, component.declared)
            election_record = {
                "elected": election.elected,
                "applied": "yes" if applied else "no",
                "reason": election.reason,
            }
            if applied:
                effective = licences.families(election.elected)
        ids = []
        for digest in sorted(component.texts, key=lambda d: (texts.get(d, ""), d)):
            if digest not in texts:
                continue
            if digest not in text_ids:
                text_ids[digest] = f"T{len(text_ids) + 1:04d}"
                ordered_texts.append((text_ids[digest], digest, texts[digest]))
            ids.append(text_ids[digest])
        entry = Entry(
            id=f"C{number:04d}",
            component=component,
            families=found,
            election=election_record,
            source_required=licences.needs_source(effective) or bool(matched),
            text_ids=ids,
            sources=matched,
        )
        entries.append(entry)
    return Notice(
        version=version,
        images_total=len(all_images),
        images_sha256=images_sha256,
        web_ui_bundle=web_ui_bundle,
        entries=entries,
        texts=ordered_texts,
        checks=sorted(checks, key=lambda c: c.image),
        unread=sorted(set(unread)),
        first_party=sorted(set(first_party)),
        referred=referred,
        all_images=all_images,
        source_index_read=sources is not None,
        unmatched_sources=unmatched,
        product=product,
        **({"first_party_licence": first_party_licence} if first_party_licence else {}),
    )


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


_TITLES = {
    "Apache-2.0": "APACHE LICENSE",
    "MPL-2.0": "MOZILLA PUBLIC LICENSE",
    "EPL-2.0": "ECLIPSE PUBLIC LICENSE",
}


def _sort_key(component: Component) -> tuple[int, str, str, str]:
    kind = KIND_ORDER.index(component.kind) if component.kind in KIND_ORDER else 99
    return (kind, component.name.lower(), component.version, component.declared)
