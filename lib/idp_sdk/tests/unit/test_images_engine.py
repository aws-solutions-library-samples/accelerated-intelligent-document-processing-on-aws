# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The image build engine (``idp_sdk/_core/images``), driven through stand-in tools.

``fixtures/images_stub_tools.py`` stands in for ``docker``, ``uv`` and ``npm`` on
``PATH`` and records every call, so these tests read back exactly what the build ran:
the platform and exporter options, the build arguments by digest, the indexes, the
Maven container's user and the cache behaviour. The real tools are exercised by
``make images-smoke`` (``scripts/images_smoke.py``), which builds real images twice
and compares them.
"""

import json
import os
import shutil
import stat
import sys
from pathlib import Path

import pytest

from idp_sdk._core.images import (
    BuildError,
    BuildOptions,
    ImageSpec,
    MirrorSettings,
    build_images,
    bytecode_report,
    python_build,
)
from idp_sdk._core.images.store import Store

REPO_ROOT = Path(__file__).resolve().parents[4]
STUB = Path(__file__).parent / "fixtures" / "images_stub_tools.py"
PYC_STANDIN = Path(__file__).parent / "fixtures" / "pyc_312_standin.py"
LOCK = REPO_ROOT / "images" / "base-images.lock.json"


@pytest.fixture
def tools(tmp_path, monkeypatch):
    """``docker``, ``uv`` and ``npm`` stand-ins first on PATH; returns the call log."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("docker", "uv", "npm"):
        path = bin_dir / tool
        path.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{STUB}" {tool} "$@"\n')
        path.chmod(path.stat().st_mode | stat.S_IXUSR)
    log = tmp_path / "calls.jsonl"
    log.write_text("")
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("IMAGES_STUB_LOG", str(log))
    for name in (
        "UV_INDEX_URL",
        "PIP_INDEX_URL",
        "npm_config_registry",
        "BUILDKIT_IMAGE",
    ):
        monkeypatch.delenv(name, raising=False)
    compiler = sys.executable
    if sys.version_info[:2] != (3, 12):
        # Another minor version would write cpython-3XX.pyc files the image check
        # rightly reports as missing; PYC_STANDIN makes it write 3.12's names.
        compiler = str(bin_dir / "python3.12-standin")
        Path(compiler).write_text(
            f'#!/bin/sh\nexec "{sys.executable}" "{PYC_STANDIN}" "$@"\n'
        )
        Path(compiler).chmod(Path(compiler).stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(
        python_build,
        "find_compiler",
        lambda runner: python_build.Compiler(compiler, "3.12.0"),
    )

    def calls(tool=None, sub=None):
        records = [json.loads(line) for line in log.read_text().splitlines()]
        return [
            r
            for r in records
            if (tool is None or r["tool"] == tool)
            and (sub is None or r["argv"][: len(sub)] == sub)
        ]

    return calls


@pytest.fixture
def source(tmp_path):
    """A checkout with one first-party package and four functions, one per recipe."""
    root = tmp_path / "src"
    (root / "images").mkdir(parents=True)
    shutil.copy(LOCK, root / "images" / "base-images.lock.json")
    shutil.copy(LOCK.with_name("build-constraints.txt"), root / "images")
    package = root / "lib" / "idp_common_pkg"
    package.mkdir(parents=True)
    (package / "pyproject.toml").write_text('[project]\nname = "idp_common"\n')
    a = root / "functions" / "a"
    a.mkdir(parents=True)
    (a / "index.py").write_text("def handler(event, context):\n    return {'x', 'y'}\n")
    (a / "requirements.txt").write_text(
        "requests>=2  # http\n../../lib/idp_common_pkg[core,docs]  # first party\n"
    )
    (a / "test_index.py").write_text("raise SystemExit('tests are not shipped')\n")
    (a / "tests").mkdir()
    (a / "tests" / "helper.py").write_text("HELPER = 1\n")
    (a / "manual_tests").mkdir()
    (a / "manual_tests" / "run.py").write_text("RUN = 1\n")
    b = root / "functions" / "b"
    b.mkdir()
    (b / "index.py").write_text("def handler(event, context):\n    return 1\n")
    chat = root / "functions" / "chat"
    chat.mkdir()
    (chat / "app.py").write_text("app = None\n")
    (chat / "run.sh").write_text("#!/bin/sh\nexec true\n")
    (chat / "requirements.txt").write_text("fastapi\n")
    dmn = root / "functions" / "dmn"
    (dmn / "src" / "test").mkdir(parents=True)
    (dmn / "pom.xml").write_text("<project/>\n")
    (dmn / "src" / "Handler.java").write_text("class Handler {}\n")
    (dmn / "src" / "test" / "HandlerTest.java").write_text("class HandlerTest {}\n")
    only = root / "functions" / "only-first-party"
    only.mkdir()
    (only / "index.py").write_text("X = 1\n")
    (only / "requirements.txt").write_text("../../lib/idp_common_pkg[core]\n")
    return root


SPECS = [
    ImageSpec("fn-a", "python", "functions/a", stacks=("template.yaml",)),
    ImageSpec("fn-b", "python", "functions/b", command=("other.handler",)),
    ImageSpec("chat", "python-lwa", "functions/chat"),
    ImageSpec("dmn", "java", "functions/dmn", command=("x.Handler::handleRequest",)),
]


def _build(source, tmp_path, name, specs=SPECS, **kwargs):
    settings = kwargs.pop("settings", MirrorSettings())
    return build_images(
        specs,
        BuildOptions(
            source_dir=source,
            work_dir=tmp_path / name / "work",
            store_dir=tmp_path / name / "oci",
            settings=settings,
            log=lambda message: None,
            **kwargs,
        ),
    )


# --------------------------------------------------------------------------- #
# What BuildKit is asked to do
# --------------------------------------------------------------------------- #


def test_every_image_is_built_for_arm64_with_reproducible_export_options(
    tools, source, tmp_path
):
    _build(source, tmp_path, "one")

    builds = tools("docker", ["buildx", "build"])
    assert len(builds) == 4
    for call in builds:
        argv = call["argv"]
        assert argv[argv.index("--platform") + 1] == "linux/arm64"
        assert "--provenance=false" in argv and "--sbom=false" in argv
        assert "SOURCE_DATE_EPOCH=0" in argv
        output = argv[argv.index("--output") + 1]
        assert (
            output.startswith("type=oci,dest=") and "rewrite-timestamp=true" in output
        )
        assert argv[argv.index("--builder") + 1] == "idp-publish"


def test_the_base_images_are_passed_pinned_by_digest(tools, source, tmp_path):
    pins = json.loads(LOCK.read_text())["images"]
    _build(source, tmp_path, "one")

    args = {
        call["argv"][call["argv"].index("--file") + 1].split("/")[-2]: call["argv"]
        for call in tools("docker", ["buildx", "build"])
    }
    python = (
        f"BASE_IMAGE={pins['lambda-python']['ref']}@{pins['lambda-python']['digest']}"
    )
    java = f"BASE_IMAGE={pins['lambda-java']['ref']}@{pins['lambda-java']['digest']}"
    adapter = pins["lambda-adapter"]
    assert python in args["fn-a"] and python in args["chat"]
    assert java in args["dmn"]
    assert f"LAMBDA_ADAPTER_IMAGE={adapter['ref']}@{adapter['digest']}" in args["chat"]


def test_the_first_party_layer_is_shared_and_built_from_the_checkout(
    tools, source, tmp_path
):
    report = _build(source, tmp_path, "one")

    wheels = tools("uv", ["build"])
    assert len(wheels) == 1 and wheels[0]["argv"][-1].endswith("/source")
    compiled = tools("uv", ["pip", "compile"])
    assert len(compiled) == 2  # fn-a and chat; fn-b and dmn have no requirements
    records = {r["key"]: r for r in report.records}
    assert len(records["fn-a"]["layers"]) == 4  # base, idp_common, deps, code
    assert len(records["fn-b"]["layers"]) == 2  # base, code
    assert len(records["chat"]["layers"]) == 4  # base, adapter, deps, code


def test_the_code_layer_leaves_out_tests_and_requirements(tools, source, tmp_path):
    report = _build(source, tmp_path, "one")
    store = Store(tmp_path / "one" / "oci")
    record = next(r for r in report.records if r["key"] == "fn-a")
    from idp_sdk._core.images.store import task_files

    files = task_files(store, record["digest"])
    assert "var/task/index.py" in files
    assert "var/task/test_index.py" not in files
    assert "var/task/requirements.txt" not in files
    assert "var/task/tests/helper.py" not in files
    assert "var/task/manual_tests/run.py" not in files


# --------------------------------------------------------------------------- #
# Mirrors reach the tools
# --------------------------------------------------------------------------- #


def test_the_python_index_flags_reach_every_uv_resolution_and_install(
    tools, source, tmp_path
):
    settings = MirrorSettings.from_sources(
        {
            "python_index_url": "https://pypi.example.com/simple",
            "python_extra_index_url": ["https://extra.example.com/simple"],
        },
        environ={},
    )
    _build(source, tmp_path, "one", settings=settings)

    uv_calls = tools("uv", ["pip"])
    assert uv_calls
    for call in uv_calls:
        argv = call["argv"]
        assert argv[argv.index("--index-url") + 1] == "https://pypi.example.com/simple"
        assert (
            argv[argv.index("--extra-index-url") + 1]
            == "https://extra.example.com/simple"
        )
        assert "--no-config" in argv


def test_the_index_defaults_from_the_environment(tools, source, tmp_path):
    settings = MirrorSettings.from_sources(
        {}, environ={"PIP_INDEX_URL": "https://pip.example.com/simple"}
    )
    _build(source, tmp_path, "one", settings=settings)

    for call in tools("uv", ["pip"]):
        assert "https://pip.example.com/simple" in call["argv"]


def test_a_registry_mirror_rewrites_the_pull_and_keeps_the_digest(
    tools, source, tmp_path
):
    pins = json.loads(LOCK.read_text())["images"]
    settings = MirrorSettings.from_sources(
        {"registry_mirrors": ["public.ecr.aws=mirror.example.com/ecr-public"]},
        environ={},
    )
    plain = _build(source, tmp_path, "plain")
    mirrored = _build(source, tmp_path, "mirrored", settings=settings, no_cache=True)

    digest = pins["lambda-python"]["digest"]
    expected = (
        f"BASE_IMAGE=mirror.example.com/ecr-public/lambda/python:3.12-arm64@{digest}"
    )
    assert any(expected in c["argv"] for c in tools("docker", ["buildx", "build"]))
    assert [r["digest"] for r in plain.records] == [
        r["digest"] for r in mirrored.records
    ]


def test_the_maven_mirror_and_the_host_user_reach_the_maven_container(
    tools, source, tmp_path
):
    settings = MirrorSettings.from_sources(
        {"maven_mirror_url": "https://maven.example.com/m2"}, environ={}
    )
    _build(source, tmp_path, "one", settings=settings)

    (run,) = tools("docker", ["run"])
    argv = run["argv"]
    assert argv[argv.index("--user") + 1] == f"{os.getuid()}:{os.getgid()}"
    assert "HOME=/tmp" in argv
    assert "-Dmaven.repo.local=/m2" in argv
    assert any(a.startswith("-Dproject.build.outputTimestamp=") for a in argv)
    assert argv[argv.index("-s") + 1] == "/settings.xml"
    settings_mount = next(
        v for v in _values(argv, "-v") if v.endswith(":/settings.xml:ro")
    )
    assert not Path(
        settings_mount.split(":")[0]
    ).exists()  # removed with the staging dir
    pins = json.loads(LOCK.read_text())["images"]["maven"]
    assert f"{pins['ref']}@{pins['digest']}" in argv


def test_the_maven_stage_leaves_no_file_another_user_owns(tools, source, tmp_path):
    _build(source, tmp_path, "one")

    for path in (tmp_path / "one").rglob("*"):
        assert path.lstat().st_uid == os.getuid(), path


def _values(argv, name):
    return [argv[i + 1] for i, a in enumerate(argv) if a == name]


# --------------------------------------------------------------------------- #
# Caching and digests
# --------------------------------------------------------------------------- #


def test_a_second_build_with_nothing_changed_runs_no_tool(tools, source, tmp_path):
    first = _build(source, tmp_path, "one")
    before = len(tools())
    second = _build(source, tmp_path, "one")

    new = tools()[before:]
    assert [c["argv"][:2] for c in new if c["tool"] == "uv"] == []
    assert not [
        c
        for c in new
        if c["argv"][:2] == ["buildx", "build"] or c["argv"][:1] == ["run"]
    ]
    assert sorted(second.cached) == sorted(s.key for s in SPECS) and second.built == []
    assert first.images_json.read_bytes() == second.images_json.read_bytes()


def test_a_changed_build_argument_changes_the_digest(tools, source, tmp_path):
    """PR #2629's finding: a file-list hash ignored build-argument values."""
    other = "public.ecr.aws/lambda/python:3.12-arm64@sha256:" + "1" * 64
    plain = _build(source, tmp_path, "one")
    changed = _build(
        source,
        tmp_path,
        "one",
        settings=MirrorSettings.from_sources(
            {"lambda_python_base_image": other}, environ={}
        ),
    )

    before = {r["key"]: r["digest"] for r in plain.records}
    after = {r["key"]: r["digest"] for r in changed.records}
    assert before["fn-a"] != after["fn-a"] and before["chat"] != after["chat"]
    assert before["dmn"] == after["dmn"]  # the java image does not use that base
    assert "fn-a" in changed.built and "dmn" in changed.cached


def test_a_changed_source_file_changes_the_digest(tools, source, tmp_path):
    plain = _build(source, tmp_path, "one")
    (source / "functions" / "b" / "index.py").write_text(
        "def handler(e, c):\n    return 2\n"
    )
    changed = _build(source, tmp_path, "one")

    assert changed.built == ["fn-b"]
    before = {r["key"]: r["digest"] for r in plain.records}
    after = {r["key"]: r["digest"] for r in changed.records}
    assert before["fn-b"] != after["fn-b"] and before["fn-a"] == after["fn-a"]


def test_two_builds_in_different_directories_give_the_same_images_json(
    tools, source, tmp_path
):
    one = _build(source, tmp_path, "one")
    two = _build(source, tmp_path, "two", no_cache=True)

    assert one.images_json.read_bytes() == two.images_json.read_bytes()
    assert str(tmp_path) not in one.images_json.read_text()


def test_images_json_follows_the_copier_contract(tools, source, tmp_path):
    from idp_sdk._core import oci_ecr

    report = _build(source, tmp_path, "one")
    data = json.loads(report.images_json.read_text())
    assert data["schemaVersion"] == oci_ecr.IMAGES_MANIFEST_SCHEMA_VERSION
    source_layout = oci_ecr.DirSource(str(tmp_path / "one" / "oci"))
    images = oci_ecr.load_images_manifest(source_layout)
    assert sorted(i["key"] for i in images) == sorted(s.key for s in SPECS)
    record = next(r for r in data["images"] if r["key"] == "fn-a")
    assert record["platform"] == "linux/arm64" and record["stacks"] == ["template.yaml"]
    assert record["lock"]["sha256"]


def test_the_layout_holds_only_the_current_images_blobs(tools, source, tmp_path):
    _build(source, tmp_path, "one")
    (source / "functions" / "b" / "index.py").write_text(
        "def handler(e, c):\n    return 3\n"
    )
    report = _build(source, tmp_path, "one")

    store = Store(tmp_path / "one" / "oci")
    wanted = set()
    for record in report.records:
        wanted.update(store.manifest(record["digest"]).blobs())
    present = {f"sha256:{p.name}" for p in store.blob_dir.iterdir()}
    assert present == wanted and report.pruned_blobs > 0


def test_a_first_party_only_requirements_file_still_gets_its_dependencies(
    tools, source, tmp_path
):
    """idp_common's own dependencies are in the lock, so they are installed."""
    spec = ImageSpec("only", "python", "functions/only-first-party")
    report = _build(source, tmp_path, "one", specs=[spec])
    from idp_sdk._core.images.store import task_files

    (record,) = report.records
    files = task_files(Store(tmp_path / "one" / "oci"), record["digest"])
    assert "var/task/pydantic/__init__.py" in files
    assert len(record["layers"]) == 4  # base, idp_common, deps, code
    assert "pydantic==1.0" in record["lock"]["pins"]


def test_console_scripts_name_the_runtime_interpreter_not_this_host(
    tools, source, tmp_path
):
    """Both shapes uv writes: ``#!<interpreter>``, and the ``/bin/sh`` launcher it
    writes when that path is longer than a shebang line may be (a CI checkout's is).
    The stub writes the launcher into a ``.py`` script as well, whose bytecode would
    carry the path as a string constant, and a ``RECORD`` whose rows hash the scripts
    as written, which would carry a hash of the path."""
    report = _build(source, tmp_path, "one")
    store = Store(tmp_path / "one" / "oci")
    record = next(r for r in report.records if r["key"] == "fn-a")
    import gzip
    import tarfile

    scripts = {}
    records = []
    for digest, _ in store.manifest(record["digest"]).layers:
        with (
            gzip.open(store.blob_path(digest)) as raw,
            tarfile.open(fileobj=raw) as layer,
        ):
            for member in layer.getmembers():
                if member.isfile():
                    data = layer.extractfile(member).read()
                    assert sys.executable.encode() not in data, member.name
                    assert str(tmp_path).encode() not in data, member.name
                    assert b"'''exec'" not in data, member.name
                    name = member.name.lstrip("./")
                    if name.startswith("var/task/bin/"):
                        scripts[name.removeprefix("var/task/bin/")] = data
                    if name.endswith(".dist-info/RECORD"):
                        records.append(data.decode())
                    assert not member.name.endswith("/.lock"), member.name
    rows = {
        line.split(",")[0]: line.split(",", 1)[1]
        for text in records
        for line in text.splitlines()
        if line.startswith("bin/")
    }
    assert set(rows) == {"bin/tool", "bin/long-tool", "bin/data_script.py"}
    import base64
    import hashlib

    for name, hash_and_size in rows.items():
        data = scripts[name.removeprefix("bin/")]
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
        assert hash_and_size == f"sha256={digest.decode()},{len(data)}", name
    assert scripts["tool"] == b"#!/var/lang/bin/python3.12\nimport sys\n"
    assert scripts["long-tool"] == b"#!/var/lang/bin/python3.12\nimport sys\n"
    assert scripts["data_script.py"] == b"#!/var/lang/bin/python3.12\n\nimport sys\n"
    assert any(
        n.startswith("__pycache__/data_script.") and n.endswith(".pyc") for n in scripts
    ), sorted(scripts)


def test_maven_gets_the_module_with_its_tests(tools, source, tmp_path):
    _build(source, tmp_path, "one", specs=[SPECS[3]])
    listed = Path(os.environ["IMAGES_STUB_LOG"] + ".maven-files").read_text().split()
    assert "src/test/HandlerTest.java" in listed and "pom.xml" in listed


def test_the_wheel_is_built_from_a_copy_not_in_the_checkout(tools, source, tmp_path):
    _build(source, tmp_path, "one", specs=[SPECS[0]])
    (build,) = tools("uv", ["build"])
    assert not build["argv"][-1].startswith(str(source))
    assert not (source / "lib" / "idp_common_pkg" / "build").exists()


def test_the_image_key_moves_with_the_install_recipe(
    tools, source, tmp_path, monkeypatch
):
    _build(source, tmp_path, "one", specs=[SPECS[1]])
    monkeypatch.setattr(python_build, "INSTALL_RECIPE_VERSION", 999)
    again = _build(source, tmp_path, "one", specs=[SPECS[1]])
    assert again.built == ["fn-b"]


def test_an_empty_code_layer_is_refused(tools, source, tmp_path):
    (source / "functions" / "empty").mkdir()
    with pytest.raises(BuildError, match="no files to ship"):
        _build(
            source, tmp_path, "one", specs=[ImageSpec("e", "python", "functions/empty")]
        )


def test_credentials_in_an_index_url_never_reach_the_log_or_an_error(
    tools, source, tmp_path, monkeypatch
):
    settings = MirrorSettings.from_sources(
        {"python_index_url": "https://user:s3cret-token@pypi.example.com/simple"},
        environ={},
    )
    _build(source, tmp_path, "one", settings=settings, specs=[SPECS[0]])
    log = (tmp_path / "one" / "work" / "build.log").read_text()
    assert "s3cret-token" not in log and "https://***@pypi.example.com/simple" in log
    monkeypatch.setenv("IMAGES_STUB_FAIL_BUILD", "1")
    with pytest.raises(BuildError) as caught:
        _build(source, tmp_path, "two", settings=settings, specs=[SPECS[1]])
    assert "s3cret-token" not in str(caught.value)


def test_ambient_uv_and_pip_settings_do_not_reach_the_tools(
    tools, source, tmp_path, monkeypatch
):
    monkeypatch.setenv("UV_PRERELEASE", "allow")
    monkeypatch.setenv("PIP_INDEX_URL", "https://ambient.example.com/simple")
    monkeypatch.setenv("UV_CACHE_DIR", str(tmp_path / "uv-cache"))
    from idp_sdk._core.images.tools import Runner

    env = Runner().env()
    assert "UV_PRERELEASE" not in env and "PIP_INDEX_URL" not in env
    assert env["UV_CACHE_DIR"] == str(tmp_path / "uv-cache")


def test_the_wheel_build_backend_is_pinned_with_hashes(tools, source, tmp_path):
    _build(source, tmp_path, "one", specs=[SPECS[0]])
    (build,) = tools("uv", ["build"])
    argv = build["argv"]
    assert argv[argv.index("--build-constraints") + 1].endswith(
        "images/build-constraints.txt"
    )
    assert "--require-hashes" in argv


def test_a_checkout_without_the_build_constraints_is_refused(tools, source, tmp_path):
    (source / "images" / "build-constraints.txt").unlink()
    with pytest.raises(BuildError, match="pins the wheel build backend"):
        _build(source, tmp_path, "one", specs=[SPECS[0]])


def test_a_java_source_that_is_not_a_directory_is_refused(tools, source, tmp_path):
    from idp_sdk._core.images import java_build
    from idp_sdk._core.images.settings import load_lock
    from idp_sdk._core.images.tools import Runner

    with pytest.raises(BuildError, match="is not a directory"):
        java_build.build_jar(
            source,
            "functions/none",
            load_lock(source)["maven"],
            None,
            tmp_path,
            Runner(),
        )


def test_a_first_party_name_resolved_from_the_index_is_refused():
    lock = (
        "boto3==1.0 \\\n    --hash=sha256:aa\n"
        "idp-common==0.1.0 \\\n    --hash=sha256:bb\n"
        "idp_common @ file:///x/idp_common-1.whl \\\n    --hash=sha256:cc\n"
    )
    with pytest.raises(
        BuildError, match=r"resolved from the package index.*idp-common==0.1.0"
    ):
        python_build._refuse_first_party_pins(lock, {"idp-common"})
    python_build._refuse_first_party_pins(
        lock.replace("idp-common==", "other=="), {"idp-common"}
    )


def test_a_tree_an_enclosing_repository_ignores_is_read_without_git(tmp_path):
    import subprocess

    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".gitignore").write_text("exported/\n")
    tree = tmp_path / "exported" / "fn"
    tree.mkdir(parents=True)
    (tree / "index.py").write_text("X = 1\n")
    assert python_build.ignored_by_git(tree)
    assert python_build.source_files(tree) == ["index.py"]
    plain = tmp_path / "kept"
    plain.mkdir()
    (plain / "a.py").write_text("")
    assert not python_build.ignored_by_git(plain)


