# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""`scripts/images_smoke.py` (`make images-smoke`): its checks, without Docker.

The script's build runs only where Docker is; what is tested here is that its
verdicts are right: a missing daemon is a skip locally and a failure where CI
requires Docker, and the layer check finds a host path and a missing pin.
"""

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


def test_a_clean_image_has_no_layer_findings(smoke, tmp_path):
    layers = _store(
        tmp_path,
        {
            "var/task/index.py": b"X = 1\n",
            "var/task/boto3-1.0.dist-info/METADATA": b"Name: boto3\n",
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


def test_the_plan_covers_every_recipe(smoke):
    assert {s.recipe for s in smoke.SPECS} == {"python", "python-lwa", "java"}
    for spec in smoke.SPECS:
        assert (smoke.REPO_ROOT / spec.source).is_dir(), spec.source
    assert json.dumps([s.key for s in smoke.SPECS])
