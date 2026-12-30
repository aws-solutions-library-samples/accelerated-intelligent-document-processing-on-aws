# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The checked-in spec of the sources a release ships, and the notices rendered from it.

``third-party-sources.json`` at the repository root lists:

* ``groups``: the images that carry the components, one group per pinned base
  image, so an image belongs to the group of the base it is built ``FROM``. The
  base is an entry of ``images/base-images.lock.json`` (``baseImage`` names it), or
  the digest a ``dockerfile`` recipe's ``image.json`` pins inline (``baseDigest``).
  ``extension`` names the extension (its ``featureId``) whose images alone a group
  holds: its sources are published in that extension's ``sources/``, and its
  ``SOURCES.txt`` says so. ``distribution`` (``amazonlinux``, the default, or
  ``debian``) is the base image's distribution, for the notice's paragraph about
  the packages its package manager installed. A group with ``webUi`` and no base
  is the release's web UI bundle, whose packages every release publishes;
* ``detectors``: how a component and its version are found in an image: a path
  pattern, a content pattern with a ``(?P<version>...)`` group (and a
  ``(?P<name>...)`` group when the detector has no ``name``), and optionally a
  ``version`` template built from the groups (``{version}.{build}``).
  ``contentRequired`` makes a file the path matches but the content does not a
  finding of its own, at a version no package lists, so a version string that
  moves fails the check instead of hiding the component (such a file is read
  whatever its size, so ``maxSize`` does not apply to it);
* ``notShipped``: components a detector finds whose licence asks for no source,
  each with the groups it is in and the reason. They are kept in their own file,
  ``images/third-party-sources-allowlist.json``, because each one turns the check off
  for a component, and that file is registered as a gate exemption
  (``scripts/tests/gate_exemptions.json``); an entry is one exact component name,
  and one that no image of its groups holds is stale and fails the check;