def test_a_first_party_name_the_resolver_pins_from_an_index_fails_the_build(
    tools, source, tmp_path
):
    """The engine passes every lib/ name, so a pin nobody named is still caught."""
    (source / "functions" / "b" / "requirements.txt").write_text("pulls-first-party\n")
    with pytest.raises(
        BuildError, match=r"resolved from the package index.*idp-common"
    ):
        _build(source, tmp_path, "one", specs=[SPECS[1]])


def test_a_changed_build_backend_pin_rebuilds_the_wheel(tools, source, tmp_path):
    _build(source, tmp_path, "one", specs=[SPECS[0]])
    constraints = source / "images" / "build-constraints.txt"
    constraints.write_text(constraints.read_text() + "# changed\n")
    _build(source, tmp_path, "one", specs=[SPECS[0]])
    assert len(tools("uv", ["build"])) == 2


def test_outside_git_build_output_is_not_source(tmp_path):
    (tmp_path / "pkg" / "build" / "lib").mkdir(parents=True)
    (tmp_path / "pkg" / "build" / "lib" / "stale.py").write_text("")
    (tmp_path / "pkg" / "x.egg-info").mkdir()
    (tmp_path / "pkg" / "x.egg-info" / "PKG-INFO").write_text("")
    (tmp_path / "pkg" / "mod.py").write_text("")
    assert python_build.source_files(tmp_path / "pkg") == ["mod.py"]


