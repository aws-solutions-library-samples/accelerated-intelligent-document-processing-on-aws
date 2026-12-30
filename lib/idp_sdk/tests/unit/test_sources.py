# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The release's third-party sources (``idp_sdk/_core/sources``).

The spec, the notice files the image build adds, the publish's image check and the
upload are exercised against a synthetic checkout (a small spec, the repository's
real base-image lock), a synthetic OCI layout and a fake upstream and S3, so
nothing reaches the network. The checked-in spec itself is checked too: it parses,
its licence copies have their pinned SHA-256, and its notices name every package.
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import re
import shutil
import tarfile
import urllib.error
from pathlib import Path

import botocore.exceptions
import pytest

from idp_sdk._core import sources
from idp_sdk._core.images import notices, recipes
from idp_sdk._core.images import sources_spec as spec_module
from idp_sdk._core.images.tools import BuildError
from idp_sdk._core.sources import __main__ as cli
from idp_sdk._core.sources import collect, detect, release

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
LOCK = json.loads((REPO / "images" / "base-images.lock.json").read_text())
PYTHON_BASE = LOCK["images"]["lambda-python"]["digest"]
JAVA_BASE = LOCK["images"]["lambda-java"]["digest"]
SRPM = b"a source rpm"
JDK = b"a jdk source archive"
COPYING = b"GNU GENERAL PUBLIC LICENSE\n"
NOTE = b'\x00{"type":"rpm","name":"%s","version":"%s","architecture":"aarch64"}\x00'


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _jdk_archive() -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        data = b"21.0.1.1.1\n"
        info = tarfile.TarInfo("jdk-21.0.1.1.1/version.txt")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    return raw.getvalue()


JDK = _jdk_archive()


def spec_document() -> dict:
    return {
        "schemaVersion": 1,
        "releaseLocation": "https://example.test/artifacts/genai-idp/",
        "groups": {
            "lambda-python": {
                "title": "the Python images",
                "baseImage": "lambda-python",
            },
            "lambda-java": {"title": "the Java image", "baseImage": "lambda-java"},
        },
        "detectors": [
            {
                "ecosystem": "amazonlinux",
                "path": r"^var/lang/.*\.so(?:\.\d+)*$",
                "content": r"\{\"type\":\"rpm\",\"name\":\"(?P<name>[^\"]+)\",\"version\":\"(?P<version>[^\"]+)\"",
            },
            {
                "name": "jdk",
                "ecosystem": "corretto",
                "path": r"^var/lang/lib/server/libjvm\.so$",
                "content": r"(?P<version>\d+\.\d+\.\d+\.\d+)\+(?P<build>\d+)-LTS",
                "version": "{version}.{build}",
            },
            {
                "name": "jdk",
                "ecosystem": "corretto",
                "path": r"^var/lang/release$",
                "content": 'JAVA_VERSION="(?P<version>[0-9.]+)"',
            },
        ],
        "notShipped": [
            {
                "ecosystem": "amazonlinux",
                "name": "xz",
                "groups": ["lambda-python"],
                "reason": "liblzma is in the public domain, so nothing asks for it.",
            }
        ],
        "packages": [
            {
                "name": "gdbm",
                "version": "1.19-2",
                "ecosystem": "amazonlinux",
                "licence": "GPL-3.0-or-later",
                "groups": ["lambda-python"],
                "ext": "src.rpm",
                "sha256": _sha(SRPM),
                "size": len(SRPM),
                "downloads": [
                    {
                        "name": "gdbm-1.19-2.src.rpm",
                        "urls": ["https://example.test/gdbm-1.19-2.src.rpm"],
                        "sha256": _sha(SRPM),
                        "size": len(SRPM),
                    }
                ],
                "where": {"lambda-python": "/var/lang/lib/libgdbm.so.6"},
                "covers": [{"kind": "copied-package", "name": "gdbm"}],
                "licenceFiles": [
                    {
                        "path": "usr/share/doc/idp/gdbm/COPYING",
                        "sha256": _sha(COPYING),
                        "from": "gdbm-1.19/COPYING",
                        "copy": "images/notices/gdbm/COPYING",
                    }
                ],
            },
            {
                "name": "jdk",
                "version": "21.0.1.1.1",
                "alsoDetectedAs": ["21.0.1.1"],
                "ecosystem": "corretto",
                "licence": "GPL-2.0-only WITH Classpath-exception-2.0",
                "groups": ["lambda-java"],
                "ext": "tar.gz",
                "sha256": _sha(JDK),
                "size": len(JDK),
                "downloads": [
                    {
                        "name": "jdk.tar.gz",
                        "urls": ["https://example.test/jdk.tar.gz"],
                        "sha256": _sha(JDK),
                        "size": len(JDK),
                    }
                ],
                "archiveCheck": {
                    "member": "jdk-21.0.1.1.1/version.txt",
                    "text": "21.0.1.1.1",
                },
                "covers": [{"kind": "runtime", "name": "Java runtime"}],
            },
        ],
    }


def write_project(root: Path, document: dict | None = None) -> Path:
    (root / "images" / "notices" / "gdbm").mkdir(parents=True)
    shutil.copyfile(
        REPO / "images" / "base-images.lock.json",
        root / "images" / "base-images.lock.json",
    )
    (root / "images" / "notices" / "gdbm" / "COPYING").write_bytes(COPYING)
    write_spec(root, document or spec_document())
    return root


def write_spec(root: Path, document: dict) -> None:
    """The spec, with its notShipped entries in their own file, as the repository
    keeps them."""
    document = dict(document)
    skipped = document.pop("notShipped", [])
    (root / spec_module.SPEC_FILE).write_text(json.dumps(document, indent=1))
    (root / spec_module.NOT_SHIPPED_FILE).write_text(
        json.dumps({"notShipped": skipped}, indent=1)
    )


@pytest.fixture
def project(tmp_path: Path) -> Path:
    return write_project(tmp_path / "checkout")


def _layer(files: dict) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return gzip.compress(raw.getvalue(), mtime=0)


def write_layout(root: Path, images: list) -> Path:
    """An OCI layout of ``(key, base digest, [layer files])`` images."""
    blobs = root / "blobs" / "sha256"
    blobs.mkdir(parents=True)
    records = []
    for key, base, layers in images:
        digests = []
        for files in layers:
            data = _layer(files)
            digest = _sha(data)
            (blobs / digest).write_bytes(data)
            digests.append({"digest": f"sha256:{digest}", "size": len(data)})
        records.append(
            {
                "key": key,
                "baseImage": base,
                "layers": digests,
                "digest": "sha256:" + "0" * 64,
            }
        )
    (root / "images.json").write_text(
        json.dumps({"schemaVersion": 1, "images": records}), encoding="utf-8"
    )
    return root


def python_base_layer() -> dict:
    return {
        "var/lang/lib/libgdbm.so.6": NOTE % (b"gdbm", b"1.19-2"),
        "var/lang/lib/liblzma.so.5": NOTE % (b"xz", b"5.2.5"),
        "var/lib/rpm/rpmdb.sqlite": b"rpmdb",
    }


def java_base_layer() -> dict:
    return {
        "var/lang/lib/server/libjvm.so": b"\x00 21.0.1.1+1-LTS \x00",
        "var/lang/release": b'JAVA_VERSION="21.0.1.1"\n',
    }


def notice_layer(project: Path, group: str) -> dict:
    spec = spec_module.load_spec(project)
    return spec_module.image_files(spec, group, project)


def good_layout(root: Path, project: Path) -> Path:
    return write_layout(
        root,
        [
            (
                "fn-a",
                PYTHON_BASE,
                [python_base_layer(), notice_layer(project, "lambda-python")],
            ),
            (
                "dmn",
                JAVA_BASE,
                [java_base_layer(), notice_layer(project, "lambda-java")],
            ),
        ],
    )


class FakeS3:
    """The S3 calls the upload makes; objects as {key: (bytes, metadata)}."""

    def __init__(self, objects: dict | None = None):
        self.objects = dict(objects or {})
        self.uploads: list = []

    def head_object(self, Bucket, Key):  # noqa: N803 - boto3's names
        if Key not in self.objects:
            raise botocore.exceptions.ClientError(
                {"Error": {"Code": "404"}}, "HeadObject"
            )
        data, metadata = self.objects[Key]
        return {"Metadata": metadata, "ContentLength": len(data)}

    def upload_file(self, path, bucket, key, ExtraArgs=None):  # noqa: N803
        self.uploads.append((key, ExtraArgs))
        self.objects[key] = (Path(path).read_bytes(), ExtraArgs["Metadata"])

    def put_object(self, Bucket, Key, Body, Metadata, **extra):  # noqa: N803
        self.uploads.append((Key, extra))
        self.objects[Key] = (Body, Metadata)


def fake_fetch(table: dict):
    calls: list = []

    def fetch(url: str, dest: Path) -> None:
        calls.append(url)
        if url not in table:
            raise spec_module.SourcesError(f"{url}: HTTP 404")
        dest.write_bytes(table[url])

    fetch.calls = calls  # type: ignore[attr-defined]
    return fetch


UPSTREAM = {
    "https://example.test/gdbm-1.19-2.src.rpm": SRPM,
    "https://example.test/jdk.tar.gz": JDK,
}


# ── The checked-in spec ──────────────────────────────────────


def test_the_checked_in_spec_parses_and_its_licence_copies_are_pinned():
    spec = spec_module.load_spec(REPO)
    assert spec_module.stale_licence_copies(spec, REPO) == []
    assert cli.offline_problems(REPO) == []
    names = {(p.name, tuple(p.groups)) for p in spec.packages}
    assert names == {
        ("certifi", ("lambda-python", "idp-data-generator")),
        ("com.github.javaparser:javaparser-core", ("lambda-java",)),
        ("corretto", ("lambda-java",)),
        ("cpython", ("lambda-python", "idp-data-generator")),
        ("dompurify", ("web-ui",)),
        ("ffmpeg", ("idp-data-generator",)),
        ("gdbm", ("lambda-python",)),
        ("jszip", ("web-ui",)),
        ("libxcrypt", ("lambda-python",)),
        ("net.sf.saxon:Saxon-HE", ("lambda-java",)),
        ("opencv-python", ("idp-data-generator",)),
        ("org.eclipse.jdt:ecj", ("lambda-java",)),
        ("pathspec", ("lambda-python",)),
        ("pyphen", ("idp-data-generator",)),
        ("qtbase", ("idp-data-generator",)),
        ("readline", ("lambda-python",)),
        ("svglib", ("idp-data-generator",)),
        ("terraform-provider-aws", ("lambda-python",)),
        ("terraform-provider-random", ("lambda-python",)),
        ("terraform-provider-time", ("lambda-python",)),
        ("tqdm", ("lambda-python",)),
    }
    # Every package says which inventory components it is the source of, so the
    # licence-class check can find it.
    assert all(p.covers for p in spec.packages)
    for group, info in spec.groups.items():
        if "baseImage" in info:
            assert spec.group_for_base(info["baseImage"]) == group
            assert info["baseImage"] in LOCK["images"]
        elif "baseDigest" in info:
            assert spec.group_for_digest(info["baseDigest"]) == group
        else:
            assert info["webUi"] is True and spec.web_ui_group == group


def test_the_generator_group_is_pinned_to_the_base_its_recipe_pins():
    """The group of the Test Set Generator's runtime image is the base digest its
    image.json pins inline; a moved pin leaves the image in no group, and its
    copyleft components then fail the check rather than going unpublished."""
    spec = spec_module.load_spec(REPO)
    descriptor = json.loads(
        (
            REPO / "feature-platform/idp-data-generator/agent-source/image.json"
        ).read_text()
    )
    group = spec.group_for_digest(descriptor["baseImage"]["digest"])
    assert group == "idp-data-generator"
    assert spec.extension_of(group) == "idp-data-generator"


