# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""`scripts/images_smoke.py` (`make images-smoke`): its checks, without Docker.

The script's build runs only where Docker is; what is tested here is that its
verdicts are right: a missing daemon is a skip locally and a failure where CI
requires Docker, and the layer check finds a host path, a stale or dangling RECORD
row and a missing pin.
"""

import base64
import gzip
import hashlib
import importlib.util
import io
import json
import sys
import tarfile
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "images_smoke.py"


@pytest.fixture(scope="module")
def smoke():
    spec = importlib.util.spec_from_file_location("images_smoke_under_test", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _layer(files):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return gzip.compress(raw.getvalue(), mtime=0)


def _store(tmp_path, files):
    blob = _layer(files)
    digest = hashlib.sha256(blob).hexdigest()
    (tmp_path / "blobs" / "sha256").mkdir(parents=True)
    (tmp_path / "blobs" / "sha256" / digest).write_bytes(blob)
    return [{"digest": f"sha256:{digest}", "size": len(blob)}]


def test_a_missing_daemon_is_a_skip_locally(smoke, monkeypatch, capsys):
    monkeypatch.setattr(smoke, "docker_available", lambda: False)
    monkeypatch.delenv("IMAGES_SMOKE_REQUIRE_DOCKER", raising=False)
    assert smoke.main() == 0
    assert capsys.readouterr().out.startswith("SKIPPED")


def test_a_missing_daemon_fails_where_docker_is_required(smoke, monkeypatch, capsys):
    monkeypatch.setattr(smoke, "docker_available", lambda: False)
    monkeypatch.setenv("IMAGES_SMOKE_REQUIRE_DOCKER", "1")
    assert smoke.main() == 1
    assert capsys.readouterr().out.startswith("FAILED")


def _record_hash(data):
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
    return "sha256=" + digest.decode()


SCRIPT_BYTES = b"#!/var/lang/bin/python3.12\nimport boto3\n"
METADATA = b"Name: boto3\n"


def _record(script=SCRIPT_BYTES):
    rows = [
        f"bin/tool,{_record_hash(script)},{len(script)}",
        f"boto3-1.0.dist-info/METADATA,{_record_hash(METADATA)},{len(METADATA)}",
        "boto3-1.0.dist-info/RECORD,,",
    ]
    return ("\n".join(rows) + "\n").encode()


def test_a_clean_image_has_no_layer_findings(smoke, tmp_path):
    layers = _store(
        tmp_path,
        {
            "var/task/index.py": b"X = 1\n",
            "var/task/bin/tool": SCRIPT_BYTES,
            "var/task/boto3-1.0.dist-info/METADATA": METADATA,
            "var/task/boto3-1.0.dist-info/RECORD": _record(),
        },
    )
    record = {
        "key": "k",
        "recipe": "python",
        "layers": layers,
        "lock": {"pins": ["boto3==1.0"]},
    }
    assert smoke.layer_findings(tmp_path, [record]) == []


def test_a_host_path_and_a_missing_pin_are_both_found(smoke, tmp_path):
    layers = _store(
        tmp_path,
        {"var/task/bin/tool": b"#!" + sys.executable.encode() + b"\n"},
    )
    record = {
        "key": "k",
        "recipe": "python",
        "layers": layers,
        "lock": {"pins": ["boto3==1.0"]},
    }
    findings = smoke.layer_findings(tmp_path, [record])
    assert any("holds" in f and "bin/tool" in f for f in findings)
    assert any("boto3==1.0 is in the lock but not installed" in f for f in findings)


def test_a_record_row_left_as_uv_wrote_it_is_found(smoke, tmp_path):
    """The script was rewritten, its RECORD row still hashes the host-path version."""
    as_installed = (
        b"#!/bin/sh\n'''exec' '/long/host/path/python' \"$0\" \"$@\"\n' '''\n"
    )
    layers = _store(
        tmp_path,
        {
            "var/task/bin/tool": SCRIPT_BYTES,
            "var/task/boto3-1.0.dist-info/METADATA": METADATA,
            "var/task/boto3-1.0.dist-info/RECORD": _record(as_installed),
        },
    )
    record = {"key": "k", "recipe": "python", "layers": layers, "lock": {}}
    assert smoke.layer_findings(tmp_path, [record]) == [
        "k: var/task/boto3-1.0.dist-info/RECORD lists bin/tool"
        " with a hash its content does not have"
    ]


def test_a_record_row_with_the_right_hash_and_a_wrong_size_is_found(smoke, tmp_path):
    wrong_size = _record().replace(
        f",{len(SCRIPT_BYTES)}\n".encode(), f",{len(SCRIPT_BYTES) + 1}\n".encode(), 1
    )
    layers = _store(
        tmp_path,
        {
            "var/task/bin/tool": SCRIPT_BYTES,
            "var/task/boto3-1.0.dist-info/METADATA": METADATA,
            "var/task/boto3-1.0.dist-info/RECORD": wrong_size,
        },
    )
    record = {"key": "k", "recipe": "python", "layers": layers, "lock": {}}
    assert smoke.layer_findings(tmp_path, [record]) == [
        "k: var/task/boto3-1.0.dist-info/RECORD lists bin/tool with size "
        f"{len(SCRIPT_BYTES) + 1}, and it holds {len(SCRIPT_BYTES)} bytes"
    ]


def test_a_record_row_naming_a_file_the_image_lacks_is_found(smoke, tmp_path):
    layers = _store(
        tmp_path,
        {
            "var/task/boto3-1.0.dist-info/METADATA": METADATA,
            "var/task/boto3-1.0.dist-info/RECORD": _record(),
        },
    )
    record = {"key": "k", "recipe": "python", "layers": layers, "lock": {}}
    findings = smoke.layer_findings(tmp_path, [record])
    assert findings == [
        "k: var/task/boto3-1.0.dist-info/RECORD lists bin/tool"
        ", which the image does not hold"
    ]


def test_an_image_with_a_lock_and_no_record_has_nothing_checked_and_says_so(
    smoke, tmp_path
):
    layers = _store(tmp_path, {"var/task/index.py": b"X = 1\n"})
    record = {"key": "k", "recipe": "python", "layers": layers, "lock": {"pins": []}}
    assert smoke.layer_findings(tmp_path, [record]) == [
        "k: no .dist-info/RECORD to check"
    ]


def test_a_code_only_image_needs_no_record(smoke, tmp_path):
    """No requirements means no lock and no installed distribution."""
    layers = _store(tmp_path, {"var/task/index.py": b"X = 1\n"})
    record = {"key": "k", "recipe": "python", "layers": layers, "lock": None}
    assert smoke.layer_findings(tmp_path, [record]) == []


def test_the_plan_covers_every_recipe(smoke):
    assert {s.recipe for s in smoke.SPECS} == {"python", "python-lwa", "java"}
    for spec in smoke.SPECS:
        assert (smoke.REPO_ROOT / spec.source).is_dir(), spec.source
    assert json.dumps([s.key for s in smoke.SPECS])


def _layers(tmp_path, *layer_files):
    blobs = tmp_path / "blobs" / "sha256"
    blobs.mkdir(parents=True, exist_ok=True)
    layers = []
    for files in layer_files:
        blob = _layer(files)
        digest = hashlib.sha256(blob).hexdigest()
        (blobs / digest).write_bytes(blob)
        layers.append({"digest": f"sha256:{digest}", "size": len(blob)})
    return layers


def _lock():
    lock = SCRIPT.parent.parent / "images" / "base-images.lock.json"
    return json.loads(lock.read_text())["images"]


BASE_FILES = {
    "var/lib/rpm/rpmdb.sqlite": b"db",
    "usr/bin/rpm": b"rpm",
    "usr/bin/microdnf": b"microdnf",
    "usr/bin/dnf": b"link",
}


def _notice_files(smoke, group):
    spec = smoke.sources_spec.load_spec(smoke.REPO_ROOT)
    return smoke.sources_spec.image_files(spec, group, smoke.REPO_ROOT)


def test_an_image_with_its_notices_and_its_package_manager_passes(smoke, tmp_path):
    layers = _layers(tmp_path, BASE_FILES, _notice_files(smoke, "lambda-python"))
    record = {
        "key": "fn",
        "baseImage": _lock()["lambda-python"]["digest"],
        "layers": layers,
    }
    assert smoke.notice_findings(tmp_path, [record]) == []


def test_a_missing_notice_and_a_touched_rpm_database_are_found(smoke, tmp_path):
    files = _notice_files(smoke, "lambda-java")
    files["usr/share/doc/idp/SOURCES.txt"] = b"stale"
    layers = _layers(
        tmp_path,
        BASE_FILES,
        files,
        {"var/lib/rpm/.wh..wh..opq": b"", "usr/bin/.wh.microdnf": b""},
    )
    record = {
        "key": "dmn",
        "baseImage": _lock()["lambda-java"]["digest"],
        "layers": layers,
    }
    found = smoke.notice_findings(tmp_path, [record])
    assert "dmn: /usr/share/doc/idp/SOURCES.txt is missing or differs" in found
    assert "dmn: a build layer holds /var/lib/rpm/.wh..wh..opq" in found
    assert "dmn: a build layer holds /usr/bin/.wh.microdnf" in found


def test_an_image_on_an_unknown_base_or_without_rpm_is_found(smoke, tmp_path):
    layers = _layers(tmp_path, {"usr/bin/x": b"x"})
    record = {"key": "odd", "baseImage": "sha256:" + "9" * 64, "layers": layers}
    assert smoke.notice_findings(tmp_path, [record]) == [
        "odd: its base is the base of no group",
        "odd: no layer holds /var/lib/rpm/rpmdb.sqlite",
    ]


@pytest.mark.parametrize(
    "entries, expected",
    [
        ({"usr/bin/rpm": None}, "usr/bin/rpm"),
        ({"usr/bin/.wh.rpm": None}, "usr/bin/.wh.rpm"),
        ({"usr/.wh.bin": None}, "usr/.wh.bin"),
        ({"usr/bin/.wh..wh..opq": None}, "usr/bin/.wh..wh..opq"),
        ({"usr/bin/rpmkeys": None}, None),
    ],
)
def test_a_layer_that_replaces_or_deletes_a_path_is_recognised(
    smoke, entries, expected
):
    assert smoke._touches(entries, "usr/bin/rpm") == expected


def test_rpm_is_not_run_where_arm64_binaries_cannot_run(smoke, monkeypatch, capsys):
    def refuse():
        raise smoke.engine.BuildError("no QEMU")

    monkeypatch.setattr(smoke.dockerfile_build, "arm64_execution", refuse)
    assert smoke.rpm_listings(Path("/nowhere"), [{"key": "fn"}]) == []
    assert "rpm -qa was not run" in capsys.readouterr().out


def test_each_image_is_loaded_and_lists_its_packages(smoke, tmp_path, monkeypatch):
    import subprocess

    layers = _layers(tmp_path, BASE_FILES)
    config = b"{}"
    manifest = json.dumps(
        {
            "config": {"digest": "sha256:" + hashlib.sha256(config).hexdigest()},
            "layers": layers,
        }
    ).encode()
    blobs = tmp_path / "blobs" / "sha256"
    (blobs / hashlib.sha256(config).hexdigest()).write_bytes(config)
    (blobs / hashlib.sha256(manifest).hexdigest()).write_bytes(manifest)
    records = [
        {"key": key, "digest": "sha256:" + hashlib.sha256(manifest).hexdigest()}
        for key in ("good", "empty")
    ]
    monkeypatch.setattr(smoke.dockerfile_build, "arm64_execution", lambda: "emulated")
    monkeypatch.setattr(smoke, "WORK", tmp_path)
    calls = []

    def run(argv, **kwargs):
        calls.append(argv)
        if argv[1] == "load":
            with tarfile.open(argv[3]) as tar:
                listing = json.loads(tar.extractfile("manifest.json").read())
            assert listing[0]["RepoTags"][0].startswith("idp-images-smoke/")
            return subprocess.CompletedProcess(argv, 0, "Loaded", "")
        if argv[1] == "run":
            out = "rpm-4.16.1-1.aarch64\nbash-5.2\n" if "good" in argv[-2] else ""
            return subprocess.CompletedProcess(argv, 0, out, "")
        return subprocess.CompletedProcess(argv, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    found = smoke.rpm_listings(tmp_path, records)
    assert found == ["empty: rpm -qa exited 0 and listed 0 packages, without rpm: "]
    assert ["docker", "rmi", "-f", "idp-images-smoke/good:check"] in calls


def test_a_root_level_whiteout_of_var_is_found(smoke, tmp_path):
    layers = _layers(tmp_path, BASE_FILES, {".wh.var": b"", "./.wh.usr": b""})
    record = {"key": "fn", "baseImage": "sha256:" + "9" * 64, "layers": layers}
    found = smoke.notice_findings(tmp_path, [record])
    assert "fn: a build layer holds /.wh.var" in found
    assert "fn: a build layer holds /.wh.usr" in found