def test_a_failed_build_names_the_image(tools, source, tmp_path, monkeypatch):
    monkeypatch.setenv("IMAGES_STUB_FAIL_BUILD", "1")
    with pytest.raises(BuildError, match=r"building image \S+ \(docker buildx build\)"):
        _build(source, tmp_path, "one")


def test_no_images_writes_an_empty_layout_without_docker(tools, source, tmp_path):
    report = _build(source, tmp_path, "one", specs=[])

    assert json.loads(report.images_json.read_text()) == {
        "schemaVersion": 1,
        "images": [],
    }
    assert tools("docker") == []


# --------------------------------------------------------------------------- #
# Refusals
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "spec, message",
    [
        (ImageSpec("x", "rust", "functions/b"), "unknown recipe"),
        (ImageSpec("x", "python", "functions/none"), "not a directory"),
        (ImageSpec("x", "python-lwa", "functions/b"), "run.sh does not exist"),
        (ImageSpec("x", "java", "functions/b", command=("a::b",)), "no pom.xml"),
    ],
)
def test_an_unbuildable_spec_is_refused(tools, source, tmp_path, spec, message):
    with pytest.raises(BuildError, match=message):
        _build(source, tmp_path, "one", specs=[spec])


def test_a_duplicate_key_is_refused(tools, source, tmp_path):
    with pytest.raises(BuildError, match="both named"):
        _build(source, tmp_path, "one", specs=[SPECS[0], SPECS[0]])