def test_every_image_group_gets_its_sources_notice_and_licence_copies():
    spec = spec_module.load_spec(REPO)
    python = spec_module.image_files(spec, "lambda-python", REPO)
    assert sorted(python) == [
        "usr/share/doc/idp/SOURCES.txt",
        "usr/share/doc/idp/gdbm/COPYING",
        "usr/share/doc/idp/libxcrypt/AUTHORS",
        "usr/share/doc/idp/libxcrypt/COPYING.LIB",
        "usr/share/doc/idp/libxcrypt/LICENSING",
    ]
    text = python["usr/share/doc/idp/SOURCES.txt"].decode()
    for name in ("gdbm", "libxcrypt", "readline"):
        package = next(p for p in spec.packages if p.name == name)
        assert f"file: sources/{package.file_name}" in text
        assert package.sha256 in text
    assert "corretto" not in text
    java = spec_module.image_files(spec, "lambda-java", REPO)
    assert sorted(java) == ["usr/share/doc/idp/SOURCES.txt"]
    assert (
        "sources/corretto-21.0.13.1.2.tar.gz"
        in java["usr/share/doc/idp/SOURCES.txt"].decode()
    )


# ── The spec ─────────────────────────────────────────────────


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda d: d.update(schemaVersion=2), "schemaVersion"),
        (lambda d: d["packages"][0].update(sha256="x"), "not a SHA-256"),
        (
            lambda d: d["packages"][0]["downloads"][0].update(urls=["http://x"]),
            "https://",
        ),
        (lambda d: d["packages"][0].update(groups=["nope"]), "unknown"),
        (lambda d: d["packages"][0].update(size=1), "size"),
        (lambda d: d["packages"].append(dict(d["packages"][0])), "listed twice"),
        (lambda d: d["notShipped"][0].update(reason="no"), "in a sentence"),
        (lambda d: d["detectors"][1].update(version="{nothing}"), "template"),
        (lambda d: d["detectors"][2].update(content="JAVA"), "version"),
        (
            lambda d: d["packages"][0]["licenceFiles"][0].update(path="etc/COPYING"),
            "/usr/share/doc/idp/",
        ),
        (
            lambda d: d["packages"][0]["licenceFiles"][0].update(copy="../x"),
            "without '..'",
        ),
        (
            lambda d: d["groups"]["lambda-java"].update(baseImage="lambda-python"),
            "also group",
        ),
    ],
)
def test_a_malformed_spec_is_refused(change, message):
    document = spec_document()
    change(document)
    with pytest.raises(spec_module.SourcesError, match=message):
        spec_module.parse_spec(json.dumps(document))


def test_file_names_need_no_quoting_in_a_url():
    assert spec_module.file_name("@scope/pkg", "1:2.0+dfsg", "tar.gz") == (
        "scope-pkg-2.0_dfsg.tar.gz"
    )


def test_a_licence_copy_that_differs_is_reported_and_refused(project):
    (project / "images" / "notices" / "gdbm" / "COPYING").write_bytes(b"edited")
    spec = spec_module.load_spec(project)
    assert (
        "does not have the SHA-256"
        in spec_module.stale_licence_copies(spec, project)[0]
    )
    with pytest.raises(spec_module.SourcesError, match="does not have the SHA-256"):
        spec_module.image_files(spec, "lambda-python", project)
    (project / "images" / "notices" / "gdbm" / "COPYING").unlink()
    assert "is missing" in spec_module.stale_licence_copies(spec, project)[0]
    assert cli.main(["--project-dir", str(project), "check"]) == 1


# ── The image build's notice layer ───────────────────────────


def test_the_notice_layer_is_staged_once_per_group(project, tmp_path):
    layers = notices.Notices(project, tmp_path / "cache")
    python = layers.for_base("lambda-python")
    assert python is not None
    tree, content = python
    assert (tree / "usr/share/doc/idp/gdbm/COPYING").read_bytes() == COPYING
    assert (tree / "usr/share/doc/idp/SOURCES.txt").stat().st_mode & 0o777 == 0o644
    assert layers.for_base("lambda-python") == python
    java = layers.for_base("lambda-java")
    assert java is not None and java[1] != content
    assert layers.for_base(None) is None
    assert layers.for_base("maven") is None


def test_a_checkout_without_the_spec_adds_no_layer(tmp_path):
    assert (
        notices.Notices(tmp_path, tmp_path / "cache").for_base("lambda-python") is None
    )


def test_a_broken_spec_fails_the_image_build(project, tmp_path):
    (project / spec_module.SPEC_FILE).write_text("{}")
    with pytest.raises(BuildError, match="schemaVersion"):
        notices.Notices(project, tmp_path / "cache").for_base("lambda-python")


def test_the_generated_recipes_copy_the_notice_layer_after_the_base():
    layers = recipes.Layers(first_party=1, deps=True, code=True, notices=True)
    text = recipes.dockerfile("python", layers, None)
    lines = text.splitlines()
    assert lines.index("COPY --from=notices . /") < lines.index(
        "COPY --from=fp-0 . /var/task/"
    )
    java = recipes.dockerfile("java", layers, ("Handler::handleRequest",))
    assert "COPY --from=notices . /" in java
    plain = recipes.dockerfile("python", recipes.Layers(1, True, True), None)
    assert "notices" not in plain


def test_a_dockerfile_recipe_gets_the_notice_layer_last():
    text = notices.with_notices("FROM base\nRUN true\n")
    assert text.endswith("COPY --from=idp-notices . /\n")


# ── The image check ──────────────────────────────────────────


def check(project: Path, layout: Path, tmp_path: Path):
    return release.check_layouts(project, [layout], tmp_path / "cache")


def test_a_layout_whose_images_carry_their_notices_passes(project, tmp_path):
    layout = good_layout(tmp_path / "oci", project)
    spec, images = check(project, layout, tmp_path)
    assert [(i.key, i.group) for i in images] == [
        ("fn-a", "lambda-python"),
        ("dmn", "lambda-java"),
    ]
    held = {(p.name, p.version) for p in detect.held_packages(spec, images)}
    assert held == {("gdbm", "1.19-2"), ("jdk", "21.0.1.1.1")}
    # The scans are cached by layer, so a second check reads no blob.
    for blob in (layout / "blobs" / "sha256").iterdir():
        blob.write_bytes(b"not a tar")
    check(project, layout, tmp_path)


def test_an_image_without_its_licence_file_or_notice_fails(project, tmp_path):
    files = notice_layer(project, "lambda-python")
    del files["usr/share/doc/idp/gdbm/COPYING"]
    layout = write_layout(
        tmp_path / "oci",
        [
            ("fn-a", PYTHON_BASE, [python_base_layer(), files]),
            ("fn-b", PYTHON_BASE, [python_base_layer()]),
        ],
    )
    with pytest.raises(spec_module.SourcesError) as raised:
        check(project, layout, tmp_path)
    message = str(raised.value)
    assert "fn-a holds gdbm 1.19-2 but not its licence file" in message
    assert "fn-b does not carry /usr/share/doc/idp/SOURCES.txt" in message


def test_a_stale_notice_or_altered_licence_file_fails(project, tmp_path):
    files = notice_layer(project, "lambda-python")
    files["usr/share/doc/idp/SOURCES.txt"] = b"old notice"
    files["usr/share/doc/idp/gdbm/COPYING"] = b"edited"
    layout = write_layout(
        tmp_path / "oci", [("fn-a", PYTHON_BASE, [python_base_layer(), files])]
    )
    with pytest.raises(spec_module.SourcesError) as raised:
        check(project, layout, tmp_path)
    assert "is not what third-party-sources.json renders" in str(raised.value)
    assert "does not have the SHA-256" in str(raised.value)


def test_a_component_at_a_version_the_spec_does_not_list_fails(project, tmp_path):
    base = python_base_layer()
    base["var/lang/lib/libgdbm.so.6"] = NOTE % (b"gdbm", b"1.23-1")
    base["var/lang/lib/libcrypt.so.2"] = NOTE % (b"libxcrypt", b"4.4.33")
    layout = write_layout(
        tmp_path / "oci",
        [("fn-a", PYTHON_BASE, [base, notice_layer(project, "lambda-python")])],
    )
    with pytest.raises(spec_module.SourcesError) as raised:
        check(project, layout, tmp_path)
    message = str(raised.value)
    assert "holds gdbm 1.23-1" in message
    assert "lists gdbm for lambda-python at 1.19-2 only" in message
    assert "holds libxcrypt 4.4.33" in message and "does not list libxcrypt" in message
    # The spec's gdbm is held by no image of the group now.
    assert "which none of the layout's 1 lambda-python image(s) holds" in message


def test_a_jdk_that_does_not_match_the_archive_fails(project, tmp_path):
    base = java_base_layer()
    base["var/lang/lib/server/libjvm.so"] = b"21.0.2.1+3-LTS"
    base["var/lang/release"] = b'JAVA_VERSION="21.0.2.1"\n'
    layout = write_layout(
        tmp_path / "oci",
        [("dmn", JAVA_BASE, [base, notice_layer(project, "lambda-java")])],
    )
    with pytest.raises(spec_module.SourcesError) as raised:
        check(project, layout, tmp_path)
    assert "holds jdk 21.0.2.1.3" in str(raised.value)
    assert "holds jdk 21.0.2.1 " in str(raised.value)
    # Only the release file moved: still refused.
    base["var/lang/lib/server/libjvm.so"] = b"21.0.1.1+1-LTS"
    shutil.rmtree(tmp_path / "oci")
    layout = write_layout(
        tmp_path / "oci",
        [("dmn", JAVA_BASE, [base, notice_layer(project, "lambda-java")])],
    )
    with pytest.raises(spec_module.SourcesError, match="holds jdk 21.0.2.1 "):
        release.check_layouts(project, [layout], tmp_path / "cache2")


def test_an_image_on_another_base_may_hold_no_listed_component(project, tmp_path):
    other = "sha256:" + "e" * 64
    clean = write_layout(tmp_path / "a", [("generator", other, [{"usr/bin/x": b"x"}])])
    check(project, clean, tmp_path)
    layout = write_layout(tmp_path / "b", [("generator", other, [python_base_layer()])])
    with pytest.raises(spec_module.SourcesError, match="the base of no group"):
        check(project, layout, tmp_path)


def test_a_file_a_later_layer_deletes_is_still_found(project, tmp_path):
    layout = write_layout(
        tmp_path / "oci",
        [
            (
                "fn-a",
                PYTHON_BASE,
                [
                    python_base_layer(),
                    notice_layer(project, "lambda-python"),
                    {"var/lang/lib/libcrypt.so.2": NOTE % (b"libxcrypt", b"9")},
                    {"var/lang/lib/.wh.libcrypt.so.2": b""},
                ],
            )
        ],
    )
    with pytest.raises(spec_module.SourcesError, match="holds libxcrypt 9"):
        check(project, layout, tmp_path)


def test_an_unreadable_layout_is_reported(project, tmp_path):
    with pytest.raises(spec_module.SourcesError, match="images.json"):
        check(project, tmp_path / "missing", tmp_path)
    layout = good_layout(tmp_path / "oci", project)
    for blob in (layout / "blobs" / "sha256").iterdir():
        blob.write_bytes(b"not a tar")
    with pytest.raises(spec_module.SourcesError, match="cannot be read"):
        check(project, layout, tmp_path)


# ── Fetching ─────────────────────────────────────────────────


def test_a_download_is_checked_and_cached_by_its_sha256(tmp_path):
    fetch = fake_fetch({"https://a.test/x": b"bad", "https://b.test/x": SRPM})
    path = collect.fetch_verified(
        "x", ("https://a.test/x", "https://b.test/x"), _sha(SRPM), tmp_path, fetch
    )
    assert path.read_bytes() == SRPM and path.name == _sha(SRPM)
    assert (
        collect.fetch_verified("x", ("https://a.test/x",), _sha(SRPM), tmp_path, fetch)
        == path
    )
    assert fetch.calls == ["https://a.test/x", "https://b.test/x"]
    with pytest.raises(spec_module.SourcesError, match="has SHA-256"):
        collect.fetch_verified("y", ("https://a.test/x",), "1" * 64, tmp_path, fetch)


