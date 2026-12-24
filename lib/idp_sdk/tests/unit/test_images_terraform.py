# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The ``python-terraform`` recipe and the ``terraform`` context it copies.

Downloads go through a fake ``fetch`` serving made-up archives from a dict, so no
test reaches the network; the engine tests use the stand-in ``docker`` and ``uv`` of
``test_images_engine.py``. The archive hashes in a fake checkout's lock are computed
from those made-up archives, so the checks under test are the real ones.
"""

import gzip
import hashlib
import io
import json
import os
import shutil
import tarfile
import zipfile
from pathlib import Path

import pytest

# The engine tests' stand-in tools and checkout, reused rather than copied.
import test_images_engine

from idp_sdk._core.images import (
    BuildError,
    BuildOptions,
    ImageSpec,
    MirrorSettings,
    build_images,
    recipes,
    terraform_tools,
)
from idp_sdk._core.images.settings import SettingsError
from idp_sdk._core.images.store import Store
from idp_sdk._core.images.tools import tree_hash

REPO_ROOT = Path(__file__).resolve().parents[4]
REAL_LOCK = REPO_ROOT / terraform_tools.LOCK_FILE
BASE = "https://releases.example.test"

# The engine tests' stand-in ``docker`` and ``uv`` and their fake checkout.
tools = test_images_engine.tools
source = test_images_engine.source


def _zip(members: dict[str, bytes]) -> bytes:
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w") as archive:
        for name, data in sorted(members.items()):
            archive.writestr(zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0)), data)
    return raw.getvalue()


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Release:
    """Made-up vendor releases, the matching lock, and a fake ``fetch``."""

    def __init__(self, terraform: bytes = b"terraform-binary-1"):
        self.files: dict[str, bytes] = {}
        self.calls: list[str] = []
        self.add(
            "terraform", "1.17.1", _zip({"terraform": terraform, "LICENSE.txt": b"l"})
        )
        self.add(
            "terraform-provider-aws", "6.72.0", _zip({"terraform-provider-aws": b"a"})
        )
        self.add(
            "terraform-provider-time", "0.14.2", _zip({"terraform-provider-time": b"t"})
        )

    def add(self, product: str, version: str, data: bytes) -> None:
        name = f"{product}_{version}_linux_arm64.zip"
        other = f"{product}_{version}_linux_amd64.zip"
        self.files[f"{BASE}/{product}/{version}/{name}"] = data
        self.files[f"{BASE}/{product}/{version}/{product}_{version}_SHA256SUMS"] = (
            f"{'0' * 64}  {other}\n{_sha(data)}  {name}\n".encode()
        )

    def archive(self, product: str, version: str) -> bytes:
        return self.files[
            f"{BASE}/{product}/{version}/{product}_{version}_linux_arm64.zip"
        ]

    def lock(self) -> dict:
        def sha(product, version):
            return _sha(self.archive(product, version))

        return {
            "_comment": "test",
            "providers": {"hashicorp/aws": "6.72.0", "hashicorp/time": "0.14.2"},
            "runner": {"terraform": "1.17.1"},
            "providerArchives": {
                "hashicorp/aws@6.72.0": {
                    "linux_arm64": sha("terraform-provider-aws", "6.72.0")
                },
                "hashicorp/time@0.14.2": {
                    "linux_arm64": sha("terraform-provider-time", "0.14.2")
                },
            },
            "binaries": {
                "terraform@1.17.1": {"linux_arm64": sha("terraform", "1.17.1")}
            },
        }

    def write_lock(self, checkout: Path, lock: dict | None = None) -> None:
        path = checkout / terraform_tools.LOCK_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(lock or self.lock()), encoding="utf-8")

    def fetch(self, url: str, destination: Path) -> None:
        self.calls.append(url)
        if url not in self.files:
            raise BuildError(f"404 {url}")
        destination.write_bytes(self.files[url])


@pytest.fixture
def release():
    return Release()


@pytest.fixture
def checkout(tmp_path, release):
    root = tmp_path / "checkout"
    release.write_lock(root)
    return root


# --------------------------------------------------------------------------- #
# The recipe
# --------------------------------------------------------------------------- #


def test_the_recipe_is_python_plus_the_terraform_bundle_and_its_own_entrypoint():
    text = recipes.dockerfile(
        "python-terraform", recipes.Layers(1, True, True), ("ignored.handler",)
    )
    assert text.splitlines() == [
        "ARG BASE_IMAGE",
        "FROM ${BASE_IMAGE}",
        "COPY --from=fp-0 . /var/task/",
        "COPY --from=deps . /var/task/",
        "COPY --from=code . /var/task/",
        "COPY --from=terraform . /opt/idp-terraform/",
        "ENV PYTHONDONTWRITEBYTECODE=1 GIT_PYTHON_REFRESH=quiet",
        "ENV TF_CLI_CONFIG_FILE=/opt/idp-terraform/terraformrc "
        "IDP_TERRAFORM_BIN=/opt/idp-terraform/bin/terraform "
        "TF_IN_AUTOMATION=1 CHECKPOINT_DISABLE=1",
        'ENTRYPOINT ["/var/lang/bin/python3", "/var/task/runner.py"]',
        "CMD []",
    ]
    assert "python-terraform" in recipes.PYTHON_RECIPES
    assert "RUN" not in text


def test_the_new_recipe_moves_no_other_recipes_cache_key():
    """The recipe version is in every image's key; the new recipe keys itself by
    its context's content hash instead of bumping it."""
    assert recipes.RECIPE_VERSION == 1
    python = recipes.dockerfile("python", recipes.Layers(1, True, True), None)
    assert "terraform" not in python