# --------------------------------------------------------------------------- #
# Bytecode
# --------------------------------------------------------------------------- #


def test_every_python_image_carries_unchecked_hash_bytecode(tools, source, tmp_path):
    report = _build(source, tmp_path, "one")

    findings = bytecode_report(tmp_path / "one" / "oci", report.records)
    assert set(findings) == {"fn-a", "fn-b", "chat"}
    for key, problems in findings.items():
        assert problems == [], key


class _InspectRunner:
    """Answers `docker buildx inspect` with each of ``outputs`` in turn."""

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.bootstraps = 0

    def run(self, command, what, cwd=None, timeout=3600, check=True):
        import subprocess

        if "--bootstrap" in command:
            self.bootstraps += 1
            return subprocess.CompletedProcess(command, 0, self.outputs.pop(0), "")
        return subprocess.CompletedProcess(command, 0, "Name: idp-publish\n", "")


def _buildkit():
    from idp_sdk._core.images.settings import ImageRef

    return ImageRef("docker.io/moby/buildkit:v0.35.2", "sha256:" + "ab" * 32)


def test_the_builder_is_asked_again_until_buildkitd_reports_its_version(monkeypatch):
    from idp_sdk._core.images import engine

    monkeypatch.setattr(engine.time, "sleep", lambda _s: None)
    runner = _InspectRunner(
        ["Name: idp-publish\nStatus: running\n"] * 2
        + ["Status: running\nBuildKit version:      v0.35.2\n"]
    )
    assert engine.ensure_builder(runner, "idp-publish", _buildkit()) == "0.35.2"
    assert runner.bootstraps == 3