def test_an_archive_check_refuses_the_wrong_archive(project, tmp_path):
    spec = spec_module.load_spec(project)
    jdk = next(p for p in spec.packages if p.name == "jdk")
    path = collect.materialize(jdk, tmp_path, fake_fetch(UPSTREAM))
    assert path.read_bytes() == JDK
    wrong = spec_module.Package(
        **{
            **jdk.__dict__,
            "archive_check": {"member": "jdk-21.0.1.1.1/version.txt", "text": "99"},
        }
    )
    with pytest.raises(spec_module.SourcesError, match="says '21.0.1.1.1'"):
        collect.check_archive(wrong, path)
    missing = spec_module.Package(
        **{**jdk.__dict__, "archive_check": {"member": "x", "text": "1"}}
    )
    with pytest.raises(spec_module.SourcesError, match="has no x"):
        collect.check_archive(missing, path)
    (tmp_path / "junk").write_bytes(b"junk")
    with pytest.raises(spec_module.SourcesError, match="cannot be read"):
        collect.check_archive(jdk, tmp_path / "junk")


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(code: int, retry_after: str | None = None):
    headers = {"Retry-After": retry_after} if retry_after else {}
    return urllib.error.HTTPError("https://x.test/f", code, "error", headers, None)  # type: ignore[arg-type]


def test_http_fetch_retries_throttling_and_server_errors(tmp_path):
    answers = [
        _http_error(429, "3"),
        _http_error(503),
        urllib.error.URLError("reset"),
        b"data",
    ]
    waits: list = []

    def opener(request, timeout):
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Response(answer)

    collect.http_fetch(
        "https://x.test/f", tmp_path / "f", sleep=waits.append, opener=opener
    )
    assert (tmp_path / "f").read_bytes() == b"data"
    assert waits[0] == 3.0 and len(waits) == 3
    assert all(0 <= w <= collect.MAX_DELAY for w in waits)


def test_http_fetch_gives_up_on_a_client_error_and_after_its_attempts(tmp_path):
    def missing(request, timeout):
        raise _http_error(404)

    waits: list = []
    with pytest.raises(spec_module.SourcesError, match="HTTP 404"):
        collect.http_fetch(
            "https://x.test/f", tmp_path / "f", sleep=waits.append, opener=missing
        )
    assert waits == []

    def down(request, timeout):
        raise _http_error(500)

    with pytest.raises(spec_module.SourcesError, match="HTTP 500"):
        collect.http_fetch(
            "https://x.test/f",
            tmp_path / "f",
            attempts=3,
            sleep=waits.append,
            opener=down,
        )
    assert len(waits) == 2
    with pytest.raises(spec_module.SourcesError, match="not an https URL"):
        collect.http_fetch("file:///etc/passwd", tmp_path / "f")


def test_a_retry_after_date_is_honoured_and_capped():
    assert collect._delay(0, "Wed, 21 Oct 2015 07:28:00 GMT") == 0.0
    assert collect._delay(0, "9999") == collect.MAX_DELAY
    assert 0 <= collect._delay(10, None) <= collect.MAX_DELAY


# ── The upload ───────────────────────────────────────────────


def publish(project, layout, tmp_path, s3, fetch=None):
    return release.publish_release_sources(
        s3,
        "bucket",
        "idp/0.7.1",
        project,
        [layout],
        tmp_path / "cache",
        "0.7.1",
        fetch=fetch or fake_fetch(UPSTREAM),
        upload_extra={"ACL": "public-read"},
    )


def test_the_sources_and_manifest_are_uploaded_once(project, tmp_path):
    layout = good_layout(tmp_path / "oci", project)
    s3 = FakeS3()
    result = publish(project, layout, tmp_path, s3)
    assert result is not None
    assert sorted(s3.objects) == [
        "idp/0.7.1/sources/SOURCES-MANIFEST.json",
        "idp/0.7.1/sources/gdbm-1.19-2.src.rpm",
        "idp/0.7.1/sources/jdk-21.0.1.1.1.tar.gz",
    ]
    assert s3.objects["idp/0.7.1/sources/gdbm-1.19-2.src.rpm"][0] == SRPM
    assert all(extra.get("ACL") == "public-read" for _key, extra in s3.uploads)
    manifest = json.loads(s3.objects[result.manifest_key][0])
    assert manifest["idpVersion"] == "0.7.1"
    assert [p["name"] for p in manifest["packages"]] == ["gdbm", "jdk"]
    assert manifest["packages"][0]["files"] == [
        {"path": "sources/gdbm-1.19-2.src.rpm", "sha256": _sha(SRPM), "size": len(SRPM)}
    ]
    assert (result.files_uploaded, result.bytes_total, result.manifest_written) == (
        2,
        len(SRPM) + len(JDK),
        True,
    )
    assert "2 packages" in result.summary()

    again = publish(project, layout, tmp_path, s3, fetch=fake_fetch({}))
    assert again is not None
    assert (again.files_uploaded, again.manifest_written) == (0, False)
    assert len(s3.uploads) == 3


def test_a_published_source_is_never_replaced(project, tmp_path):
    layout = good_layout(tmp_path / "oci", project)
    s3 = FakeS3(
        {"idp/0.7.1/sources/gdbm-1.19-2.src.rpm": (b"other", {"sha256": "f" * 64})}
    )
    with pytest.raises(spec_module.SourcesError, match="never replaced"):
        publish(project, layout, tmp_path, s3)
    assert s3.uploads == []
    # The manifest is derived, so one with other bytes is rewritten.
    s3 = FakeS3({"idp/0.7.1/sources/SOURCES-MANIFEST.json": (b"{}", {})})
    assert publish(project, layout, tmp_path, s3).manifest_written


def test_a_failed_check_or_fetch_uploads_nothing(project, tmp_path):
    layout = write_layout(
        tmp_path / "oci", [("fn-a", PYTHON_BASE, [python_base_layer()])]
    )
    s3 = FakeS3()
    with pytest.raises(spec_module.SourcesError, match="does not carry"):
        publish(project, layout, tmp_path, s3)
    layout = good_layout(tmp_path / "oci2", project)
    with pytest.raises(spec_module.SourcesError, match="could not be fetched"):
        publish(project, layout, tmp_path, s3, fetch=fake_fetch({}))
    assert s3.uploads == []


def test_an_s3_error_other_than_a_missing_key_is_reported(project, tmp_path):
    class Denied(FakeS3):
        def head_object(self, Bucket, Key):  # noqa: N803
            raise botocore.exceptions.ClientError(
                {"Error": {"Code": "403"}}, "HeadObject"
            )

    with pytest.raises(spec_module.SourcesError, match="cannot be read"):
        publish(project, good_layout(tmp_path / "oci", project), tmp_path, Denied())


def test_a_layout_holding_no_listed_component_publishes_nothing(project, tmp_path):
    other = "sha256:" + "e" * 64
    layout = write_layout(
        tmp_path / "oci", [("generator", other, [{"usr/bin/x": b"x"}])]
    )
    s3 = FakeS3()
    assert publish(project, layout, tmp_path, s3) is None
    assert s3.objects == {}


# ── The command line ─────────────────────────────────────────


def test_the_command_line_checks_collects_and_scans(
    project, tmp_path, monkeypatch, capsys
):
    monkeypatch.setattr(collect, "http_fetch", fake_fetch(UPSTREAM))
    common = ["--project-dir", str(project), "--cache-dir", str(tmp_path / "cache")]
    assert cli.main([*common, "check"]) == 0
    assert cli.main([*common, "collect", str(tmp_path / "out")]) == 0
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == [
        "gdbm-1.19-2.src.rpm",
        "jdk-21.0.1.1.1.tar.gz",
    ]
    layout = good_layout(tmp_path / "oci", project)
    assert cli.main([*common, "scan", str(layout)]) == 0
    assert "fn-a (lambda-python): gdbm 1.19-2, xz 5.2.5" in capsys.readouterr().out
    bad = write_layout(tmp_path / "bad", [("fn-a", PYTHON_BASE, [python_base_layer()])])
    assert cli.main([*common, "scan", str(bad)]) == 1
    assert "does not carry" in capsys.readouterr().err


def test_pin_records_the_sha256_and_size_of_a_new_entry(project, tmp_path, monkeypatch):
    document = spec_document()
    entry = document["packages"][0]
    entry["sha256"] = entry["downloads"][0]["sha256"] = "0" * 64
    entry["size"] = entry["downloads"][0]["size"] = 0
    write_spec(project, document)
    monkeypatch.setattr(collect, "http_fetch", fake_fetch(UPSTREAM))
    assert (
        cli.main(
            ["--project-dir", str(project), "--cache-dir", str(tmp_path / "c"), "pin"]
        )
        == 0
    )
    pinned = json.loads((project / spec_module.SPEC_FILE).read_text())["packages"][0]
    assert (pinned["sha256"], pinned["size"]) == (_sha(SRPM), len(SRPM))
    assert pinned["downloads"][0]["sha256"] == _sha(SRPM)


def test_the_package_exports_the_spec_loader():
    assert sources.load_spec is spec_module.load_spec
    assert sources.SPEC_FILE == "third-party-sources.json"


# ── The publisher's step ─────────────────────────────────────


def _idp_publisher(s3):
    from rich.console import Console

    from idp_sdk._core.publish import IDPPublisher

    pub = IDPPublisher(verbose=False)
    pub.bucket = "bucket"
    pub.prefix = "idp"
    pub.version = "0.7.1"
    pub.prefix_and_version = "idp/0.7.1"
    pub.s3_client = s3
    pub.console = Console(file=io.StringIO(), width=1000, no_color=True)
    return pub


def test_the_publisher_checks_and_publishes_from_the_checkout(
    project, tmp_path, monkeypatch
):
    from idp_sdk._core import publish as publish_module

    good_layout(project / ".aws-sam" / "images" / "oci", project)
    monkeypatch.chdir(project)
    monkeypatch.setattr(collect, "http_fetch", fake_fetch(UPSTREAM))
    s3 = FakeS3()
    pub = _idp_publisher(s3)
    result = pub.publish_third_party_sources()
    assert result is pub.sources_upload and result is not None
    assert "idp/0.7.1/sources/SOURCES-MANIFEST.json" in s3.objects
    assert "Third-party sources: 2 packages" in pub.console.file.getvalue()
    assert (project / publish_module.SOURCES_CACHE_DIR / "downloads").is_dir()


def test_the_publisher_step_fails_naming_the_problem(project, tmp_path, monkeypatch):
    write_layout(
        project / ".aws-sam" / "images" / "oci",
        [("fn-a", PYTHON_BASE, [python_base_layer()])],
    )
    monkeypatch.chdir(project)
    pub = _idp_publisher(FakeS3())
    with pytest.raises(Exception, match="(?s)Third-party sources: .*does not carry"):
        pub.publish_third_party_sources()


def test_the_publisher_step_can_be_turned_off_and_needs_images(project, monkeypatch):
    monkeypatch.chdir(project)
    pub = _idp_publisher(FakeS3())
    assert pub.publish_third_party_sources() is None  # no layout
    pub.sources_mode = "off"
    assert pub.publish_third_party_sources() is None
    assert "--third-party-sources off" in pub.console.file.getvalue()


@pytest.mark.parametrize("value, mode", [("on", "on"), ("OFF", "off")])
def test_the_publish_flag_is_parsed(value, mode, monkeypatch):
    from idp_sdk._core.publish import IDPPublisher

    pub = IDPPublisher(verbose=False)
    monkeypatch.setattr(pub, "check_prerequisites", lambda: None, raising=False)
    pub.check_parameters(["b", "p", "us-east-1", "--third-party-sources", value])
    assert pub.sources_mode == mode


def test_a_bad_publish_flag_value_is_refused():
    from idp_sdk._core.publish import IDPPublisher

    pub = IDPPublisher(verbose=False)
    with pytest.raises(SystemExit):
        pub.check_parameters(["b", "p", "us-east-1", "--third-party-sources", "maybe"])