# --------------------------------------------------------------------------- #
# The lock
# --------------------------------------------------------------------------- #


def test_the_committed_lock_pins_the_runner_bundle():
    pins = terraform_tools.read_pins(REPO_ROOT)
    lock = json.loads(REAL_LOCK.read_text())
    assert pins.terraform.version == lock["runner"]["terraform"]
    assert (
        pins.terraform.sha256
        == lock["binaries"][f"terraform@{pins.terraform.version}"]["linux_arm64"]
    )
    assert {(a.source, a.version) for a in pins.providers} == set(
        lock["providers"].items()
    )
    for archive in pins.providers:
        assert (
            archive.sha256
            == (
                lock["providerArchives"][f"{archive.source}@{archive.version}"][
                    "linux_arm64"
                ]
            )
        )


def _mutate(lock: dict, change) -> dict:
    lock = json.loads(json.dumps(lock))
    change(lock)
    return lock


@pytest.mark.parametrize(
    "change, message",
    [
        (lambda d: d.pop("runner"), "runner.terraform"),
        (
            lambda d: d["runner"].update(terraform="1.99.0"),
            r'binaries\["terraform@1.99.0"\]',
        ),
        (
            lambda d: d["binaries"]["terraform@1.17.1"].update(linux_arm64="ABC"),
            "64 lowercase",
        ),
        (lambda d: d.pop("providerArchives"), "providerArchives must give"),
        (
            lambda d: d["providers"].update({"hashicorp/aws": "6.73.0"}),
            r"6\.72\.0.*no providers pin names",
        ),
        (
            lambda d: d["providerArchives"].pop("hashicorp/time@0.14.2"),
            r'providerArchives\["hashicorp/time@0.14.2"\]',
        ),
        (
            lambda d: d["providers"].update({"someone/else": "1.0.0"}),
            "not hashicorp/<name>",
        ),
    ],
    ids=[
        "no-runner",
        "runner-not-in-binaries",
        "bad-hash",
        "no-archives",
        "stale-archive",
        "missing-archive",
        "other-namespace",
    ],
)
def test_an_incomplete_lock_is_refused(checkout, release, change, message):
    release.write_lock(checkout, _mutate(release.lock(), change))
    with pytest.raises(BuildError, match=message):
        terraform_tools.read_pins(checkout)