def test_a_builder_that_never_reports_a_version_fails_showing_what_it_said(
    monkeypatch,
):
    from idp_sdk._core.images import engine

    monkeypatch.setattr(engine.time, "sleep", lambda _s: None)
    attempts = engine.BUILDER_VERSION_ATTEMPTS
    runner = _InspectRunner(
        ["Name: idp-publish\nStatus: starting\n"] * (attempts - 1)
        + ["Name: idp-publish\nStatus: inactive\n"]
    )
    with pytest.raises(BuildError, match="Status: inactive"):
        engine.ensure_builder(runner, "idp-publish", _buildkit())
    assert runner.bootstraps == attempts


@pytest.mark.parametrize(
    ("output", "expected"),
    [
        ("Name: idp\nBuildKit version: v0.35.2\n", "0.35.2"),
        ("Driver: docker-container\n Buildkit:  v0.12.6 extra\n", "0.12.6"),
        ("Name: idp\nBuildkit:\n", None),
        ("Name: idp\nStatus: running\n", None),
    ],
)
def test_the_buildkit_version_is_read_from_either_inspect_format(output, expected):
    from idp_sdk._core.images import engine

    assert engine.buildkit_version_of(output) == expected


# --------------------------------------------------------------------------- #
# Two specs with the same inputs, built at once
# --------------------------------------------------------------------------- #


def test_two_specs_with_the_same_inputs_record_their_cache_entry_at_once(
    tools, source, tmp_path, monkeypatch
):
    """One source and recipe behind two keys gives one image key, so both builds
    write the same cache entry. Hold both renames of that entry until each writer
    has written its temporary file, which is the interleaving a publish hit: with a
    temporary name shared between writers the first rename takes the second
    writer's file and the second rename fails with FileNotFoundError."""
    import threading

    specs = [
        ImageSpec("fn-b", "python", "functions/b", command=("other.handler",)),
        ImageSpec("fn-b-again", "python", "functions/b", command=("other.handler",)),
    ]
    both_written = threading.Barrier(2, timeout=30)
    real_replace = os.replace
    entry_renames = []

    def replace(src, dst, *args, **kwargs):
        target = Path(dst)
        if target.parent.name == "images" and target.parent.parent.name == "cache":
            entry_renames.append(target.name)
            both_written.wait()
        return real_replace(src, dst, *args, **kwargs)

    monkeypatch.setattr(os, "replace", replace)
    report = _build(source, tmp_path, "race", specs=specs, jobs=2)

    records = {
        r["key"]: r["digest"]
        for r in json.loads(report.images_json.read_text())["images"]
    }
    assert set(records) == {"fn-b", "fn-b-again"}
    assert records["fn-b"] == records["fn-b-again"]
    entries = sorted(
        p.name for p in (tmp_path / "race" / "work" / "cache" / "images").iterdir()
    )
    assert len(entries) == 1 and not entries[0].startswith("."), entries
    # Both writers went through the atomic rename; a direct write of the entry
    # would skip the barrier and pass the checks above while reopening a torn read.
    assert entry_renames == [entries[0], entries[0]], entry_renames


# --------------------------------------------------------------------------- #
# An extension project outside the checkout (BuildOptions.platform_dir)
# --------------------------------------------------------------------------- #


def _out_of_tree(source: Path, where: Path) -> Path:
    """An extension project at ``where`` with function a's code, outside ``source``.

    Its requirements name the first-party package by the checkout placeholder, and
    a second image's source is the checkout's own ``functions/b``.
    """
    project = where / "my-ext"
    (project / "api").mkdir(parents=True)
    shutil.copy(source / "functions" / "a" / "index.py", project / "api" / "index.py")
    (project / "api" / "requirements.txt").write_text(
        "requests>=2\n${IDP_PLATFORM_CHECKOUT}/lib/idp_common_pkg[core,docs]\n"
    )
    return project


OUT_OF_TREE_SPECS = [
    ImageSpec("my-ext/api", "python", "api", stacks=("template.yaml",)),
    ImageSpec(
        "my-ext/shared",
        "python",
        "${IDP_PLATFORM_CHECKOUT}/functions/b",
        command=("other.handler",),
        stacks=("template.yaml",),
    ),
]