def test_the_sdk_operation_wraps_the_step(project, tmp_path, monkeypatch):
    from idp_sdk.exceptions import IDPStackError
    from idp_sdk.operations.publish import PublishOperation

    layout = good_layout(tmp_path / "oci", project)
    monkeypatch.setattr(collect, "http_fetch", fake_fetch(UPSTREAM))
    operation = PublishOperation.__new__(PublishOperation)
    s3 = FakeS3()
    result = operation.third_party_sources(
        s3,
        "bucket",
        "ext/1.0.0",
        project_dir=str(project),
        layout_dir=str(layout),
        cache_dir=str(tmp_path / "cache"),
        version="1.0.0",
    )
    assert result is not None
    assert (result.packages, result.files_uploaded, result.manifest_written) == (
        2,
        2,
        True,
    )
    assert result.manifest_key == "ext/1.0.0/sources/SOURCES-MANIFEST.json"
    bad = write_layout(tmp_path / "bad", [("fn", PYTHON_BASE, [python_base_layer()])])
    with pytest.raises(IDPStackError, match="Third-party sources"):
        operation.third_party_sources(
            s3,
            "bucket",
            "ext/1.0.0",
            project_dir=str(project),
            layout_dir=str(bad),
            cache_dir=str(tmp_path / "cache"),
            version="1.0.0",
        )


def test_a_release_published_before_the_notices_is_checked_without_them(
    project, tmp_path
):
    layout = write_layout(
        tmp_path / "oci", [("fn-a", PYTHON_BASE, [python_base_layer()])]
    )
    spec = spec_module.load_spec(project)
    images = detect.layout_images(layout, spec, release.base_names(project))
    assert detect.check_images(spec, images, notices=False) == []
    assert "does not carry" in detect.check_images(spec, images)[0]


def test_an_unparseable_retry_after_falls_back_to_backoff():
    assert 0 <= collect._delay(1, "soon") <= collect.MAX_DELAY


def test_an_image_on_an_overridden_base_is_checked_by_its_recipe(project, tmp_path):
    other = "sha256:" + "d" * 64
    layout = write_layout(
        tmp_path / "oci",
        [
            (
                "fn-a",
                other,
                [python_base_layer(), notice_layer(project, "lambda-python")],
            )
        ],
    )
    records = json.loads((layout / "images.json").read_text())
    records["images"][0]["recipe"] = "python"
    (layout / "images.json").write_text(json.dumps(records))
    spec, images = check(project, layout, tmp_path)
    assert images[0].group == "lambda-python"
    records["images"][0]["recipe"] = "dockerfile"
    (layout / "images.json").write_text(json.dumps(records))
    with pytest.raises(spec_module.SourcesError, match="overridden base"):
        check(project, layout, tmp_path)


def test_a_spec_edit_rewrites_the_manifest_but_not_the_files(project, tmp_path):
    layout = good_layout(tmp_path / "oci", project)
    s3 = FakeS3()
    publish(project, layout, tmp_path, s3)
    document = spec_document()
    document["notShipped"][0]["reason"] = (
        "liblzma asks for no source at all, it is public domain."
    )
    write_spec(project, document)
    again = publish(project, layout, tmp_path, s3, fetch=fake_fetch({}))
    assert again is not None
    assert (again.files_uploaded, again.manifest_written) == (0, True)


def test_a_source_file_without_a_recorded_sha256_is_not_replaced(project, tmp_path):
    layout = good_layout(tmp_path / "oci", project)
    s3 = FakeS3({"idp/0.7.1/sources/gdbm-1.19-2.src.rpm": (SRPM, {})})
    with pytest.raises(spec_module.SourcesError, match="not recorded"):
        publish(project, layout, tmp_path, s3)


def test_a_skip_entry_no_image_holds_is_stale(project, tmp_path):
    base = python_base_layer()
    del base["var/lang/lib/liblzma.so.5"]
    layout = write_layout(
        tmp_path / "oci",
        [("fn-a", PYTHON_BASE, [base, notice_layer(project, "lambda-python")])],
    )
    with pytest.raises(spec_module.SourcesError, match="skips xz for lambda-python"):
        check(project, layout, tmp_path)


def test_a_skip_entry_applies_only_to_its_groups(project, tmp_path):
    base = java_base_layer()
    base["var/lang/lib/liblzma.so.5"] = NOTE % (b"xz", b"5.2.5")
    layout = write_layout(
        tmp_path / "oci",
        [("dmn", JAVA_BASE, [base, notice_layer(project, "lambda-java")])],
    )
    with pytest.raises(
        spec_module.SourcesError, match="does not list xz for lambda-java"
    ):
        check(project, layout, tmp_path)


@pytest.mark.parametrize(
    "entry, message",
    [
        ({"name": "lib*"}, "name one component exactly"),
        ({"groups": []}, "groups must name groups"),
        ({"groups": ["nope"]}, "groups must name groups"),
    ],
)
def test_a_skip_entry_names_one_component_in_known_groups(entry, message):
    document = spec_document()
    document["notShipped"][0].update(entry)
    with pytest.raises(spec_module.SourcesError, match=message):
        spec_module.parse_spec(json.dumps(document))


def test_skip_entries_live_only_in_their_registered_file(project):
    document = spec_document()
    (project / spec_module.SPEC_FILE).write_text(json.dumps(document))
    with pytest.raises(spec_module.SourcesError, match="belongs in images/"):
        spec_module.load_spec(project)
    write_spec(project, document)
    (project / spec_module.NOT_SHIPPED_FILE).write_text("{}")
    with pytest.raises(spec_module.SourcesError, match="needs a notShipped list"):
        spec_module.load_spec(project)
    (project / spec_module.NOT_SHIPPED_FILE).unlink()
    assert spec_module.load_spec(project).not_shipped == []


def test_scan_can_leave_out_the_notices(project, tmp_path):
    layout = write_layout(
        tmp_path / "oci", [("fn-a", PYTHON_BASE, [python_base_layer()])]
    )
    common = ["--project-dir", str(project), "--cache-dir", str(tmp_path / "cache")]
    assert cli.main([*common, "scan", str(layout)]) == 1
    assert cli.main([*common, "scan", "--no-notices", str(layout)]) == 0


def test_the_checked_in_skip_list_is_exact_and_scoped():
    spec = spec_module.load_spec(REPO)
    assert sorted((e["name"], tuple(e["groups"])) for e in spec.not_shipped) == [
        ("bzip2", ("lambda-python",)),
        ("libgfortran.so.5.0.0 (in the numpy wheel)", ("lambda-python",)),
        (
            "libgfortran.so.5.0.0 (in the opencv_python wheel)",
            ("idp-data-generator",),
        ),
        (
            "libgfortran.so.5.0.0 (in the scipy wheel)",
            ("lambda-python", "idp-data-generator"),
        ),
        (
            "libgomp.so.1.0.0 (in the scikit_learn wheel)",
            ("lambda-python", "idp-data-generator"),
        ),
        ("sqlite", ("lambda-python",)),
        ("xz", ("lambda-python",)),
    ]


# ── Sources derived by licence class, extension groups, upstream checks ──────

from idp_sdk._core.third_party import notice as notice_module  # noqa: E402
from idp_sdk._core.third_party.images import (  # noqa: E402
    Component,
    _section_for,
    library_sections,
)

GEN_BASE = "sha256:" + "4" * 64
SITE = "usr/local/lib/python3.12/site-packages"
SDIST = b"an sdist"
FFMPEG = b"an ffmpeg archive"
AVUTIL = b"\x00FFmpeg version to the newest\x00FFmpeg version 9.0.2\x00"


def generator_document() -> dict:
    """The fixture spec, with a Debian-based extension group pinned by digest, its
    detectors and packages, and a web UI group."""
    document = spec_document()
    document["groups"]["gen"] = {
        "title": "the generator image",
        "baseDigest": GEN_BASE,
        "extension": "gen-ext",
        "distribution": "debian",
    }
    document["groups"]["ui"] = {"title": "the web UI bundle", "webUi": True}
    document["detectors"] += [
        {
            "name": "svglib",
            "ecosystem": "pypi",
            "path": r"(?:^|/)svglib-(?P<version>[^/]+)\.dist-info/METADATA$",
        },
        {
            "name": "ffmpeg",
            "ecosystem": "ffmpeg",
            "path": r"(?:^|/)[^/]+\.libs/libavutil(?:-[0-9a-f]{8})?\.so(?:\.\d+)*$",
            "content": r"FFmpeg version (?P<version>[0-9][0-9A-Za-z.+~-]*)",
            "contentRequired": True,
        },
    ]

    def package(name, version, group, data, ecosystem, covers, verify=None):
        download = {
            "name": f"{name}-{version}.tar.gz",
            "urls": [f"https://example.test/{name}-{version}.tar.gz"],
            "sha256": _sha(data),
            "size": len(data),
        }
        if verify:
            download["verify"] = verify
        return {
            "name": name,
            "version": version,
            "ecosystem": ecosystem,
            "licence": "LGPL-3.0-or-later",
            "groups": [group],
            "ext": "tar.gz",
            "sha256": _sha(data),
            "size": len(data),
            "downloads": [download],
            "covers": covers,
        }

    document["packages"] += [
        package(
            "svglib",
            "2.6.0",
            "gen",
            SDIST,
            "pypi",
            [{"kind": "python", "name": "svglib"}],
            {"pypi": {"project": "svglib", "version": "2.6.0"}},
        ),
        package(
            "ffmpeg",
            "9.0.2",
            "gen",
            FFMPEG,
            "ffmpeg",
            [
                {
                    "kind": "native-library",
                    "name": r"re:libav\w+\.so\.[0-9.]+ \(in the opencv_python wheel\)",
                    "version": "",
                }
            ],
        ),
        package(
            "dompurify",
            "3.5.0",
            "ui",
            b"a tgz",
            "npm",
            [{"kind": "npm", "name": "dompurify"}],
        ),
    ]
    return document


def component(kind, name, version, declared, images=(), web_ui=False, evidence="/x"):
    return Component(
        kind,
        name,
        version,
        declared,
        images=set(images),
        web_ui=web_ui,
        evidence=evidence,
    )


def generator_layer(version: bytes = b"9.0.2") -> dict:
    return {
        f"{SITE}/svglib-2.6.0.dist-info/METADATA": b"Name: svglib\n",
        f"{SITE}/opencv_python.libs/libavutil-9e56afea.so.61.1.102": AVUTIL.replace(
            b"9.0.2", version
        ),
    }


@pytest.fixture
def generator_project(tmp_path: Path) -> Path:
    return write_project(tmp_path / "gen-checkout", generator_document())


def generator_layout(root: Path, project: Path, layer: dict | None = None) -> Path:
    return write_layout(
        root,
        [
            (
                "gen-ext/runtime",
                GEN_BASE,
                [layer or generator_layer(), notice_layer(project, "gen")],
            )
        ],
    )


GEN_COMPONENTS = [
    component("python", "svglib", "2.6.0", "LGPL-3.0-or-later", ["gen-ext/runtime"]),
    component(
        "native-library",
        "libavutil.so.61.1.102 (in the opencv_python wheel)",
        "",
        "LGPL-2.1 OR GPL-2.0",
        ["gen-ext/runtime"],
    ),
    component("python", "requests", "2.32.3", "Apache-2.0", ["gen-ext/runtime"]),
]


def test_a_group_is_named_by_its_inline_base_digest_and_an_extension():
    spec = spec_module.parse_spec(json.dumps(generator_document()))
    assert spec.group_for_digest(GEN_BASE) == "gen"
    assert spec.group_for_base(GEN_BASE) is None
    assert spec.extension_of("gen") == "gen-ext"
    assert spec.extension_of("lambda-python") == ""
    assert spec.web_ui_group == "ui"


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda d: d["groups"]["gen"].update(baseImage="lambda-python"), "one of"),
        (lambda d: d["groups"]["gen"].update(baseDigest="sha256:x"), "not a sha256"),
        (lambda d: d["groups"]["gen"].update(distribution="arch"), "distribution"),
        (lambda d: d["groups"]["gen"].update(extension="Bad Id"), "featureId"),
        (lambda d: d["groups"]["ui"].update(extension="gen-ext"), "webUi"),
        (
            lambda d: d["detectors"][-2].update(contentRequired=True),
            "contentRequired needs",
        ),
        (lambda d: d["detectors"][-1].update(contentRequired="yes"), "true or false"),
        (lambda d: d["packages"][-1]["covers"][0].update(extra=1), "only kind"),
        (lambda d: d["packages"][-2]["covers"][0].update(name="re:("), "covers"),
        (
            lambda d: d["packages"][-3]["downloads"][0].update(verify={"pypi": {}}),
            "project and a version",
        ),
        (
            lambda d: d["packages"][-3]["downloads"][0].update(
                verify={
                    "openpgp": {
                        "signatureUrl": "https://x",
                        "keyUrl": "https://y",
                        "fingerprint": "abc",
                    }
                }
            ),
            "40 upper-case",
        ),
        (
            lambda d: d["packages"][-3]["downloads"][0].update(
                verify={"checksum": {"url": "http://x", "algorithm": "sha256"}}
            ),
            "checksum needs",
        ),
        (
            lambda d: d["packages"][-3]["downloads"][0].update(verify={"md5": {}}),
            "is not pypi",
        ),
        (
            lambda d: d["packages"][-3].update(archiveCheck={"member": "x"}),
            "text or contains",
        ),
    ],
)
def test_a_malformed_extension_or_class_spec_is_refused(change, message):
    document = generator_document()
    change(document)
    with pytest.raises(spec_module.SourcesError, match=message):
        spec_module.parse_spec(json.dumps(document))