def test_the_configuration_installs_from_the_mirror_only(checkout):
    rc = terraform_tools.terraformrc(terraform_tools.read_pins(checkout))
    assert rc == (
        "provider_installation {\n"
        "  filesystem_mirror {\n"
        '    path    = "/opt/idp-terraform/providers"\n'
        '    include = ["registry.terraform.io/hashicorp/aws", '
        '"registry.terraform.io/hashicorp/time"]\n'
        "  }\n"
        "}\n"
    )
    assert "direct" not in rc


# --------------------------------------------------------------------------- #
# Verification
# --------------------------------------------------------------------------- #


def _terraform_pin(checkout):
    return terraform_tools.read_pins(checkout).terraform


def test_an_archive_that_disagrees_with_the_lock_is_refused(
    checkout, release, tmp_path
):
    """The vendor's list and the bytes agree with each other, not with the lock."""
    release.add("terraform", "1.17.1", _zip({"terraform": b"something else"}))
    with pytest.raises(BuildError, match="SHA256SUMS gives .* records"):
        terraform_tools.verified_archive(
            _terraform_pin(checkout), tmp_path / "cache", BASE, release.fetch
        )
    assert not list((tmp_path / "cache").rglob("*.zip"))


def test_a_lock_entry_the_vendor_does_not_publish_is_refused(
    checkout, release, tmp_path
):
    """The bytes match the lock, but the vendor's list gives another hash."""
    url = f"{BASE}/terraform/1.17.1/terraform_1.17.1_SHA256SUMS"
    release.files[url] = f"{'1' * 64}  terraform_1.17.1_linux_arm64.zip\n".encode()
    with pytest.raises(BuildError, match="SHA256SUMS gives 1111"):
        terraform_tools.verified_archive(
            _terraform_pin(checkout), tmp_path / "cache", BASE, release.fetch
        )
    release.files[url] = b""
    with pytest.raises(BuildError, match="gives no entry"):
        terraform_tools.verified_archive(
            _terraform_pin(checkout), tmp_path / "cache", BASE, release.fetch
        )


def test_downloaded_bytes_that_disagree_with_the_lock_are_refused(
    checkout, release, tmp_path
):
    """The vendor's list matches the lock, and the download is something else."""
    url = f"{BASE}/terraform/1.17.1/terraform_1.17.1_linux_arm64.zip"
    release.files[url] = b"tampered"
    with pytest.raises(BuildError, match="downloaded archive hashes to"):
        terraform_tools.verified_archive(
            _terraform_pin(checkout), tmp_path / "cache", BASE, release.fetch
        )
    assert not list((tmp_path / "cache").rglob("*.zip"))


def test_a_cached_archive_is_reused_offline_and_rechecked_against_the_lock(
    checkout, release, tmp_path
):
    pin = _terraform_pin(checkout)
    cache = tmp_path / "cache"
    first = terraform_tools.verified_archive(pin, cache, BASE, release.fetch)
    assert len(release.calls) == 2  # the SHA256SUMS, then the archive

    def offline(url, destination):
        raise AssertionError(f"fetched {url}")

    assert terraform_tools.verified_archive(pin, cache, BASE, offline) == first
    first.write_bytes(b"replaced in the cache")
    again = terraform_tools.verified_archive(pin, cache, BASE, release.fetch)
    assert _sha(again.read_bytes()) == pin.sha256 and len(release.calls) == 4


def test_a_download_that_is_not_https_is_refused(tmp_path):
    with pytest.raises(BuildError, match="not HTTPS"):
        terraform_tools.fetch_url("http://releases.hashicorp.com/x", tmp_path / "x")


# --------------------------------------------------------------------------- #
# The staged context
# --------------------------------------------------------------------------- #