def test_an_out_of_tree_project_builds_its_code_from_itself_and_the_rest_from_the_checkout(
    tools, source, tmp_path
):
    project = _out_of_tree(source, tmp_path / "elsewhere")
    report = _build(
        project, tmp_path, "oot", specs=OUT_OF_TREE_SPECS, platform_dir=source
    )

    # The first-party wheel is the checkout's, named by the placeholder.
    wheels = tools("uv", ["build"])
    assert len(wheels) == 1
    records = {r["key"]: r for r in report.records}
    assert len(records["my-ext/api"]["layers"]) == 4  # base, idp_common, deps, code
    assert records["my-ext/api"]["lock"]["firstParty"] == ["idp_common[core,docs]"]
    # A checkout source is built from the checkout and recorded as spelled.
    assert records["my-ext/shared"]["source"] == "${IDP_PLATFORM_CHECKOUT}/functions/b"
    text = report.images_json.read_text()
    assert str(source) not in text and str(project) not in text


def test_an_out_of_tree_images_json_is_the_same_wherever_the_checkout_and_project_are(
    tools, source, tmp_path
):
    one = _build(
        _out_of_tree(source, tmp_path / "p1"),
        tmp_path,
        "one",
        specs=OUT_OF_TREE_SPECS,
        platform_dir=source,
    )
    moved = tmp_path / "moved" / "deeper" / "checkout"
    shutil.copytree(source, moved)
    two = _build(
        _out_of_tree(moved, tmp_path / "p2" / "x"),
        tmp_path,
        "two",
        specs=OUT_OF_TREE_SPECS,
        platform_dir=moved,
        no_cache=True,
    )
    assert one.images_json.read_bytes() == two.images_json.read_bytes()


def test_the_same_code_has_the_same_digest_in_tree_and_out_of_tree(
    tools, source, tmp_path
):
    in_tree = _build(
        source,
        tmp_path,
        "in",
        specs=[ImageSpec("fn-a", "python", "functions/a")],
    )
    out_of_tree = _build(
        _out_of_tree(source, tmp_path / "elsewhere"),
        tmp_path,
        "out",
        specs=[ImageSpec("fn-a", "python", "api")],
        platform_dir=source,
        no_cache=True,
    )
    assert in_tree.records[0]["digest"] == out_of_tree.records[0]["digest"]


def test_a_checkout_source_without_a_platform_dir_is_refused(tools, source, tmp_path):
    spec = ImageSpec("x", "python", "${IDP_PLATFORM_CHECKOUT}/functions/b")
    with pytest.raises(BuildError, match="only an extension project outside"):
        _build(source, tmp_path, "refused", specs=[spec])


def test_an_out_of_tree_relative_first_party_path_is_refused(tools, source, tmp_path):
    project = _out_of_tree(source, tmp_path / "elsewhere")
    (project / "api" / "requirements.txt").write_text("../../lib/idp_common_pkg\n")
    with pytest.raises(Exception, match=r"\$\{IDP_PLATFORM_CHECKOUT\}/lib/<package>"):
        _build(
            project,
            tmp_path,
            "refused",
            specs=OUT_OF_TREE_SPECS[:1],
            platform_dir=source,
        )


def test_a_checkout_source_that_leaves_the_checkout_is_refused(tmp_path):
    """The inventory refuses it first; the engine does too, for a caller that
    builds its specs without the inventory."""
    from idp_sdk._core.images import engine

    checkout = tmp_path / "checkout"
    (checkout / "src").mkdir(parents=True)
    (tmp_path / "outside").mkdir()
    (checkout / "src" / "linked").symlink_to(tmp_path / "outside")
    for source in (
        "${IDP_PLATFORM_CHECKOUT}/../outside",
        "${IDP_PLATFORM_CHECKOUT}/src/linked",
    ):
        with pytest.raises(BuildError, match="leads outside the platform checkout"):
            engine.resolve_source(source, checkout)
    assert engine.resolve_source("${IDP_PLATFORM_CHECKOUT}/src", checkout) == str(
        (checkout / "src").resolve()
    )


# --------------------------------------------------------------------------- #
# The extension root: its packages, and a python image's addFiles
# --------------------------------------------------------------------------- #


def _extension_repo(source: Path, where: Path) -> tuple[Path, Path]:
    """``(repository, project)``: an extension repository with a shared package,
    a data file and a config directory, and one project using all three."""
    repo = where / "ext-repo"
    shared = repo / "lib" / "shared_pkg"
    (shared / "shared_pkg").mkdir(parents=True)
    (shared / "pyproject.toml").write_text('[project]\nname = "shared-pkg"\n')
    (shared / "shared_pkg" / "__init__.py").write_text("S = 1\n")
    (repo / "trust").mkdir()
    (repo / "trust" / "bundle.json").write_text('{"keys": []}\n')
    project = _out_of_tree(source, repo / "features")
    (project / "api" / "requirements.txt").write_text(
        "${IDP_PLATFORM_CHECKOUT}/lib/idp_common_pkg[core]\n"
        "${IDP_EXTENSION_ROOT}/lib/shared_pkg\n"
    )
    (project / "settings").mkdir()
    (project / "settings" / "a.yaml").write_text("a: 1\n")
    return repo, project


ADDED = (
    (
        "/opt/trust/bundle.json",
        "${IDP_EXTENSION_ROOT}/trust/bundle.json",
    ),
    ("/opt/settings", "settings"),
)
EXT_SPEC = ImageSpec("my-ext/api", "python", "api", add_files=ADDED)


def test_an_extension_root_package_is_a_wheel_of_its_own(tools, source, tmp_path):
    repo, project = _extension_repo(source, tmp_path)
    report = _build(
        project,
        tmp_path,
        "ext",
        specs=[EXT_SPEC],
        platform_dir=source,
        extension_dir=repo,
    )
    (record,) = report.records
    assert sorted(record["lock"]["firstParty"]) == ["idp_common[core]", "shared-pkg"]
    assert len(tools("uv", ["build"])) == 2  # idp_common and shared-pkg
    # base, idp_common, shared-pkg, the dependencies, the code, the added files
    assert len(record["layers"]) == 6