def test_an_extension_group_s_notice_names_the_extension_s_sources_and_debian():
    spec = spec_module.parse_spec(json.dumps(generator_document()))
    text = spec_module.render_notice(spec, "gen")
    assert "/extensions/gen-ext/<extension version>/sources/<file>" in text
    assert "Debian's package manager" in text and "rpm -qa" not in text
    assert "file: sources/svglib-2.6.0.tar.gz" in text
    release = spec_module.render_notice(spec, "lambda-python")
    assert "<IDP version>/sources/<file>" in release and "rpm -qa" in release
    ui = spec_module.render_notice(spec, "ui")
    assert (
        "dompurify 3.5.0" in ui
        and "package manager installed" not in ui.split("\n\n", 1)[1]
    )


def test_the_notice_layer_follows_an_inline_base_digest(generator_project, tmp_path):
    layers = notices.Notices(generator_project, tmp_path / "cache")
    tree, _content = layers.for_base(None, GEN_BASE)
    assert "gen-ext" in (tree / "usr/share/doc/idp/SOURCES.txt").read_text()
    assert layers.for_base(None, "sha256:" + "5" * 64) is None


def test_an_extension_layout_publishes_what_its_classes_and_detectors_find(
    generator_project, tmp_path
):
    layout = generator_layout(tmp_path / "oci", generator_project)
    spec, images = release.check_layouts(
        generator_project, [layout], tmp_path / "cache", components=GEN_COMPONENTS
    )
    held = {
        f"{f.name} {f.version}" for f in images[0].findings if f.kind != "licence-file"
    }
    assert {"svglib 2.6.0", "ffmpeg 9.0.2"} <= held
    assert images[0].group == "gen"
    assert sorted(p.name for p in detect.held_packages(spec, images)) == [
        "ffmpeg",
        "svglib",
    ]


def test_a_class_component_no_package_covers_fails_unless_its_source_is_derived(
    generator_project, tmp_path
):
    layout = generator_layout(tmp_path / "oci", generator_project)
    extra = GEN_COMPONENTS + [
        component("python", "certifi", "2026.11.20", "MPL-2.0", ["gen-ext/runtime"]),
        component("runtime", "CPython", "3.12.16", "PSF-2.0", ["gen-ext/runtime"]),
        component("deb", "libc6", "2.36", "LGPL-2.1", ["gen-ext/runtime"]),
    ]
    # An exact PyPI or CPython release is derived from upstream, not refused.
    spec, images = release.check_layouts(
        generator_project, [layout], tmp_path / "cache", components=extra
    )
    derived = {f.name for f in detect.derived_findings(spec, images[0])}
    assert derived == {"certifi", "CPython"}  # libc6 is the distribution's
    # A library a wheel bundles has no such rule: it needs a pinned source.
    bundled = extra + [
        component(
            "native-library", "libx.so.1 (in the y wheel)", "", "MPL-2.0",
            ["gen-ext/runtime"],
        )
    ]  # fmt: skip
    with pytest.raises(spec_module.SourcesError) as raised:
        release.check_layouts(
            generator_project, [layout], tmp_path / "c2", components=bundled
        )
    message = str(raised.value)
    assert "holds libx.so.1 (in the y wheel)" in message and "(MPL-2.0)" in message
    assert "libc6" not in message and "requests" not in message
    # Planning without a way to derive is refused rather than silently short.
    with pytest.raises(spec_module.SourcesError, match="no way to derive"):
        release.plan_sources(spec, images)


def test_a_moved_ffmpeg_version_or_an_unreadable_one_fails(generator_project, tmp_path):
    moved = generator_layout(
        tmp_path / "moved", generator_project, generator_layer(b"9.1.0")
    )
    with pytest.raises(spec_module.SourcesError, match="holds ffmpeg 9.1.0"):
        release.check_layouts(
            generator_project, [moved], tmp_path / "c1", components=GEN_COMPONENTS
        )
    layer = generator_layer()
    layer[f"{SITE}/opencv_python.libs/libavutil-9e56afea.so.61.1.102"] = b"no string"
    unreadable = generator_layout(tmp_path / "unreadable", generator_project, layer)
    with pytest.raises(spec_module.SourcesError, match=re.escape(detect.NO_VERSION)):
        release.check_layouts(
            generator_project, [unreadable], tmp_path / "c2", components=GEN_COMPONENTS
        )


def test_a_skip_entry_may_name_an_inventory_component_exactly(
    generator_project, tmp_path
):
    document = generator_document()
    document["notShipped"].append(
        {
            "ecosystem": "python",
            "name": "certifi",
            "groups": ["gen"],
            "reason": "an entry the test needs, with a reason in a sentence.",
        }
    )
    write_spec(generator_project, document)
    layout = generator_layout(tmp_path / "oci", generator_project)
    extra = GEN_COMPONENTS + [
        component("python", "certifi", "2026.11.20", "MPL-2.0", ["gen-ext/runtime"])
    ]
    release.check_layouts(
        generator_project, [layout], tmp_path / "cache", components=extra
    )
    assert spec_module.parse_spec(
        json.dumps(
            {
                **document,
                "notShipped": [
                    {**document["notShipped"][0], "name": "lib (in the x wheel)"}
                ],
            }
        )
    )
    with pytest.raises(spec_module.SourcesError, match="exactly"):
        spec_module.parse_spec(
            json.dumps(
                {
                    **document,
                    "notShipped": [{**document["notShipped"][0], "name": "lib*"}],
                }
            )
        )


def test_an_extension_group_s_sources_go_to_that_extension(generator_project, tmp_path):
    gen = generator_layout(tmp_path / "gen", generator_project)
    main = good_layout(tmp_path / "main", generator_project)
    target = release.ExtensionTarget(
        "gen-ext", "gen-ext", "idp/extensions/gen-ext/1.2.3"
    )
    s3 = FakeS3()
    fetch = fake_fetch(
        {
            **UPSTREAM,
            "https://example.test/svglib-2.6.0.tar.gz": SDIST,
            "https://example.test/ffmpeg-9.0.2.tar.gz": FFMPEG,
            "https://example.test/dompurify-3.5.0.tar.gz": b"a tgz",
        }
    )
    result = release.publish_all_sources(
        s3, "bucket", "idp/9.9.9", generator_project, [main, gen], tmp_path / "cache",
        "9.9.9", fetch=fetch, extensions=[target], web_ui=True, components=GEN_COMPONENTS,
    )  # fmt: skip
    release_files = {p["name"] for p in result.release.manifest["packages"]}
    extension_files = {p["name"] for p in result.extensions[0].manifest["packages"]}
    assert release_files == {"dompurify", "gdbm", "jdk"}
    assert extension_files == {"ffmpeg", "svglib"}
    assert result.extensions[0].manifest["idpVersion"] == "1.2.3"
    assert "idp/extensions/gen-ext/1.2.3/sources/ffmpeg-9.0.2.tar.gz" in s3.objects
    assert not any(k.startswith("idp/9.9.9/sources/ffmpeg") for k in s3.objects)
    assert len(result.manifest_keys) == 2
    # An extension group's image outside its extension's scope is refused.
    stray = write_layout(
        tmp_path / "stray",
        [
            (
                "other/runtime",
                GEN_BASE,
                [generator_layer(), notice_layer(generator_project, "gen")],
            )
        ],
    )
    stray_components = [
        dataclasses_replace(c, images={"other/runtime"}) for c in GEN_COMPONENTS
    ]
    with pytest.raises(spec_module.SourcesError, match="not one of that extension"):
        release.publish_all_sources(
            FakeS3(), "bucket", "idp/9.9.9", generator_project, [stray],
            tmp_path / "cache", "9.9.9", fetch=fetch, extensions=[target],
            components=stray_components,
        )  # fmt: skip


def dataclasses_replace(item, **changes):
    import dataclasses

    return dataclasses.replace(item, **changes)


def test_the_web_ui_is_checked_against_its_group(generator_project):
    spec = spec_module.load_spec(generator_project)
    covered = [
        component("npm", "dompurify", "3.5.0", "(MPL-2.0 OR Apache-2.0)", web_ui=True)
    ]
    assert release.check_web_ui(spec, covered) == []
    uncovered = covered + [
        component("npm", "jszip", "3.10.1", "(MIT OR GPL-3.0-or-later)", web_ui=True),
        component("npm", "react", "19.0.0", "MIT", web_ui=True),
    ]
    problems = release.check_web_ui(spec, uncovered)
    assert len(problems) == 1 and "jszip 3.10.1" in problems[0]
    stale = release.check_web_ui(spec, [])
    assert stale and "does not hold" in stale[0]
    extension = release.check_web_ui(
        spec, covered, "the x extension's UI", extension_ui=True
    )
    assert extension and "the x extension's UI holds dompurify" in extension[0]


def test_stage_writes_the_sources_the_publish_would_upload(generator_project, tmp_path):
    layout = generator_layout(tmp_path / "oci", generator_project)
    fetch = fake_fetch(
        {
            "https://example.test/svglib-2.6.0.tar.gz": SDIST,
            "https://example.test/ffmpeg-9.0.2.tar.gz": FFMPEG,
        }
    )
    document = release.stage_sources(
        generator_project, [layout], tmp_path / "cache", tmp_path / "out", "1.2.3",
        fetch=fetch, components=GEN_COMPONENTS,
    )  # fmt: skip
    out = tmp_path / "out" / "sources"
    assert sorted(p.name for p in out.iterdir()) == [
        "SOURCES-MANIFEST.json", "ffmpeg-9.0.2.tar.gz", "svglib-2.6.0.tar.gz",
    ]  # fmt: skip
    assert (out / "svglib-2.6.0.tar.gz").read_bytes() == SDIST
    assert json.loads((out / "SOURCES-MANIFEST.json").read_text()) == document


# ── Upstream checks at pin time ──────────────────────────────


def _download(
    verify: dict,
    name: str = "pkg-1.0.tar.gz",
    url: str = "https://example.test/pkg-1.0.tar.gz",
):
    return spec_module.Download(name, (url,), "0" * 64, 0, verify)


def test_a_pypi_source_must_match_the_sha256_pypi_publishes(tmp_path):
    path = tmp_path / "pkg-1.0.tar.gz"
    path.write_bytes(SDIST)
    listing = json.dumps(
        {"urls": [{"filename": "pkg-1.0.tar.gz", "digests": {"sha256": _sha(SDIST)}}]}
    ).encode()
    download = _download({"pypi": {"project": "pkg", "version": "1.0"}})
    url = collect.PYPI_RELEASE_URL.format(project="pkg", version="1.0")
    assert "matches" in collect.verify_upstream(
        download, path, fetch=fake_fetch({url: listing})
    )
    path.write_bytes(b"other bytes")
    with pytest.raises(spec_module.SourcesError, match="PyPI publishes"):
        collect.verify_upstream(download, path, fetch=fake_fetch({url: listing}))
    with pytest.raises(spec_module.SourcesError, match="no such file"):
        collect.verify_upstream(
            _download(download.verify, name="other.tar.gz"),
            path,
            fetch=fake_fetch({url: listing}),
        )