* ``packages``: every component, at one exact version, with its licence, the groups
  it is in, the file the release publishes (``<name>-<version>.<ext>``, its SHA-256
  and size) and the one upstream download it is. ``alsoDetectedAs`` lists other
  versions a detector reports for the same component (the JDK's ``/var/lang/release``
  names 21.0.13.1 for Corretto 21.0.13.1.2), ``archiveCheck`` a member of the
  downloaded archive that must hold a given text, and ``licenceFiles`` the licence
  texts every image of its groups that holds it must carry, each at its path in the
  image with its SHA-256 and, for one the image build adds itself, the checked-in
  ``copy`` it is made from. ``retiredAfter`` names the last release whose images
  hold a package a later release no longer ships: it covers that release's
  components (for ``idp-cli backfill-compliance``), and no current image's notice
  lists it or is required to hold it. ``covers`` names the components of the third-party
  inventory (``idp_sdk._core.third_party``) the package is the source of: each a
  ``kind``, a ``name`` (or ``re:<pattern>`` over the whole name) and a ``version``
  (the package's own when left out). A component in the class whose source a
  release publishes (``third_party.licences.source_published_class``) that no
  package covers for its image's group fails the check. A download's ``verify`` names what ``pin`` checks the
  file against upstream before it records its SHA-256: ``pypi`` (the SHA-256 PyPI
  publishes for that file of the project's release), ``npm`` (the integrity the
  npm registry publishes for that version), ``checksum`` (the checksum upstream
  publishes for the file, at a pinned address: Maven Central's ``.sha1`` or
  ``.sha256`` beside a sources jar, the ``.sha256`` download.qt.io serves) or
  ``openpgp`` (a detached signature made by the key
  with the pinned fingerprint).

The image build puts ``/usr/share/doc/idp/SOURCES.txt`` (:func:`render_notice`)
and the ``copy`` licence files into every image of a group (:func:`image_files`).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

SPEC_FILE = "third-party-sources.json"
#: The components the check skips, each with its reason (``notShipped``).
NOT_SHIPPED_FILE = "images/third-party-sources-allowlist.json"
SCHEMA_VERSION = 1
#: Where the release's sources are, relative to ``<prefix>/<version>/``.
SOURCES_DIR = "sources"
MANIFEST_NAME = "SOURCES-MANIFEST.json"
NOTICE_NAME = "SOURCES.txt"
#: Where an image carries the files the build adds (its path, without the ``/``).
NOTICES_ROOT = "usr/share/doc/idp"
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_FINGERPRINT = re.compile(r"^[0-9A-F]{40}$")
_FEATURE_ID = re.compile(r"^[a-z0-9][a-z0-9-]*$")
#: The algorithms a ``checksum`` verification may name, strongest first.
CHECKSUM_ALGORITHMS = ("sha512", "sha256", "sha1")
#: The distributions a group's base image may be, for its notice; the first is the
#: default.
DISTRIBUTIONS = ("amazonlinux", "debian")
_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


class SourcesError(Exception):
    """The spec is malformed, or a component's source is missing or differs."""


@dataclass(frozen=True)
class Download:
    """One upstream file: where it can be fetched (tried in order) and its SHA-256."""

    name: str
    urls: tuple
    sha256: str
    size: int
    #: What ``pin`` checks the file against upstream: ``{"pypi": {"project",
    #: "version"}}`` or ``{"openpgp": {"signatureUrl", "keyUrl", "fingerprint"}}``.
    verify: dict | None = None


@dataclass(frozen=True)
class LicenceFile:
    """A licence text an image that holds the package carries."""

    #: Its path in the image, without the leading ``/``.
    path: str
    sha256: str
    #: Where its bytes come from (the file in the source package).
    origin: str
    #: The checked-in file, relative to the repository, that the image build copies
    #: to ``path``; empty for a file the base image already has.
    copy: str = ""


@dataclass(frozen=True)
class Cover:
    """An inventory component a package is the source of."""

    kind: str
    name: str
    #: ``None``: the package's own version or one it is also detected as.
    version: str | None = None

    def matches(self, package: "Package", kind: str, name: str, version: str) -> bool:
        if kind != self.kind:
            return False
        if self.name.startswith("re:"):
            if not re.fullmatch(self.name[3:], name):
                return False
        elif name != self.name:
            return False
        if self.version is None:
            return package.detected_as(version)
        return version == self.version


@dataclass(frozen=True)
class Package:
    name: str
    version: str
    ecosystem: str
    licence: str
    groups: tuple
    ext: str
    sha256: str
    size: int
    download: Download
    also_detected_as: tuple = ()
    #: ``{"member": <path in the archive>, "text": <its content, stripped>}``, or
    #: ``"contains"``: a text the member holds.
    archive_check: dict | None = None
    where: dict = field(default_factory=dict)
    upstream: str = ""
    description: str = ""
    licence_files: tuple = ()
    covers: tuple = ()
    #: The last release whose images hold the package, for a component a later
    #: release no longer ships (``retiredAfter``): it still covers that release's
    #: components in a backfill, and is in no current notice.
    retired_after: str = ""

    @property
    def file_name(self) -> str:
        return file_name(self.name, self.version, self.ext)

    @property
    def key(self) -> tuple:
        return (self.name, self.version)

    def detected_as(self, version: str) -> bool:
        return version == self.version or version in self.also_detected_as


@dataclass(frozen=True)
class Detector:
    path: re.Pattern
    content: re.Pattern | None
    name: str
    max_size: int
    ecosystem: str
    version: str = "{version}"
    #: A file the path matches and the content does not is a finding too.
    content_required: bool = False


@dataclass
class Spec:
    groups: dict
    detectors: list
    not_shipped: list
    packages: list
    release_location: str
    text: str = ""

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()

    def package(self, name: str, version: str) -> Package | None:
        for package in self.packages:
            if package.name == name and package.detected_as(version):
                return package
        return None

    def covering(
        self, kind: str, name: str, version: str, group: str | None
    ) -> Package | None:
        """The package of ``group`` whose ``covers`` names this inventory component."""
        for package in self.packages:
            if group in package.groups and any(
                c.matches(package, kind, name, version) for c in package.covers
            ):
                return package
        return None

    @property
    def web_ui_group(self) -> str | None:
        """The group of the release's web UI bundle, if the spec has one."""
        for name, group in self.groups.items():
            if group.get("webUi"):
                return name
        return None

    def for_group(self, group: str, current: bool = False) -> list:
        """The packages of ``group``; with ``current``, only those today's images
        hold (not ``retiredAfter`` an earlier release)."""
        return [
            p
            for p in self.packages
            if group in p.groups and not (current and p.retired_after)
        ]

    def group_for_base(self, base_image: str | None) -> str | None:
        """The group of the images built ``FROM`` the lock entry ``base_image``."""
        for name, group in self.groups.items():
            if base_image is not None and group.get("baseImage") == base_image:
                return name
        return None

    def group_for_digest(self, digest: str | None) -> str | None:
        """The group of the images built ``FROM`` the inline-pinned base ``digest``."""
        for name, group in self.groups.items():
            if digest is not None and group.get("baseDigest") == digest:
                return name
        return None

    def extension_of(self, group: str | None) -> str:
        """The ``featureId`` of the extension whose images ``group`` is, or ''."""
        return str(self.groups.get(group, {}).get("extension", "")) if group else ""

    def skipped(self, ecosystem: str, name: str, group: str | None) -> str:
        """The reason the spec gives for not shipping the source of ``name`` in
        ``group``, or ''; an image in no group skips nothing."""
        for entry in self.not_shipped:
            if (
                entry["ecosystem"] == ecosystem
                and entry["name"] == name
                and group in entry["groups"]
            ):
                return entry["reason"]
        return ""


def file_name(name: str, version: str, ext: str) -> str:
    """``<name>-<version>.<ext>``, with characters that need quoting in a URL replaced."""
    base = _SAFE.sub("-", name.lstrip("@")).strip("-")
    version = re.sub(r"^\d+:", "", version)
    return f"{base}-{_SAFE.sub('_', version)}.{ext}"


def _need(entry: dict, key: str, where: str):
    if not isinstance(entry, dict) or key not in entry:
        raise SourcesError(f"{where}: missing {key!r}")
    return entry[key]


def _sha(value: object, where: str) -> str:
    sha = str(value)
    if not _SHA256.match(sha):
        raise SourcesError(f"{where}: sha256 {sha!r} is not a SHA-256")
    return sha


def _https(value: object) -> bool:
    return isinstance(value, str) and value.startswith("https://")


def _verify(entry: object, where: str) -> dict | None:
    """A download's ``verify``, checked; None when it has none."""
    if entry is None:
        return None
    where = f"{where} verify"
    if not isinstance(entry, dict) or len(entry) != 1:
        raise SourcesError(f"{where}: name one of pypi, npm, checksum or openpgp")
    ((kind, value),) = entry.items()
    if kind == "pypi":
        if not (
            isinstance(value, dict)
            and set(value) == {"project", "version"}
            and all(isinstance(v, str) and v for v in value.values())
        ):
            raise SourcesError(f"{where}: pypi needs a project and a version")
    elif kind == "npm":
        if not (
            isinstance(value, dict)
            and set(value) == {"package", "version"}
            and all(isinstance(v, str) and v for v in value.values())
        ):
            raise SourcesError(f"{where}: npm needs a package and a version")
    elif kind == "checksum":
        if not (
            isinstance(value, dict)
            and set(value) == {"url", "algorithm"}
            and _https(value["url"])
            and value["algorithm"] in CHECKSUM_ALGORITHMS
        ):
            raise SourcesError(
                f"{where}: checksum needs the https url of the file upstream publishes "
                f"it in and its algorithm ({', '.join(CHECKSUM_ALGORITHMS)})"
            )
    elif kind == "openpgp":
        if not (
            isinstance(value, dict)
            and set(value) == {"signatureUrl", "keyUrl", "fingerprint"}
            and _https(value["signatureUrl"])
            and _https(value["keyUrl"])
        ):
            raise SourcesError(
                f"{where}: openpgp needs an https signatureUrl and keyUrl, and the "
                "signing key's fingerprint"
            )
        if not _FINGERPRINT.match(str(value["fingerprint"])):
            raise SourcesError(
                f"{where}: the fingerprint must be 40 upper-case hexadecimal digits"
            )
    else:
        raise SourcesError(f"{where}: {kind!r} is not pypi, npm, checksum or openpgp")
    return {kind: dict(value)}


def _download(entry: dict, where: str) -> Download:
    sha = _sha(_need(entry, "sha256", where), where)
    urls = tuple(_need(entry, "urls", where))
    if not urls or not all(_https(u) for u in urls):
        raise SourcesError(f"{where}: urls must be one or more https:// addresses")
    return Download(
        str(_need(entry, "name", where)),
        urls,
        sha,
        int(_need(entry, "size", where)),
        _verify(entry.get("verify"), where),
    )


def _relative(value: str, what: str, where: str) -> str:
    if value.startswith("/") or ".." in Path(value).parts:
        raise SourcesError(
            f"{where}: {what} {value!r} must be a relative path without '..'"
        )
    return value


def _licence_file(entry: dict, where: str) -> LicenceFile:
    path = _relative(str(_need(entry, "path", where)), "path", where)
    copy = _relative(str(entry.get("copy", "")), "copy", where)
    if copy and not path.startswith(NOTICES_ROOT + "/"):
        raise SourcesError(
            f"{where}: a licence file the image build adds goes under /{NOTICES_ROOT}/"
        )
    sha = _sha(_need(entry, "sha256", where), where)
    return LicenceFile(path, sha, str(_need(entry, "from", where)), copy)


def _retired_after(value: object, where: str) -> str:
    if value is None:
        return ""
    if not re.fullmatch(r"\d+\.\d+\.\d+", str(value)):
        raise SourcesError(f"{where}: retiredAfter {value!r} is not a release version")
    return str(value)


def _cover(entry: dict, where: str) -> Cover:
    kind = str(_need(entry, "kind", where))
    name = str(_need(entry, "name", where))
    if name.startswith("re:"):
        try:
            re.compile(name[3:])
        except re.error as error:
            raise SourcesError(f"{where}: {error}") from None
    version = entry.get("version")
    if set(entry) - {"kind", "name", "version"}:
        raise SourcesError(f"{where}: a cover has only kind, name and version")
    return Cover(kind, name, None if version is None else str(version))


def _detector(entry: dict, where: str) -> Detector:
    try:
        path = re.compile(_need(entry, "path", where))
        content = (
            re.compile(entry["content"].encode()) if entry.get("content") else None
        )
    except re.error as error:
        raise SourcesError(f"{where}: {error}") from None
    pattern = content or path
    template = str(entry.get("version", "{version}"))
    try:
        template.format(**{g: "" for g in pattern.groupindex})
    except (KeyError, IndexError, ValueError):
        raise SourcesError(
            f"{where}: the version template {template!r} names a group the "
            "pattern does not have"
        ) from None
    if "version" not in pattern.groupindex:
        raise SourcesError(
            f"{where}: the path or content pattern needs a (?P<version>...) group"
        )
    if not entry.get("name") and "name" not in pattern.groupindex:
        raise SourcesError(f"{where}: needs a name, or a (?P<name>...) group")
    required = entry.get("contentRequired", False)
    if not isinstance(required, bool):
        raise SourcesError(f"{where}: contentRequired is true or false")
    if required and (content is None or not entry.get("name")):
        raise SourcesError(
            f"{where}: contentRequired needs a content pattern and a name"
        )
    return Detector(
        path,
        content,
        str(entry.get("name", "")),
        int(entry.get("maxSize", 1 << 20)),
        str(_need(entry, "ecosystem", where)),
        template,
        required,
    )


def parse_spec(text: str) -> Spec:
    """The spec in ``text``, checked; :class:`SourcesError` if it is malformed."""
    try:
        data = json.loads(text)
    except ValueError as error:
        raise SourcesError(f"{SPEC_FILE} is not JSON: {error}") from None
    if not isinstance(data, dict) or data.get("schemaVersion") != SCHEMA_VERSION:
        raise SourcesError(f"{SPEC_FILE}: schemaVersion must be {SCHEMA_VERSION}")
    groups = dict(_need(data, "groups", SPEC_FILE))
    bases: dict = {}
    for key, group in groups.items():
        _need(group, "title", f"group {key}")
        named = [k for k in ("baseImage", "baseDigest") if k in group]
        if group.get("webUi"):
            if (
                named
                or group["webUi"] is not True
                or {"extension", "distribution"} & set(group)
            ):
                raise SourcesError(
                    f"group {key}: a webUi group has no base image, extension or "
                    "distribution"
                )
            continue
        if len(named) != 1:
            raise SourcesError(
                f"group {key}: give one of baseImage, baseDigest or webUi"
            )
        base = group[named[0]]
        if named[0] == "baseDigest" and not _DIGEST.match(str(base)):
            raise SourcesError(
                f"group {key}: baseDigest {base!r} is not a sha256: digest"
            )
        if base in bases:
            raise SourcesError(
                f"group {key}: {named[0]} {base} is also group {bases[base]}'s"
            )
        bases[base] = key
        if group.get("distribution", DISTRIBUTIONS[0]) not in DISTRIBUTIONS:
            raise SourcesError(
                f"group {key}: distribution must be one of {', '.join(DISTRIBUTIONS)}"
            )
        if "extension" in group and not _FEATURE_ID.match(str(group["extension"])):
            raise SourcesError(
                f"group {key}: extension {group['extension']!r} is not a featureId"
            )
    detectors = [
        _detector(entry, f"detector {index}")
        for index, entry in enumerate(_need(data, "detectors", SPEC_FILE))
    ]
    not_shipped = list(data.get("notShipped") or [])
    for entry in not_shipped:
        for key in ("ecosystem", "name", "groups", "reason"):
            _need(entry, key, "notShipped entry")
        # An inventory component's name may hold spaces and brackets
        # ("libgomp.so.1.0.0 (in the scikit_learn wheel)"), never a pattern.
        if not re.fullmatch(
            r"[A-Za-z0-9._+:-]+(?: [A-Za-z0-9._+:()-]+)*", str(entry["name"])
        ):
            raise SourcesError(
                f"notShipped {entry['name']!r}: name one component exactly"
            )
        unknown = [g for g in entry["groups"] if g not in groups]
        if not entry["groups"] or unknown:
            raise SourcesError(
                f"notShipped {entry['name']}: groups must name groups of the spec "
                f"(unknown: {unknown})"
            )
        if len(entry["reason"].split()) < 6:
            raise SourcesError(
                f"notShipped {entry['name']}: give the reason in a sentence"
            )
    packages: list = []
    seen: set = set()
    names: dict = {}
    for entry in _need(data, "packages", SPEC_FILE):
        where = f"package {entry.get('name')} {entry.get('version')}"
        package_groups = tuple(_need(entry, "groups", where))
        unknown = [g for g in package_groups if g not in groups]
        if not package_groups or unknown:
            raise SourcesError(
                f"{where}: groups must name groups of the spec (unknown: {unknown})"
            )
        sha = _sha(_need(entry, "sha256", where), where)
        downloads = [_download(d, where) for d in _need(entry, "downloads", where)]
        size = int(_need(entry, "size", where))
        if len(downloads) != 1 or downloads[0].sha256 != sha:
            raise SourcesError(
                f"{where}: a package is one download, with the package's sha256"
            )
        if downloads[0].size != size:
            raise SourcesError(f"{where}: its size is not its download's")
        check = entry.get("archiveCheck")
        if check is not None:
            _need(check, "member", f"{where} archiveCheck")
            if len({"text", "contains"} & set(check)) != 1:
                raise SourcesError(
                    f"{where} archiveCheck: give the member's whole text or a line it "
                    "contains (text or contains)"
                )
        package = Package(
            name=str(_need(entry, "name", where)),
            version=str(_need(entry, "version", where)),
            ecosystem=str(_need(entry, "ecosystem", where)),
            licence=str(_need(entry, "licence", where)),
            groups=package_groups,
            ext=str(_need(entry, "ext", where)),
            sha256=sha,
            size=size,
            download=downloads[0],
            also_detected_as=tuple(str(v) for v in entry.get("alsoDetectedAs") or ()),
            archive_check=dict(check) if check is not None else None,
            where=dict(entry.get("where") or {}),
            upstream=str(entry.get("upstream", "")),
            description=str(entry.get("description", "")),
            licence_files=tuple(
                _licence_file(f, f"{where} licenceFiles")
                for f in entry.get("licenceFiles") or ()
            ),
            covers=tuple(
                _cover(c, f"{where} covers") for c in entry.get("covers") or ()
            ),
            retired_after=_retired_after(entry.get("retiredAfter"), where),
        )
        if package.key in seen:
            raise SourcesError(
                f"{where}: listed twice; list the groups of one entry instead"
            )
        seen.add(package.key)
        if package.file_name in names:
            raise SourcesError(
                f"{where}: its file name {package.file_name} is also "
                f"{names[package.file_name]}'s"
            )
        names[package.file_name] = where
        packages.append(package)
    return Spec(
        groups=groups,
        detectors=detectors,
        not_shipped=not_shipped,
        packages=packages,
        release_location=str(_need(data, "releaseLocation", SPEC_FILE)).rstrip("/"),
        text=text,
    )


def load_spec(project_dir: str | Path) -> Spec:
    """The spec of ``project_dir``, with the ``notShipped`` entries of its own file."""
    path = Path(project_dir) / SPEC_FILE
    allowlist = Path(project_dir) / NOT_SHIPPED_FILE
    try:
        text = path.read_text(encoding="utf-8")
        skipped = allowlist.read_text(encoding="utf-8") if allowlist.is_file() else None
    except OSError as error:
        raise SourcesError(f"{path} cannot be read: {error}") from None
    try:
        data = json.loads(text)
        extra = json.loads(skipped) if skipped is not None else {"notShipped": []}
    except ValueError as error:
        raise SourcesError(f"{SPEC_FILE} or {NOT_SHIPPED_FILE}: {error}") from None
    if isinstance(data, dict) and "notShipped" in data:
        raise SourcesError(
            f"{SPEC_FILE}: notShipped belongs in {NOT_SHIPPED_FILE}, the registered "
            "exemption list"
        )
    if not isinstance(extra, dict) or not isinstance(extra.get("notShipped"), list):
        raise SourcesError(f"{NOT_SHIPPED_FILE}: needs a notShipped list")
    merged = dict(data) if isinstance(data, dict) else data
    if isinstance(merged, dict):
        merged["notShipped"] = extra["notShipped"]
    # The spec's text (and so its SHA-256) is the two files' content together.
    return parse_spec(json.dumps(merged, indent=1, sort_keys=True))


# ── Notices ──────────────────────────────────────────────────

#: Where a release's own sources are (its main stack's images).
_RELEASE_LOCATION = """\
Source code of the third-party components in {title}
that no distribution's package manager installed

The GenAI IDP Accelerator publishes the complete corresponding source code of each
component below with every release, beside the release's templates, at

  <release location>/<IDP version>/{sources}/<file>

For the releases AWS publishes, <release location> is
{release}
(the release buckets of the other AWS Regions hold the same files under the same
path). For a copy you published yourself with `idp-cli publish`, it is
https://s3.<Region>.amazonaws.com/<bucket>/<prefix>. <IDP version> is the version
of the accelerator you deployed. {sources}/{manifest} there lists every file with
its version, licence and SHA-256. A release's {sources}/ files are kept with the
release's other files.
"""

#: Where the sources of a group whose images are one extension's are: in that
#: extension's own ``sources/``, beside the extension's template and images.
_EXTENSION_LOCATION = """\
Source code of the third-party components in {title}
that no distribution's package manager installed

The GenAI IDP Accelerator publishes the complete corresponding source code of each
component below with every release of the {extension} extension, beside the
extension's template and images, at

  <release location>/extensions/{extension}/<extension version>/{sources}/<file>

For the releases AWS publishes, <release location> is
{release}
(the release buckets of the other AWS Regions hold the same files under the same
path). For a copy you published yourself with `idp-cli publish` or
`idp-feature-cli publish`, it is https://s3.<Region>.amazonaws.com/<bucket>/<prefix>,
or https://s3.<Region>.amazonaws.com/<bucket> when you gave no prefix.
<extension version> is the version of the extension you installed (the version in
its feature.yaml). {sources}/{manifest} there lists every file with its version,
licence and SHA-256. An extension release's {sources}/ files are kept with its
other files.
"""

#: What the notice says, by the base image's distribution, about the packages the
#: distribution's package manager installed.
_DISTRIBUTION_NOTES = {
    "amazonlinux": """
Components installed by Amazon Linux's package manager are not listed here: their
source is the distribution's own source package for the installed version
(`rpm -qa` in the image lists them).
""",
    "debian": """
Components installed by Debian's package manager are not listed here: their source
is Debian's own source package for the installed version (`dpkg -l` in the image
lists them, and `apt-get source <package>=<version>` fetches one).
""",
}


def render_notice(spec: Spec, group: str) -> str:
    """The ``SOURCES.txt`` notice of ``group``: each of its components, file and SHA-256."""
    info = spec.groups[group]
    extension = info.get("extension", "")
    text = (_EXTENSION_LOCATION if extension else _RELEASE_LOCATION).format(
        title=info["title"],
        sources=SOURCES_DIR,
        manifest=MANIFEST_NAME,
        release=spec.release_location,
        extension=extension,
    ) + (
        ""  # a bundle, not an image: no distribution installed anything in it
        if info.get("webUi")
        else _DISTRIBUTION_NOTES[info.get("distribution", DISTRIBUTIONS[0])]
    )
    for package in sorted(
        spec.for_group(group, current=True), key=lambda p: (p.name.lower(), p.version)
    ):
        text += (
            f"\n  {package.name} {package.version}\n    licence: {package.licence}\n"
        )
        if package.where.get(group):
            text += f"    in this {info.get('noun', 'image')}: {package.where[group]}\n"
        if package.description:
            text += f"    source: {package.description}\n"
        text += (
            f"    file: {SOURCES_DIR}/{package.file_name}\n"
            f"    SHA-256 {package.sha256}\n"
        )
        if package.upstream:
            text += f"    upstream: {package.upstream}\n"
    return text


def image_files(spec: Spec, group: str, project_dir: str | Path) -> dict:
    """``{path in the image: bytes}`` the image build adds to every image of ``group``.

    ``SOURCES.txt`` and each ``licenceFiles`` entry with a ``copy``, checked against
    the SHA-256 the spec pins.
    """
    files = {
        f"{NOTICES_ROOT}/{NOTICE_NAME}": render_notice(spec, group).encode("utf-8")
    }
    for package in spec.for_group(group, current=True):
        for item in package.licence_files:
            if not item.copy:
                continue
            path = Path(project_dir) / item.copy
            try:
                data = path.read_bytes()
            except OSError as error:
                raise SourcesError(f"{path} cannot be read: {error}") from None
            if hashlib.sha256(data).hexdigest() != item.sha256:
                raise SourcesError(
                    f"{package.name} {package.version}: {item.copy} does not have the "
                    f"SHA-256 {SPEC_FILE} pins for /{item.path}"
                )
            files[item.path] = data
    return files


def stale_licence_copies(spec: Spec, project_dir: str | Path) -> list:
    """Problems with the checked-in licence files the spec's packages copy into images."""
    problems = []
    for package in spec.packages:
        for item in package.licence_files:
            if not item.copy:
                continue
            path = Path(project_dir) / item.copy
            if not path.is_file():
                problems.append(
                    f"{package.name} {package.version}: {item.copy} is missing"
                )
            elif hashlib.sha256(path.read_bytes()).hexdigest() != item.sha256:
                problems.append(
                    f"{package.name} {package.version}: {item.copy} does not have the "
                    f"SHA-256 {SPEC_FILE} pins for /{item.path}"
                )
    return problems
