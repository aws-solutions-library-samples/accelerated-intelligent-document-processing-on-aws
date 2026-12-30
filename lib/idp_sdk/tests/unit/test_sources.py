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
        ("corretto", ("lambda-java",)),
        ("gdbm", ("lambda-python",)),
        ("libxcrypt", ("lambda-python",)),
        ("readline", ("lambda-python",)),
    }
    for group in spec.groups:
        assert spec.group_for_base(spec.groups[group]["baseImage"]) == group
        assert spec.groups[group]["baseImage"] in LOCK["images"]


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
        ("sqlite", ("lambda-python",)),
        ("xz", ("lambda-python",)),
    ]