def test_an_npm_tarball_must_match_the_registry_s_integrity(tmp_path):
    import base64

    path = tmp_path / "pkg-1.0.tgz"
    path.write_bytes(b"a tgz")
    tarball = "https://registry.npmjs.org/pkg/-/pkg-1.0.tgz"
    integrity = "sha512-" + base64.b64encode(hashlib.sha512(b"a tgz").digest()).decode()
    url = collect.NPM_VERSION_URL.format(package="pkg", version="1.0")
    meta = json.dumps({"dist": {"integrity": integrity, "tarball": tarball}}).encode()
    download = _download(
        {"npm": {"package": "pkg", "version": "1.0"}}, "pkg-1.0.tgz", tarball
    )
    assert "integrity" in collect.verify_upstream(
        download, path, fetch=fake_fetch({url: meta})
    )
    path.write_bytes(b"other")
    with pytest.raises(spec_module.SourcesError, match="npm registry publishes"):
        collect.verify_upstream(download, path, fetch=fake_fetch({url: meta}))


def test_a_file_must_match_the_checksum_upstream_publishes(tmp_path):
    path = tmp_path / "pkg-1.0.tar.gz"
    path.write_bytes(SDIST)
    url = "https://example.test/pkg-1.0.tar.gz.sha1"
    download = _download({"checksum": {"url": url, "algorithm": "sha1"}})
    # The checksum Maven Central publishes, not a security use.
    bare = hashlib.sha1(SDIST, usedforsecurity=False).hexdigest().encode()
    assert "sha1" in collect.verify_upstream(
        download, path, fetch=fake_fetch({url: bare})
    )
    listed = b"%s  pkg-1.0.tar.gz\n%s  other.tar.gz\n" % (bare, b"0" * 40)
    assert collect.verify_upstream(download, path, fetch=fake_fetch({url: listed}))
    wrong = b"%s  other.tar.gz\n" % bare
    with pytest.raises(spec_module.SourcesError, match="no checksum for it"):
        collect.verify_upstream(download, path, fetch=fake_fetch({url: wrong}))


FINGERPRINT = "A" * 40


def test_a_signed_archive_needs_a_good_signature_by_the_pinned_key(tmp_path):
    path = tmp_path / "pkg-1.0.tar.gz"
    path.write_bytes(SDIST)
    verify = {
        "openpgp": {
            "signatureUrl": "https://example.test/pkg.asc",
            "keyUrl": "https://example.test/key.asc",
            "fingerprint": FINGERPRINT,
        }
    }
    seen = []

    def check(file, signature, key, fingerprint):
        seen.append((signature.read_bytes(), key.read_bytes(), fingerprint))
        if signature.read_bytes() != b"good":
            raise spec_module.SourcesError("bad signature")

    upstream = {
        "https://example.test/pkg.asc": b"good",
        "https://example.test/key.asc": b"key",
    }
    assert "good signature" in collect.verify_upstream(
        _download(verify), path, fetch=fake_fetch(upstream), signature_check=check
    )
    assert seen == [(b"good", b"key", FINGERPRINT)]
    upstream["https://example.test/pkg.asc"] = b"forged"
    with pytest.raises(spec_module.SourcesError, match="bad signature"):
        collect.verify_upstream(
            _download(verify), path, fetch=fake_fetch(upstream), signature_check=check
        )
    # The scratch copies of the signature and key are removed either way.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["pkg-1.0.tar.gz"]


class _Run:
    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.calls: list = []

    def __call__(self, argv, **kwargs):
        import subprocess

        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, 2, self.outputs.pop(0), "")


def test_gpg_is_judged_by_its_status_lines_not_its_exit_code(tmp_path, monkeypatch):
    for name in ("f", "sig", "key"):
        (tmp_path / name).write_bytes(b"x")
    monkeypatch.setattr(collect.shutil, "which", lambda _name: "/usr/bin/gpg")
    good = _Run(
        f"[GNUPG:] IMPORT_OK 1 {FINGERPRINT}\n",
        f"[GNUPG:] GOODSIG X name\n[GNUPG:] VALIDSIG {'B' * 40} 2026 1 0 4 0 1 10 00 {FINGERPRINT}\n",
    )
    monkeypatch.setattr(collect.subprocess, "run", good)
    collect.gpg_signature_check(
        tmp_path / "f", tmp_path / "sig", tmp_path / "key", FINGERPRINT
    )
    assert all("--no-autostart" in argv for argv in good.calls)
    other_key = _Run(f"[GNUPG:] IMPORT_OK 1 {'C' * 40}\n")
    monkeypatch.setattr(collect.subprocess, "run", other_key)
    with pytest.raises(spec_module.SourcesError, match="is not the key"):
        collect.gpg_signature_check(
            tmp_path / "f", tmp_path / "sig", tmp_path / "key", FINGERPRINT
        )
    revoked = _Run(
        f"[GNUPG:] IMPORT_OK 1 {FINGERPRINT}\n",
        f"[GNUPG:] REVKEYSIG X name\n[GNUPG:] VALIDSIG {'B' * 40} 2026 1 0 4 0 1 10 00 {FINGERPRINT}\n",
    )
    monkeypatch.setattr(collect.subprocess, "run", revoked)
    with pytest.raises(spec_module.SourcesError, match="REVKEYSIG"):
        collect.gpg_signature_check(
            tmp_path / "f", tmp_path / "sig", tmp_path / "key", FINGERPRINT
        )


def test_pin_checks_a_new_download_against_upstream_before_recording_it(
    generator_project, tmp_path
):
    document = generator_document()
    entry = next(p for p in document["packages"] if p["name"] == "svglib")
    entry["sha256"] = entry["downloads"][0]["sha256"] = cli.ZERO
    entry["size"] = entry["downloads"][0]["size"] = 0
    write_spec(generator_project, document)
    url = collect.PYPI_RELEASE_URL.format(project="svglib", version="2.6.0")
    upstream = {
        **UPSTREAM,
        "https://example.test/svglib-2.6.0.tar.gz": SDIST,
        "https://example.test/ffmpeg-9.0.2.tar.gz": FFMPEG,
        "https://example.test/dompurify-3.5.0.tar.gz": b"a tgz",
    }
    wrong = json.dumps(
        {"urls": [{"filename": "svglib-2.6.0.tar.gz", "digests": {"sha256": "1" * 64}}]}
    ).encode()
    with pytest.raises(spec_module.SourcesError, match="PyPI publishes"):
        cli.pin(
            generator_project,
            tmp_path / "dl",
            fetch=fake_fetch({**upstream, url: wrong}),
        )
    assert cli.ZERO in (generator_project / spec_module.SPEC_FILE).read_text()
    right = json.dumps(
        {
            "urls": [
                {"filename": "svglib-2.6.0.tar.gz", "digests": {"sha256": _sha(SDIST)}}
            ]
        }
    ).encode()
    pinned = cli.pin(
        generator_project, tmp_path / "dl", fetch=fake_fetch({**upstream, url: right})
    )
    assert pinned and "matches the SHA-256 PyPI publishes" in pinned[0]
    assert _sha(SDIST) in (generator_project / spec_module.SPEC_FILE).read_text()
    assert cli.verify(
        generator_project, tmp_path / "dl", fetch=fake_fetch({**upstream, url: right})
    )


def test_a_contains_archive_check_reads_the_member(tmp_path):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        data = b'#define PY_VERSION "3.12.16"\n'
        info = tarfile.TarInfo("Python-3.12.16/Include/patchlevel.h")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    archive = tmp_path / "a.tar.gz"
    archive.write_bytes(raw.getvalue())
    document = generator_document()
    entry = document["packages"][0]
    entry["archiveCheck"] = {
        "member": "Python-3.12.16/Include/patchlevel.h",
        "contains": '"3.12.16"',
    }
    package = spec_module.parse_spec(json.dumps(document)).packages[0]
    collect.check_archive(package, archive)
    entry["archiveCheck"]["contains"] = '"3.12.17"'
    package = spec_module.parse_spec(json.dumps(document)).packages[0]
    with pytest.raises(spec_module.SourcesError, match="does not hold"):
        collect.check_archive(package, archive)


# ── The notice's claim, and the bundled-library attribution ──


def test_the_notice_claims_a_published_source_by_class_and_the_list_that_backs_it():
    listing = (
        "  certifi 2026.11.20\n  cpython 3.12.16\n"
        "    in this image: opencv_python.libs/ (libavcodec, libQt5Core)\n"
    )
    built = notice_module.build(
        version="1", components=[], texts={},
        sources_lists={"img": listing, notice_module.WEB_UI_SOURCES: "  dompurify 3.5.0\n"},
    )  # fmt: skip
    claimed = [
        component("python", "certifi", "2026.11.20", "MPL-2.0", ["img"]),
        component("runtime", "CPython", "3.12.16", "PSF-2.0", ["img"]),
        component(
            "native-library",
            "libavcodec.so.63.1.102 (in the opencv_python wheel)",
            "",
            "LGPL-2.1",
            ["img"],
        ),
        component(
            "native-library",
            "libQt5Core.so.5.15.19 (in the opencv_python wheel)",
            "",
            "LGPL-3.0",
            ["img"],
        ),
        component("npm", "dompurify", "3.5.0", "(MPL-2.0 OR Apache-2.0)", web_ui=True),
    ]
    assert all(built.source_published(c) for c in claimed)
    unclaimed = [
        component("python", "certifi", "2024.8.30", "MPL-2.0", ["img"]),  # not listed
        component("python", "requests", "2.32.3", "Apache-2.0", ["img"]),  # no class
        component("python", "certifi", "2026.11.20", "MPL-2.0", ["bare"]),  # no list
        component("npm", "jszip", "3.10.1", "(MIT OR GPL-3.0-or-later)", web_ui=True),
    ]
    assert not any(built.source_published(c) for c in unclaimed)


def test_ffmpeg_and_qt_libraries_take_their_project_s_section():
    text = (
        "OpenCV library is redistributed within opencv-python package.\n"
        "Apache License, Version 2.0\n"
        "------------------------------------------------------------------------\n"
        "FFmpeg is redistributed within all opencv-python packages.\n"
        "GNU LESSER GENERAL PUBLIC LICENSE Version 2.1\n"
        "------------------------------------------------------------------------\n"
        "Qt 5 is redistributed within non-headless opencv-python packages.\n"
        "GNU LESSER GENERAL PUBLIC LICENSE Version 3\n"
    )
    sections = library_sections(text)
    assert _section_for("avcodec", sections).lstrip().startswith("FFmpeg")
    assert _section_for("swscale", sections).lstrip().startswith("FFmpeg")
    assert _section_for("qt5core", sections).lstrip().startswith("Qt 5")


def test_the_sdk_operation_refuses_an_extension_ui_with_a_class_component(
    generator_project, tmp_path
):
    from idp_sdk.operations.publish import PublishOperation

    operation = PublishOperation.__new__(PublishOperation)
    ui = [
        component("npm", "dompurify", "3.5.0", "(MPL-2.0 OR Apache-2.0)", web_ui=True)
    ]
    problems = operation.check_ui_sources(
        str(generator_project), ui, "the x extension's UI"
    )
    assert problems and "the x extension's UI holds dompurify 3.5.0" in problems[0]
    permissive = [component("npm", "react", "19.0.0", "MIT", web_ui=True)]
    assert (
        operation.check_ui_sources(
            str(generator_project), permissive, "the x extension's UI"
        )
        == []
    )
    # A checkout without the spec publishes no sources, so it checks nothing.
    assert operation.check_ui_sources(str(tmp_path), ui, "the x extension's UI") == []


def test_the_publisher_targets_each_bundled_extension_s_own_sources(
    tmp_path, monkeypatch
):
    for name, feature_id, version in (
        ("gen-dir", "gen-ext", "1.2.3"),
        ("left", "left-ext", "1.0.0"),
    ):
        (tmp_path / name).mkdir()
        (tmp_path / name / "feature.yaml").write_text(
            f"featureId: {feature_id}\nversion: {version}\n", encoding="utf-8"
        )
    pub = _idp_publisher(FakeS3())
    monkeypatch.setattr(
        pub,
        "_bundled_feature_dirs",
        lambda: [
            str(tmp_path / "gen-dir"),
            str(tmp_path / "left"),
            str(tmp_path / "missing"),
        ],
    )
    pub.extensions_left_out = ["left"]
    assert pub.extension_source_targets() == [
        release.ExtensionTarget("gen-dir", "gen-ext", "idp/extensions/gen-ext/1.2.3")
    ]