def test_added_files_land_where_the_template_says_after_the_code(
    tools, source, tmp_path
):
    repo, project = _extension_repo(source, tmp_path)
    _build(
        project,
        tmp_path,
        "ext",
        specs=[EXT_SPEC],
        platform_dir=source,
        extension_dir=repo,
    )
    (call,) = tools("docker", ["buildx", "build"])
    contexts = dict(
        a.partition("=")[::2]
        for a in [
            call["argv"][i + 1]
            for i, a in enumerate(call["argv"])
            if a == "--build-context"
        ]
    )
    added = Path(contexts["added"])
    assert sorted(
        p.relative_to(added).as_posix() for p in added.rglob("*") if p.is_file()
    ) == [
        "opt/settings/a.yaml",
        "opt/trust/bundle.json",
    ]
    from idp_sdk._core.images import recipes

    # The generated Dockerfile copies them last, over the code.
    text = recipes.dockerfile(
        "python", recipes.Layers(first_party=1, deps=False, code=True, added=True), None
    )
    assert text.index("COPY --from=code") < text.index("COPY --from=added . /")


def test_an_image_without_added_files_is_built_exactly_as_before(
    tools, source, tmp_path
):
    """No addFiles: no added context and the same Dockerfile, so its digest does
    not move."""
    from idp_sdk._core.images import recipes

    layers = recipes.Layers(first_party=1, deps=True, code=True)
    assert "added" not in recipes.dockerfile("python", layers, None)
    report = _build(source, tmp_path, "plain", specs=[SPECS[0]])
    (call,) = tools("docker", ["buildx", "build"])
    assert not any(a.startswith("added=") for a in call["argv"])
    assert report.records[0]["layers"]


def test_the_extension_images_are_the_same_wherever_both_repositories_are(
    tools, source, tmp_path
):
    one_repo, one = _extension_repo(source, tmp_path / "a")
    first = _build(
        one,
        tmp_path,
        "one",
        specs=[EXT_SPEC],
        platform_dir=source,
        extension_dir=one_repo,
    )
    moved = tmp_path / "moved" / "checkout"
    shutil.copytree(source, moved)
    two_repo, two = _extension_repo(moved, tmp_path / "b" / "deeper")
    second = _build(
        two,
        tmp_path,
        "two",
        specs=[EXT_SPEC],
        platform_dir=moved,
        extension_dir=two_repo,
        no_cache=True,
    )
    assert first.images_json.read_bytes() == second.images_json.read_bytes()


@pytest.mark.parametrize(
    "context, message",
    [
        ("${IDP_EXTENSION_ROOT}/../outside.json", "stay inside the extension root"),
        ("${IDP_EXTENSION_ROOT}/trust/absent.json", "is not a file or directory"),
        ("../../../escape", "stay inside the extension project"),
        ("${IDP_OTHER}/x", "the variables a path may start with"),
    ],
)
def test_an_added_file_that_escapes_or_is_missing_is_refused_before_any_build(
    tools, source, tmp_path, context, message
):
    repo, project = _extension_repo(source, tmp_path)
    spec = ImageSpec("my-ext/api", "python", "api", add_files=(("/opt/x", context),))
    with pytest.raises(BuildError, match=message):
        _build(
            project,
            tmp_path,
            "r",
            specs=[spec],
            platform_dir=source,
            extension_dir=repo,
        )
    # Refused before the wheels, the locks and the image build, not part-way.
    assert tools("docker", ["buildx", "build"]) == []
    assert tools("uv", ["build"]) == []


def test_an_ignored_added_file_is_refused(tools, source, tmp_path):
    import subprocess

    repo, project = _extension_repo(source, tmp_path)
    subprocess.run(["git", "init", "-q", "."], cwd=repo, check=True)
    (repo / ".gitignore").write_text("trust/\n")
    spec = ImageSpec(
        "my-ext/api",
        "python",
        "api",
        add_files=(("/opt/t.json", "${IDP_EXTENSION_ROOT}/trust/bundle.json"),),
    )
    with pytest.raises(BuildError, match="git ignores"):
        _build(
            project,
            tmp_path,
            "r",
            specs=[spec],
            platform_dir=source,
            extension_dir=repo,
        )


def test_an_added_link_out_of_its_root_is_refused(tools, source, tmp_path):
    repo, project = _extension_repo(source, tmp_path)
    outside = tmp_path / "host-secrets"
    outside.mkdir()
    (outside / "key").write_text("secret\n")
    (repo / "linked").symlink_to(outside)
    spec = ImageSpec(
        "my-ext/api",
        "python",
        "api",
        add_files=(("/opt/x", "${IDP_EXTENSION_ROOT}/linked"),),
    )
    with pytest.raises(BuildError, match="leads outside the extension root"):
        _build(
            project,
            tmp_path,
            "r",
            specs=[spec],
            platform_dir=source,
            extension_dir=repo,
        )


# --------------------------------------------------------------------------- #
# What git ignores, links out of a root, the name guard, nested added files
# --------------------------------------------------------------------------- #


def _git_repo(repo: Path, ignore: str) -> None:
    import subprocess

    (repo / ".gitignore").write_text(ignore)
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    subprocess.run([*git, "init", "-q", "."], cwd=repo, check=True)
    subprocess.run([*git, "add", "-A"], cwd=repo, check=True)
    subprocess.run([*git, "commit", "-qm", "x"], cwd=repo, check=True)


def _added(context: str) -> ImageSpec:
    return ImageSpec("my-ext/api", "python", "api", add_files=(("/opt/s", context),))


def test_an_ignored_added_directory_is_refused(tools, source, tmp_path):
    repo, project = _extension_repo(source, tmp_path)
    (repo / "secrets").mkdir()
    (repo / "secrets" / "key.txt").write_text("secret\n")
    _git_repo(repo, "secrets/\n")
    with pytest.raises(BuildError, match="git ignores"):
        _build(
            project,
            tmp_path,
            "r",
            specs=[_added("${IDP_EXTENSION_ROOT}/secrets")],
            platform_dir=source,
            extension_dir=repo,
        )


def test_an_ignored_file_reached_through_a_tracked_link_is_refused(
    tools, source, tmp_path
):
    repo, project = _extension_repo(source, tmp_path)
    (repo / "secrets").mkdir()
    (repo / "secrets" / "key.txt").write_text("secret\n")
    (repo / "linkdir").symlink_to("secrets")
    _git_repo(repo, "secrets/\n")
    with pytest.raises(BuildError, match="git ignores"):
        _build(
            project,
            tmp_path,
            "r",
            specs=[_added("${IDP_EXTENSION_ROOT}/linkdir/key.txt")],
            platform_dir=source,
            extension_dir=repo,
        )