def _files(root: Path) -> dict[str, tuple[int, bytes]]:
    return {
        p.relative_to(root).as_posix(): (p.stat().st_mode & 0o777, p.read_bytes())
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


def test_the_context_holds_the_binary_the_packed_mirror_and_the_configuration(
    checkout, release, tmp_path
):
    context, content = terraform_tools.stage_terraform_context(
        checkout, tmp_path / "cache", BASE, release.fetch
    )
    files = _files(context)
    assert sorted(files) == [
        "bin/terraform",
        "providers/registry.terraform.io/hashicorp/aws/"
        "terraform-provider-aws_6.72.0_linux_arm64.zip",
        "providers/registry.terraform.io/hashicorp/time/"
        "terraform-provider-time_0.14.2_linux_arm64.zip",
        "terraformrc",
    ]
    assert files["bin/terraform"] == (0o755, b"terraform-binary-1")
    aws = files[
        "providers/registry.terraform.io/hashicorp/aws/"
        "terraform-provider-aws_6.72.0_linux_arm64.zip"
    ]
    # Unextracted: the vendor's archive itself, which a packed mirror holds.
    assert aws == (0o644, release.archive("terraform-provider-aws", "6.72.0"))
    assert files["terraformrc"][0] == 0o644
    assert content == tree_hash(context)


def test_the_context_is_the_same_wherever_and_whenever_it_is_staged(
    checkout, release, tmp_path
):
    first, first_hash = terraform_tools.stage_terraform_context(
        checkout, tmp_path / "one", BASE, release.fetch
    )
    # Another host's umask must not change the modes the layer records.
    previous = os.umask(0o077)
    try:
        second, second_hash = terraform_tools.stage_terraform_context(
            checkout, tmp_path / "two", BASE, release.fetch
        )
    finally:
        os.umask(previous)
    assert first_hash == second_hash and _files(first) == _files(second)
    for path in [second, *second.rglob("*")]:
        assert path.stat().st_mtime == 0, path
    # Staged once: a second call in the same cache fetches nothing.
    calls = len(release.calls)
    assert terraform_tools.stage_terraform_context(
        checkout, tmp_path / "two", BASE, release.fetch
    ) == (second, second_hash)
    assert len(release.calls) == calls


def test_a_changed_pin_changes_the_content_hash(checkout, release, tmp_path):
    _, before = terraform_tools.stage_terraform_context(
        checkout, tmp_path / "cache", BASE, release.fetch
    )
    release.add("terraform", "1.17.1", _zip({"terraform": b"terraform-binary-2"}))
    release.write_lock(checkout)
    _, after = terraform_tools.stage_terraform_context(
        checkout, tmp_path / "cache", BASE, release.fetch
    )
    assert before != after


def test_a_terraform_archive_without_the_binary_is_refused(checkout, release, tmp_path):
    release.add("terraform", "1.17.1", _zip({"LICENSE.txt": b"l"}))
    release.write_lock(checkout)
    with pytest.raises(BuildError, match="no 'terraform' member"):
        terraform_tools.stage_terraform_context(
            checkout, tmp_path / "cache", BASE, release.fetch
        )


def test_the_releases_mirror_is_an_environment_setting_only():
    environ = {"IDP_TERRAFORM_RELEASES_URL": " https://mirror.example.test/hc "}
    settings = MirrorSettings.from_sources({}, environ)
    assert settings.terraform_releases_url == "https://mirror.example.test/hc"
    assert MirrorSettings.from_sources({}, {}).terraform_releases_url is None
    with pytest.raises(SettingsError, match="unknown mirror settings"):
        MirrorSettings.from_sources({"terraform_releases_url": "https://x"}, {})


# --------------------------------------------------------------------------- #
# The engine
# --------------------------------------------------------------------------- #


@pytest.fixture
def runner_source(source, release):
    runner = source / "functions" / "runner"
    runner.mkdir()
    (runner / "runner.py").write_text("print('run')\n")
    (runner / "requirements.txt").write_text("requests\n")
    release.write_lock(source)
    return source


def _build_runner(root, tmp_path, release, name="one", releases_url=BASE):
    environ = {"IDP_TERRAFORM_RELEASES_URL": releases_url}
    return build_images(
        [ImageSpec("runner", "python-terraform", "functions/runner")],
        BuildOptions(
            source_dir=root,
            work_dir=tmp_path / name / "work",
            store_dir=tmp_path / name / "oci",
            settings=MirrorSettings.from_sources({}, environ),
            log=lambda message: None,
            fetch=release.fetch,
        ),
    )


def _layer_names(store_dir: Path, digest: str) -> set[str]:
    store = Store(store_dir)
    names: set[str] = set()
    for layer, _ in store.manifest(digest).layers:
        data = gzip.decompress(store.blob_path(layer).read_bytes())
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            names |= set(tar.getnames())
    return names


def test_the_engine_builds_the_runner_with_the_terraform_context(
    tools,
    runner_source,
    release,
    tmp_path,
):
    report = _build_runner(runner_source, tmp_path, release)
    (build,) = tools("docker", ["buildx", "build"])
    argv = build["argv"]
    contexts = dict(
        argv[i + 1].split("=", 1) for i, a in enumerate(argv) if a == "--build-context"
    )
    assert set(contexts) == {"code", "deps", "terraform"}
    assert (Path(contexts["terraform"]) / "bin" / "terraform").is_file()
    (record,) = report.records
    assert record["recipe"] == "python-terraform"
    names = _layer_names(tmp_path / "one" / "oci", record["digest"])
    assert {
        "opt/idp-terraform/bin/terraform",
        "opt/idp-terraform/terraformrc",
        "opt/idp-terraform/providers/registry.terraform.io/hashicorp/aws/"
        "terraform-provider-aws_6.72.0_linux_arm64.zip",
        "var/task/runner.py",
    } <= names


def test_a_changed_terraform_pin_rebuilds_the_runner_and_a_mirror_does_not(
    tools,
    runner_source,
    release,
    tmp_path,
):
    first = _build_runner(runner_source, tmp_path, release)
    mirror = "https://mirror.example.test"
    mirrored = Release()
    mirrored.files = {
        url.replace(BASE, mirror): data for url, data in release.files.items()
    }
    again = _build_runner(
        runner_source, tmp_path, mirrored, name="two", releases_url=mirror
    )
    assert mirrored.calls and again.records[0]["digest"] == first.records[0]["digest"]

    release.add("terraform", "1.17.1", _zip({"terraform": b"terraform-binary-2"}))
    release.write_lock(runner_source)
    changed = _build_runner(runner_source, tmp_path, release)
    assert changed.built == ["runner"]
    assert changed.records[0]["digest"] != first.records[0]["digest"]


def test_a_runner_source_without_runner_py_is_refused(
    tools,
    runner_source,
    release,
    tmp_path,
):
    os.remove(runner_source / "functions" / "runner" / "runner.py")
    with pytest.raises(BuildError, match="runner.py does not exist"):
        _build_runner(runner_source, tmp_path, release)


def test_the_real_checkout_lock_is_what_a_publish_reads(tmp_path):
    """Non-vacuity of the fake lock: the committed one stages the same layout."""
    copy = tmp_path / "checkout"
    (copy / "scripts").mkdir(parents=True)
    shutil.copy(REAL_LOCK, copy / terraform_tools.LOCK_FILE)
    pins = terraform_tools.read_pins(copy)
    assert [a.mirror_path for a in pins.providers] == [
        "registry.terraform.io/hashicorp/aws/terraform-provider-aws_6.72.0_linux_arm64.zip",
        "registry.terraform.io/hashicorp/random/terraform-provider-random_3.9.1_linux_arm64.zip",
        "registry.terraform.io/hashicorp/time/terraform-provider-time_0.14.2_linux_arm64.zip",
    ]