def test_the_publisher_refuses_a_web_ui_whose_class_component_has_no_source(
    generator_project, monkeypatch
):
    from types import SimpleNamespace

    monkeypatch.chdir(generator_project)
    pub = _idp_publisher(FakeS3())
    pub.sources_mode = "on"
    covered = [
        component("npm", "dompurify", "3.5.0", "(MPL-2.0 OR Apache-2.0)", web_ui=True)
    ]
    pub.check_web_ui_sources(SimpleNamespace(components=covered))
    uncovered = covered + [
        component("npm", "jszip", "3.10.1", "(MIT OR GPL-3.0-or-later)", web_ui=True)
    ]
    with pytest.raises(Exception, match="jszip 3.10.1"):
        pub.check_web_ui_sources(SimpleNamespace(components=uncovered))
    pub.sources_mode = "off"
    pub.check_web_ui_sources(SimpleNamespace(components=uncovered))
    assert pub.web_ui_sources_list() == ""
    pub.sources_mode = "on"
    assert "dompurify 3.5.0" in pub.web_ui_sources_list()


GEN_UPSTREAM = {
    **UPSTREAM,
    "https://example.test/svglib-2.6.0.tar.gz": SDIST,
    "https://example.test/ffmpeg-9.0.2.tar.gz": FFMPEG,
    "https://example.test/dompurify-3.5.0.tar.gz": b"a tgz",
}


def test_the_publisher_writes_a_bundled_extension_s_own_sources(
    generator_project, tmp_path, monkeypatch
):
    from types import SimpleNamespace

    layout = generator_project / ".aws-sam" / "images" / "oci"
    write_layout(
        layout,
        [
            (
                "fn-a",
                PYTHON_BASE,
                [python_base_layer(), notice_layer(generator_project, "lambda-python")],
            ),
            (
                "gen-ext/runtime",
                GEN_BASE,
                [generator_layer(), notice_layer(generator_project, "gen")],
            ),
        ],
    )
    monkeypatch.chdir(generator_project)
    monkeypatch.setattr(collect, "http_fetch", fake_fetch(GEN_UPSTREAM))
    s3 = FakeS3()
    pub = _idp_publisher(s3)
    pub.third_party_images_found = SimpleNamespace(
        inventory=SimpleNamespace(components=GEN_COMPONENTS)
    )
    target = release.ExtensionTarget(
        "gen-ext", "gen-ext", "idp/extensions/gen-ext/1.2.3"
    )
    monkeypatch.setattr(pub, "extension_source_targets", lambda: [target])
    pub.publish_third_party_sources()
    assert "idp/extensions/gen-ext/1.2.3/sources/SOURCES-MANIFEST.json" in s3.objects
    assert "idp/0.7.1/sources/dompurify-3.5.0.tar.gz" in s3.objects
    assert [u.manifest_key for u in pub.extension_sources_uploads] == [
        "idp/extensions/gen-ext/1.2.3/sources/SOURCES-MANIFEST.json"
    ]
    assert "idp/extensions/gen-ext/1.2.3" in pub.console.file.getvalue()


def test_the_command_line_verifies_and_stages(
    generator_project, tmp_path, monkeypatch, capsys
):
    url = collect.PYPI_RELEASE_URL.format(project="svglib", version="2.6.0")
    listing = json.dumps(
        {
            "urls": [
                {"filename": "svglib-2.6.0.tar.gz", "digests": {"sha256": _sha(SDIST)}}
            ]
        }
    ).encode()
    monkeypatch.setattr(
        collect, "http_fetch", fake_fetch({**GEN_UPSTREAM, url: listing})
    )
    base = [
        "--project-dir",
        str(generator_project),
        "--cache-dir",
        str(tmp_path / "cache"),
    ]
    assert cli.main([*base, "verify"]) == 0
    assert "matches the SHA-256 PyPI publishes" in capsys.readouterr().out
    layout = generator_layout(tmp_path / "oci", generator_project)
    monkeypatch.setattr(
        release, "inventory_components", lambda *_a, **_k: GEN_COMPONENTS
    )
    stage = tmp_path / "stage"
    assert (
        cli.main(
            [*base, "scan", str(layout), "--stage", str(stage), "--version", "1.2.3"]
        )
        == 0
    )
    out = capsys.readouterr().out
    assert (
        "sources/ffmpeg-9.0.2.tar.gz" in out
        and (stage / "sources" / "SOURCES-MANIFEST.json").is_file()
    )


def test_pin_reports_a_download_no_address_serves(generator_project, tmp_path):
    document = generator_document()
    entry = next(p for p in document["packages"] if p["name"] == "svglib")
    entry["sha256"] = entry["downloads"][0]["sha256"] = cli.ZERO
    entry["size"] = entry["downloads"][0]["size"] = 0
    write_spec(generator_project, document)
    with pytest.raises(spec_module.SourcesError, match="no URL could be fetched"):
        cli.pin(generator_project, tmp_path / "dl", fetch=fake_fetch({}))


def test_an_upstream_listing_that_is_not_json_or_lacks_the_integrity_is_refused(
    tmp_path,
):
    path = tmp_path / "pkg-1.0.tgz"
    path.write_bytes(b"a tgz")
    pypi = _download({"pypi": {"project": "pkg", "version": "1.0"}})
    pypi_url = collect.PYPI_RELEASE_URL.format(project="pkg", version="1.0")
    with pytest.raises(spec_module.SourcesError, match="is not JSON"):
        collect.verify_upstream(pypi, path, fetch=fake_fetch({pypi_url: b"<html>"}))
    tarball = "https://registry.npmjs.org/pkg/-/pkg-1.0.tgz"
    npm = _download(
        {"npm": {"package": "pkg", "version": "1.0"}}, "pkg-1.0.tgz", tarball
    )
    npm_url = collect.NPM_VERSION_URL.format(package="pkg", version="1.0")
    with pytest.raises(spec_module.SourcesError, match="is not JSON"):
        collect.verify_upstream(npm, path, fetch=fake_fetch({npm_url: b"<html>"}))
    sha1 = json.dumps({"dist": {"shasum": "x", "tarball": tarball}}).encode()
    with pytest.raises(spec_module.SourcesError, match="no sha512 integrity"):
        collect.verify_upstream(npm, path, fetch=fake_fetch({npm_url: sha1}))
    import base64

    integrity = "sha512-" + base64.b64encode(hashlib.sha512(b"a tgz").digest()).decode()
    elsewhere = json.dumps(
        {"dist": {"integrity": integrity, "tarball": "https://elsewhere.test/pkg.tgz"}}
    ).encode()
    with pytest.raises(spec_module.SourcesError, match="does not list"):
        collect.verify_upstream(npm, path, fetch=fake_fetch({npm_url: elsewhere}))
    assert "no upstream check" in collect.verify_upstream(_download(None), path)


def test_a_signature_cannot_be_checked_without_gpg(tmp_path, monkeypatch):
    monkeypatch.setattr(collect.shutil, "which", lambda _name: None)
    with pytest.raises(spec_module.SourcesError, match="gpg is not installed"):
        collect.gpg_signature_check(
            tmp_path / "f", tmp_path / "s", tmp_path / "k", FINGERPRINT
        )


def test_the_sdk_ui_check_reports_a_malformed_spec(generator_project):
    from idp_sdk.operations.publish import PublishOperation

    (generator_project / spec_module.SPEC_FILE).write_text("{}")
    operation = PublishOperation.__new__(PublishOperation)
    problems = operation.check_ui_sources(
        str(generator_project), [], "the x extension's UI"
    )
    assert problems and "schemaVersion" in problems[0]


def test_a_retired_package_covers_an_older_release_and_is_in_no_current_notice(
    generator_project, tmp_path
):
    document = generator_document()
    retired = json.loads(json.dumps(document["packages"][0]))
    retired.update(
        name="old-provider",
        version="1.0.0",
        retiredAfter="0.7.0",
        licenceFiles=[],
        covers=[{"kind": "binary", "name": "old-provider"}],
    )
    retired["downloads"][0]["name"] = "old-provider-1.0.0.src.rpm"
    document["packages"].append(retired)
    spec = spec_module.parse_spec(json.dumps(document))
    package = next(p for p in spec.packages if p.name == "old-provider")
    assert package.retired_after == "0.7.0"
    assert "old-provider" not in spec_module.render_notice(spec, "lambda-python")
    assert package not in spec.for_group("lambda-python", current=True)
    # No current image holds it, and that is not a stale entry.
    write_spec(generator_project, document)
    layout = good_layout(tmp_path / "oci", generator_project)
    release.check_layouts(
        generator_project, [layout], tmp_path / "cache", components=[]
    )
    # An older release's image that holds it is covered.
    old = component("binary", "old-provider", "1.0.0", "MPL-2.0", ["fn-a"])
    _spec, images = release.check_layouts(
        generator_project, [layout], tmp_path / "c2", components=[old], notices=True
    )
    assert "old-provider" in {p.name for p in detect.held_packages(_spec, images)}
    with pytest.raises(spec_module.SourcesError, match="release version"):
        spec_module.parse_spec(
            json.dumps({**document, "packages": [{**retired, "retiredAfter": "next"}]})
        )


def test_an_extension_s_images_alone_are_checked_without_group_completeness(
    generator_project, tmp_path
):
    spec = spec_module.load_spec(generator_project)
    image = detect.ImageFindings("ext/fn", "lambda-python", "lambda-python", ())
    assert detect.check_images(spec, [image], notices=False, complete=False) == []
    assert any(
        "which none of the layout's" in p
        for p in detect.check_images(spec, [image], notices=False)
    )


CERTIFI = b"a certifi sdist"


def _with_certifi(document: dict) -> dict:
    document["packages"].append(
        {
            "name": "certifi",
            "version": "2026.11.20",
            "ecosystem": "pypi",
            "licence": "MPL-2.0",
            "groups": ["lambda-python"],
            "ext": "tar.gz",
            "sha256": _sha(CERTIFI),
            "size": len(CERTIFI),
            "downloads": [
                {
                    "name": "certifi-2026.11.20.tar.gz",
                    "urls": ["https://example.test/certifi-2026.11.20.tar.gz"],
                    "sha256": _sha(CERTIFI),
                    "size": len(CERTIFI),
                }
            ],
            "covers": [{"kind": "python", "name": "certifi"}],
        }
    )
    return document


def test_an_extension_holding_none_of_the_host_s_components_publishes_cleanly(
    tmp_path,
):
    """The host's spec lists gdbm and certifi for the Lambda Python images and skips
    xz there; an extension whose one Lambda Python image holds none of them is
    neither missing those packages nor holding a stale skip entry."""
    project = write_project(tmp_path / "host", _with_certifi(spec_document()))
    layout = write_layout(
        tmp_path / "oci",
        [("market-ext/fn", PYTHON_BASE, [{}, notice_layer(project, "lambda-python")])],
    )
    s3 = FakeS3()
    result = release.publish_release_sources(
        s3, "bucket", "ext/1.0.0", project, [layout], tmp_path / "cache", "1.0.0",
        fetch=fake_fetch({}), components=[],
    )  # fmt: skip
    assert result is None and s3.objects == {}
    # The same layout checked as a whole release is incomplete, as it should be.
    with pytest.raises(spec_module.SourcesError, match="none of the layout's"):
        release.check_layouts(project, [layout], tmp_path / "c2", components=[])