def test_added_files_may_not_nest_a_file_inside_another(tools, source, tmp_path):
    repo, project = _extension_repo(source, tmp_path)
    spec = ImageSpec(
        "my-ext/api",
        "python",
        "api",
        add_files=(
            ("/opt/a", "${IDP_EXTENSION_ROOT}/trust/bundle.json"),
            ("/opt/a-x", "settings"),
            ("/opt/a/b", "${IDP_EXTENSION_ROOT}/trust/bundle.json"),
        ),
    )
    with pytest.raises(BuildError, match="under the file /opt/a"):
        _build(
            project,
            tmp_path,
            "r",
            specs=[spec],
            platform_dir=source,
            extension_dir=repo,
        )


def test_a_link_out_of_an_extension_package_is_refused(tools, source, tmp_path):
    repo, project = _extension_repo(source, tmp_path)
    outside = tmp_path / "host-file.txt"
    outside.write_text("host\n")
    (repo / "lib" / "shared_pkg" / "shared_pkg" / "leak.txt").symlink_to(outside)
    with pytest.raises(BuildError, match="is a link out of the package"):
        _build(
            project,
            tmp_path,
            "r",
            specs=[ImageSpec("my-ext/api", "python", "api")],
            platform_dir=source,
            extension_dir=repo,
        )


def test_every_package_of_the_extensions_repository_is_guarded(tmp_path):
    """A sibling package no requirements file lists is first-party too, so a
    resolver that pins it from an index is refused."""
    from idp_sdk._core.images.requirements import extension_distributions

    repo = tmp_path / "repo"
    for name in ("ext_a", "ext_shared"):
        (repo / "lib" / name).mkdir(parents=True)
        (repo / "lib" / name / "pyproject.toml").write_text(
            f'[project]\nname = "{name.replace("_", "-")}"\n'
        )
    (repo / "node_modules" / "x").mkdir(parents=True)
    (repo / "node_modules" / "x" / "pyproject.toml").write_text(
        '[project]\nname = "x"\n'
    )
    assert extension_distributions(repo) == {"ext-a", "ext-shared"}
    _git_repo(repo, "node_modules/\n")
    names = extension_distributions(repo)
    assert names == {"ext-a", "ext-shared"}
    with pytest.raises(BuildError, match="ext-shared"):
        python_build._refuse_first_party_pins("ext-shared==9.9 \\\n", names)


def test_an_ignore_question_git_cannot_answer_counts_as_ignored(tmp_path, monkeypatch):
    """Inside a work tree, an error from git check-ignore is not "not ignored";
    outside one there are no ignore rules at all."""
    import subprocess
    from types import SimpleNamespace

    from idp_sdk._core.images import roots

    answers = {}

    def fake_run(argv, **_kwargs):
        if argv[:2] == ["git", "rev-parse"]:
            return SimpleNamespace(returncode=0, stdout=answers["inside"])
        return SimpleNamespace(returncode=answers["check"], stdout="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    answers.update(inside="true\n", check=128)
    assert roots.git_ignores(tmp_path, "x") is True
    answers.update(check=1)
    assert roots.git_ignores(tmp_path, "x") is False
    answers.update(check=0)
    assert roots.git_ignores(tmp_path, "x") is True
    answers.update(inside="false\n", check=128)
    assert roots.git_ignores(tmp_path, "x") is False


@pytest.mark.parametrize(
    "context", ["${IDP_EXTENSION_ROOT}/.", "${IDP_PLATFORM_CHECKOUT}/.", "."]
)
def test_an_added_context_that_is_a_whole_root_is_refused(
    tools, source, tmp_path, context
):
    repo, project = _extension_repo(source, tmp_path)
    with pytest.raises(BuildError, match="names the whole of a root"):
        _build(
            project,
            tmp_path,
            "r",
            specs=[_added(context)],
            platform_dir=source,
            extension_dir=repo,
        )


# --------------------------------------------------------------------------- #
# The notice layer (third-party-sources.json)
# --------------------------------------------------------------------------- #

REPO_ROOT = Path(__file__).resolve().parents[4]


def _with_sources_spec(source: Path) -> None:
    """The repository's spec and licence copies, in the stand-in checkout."""
    shutil.copy(REPO_ROOT / "third-party-sources.json", source)
    shutil.copytree(REPO_ROOT / "images" / "notices", source / "images" / "notices")


def _contexts(call) -> dict:
    argv = call["argv"]
    return dict(
        argv[i + 1].partition("=")[::2]
        for i, a in enumerate(argv)
        if a == "--build-context"
    )


def test_every_lambda_image_gets_the_notice_layer_of_its_base(tools, source, tmp_path):
    _with_sources_spec(source)
    report = _build(source, tmp_path, "one")
    records = {r["key"]: r for r in report.records}
    # base, notices, idp_common, deps, code
    assert len(records["fn-a"]["layers"]) == 5
    trees = {}
    for call in tools("docker", ["buildx", "build"]):
        argv = call["argv"]
        key = argv[argv.index("--file") + 1].split("/")[-2]
        tree = Path(_contexts(call)["notices"])
        trees[key] = tree
        files = sorted(
            p.relative_to(tree).as_posix() for p in tree.rglob("*") if p.is_file()
        )
        if key == "dmn":
            assert files == ["usr/share/doc/idp/SOURCES.txt"]
        else:
            assert files == [
                "usr/share/doc/idp/SOURCES.txt",
                "usr/share/doc/idp/gdbm/COPYING",
                "usr/share/doc/idp/libxcrypt/AUTHORS",
                "usr/share/doc/idp/libxcrypt/COPYING.LIB",
                "usr/share/doc/idp/libxcrypt/LICENSING",
            ]
    # One tree per group, shared by every image of that base.
    assert trees["fn-a"] == trees["fn-b"] == trees["chat"] != trees["dmn"]


def test_a_changed_notice_rebuilds_the_images_of_its_group(tools, source, tmp_path):
    _with_sources_spec(source)
    first = _build(source, tmp_path, "one")
    spec = json.loads((source / "third-party-sources.json").read_text())
    spec["groups"]["lambda-java"]["title"] = "another title"
    (source / "third-party-sources.json").write_text(json.dumps(spec))
    second = _build(source, tmp_path, "one")
    before = {r["key"]: r["digest"] for r in first.records}
    after = {r["key"]: r["digest"] for r in second.records}
    assert before["fn-a"] == after["fn-a"]
    assert before["dmn"] != after["dmn"]


def test_a_licence_copy_that_differs_from_its_pin_fails_the_build(
    tools, source, tmp_path
):
    _with_sources_spec(source)
    (source / "images" / "notices" / "gdbm" / "COPYING").write_text("edited\n")
    with pytest.raises(BuildError, match="does not have the SHA-256"):
        _build(source, tmp_path, "one", specs=[SPECS[0]])