def test_an_extension_holding_certifi_gets_certifi_s_source(tmp_path):
    project = write_project(tmp_path / "host", _with_certifi(spec_document()))
    layout = write_layout(
        tmp_path / "oci",
        [("market-ext/fn", PYTHON_BASE, [{}, notice_layer(project, "lambda-python")])],
    )
    held = [component("python", "certifi", "2026.11.20", "MPL-2.0", ["market-ext/fn"])]
    s3 = FakeS3()
    result = release.publish_release_sources(
        s3, "bucket", "ext/1.0.0", project, [layout], tmp_path / "cache", "1.0.0",
        fetch=fake_fetch({"https://example.test/certifi-2026.11.20.tar.gz": CERTIFI}),
        components=held,
    )  # fmt: skip
    assert result is not None
    assert [p["name"] for p in result.manifest["packages"]] == ["certifi"]
    assert s3.objects["ext/1.0.0/sources/certifi-2026.11.20.tar.gz"][0] == CERTIFI
    # A class component the host spec does not cover still fails the extension.
    other = [component("python", "certifi", "2027.1.1", "MPL-2.0", ["market-ext/fn"])]
    with pytest.raises(spec_module.SourcesError, match="certifi 2027.1.1"):
        release.publish_release_sources(
            FakeS3(), "bucket", "ext/1.0.0", project, [layout], tmp_path / "c3",
            "1.0.0", fetch=fake_fetch({}), components=other,
        )  # fmt: skip


# ── Sources derived from upstream, for an image on any base ──

from idp_sdk._core.sources import upstream  # noqa: E402

UV_BASE = "sha256:" + "6" * 64
PY313 = b"a cpython 3.13.11 archive"


def _pypi_listing(name, version, data, filename=None):
    filename = filename or f"{name}-{version}.tar.gz"
    return json.dumps(
        {
            "urls": [
                {
                    "packagetype": "bdist_wheel",
                    "filename": f"{name}-{version}-py3-none-any.whl",
                },
                {
                    "packagetype": "sdist",
                    "filename": filename,
                    "url": f"https://files.example.test/{filename}",
                    "digests": {"sha256": _sha(data)},
                    "size": len(data),
                },
            ]
        }
    ).encode()


def _good_signature(path, signature, key, fingerprint):
    assert signature.read_bytes() == b"signature" and key.read_bytes() == b"key"
    assert fingerprint == upstream.CPYTHON_SIGNERS["3.13"][0]


CPYTHON_UPSTREAM = {
    "https://www.python.org/ftp/python/3.13.11/Python-3.13.11.tar.xz": PY313,
    "https://www.python.org/ftp/python/3.13.11/Python-3.13.11.tar.xz.asc": b"signature",
    upstream.CPYTHON_SIGNERS["3.13"][1]: b"key",
}


def test_an_image_on_a_base_no_group_names_gets_its_cpython_and_certifi_derived(
    tmp_path,
):
    """An extension image on its own Debian Python base (no group of the host spec,
    no spec in the extension) holding CPython 3.13.11 and certifi publishes both
    sources, fetched from python.org and PyPI and checked against them."""
    project = write_project(tmp_path / "host")
    layout = write_layout(tmp_path / "oci", [("auto-optimizer/agent", UV_BASE, [{}])])
    held = [
        component("runtime", "CPython", "3.13.11", "PSF-2.0", ["auto-optimizer/agent"]),
        component("python", "certifi", "2026.11.20", "License: MPL-2.0", ["auto-optimizer/agent"]),
        component("native-library", "icu (in the pypdfium2 wheel)", "", "Unicode-3.0 OR ICU", ["auto-optimizer/agent"]),
    ]  # fmt: skip
    fetch = fake_fetch(
        {
            **CPYTHON_UPSTREAM,
            collect.PYPI_RELEASE_URL.format(project="certifi", version="2026.11.20"): _pypi_listing("certifi", "2026.11.20", CERTIFI),
            "https://files.example.test/certifi-2026.11.20.tar.gz": CERTIFI,
        }
    )  # fmt: skip
    s3 = FakeS3()
    result = release.publish_release_sources(
        s3, "bucket", "ext/0.2.1", project, [layout], tmp_path / "cache", "0.2.1",
        fetch=fetch, components=held, signature_check=_good_signature,
    )  # fmt: skip
    files = {p["name"]: p["files"][0] for p in result.manifest["packages"]}
    assert set(files) == {"certifi", "cpython"}
    assert files["cpython"]["sha256"] == _sha(PY313)
    assert s3.objects["ext/0.2.1/sources/cpython-3.13.11.tar.xz"][0] == PY313
    assert s3.objects["ext/0.2.1/sources/certifi-2026.11.20.tar.gz"][0] == CERTIFI


def test_a_derived_source_that_does_not_match_its_upstream_fails_naming_it(tmp_path):
    project = write_project(tmp_path / "host")
    layout = write_layout(tmp_path / "oci", [("ext/agent", UV_BASE, [{}])])
    held = [component("python", "certifi", "2026.11.20", "MPL-2.0", ["ext/agent"])]
    fetch = fake_fetch(
        {
            collect.PYPI_RELEASE_URL.format(project="certifi", version="2026.11.20"): _pypi_listing("certifi", "2026.11.20", CERTIFI),
            "https://files.example.test/certifi-2026.11.20.tar.gz": b"other bytes",
        }
    )  # fmt: skip
    s3 = FakeS3()
    with pytest.raises(spec_module.SourcesError, match="certifi 2026.11.20"):
        release.publish_release_sources(
            s3, "bucket", "ext/1", project, [layout], tmp_path / "cache", "1",
            fetch=fetch, components=held,
        )  # fmt: skip
    assert s3.objects == {}


def test_a_component_no_rule_derives_still_needs_a_pinned_source(tmp_path):
    project = write_project(tmp_path / "host")
    layout = write_layout(tmp_path / "oci", [("ext/agent", UV_BASE, [{}])])
    held = [
        component(
            "native-library",
            "libav.so.1 (in the x wheel)",
            "",
            "LGPL-2.1",
            ["ext/agent"],
        )
    ]
    with pytest.raises(spec_module.SourcesError, match="libav.so.1") as raised:
        release.check_layouts(project, [layout], tmp_path / "cache", components=held)
    assert "pin --help" not in str(raised.value)
    assert "docs/deployment.md" in str(raised.value)


def test_upstream_derives_npm_and_maven_and_refuses_what_it_cannot_check(tmp_path):
    import base64

    tgz = b"an npm tarball"
    npm_meta = json.dumps(
        {
            "dist": {
                "tarball": "https://registry.npmjs.org/pkg/-/pkg-1.0.0.tgz",
                "integrity": "sha512-"
                + base64.b64encode(hashlib.sha512(tgz).digest()).decode(),
            }
        }
    ).encode()
    jar = b"a sources jar"
    base = "https://repo1.maven.org/maven2/org/example/lib/2.0"
    fetch = fake_fetch(
        {
            collect.NPM_VERSION_URL.format(package="pkg", version="1.0.0"): npm_meta,
            "https://registry.npmjs.org/pkg/-/pkg-1.0.0.tgz": tgz,
            f"{base}/lib-2.0-sources.jar": jar,
            f"{base}/lib-2.0-sources.jar.sha1": hashlib.sha1(jar, usedforsecurity=False).hexdigest().encode(),
        }
    )  # fmt: skip
    npm = upstream.derive(
        detect.Finding("pkg", "1.0.0", "x", "npm", licence="MPL-2.0"), tmp_path, fetch
    )
    assert npm.sha256 == _sha(tgz) and npm.file_name == "pkg-1.0.0.tgz"
    maven = upstream.derive(
        detect.Finding("org.example:lib", "2.0", "x", "maven", licence="EPL-2.0"),
        tmp_path,
        fetch,
    )
    assert maven.sha256 == _sha(jar) and maven.ext == "sources.jar"
    no_sdist = json.dumps(
        {"urls": [{"packagetype": "bdist_wheel", "filename": "w.whl"}]}
    ).encode()
    with pytest.raises(spec_module.SourcesError, match="no source distribution"):
        upstream.derive(
            detect.Finding("wheelonly", "1.0", "x", "python", licence="LGPL-3.0"),
            tmp_path,
            fake_fetch(
                {
                    collect.PYPI_RELEASE_URL.format(
                        project="wheelonly", version="1.0"
                    ): no_sdist
                }
            ),
        )
    with pytest.raises(spec_module.SourcesError, match="Sigstore"):
        upstream.derive(
            detect.Finding("CPython", "3.14.2", "x", "runtime", licence="PSF-2.0"),
            tmp_path,
            fake_fetch({}),
        )
    assert upstream.derivable("runtime", "CPython", "3.13.11")
    assert not upstream.derivable("runtime", "Java runtime", "21.0.1")
    assert not upstream.derivable("python", "x", "")
    assert not upstream.derivable("native-library", "libx.so", "1")


def test_icu_s_licence_file_reads_as_unicode_not_gpl():
    """ICU's licence file ends with the GPL of its Autoconf build scripts, which no
    binary contains; named from the text, ICU is Unicode-3.0 OR ICU."""
    from idp_sdk._core.third_party import licences

    text = (
        "UNICODE LICENSE V3\n\nCOPYRIGHT AND PERMISSION NOTICE\n"
        "Permission is hereby granted, free of charge, to any person obtaining a copy\n"
        "\n----------------------------------------------------------------------\n\n"
        "ICU License - ICU 1.8.1 to ICU 57.1\n"
        "\n----------------------------------------------------------------------\n\n"
        "File: config.guess (only for ICU4C)\n"
        "under the terms of the GNU General Public License as published by the Free\n"
        "Software Foundation; either version 3 of the License, or (at your option)\n"
        "As a special exception to the GNU General Public License, if you distribute\n"
        "this file as part of a program that contains a configuration script\n"
        "generated by Autoconf, you may include it under the same terms.\n"
    )
    named = licences.identify_all(text)
    assert "GPL" not in named and "Unicode" in named
    assert not licences.source_published_class("native-library", named)


def test_the_publisher_checks_the_web_ui_lockfile_before_uploading_sources(
    generator_project, monkeypatch
):
    monkeypatch.chdir(generator_project)
    pub = _idp_publisher(FakeS3())
    pub.sources_mode = "on"
    pub.check_web_ui_lockfile_sources()  # no lockfile: nothing to check
    ui = generator_project / "src" / "ui"
    ui.mkdir(parents=True)
    lock = {
        "name": "ui",
        "lockfileVersion": 3,
        "packages": {
            "": {"name": "ui", "version": "1.0.0"},
            "node_modules/dompurify": {
                "version": "3.5.0",
                "license": "(MPL-2.0 OR Apache-2.0)",
                "resolved": "https://registry.npmjs.org/dompurify/-/dompurify-3.5.0.tgz",
                "integrity": "sha512-AAAA",
            },
        },
    }
    (ui / "package-lock.json").write_text(json.dumps(lock))
    pub.check_web_ui_lockfile_sources()
    lock["packages"]["node_modules/jszip"] = {
        "version": "3.10.1",
        "license": "(MIT OR GPL-3.0-or-later)",
        "resolved": "https://registry.npmjs.org/jszip/-/jszip-3.10.1.tgz",
        "integrity": "sha512-AAAA",
    }
    (ui / "package-lock.json").write_text(json.dumps(lock))
    with pytest.raises(Exception, match="jszip 3.10.1"):
        pub.check_web_ui_lockfile_sources()
    (generator_project / spec_module.SPEC_FILE).write_text("{}")
    with pytest.raises(Exception, match="schemaVersion"):
        pub.check_web_ui_lockfile_sources()


def test_the_sdk_ui_check_reads_the_ui_lockfile_when_given_no_components(
    generator_project, tmp_path
):
    from idp_sdk.operations.publish import PublishOperation

    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "package-lock.json").write_text(
        json.dumps(
            {
                "name": "ui",
                "lockfileVersion": 3,
                "packages": {
                    "": {"name": "ui", "version": "1.0.0"},
                    "node_modules/jszip": {
                        "version": "3.10.1",
                        "license": "(MIT OR GPL-3.0-or-later)",
                        "resolved": "https://registry.npmjs.org/jszip/-/jszip-3.10.1.tgz",
                        "integrity": "sha512-AAAA",
                    },
                },
            }
        )
    )
    operation = PublishOperation.__new__(PublishOperation)
    problems = operation.check_ui_sources(
        str(generator_project), None, "the x extension's UI", ui_project=str(ui)
    )
    assert problems and "jszip 3.10.1" in problems[0]
    assert operation.check_ui_sources(str(generator_project), None, "x") == []
