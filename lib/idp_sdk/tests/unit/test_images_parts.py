# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The image build's parts: settings, requirements, recipes, bytecode and the store."""

import base64
import gzip
import hashlib
import importlib.util
import io
import json
import shutil
import sys
import tarfile
from pathlib import Path

import pytest

from idp_sdk._core.images import python_build, recipes
from idp_sdk._core.images.requirements import RequirementsError, read_requirements
from idp_sdk._core.images.settings import (
    MirrorSettings,
    RegistryMirror,
    SettingsError,
    apply_mirrors,
    load_lock,
    normalize_reference,
)
from idp_sdk._core.images.store import (
    PYC_MAGIC_312,
    Store,
    bytecode_findings,
)
from idp_sdk._core.images.tools import BuildError, Runner

REPO_ROOT = Path(__file__).resolve().parents[4]


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #


def test_the_committed_lock_pins_every_image_by_digest():
    lock = load_lock(REPO_ROOT)
    assert set(lock) == {
        "lambda-python",
        "lambda-java",
        "maven",
        "lambda-adapter",
        "buildkit",
    }
    for ref in lock.values():
        assert ref.digest.startswith("sha256:") and len(ref.digest) == 71
        assert "@" not in ref.name
    assert lock["lambda-python"].name.endswith(":3.12-arm64")
    assert lock["lambda-java"].name.endswith(":21-arm64")


def test_a_flag_beats_its_environment_variable_which_beats_nothing():
    environ = {"PIP_INDEX_URL": "https://pip", "UV_INDEX_URL": "https://uv"}
    assert MirrorSettings.from_sources({}, environ).python_index_url == "https://uv"
    assert (
        MirrorSettings.from_sources(
            {}, {"PIP_INDEX_URL": "https://pip"}
        ).python_index_url
        == "https://pip"
    )
    flagged = MirrorSettings.from_sources({"python_index_url": "https://flag"}, environ)
    assert flagged.python_index_url == "https://flag"
    assert MirrorSettings.from_sources({}, {}).python_index_url is None


@pytest.mark.parametrize(
    "setting, variable",
    [
        ("npm_registry", "npm_config_registry"),
        ("npm_registry", "NPM_CONFIG_REGISTRY"),
        ("node_mirror", "NODE_MIRROR"),
        ("node_mirror", "NVM_NODEJS_ORG_MIRROR"),
        ("maven_mirror_url", "MAVEN_MIRROR_URL"),
        ("buildkit_image", "BUILDKIT_IMAGE"),
        ("lambda_python_base_image", "IDP_LAMBDA_PYTHON_BASE_IMAGE"),
    ],
)
def test_each_setting_defaults_from_its_environment_variable(setting, variable):
    settings = MirrorSettings.from_sources({}, {variable: "value"})
    assert getattr(settings, setting) == "value"


def test_list_settings_split_and_repeat():
    settings = MirrorSettings.from_sources(
        {},
        {
            "UV_EXTRA_INDEX_URL": "https://a https://b",
            "IDP_REGISTRY_MIRRORS": "public.ecr.aws=m/e, docker.io=m/d",
        },
    )
    assert settings.python_extra_index_url == ("https://a", "https://b")
    assert [m.prefix for m in settings.registry_mirrors] == [
        "public.ecr.aws",
        "docker.io",
    ]


def test_the_tool_environment_carries_the_mirrors_to_npm_pip_and_uv():
    env = MirrorSettings.from_sources(
        {
            "python_index_url": "https://p",
            "npm_registry": "https://n",
            "node_mirror": "https://o",
        },
        {},
    ).tool_environment()
    assert env == {
        "UV_INDEX_URL": "https://p",
        "PIP_INDEX_URL": "https://p",
        "npm_config_registry": "https://n",
        "NODE_MIRROR": "https://o",
    }


@pytest.mark.parametrize(
    "reference, expected",
    [
        ("moby/buildkit:v1", "docker.io/moby/buildkit:v1"),
        ("python:3", "docker.io/library/python:3"),
        ("public.ecr.aws/lambda/python:3.12", "public.ecr.aws/lambda/python:3.12"),
        ("localhost/x:1", "localhost/x:1"),
        ("registry:5000/x", "registry:5000/x"),
    ],
)
def test_references_are_normalized_as_docker_reads_them(reference, expected):
    assert normalize_reference(reference) == expected


def test_the_longest_registry_mirror_prefix_wins_and_docker_hub_matches_either_spelling():
    mirrors = [
        RegistryMirror.parse("public.ecr.aws=m.example.com/ecr"),
        RegistryMirror.parse("public.ecr.aws/lambda=m.example.com/lambda"),
        RegistryMirror.parse("moby=m.example.com/hub/moby"),
    ]
    assert (
        apply_mirrors("public.ecr.aws/lambda/python:3", mirrors)
        == "m.example.com/lambda/python:3"
    )
    assert (
        apply_mirrors("public.ecr.aws/docker/library/maven:3", mirrors)
        == "m.example.com/ecr/docker/library/maven:3"
    )
    assert (
        apply_mirrors("docker.io/moby/buildkit:v1", mirrors)
        == "m.example.com/hub/moby/buildkit:v1"
    )
    assert apply_mirrors("public.ecr.awsx/y", mirrors) == "public.ecr.awsx/y"


def test_a_malformed_registry_mirror_is_refused():
    with pytest.raises(SettingsError, match="PREFIX=REPLACEMENT"):
        RegistryMirror.parse("public.ecr.aws")


def test_an_override_without_a_digest_is_pinned_by_asking_the_registry():
    lock = load_lock(REPO_ROOT)
    asked = []
    settings = MirrorSettings.from_sources(
        {
            "maven_image": "mirror.example.com/maven:3",
            "registry_mirrors": ["mirror.example.com=m2.example.com"],
        },
        {},
    )
    resolved = settings.resolve_images(
        lock, lambda ref: asked.append(ref) or "sha256:" + "a" * 64
    )
    assert asked == ["m2.example.com/maven:3"]
    assert resolved["maven"].pinned == "m2.example.com/maven:3@sha256:" + "a" * 64
    assert resolved["lambda-python"] == lock["lambda-python"]


def test_an_override_without_a_digest_and_no_lookup_is_refused():
    settings = MirrorSettings.from_sources({"maven_image": "maven:3"}, {})
    with pytest.raises(SettingsError, match="no digest"):
        settings.resolve_images(load_lock(REPO_ROOT), None)


def test_a_lock_that_misses_an_image_or_pins_an_unknown_one_is_refused(tmp_path):
    (tmp_path / "images").mkdir()
    data = json.loads((REPO_ROOT / "images" / "base-images.lock.json").read_text())
    del data["images"]["maven"]
    (tmp_path / "images" / "base-images.lock.json").write_text(json.dumps(data))
    with pytest.raises(SettingsError, match="does not pin the 'maven' image"):
        load_lock(tmp_path)
    data = json.loads((REPO_ROOT / "images" / "base-images.lock.json").read_text())
    data["images"]["extra"] = data["images"]["maven"]
    (tmp_path / "images" / "base-images.lock.json").write_text(json.dumps(data))
    with pytest.raises(SettingsError, match="nothing uses"):
        load_lock(tmp_path)


# --------------------------------------------------------------------------- #
# Requirements
# --------------------------------------------------------------------------- #


@pytest.fixture
def checkout(tmp_path):
    for name, dist in (("idp_common_pkg", "idp_common"), ("idp_sdk", "idp-sdk")):
        (tmp_path / "lib" / name).mkdir(parents=True)
        (tmp_path / "lib" / name / "pyproject.toml").write_text(
            f'[project]\nname = "{dist}"\n'
        )
    (tmp_path / "fn").mkdir()
    return tmp_path


def _requirements(checkout, text):
    (checkout / "fn" / "requirements.txt").write_text(text)
    return read_requirements(checkout, "fn")


@pytest.mark.parametrize(
    "line",
    [
        "../../lib/idp_common_pkg[ocr,core]",
        "../../../lib/idp_common_pkg[core, ocr]  # comment",
        "./lib/idp_common_pkg/[ocr,core]",
        "../../lib/idp_common_pkg[core]\n../../lib/idp_common_pkg[ocr]",
    ],
)
def test_a_first_party_path_at_any_depth_is_named_by_its_lib_directory(checkout, line):
    parsed = _requirements(checkout, f"boto3>=1\n{line}\n")
    assert parsed.third_party == ("boto3>=1",)
    (first,) = parsed.first_party
    assert (first.directory, first.distribution, first.extras) == (
        "lib/idp_common_pkg",
        "idp_common",
        ("core", "ocr"),
    )


@pytest.mark.parametrize(
    "line, message",
    [
        ("-r other.txt", "is an option"),
        ("--extra-index-url https://x", "is an option"),
        ("-e ../../lib/idp_common_pkg", "is an option"),
        ("../../vendor/thing", "something other than a package under lib/"),
        ("thing @ file:///tmp/thing.whl", "is a direct reference"),
        (
            "requests @ https://example.invalid/requests-2.0-py3-none-any.whl",
            "is a direct reference",
        ),
        ("git+https://example.invalid/repo.git", "is a direct reference"),
        ("thing@file:///tmp/thing.whl", "is a direct reference"),
        ("thing@file:/tmp/thing.whl", "is a direct reference"),
        ("thing @ file:thing.whl", "is a direct reference"),
        ("thing@ https://example.invalid/t.whl", "is a direct reference"),
        ("idp_common[core]>=0.1", "first-party package"),
        ("idp-sdk", "first-party package"),
        ("IDP.Common", "first-party package"),
    ],
)
def test_options_includes_and_other_paths_are_refused(checkout, line, message):
    with pytest.raises(RequirementsError, match=message):
        _requirements(checkout, line + "\n")


def test_no_requirements_file_is_an_empty_set(checkout):
    assert read_requirements(checkout, "fn").empty


# --------------------------------------------------------------------------- #
# Recipes
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "recipe", [r for r in recipes.RECIPES if r not in recipes.DOCKERFILE_RECIPES]
)
def test_no_recipe_runs_anything_in_the_image(recipe):
    text = recipes.dockerfile(
        recipe, recipes.Layers(1, True, True), ("a::b",), {"k": "v"}
    )
    instructions = {line.split()[0] for line in text.splitlines()}
    assert instructions <= {"ARG", "FROM", "COPY", "ENV", "CMD", "ENTRYPOINT", "LABEL"}


def test_the_dockerfile_recipe_is_never_generated():
    """Its Dockerfile is the image's own; generating one would drop its RUN steps."""
    assert recipes.DOCKERFILE_RECIPES == ("dockerfile",)
    with pytest.raises(recipes.RecipeError, match="none is generated"):
        recipes.dockerfile("dockerfile", recipes.Layers(0, False, True), None)


def test_the_lwa_recipe_overrides_the_entrypoint_and_copies_the_arm64_adapter():
    text = recipes.dockerfile("python-lwa", recipes.Layers(1, True, True), None)
    assert "FROM ${LAMBDA_ADAPTER_IMAGE} AS adapter" in text
    assert "COPY --from=adapter /lambda-adapter /opt/extensions/lambda-adapter" in text
    assert 'ENTRYPOINT ["/var/task/run.sh"]' in text
    assert "AWS_LWA_INVOKE_MODE=response_stream" in text and "PORT=8080" in text
    assert "AWS_LAMBDA_EXEC_WRAPPER" not in text


def test_the_python_recipe_defaults_its_command_and_tolerates_no_git():
    text = recipes.dockerfile("python", recipes.Layers(0, False, True), None)
    assert text.splitlines()[-1] == 'CMD ["index.handler"]'
    assert "GIT_PYTHON_REFRESH=quiet" in text and "PYTHONDONTWRITEBYTECODE=1" in text


def test_the_java_recipe_needs_a_handler():
    with pytest.raises(recipes.RecipeError, match="ImageConfig.Command"):
        recipes.dockerfile("java", recipes.Layers(0, False, True), None)


def test_the_first_party_layers_come_first():
    text = recipes.dockerfile("python", recipes.Layers(2, True, True), None)
    copies = [line for line in text.splitlines() if line.startswith("COPY")]
    assert copies == [
        "COPY --from=fp-0 . /var/task/",
        "COPY --from=fp-1 . /var/task/",
        "COPY --from=deps . /var/task/",
        "COPY --from=code . /var/task/",
    ]


# --------------------------------------------------------------------------- #
# Bytecode
# --------------------------------------------------------------------------- #

SET_HEAVY = "def f(x):\n    return x in {'alpha', 'beta', 'gamma', 'delta', 'epsilon', 'zeta'}\n"


def _tree(root, count=12):
    for index in range(count):
        package = root / f"pkg{index % 3}"
        package.mkdir(parents=True, exist_ok=True)
        (package / f"m{index}.py").write_text(SET_HEAVY + f"VALUE = {index}\n")


# --------------------------------------------------------------------------- #
# Console scripts
# --------------------------------------------------------------------------- #

#: An interpreter path longer than Linux reads from a shebang line (127 bytes), the
#: length that makes uv write its /bin/sh launcher instead of ``#!<path>``.
LONG_INTERPRETER = "/home/runner/work/" + "x" * 120 + "/.venv/bin/python"
RUNTIME_SHEBANG = b"#!/var/lang/bin/python3.12"


def _launcher(interpreter, newline="\n"):
    return newline.join(
        ["#!/bin/sh", f"'''exec' '{interpreter}' \"$0\" \"$@\"", "' '''", ""]
    ).encode()


@pytest.mark.parametrize(
    "written, expected",
    [
        (b"#!/build/.venv/bin/python\nimport sys\n", b"\nimport sys\n"),
        (b"#!/usr/bin/env python3\nimport sys\n", b"\nimport sys\n"),
        (_launcher(LONG_INTERPRETER) + b"import sys\n", b"\nimport sys\n"),
        (
            _launcher(LONG_INTERPRETER, "\r\n") + b"import sys\r\n",
            b"\r\nimport sys\r\n",
        ),
        (_launcher(LONG_INTERPRETER) + b"\nimport sys\n", b"\n\nimport sys\n"),
    ],
    ids=["short", "env", "sh-launcher", "sh-launcher-crlf", "sh-launcher-py-script"],
)
def test_every_console_script_shape_uv_writes_names_the_runtime(
    tmp_path, written, expected
):
    (tmp_path / "bin").mkdir()
    script = tmp_path / "bin" / "tool"
    script.write_bytes(written)
    assert python_build.rewrite_shebangs(tmp_path) == 1
    assert script.read_bytes() == RUNTIME_SHEBANG + expected


def test_the_launcher_line_is_what_puts_the_path_into_a_scripts_bytecode(tmp_path):
    """Why a ``bin/*.py`` launcher has to be rewritten before the compile step."""
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "jp.py").write_bytes(
        _launcher(LONG_INTERPRETER) + b"\nimport sys\n"
    )
    compiler = python_build.Compiler(sys.executable, "3.12.0")
    python_build.compile_bytecode(tmp_path, compiler, Runner(), jobs=1)
    (pyc,) = (tmp_path / "bin" / "__pycache__").glob("jp.*.pyc")
    assert LONG_INTERPRETER.encode() in pyc.read_bytes()

    shutil.rmtree(tmp_path / "bin" / "__pycache__")
    python_build.rewrite_shebangs(tmp_path)
    python_build.compile_bytecode(tmp_path, compiler, Runner(), jobs=1)
    (pyc,) = (tmp_path / "bin" / "__pycache__").glob("jp.*.pyc")
    assert LONG_INTERPRETER.encode() not in pyc.read_bytes()


def _record_hash(data):
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
    return "sha256=" + digest.decode()


@pytest.mark.parametrize("newline", ["\n", "\r\n"])
def test_the_record_row_of_a_rewritten_script_hashes_what_ships(tmp_path, newline):
    """A RECORD written for the as-installed script holds a hash of the host path."""
    (tmp_path / "bin").mkdir()
    written = _launcher(LONG_INTERPRETER) + b"import sys\n"
    (tmp_path / "bin" / "tool").write_bytes(written)
    (tmp_path / "bin" / "hello").write_bytes(b"#!/bin/sh\necho hello\n")
    dist_info = tmp_path / "pkg-1.0.dist-info"
    dist_info.mkdir()
    kept = [
        "pkg/__init__.py,sha256=abc,3",
        '"pkg/a,b.py",sha256=def,4',
        "bin/hello,sha256=ghi,22",
        "pkg-1.0.dist-info/RECORD,,",
    ]
    rows = [f"bin/tool,{_record_hash(written)},{len(written)}", *kept]
    (dist_info / "RECORD").write_bytes(newline.join(rows + [""]).encode())

    python_build.rewrite_shebangs(tmp_path)

    shipped = (tmp_path / "bin" / "tool").read_bytes()
    assert (dist_info / "RECORD").read_bytes() == newline.join(
        [f"bin/tool,{_record_hash(shipped)},{len(shipped)}", *kept, ""]
    ).encode()


def test_scripts_that_run_no_python_are_left_alone(tmp_path):
    (tmp_path / "bin").mkdir()
    shell = b"#!/bin/sh\necho hello\n"
    (tmp_path / "bin" / "hello").write_bytes(shell)
    (tmp_path / "bin" / "data").write_bytes(b"not a script")
    assert python_build.rewrite_shebangs(tmp_path) == 0
    assert (tmp_path / "bin" / "hello").read_bytes() == shell


def test_a_launcher_of_another_shape_fails_the_build_naming_it(tmp_path):
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "odd").write_bytes(
        f"#!/bin/sh\n# generated\n'''exec' '{LONG_INTERPRETER}' \"$0\"\n' '''\n".encode()
    )
    with pytest.raises(BuildError, match="bin/odd starts with a launcher"):
        python_build.rewrite_shebangs(tmp_path)


def test_bytecode_is_unchecked_hash_and_records_the_task_path(tmp_path):
    _tree(tmp_path / "a")
    compiler = python_build.Compiler(sys.executable, "3.12.0")
    python_build.compile_bytecode(tmp_path / "a", compiler, Runner(), jobs=8)

    pycs = sorted((tmp_path / "a").rglob("*.pyc"))
    assert len(pycs) == 12
    for pyc in pycs:
        data = pyc.read_bytes()
        assert data[:4] == importlib.util.MAGIC_NUMBER
        assert int.from_bytes(data[4:8], "little") == 1  # unchecked-hash
        assert b"/var/task/pkg" in data and str(tmp_path).encode() not in data


def test_bytecode_is_the_same_whichever_directory_it_was_compiled_in(tmp_path):
    compiler = python_build.Compiler(sys.executable, "3.12.0")
    for name in ("a", "b"):
        _tree(tmp_path / name)
        python_build.compile_bytecode(tmp_path / name, compiler, Runner(), jobs=8)
    a = {
        p.relative_to(tmp_path / "a"): p.read_bytes()
        for p in (tmp_path / "a").rglob("*.pyc")
    }
    b = {
        p.relative_to(tmp_path / "b"): p.read_bytes()
        for p in (tmp_path / "b").rglob("*.pyc")
    }
    assert a == b


def test_the_share_count_is_a_constant_not_the_host_cpu_count():
    assert python_build.BYTECODE_SHARES == 4


def test_a_file_that_does_not_compile_fails_the_build_naming_it(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "bad.py").write_text("def (:\n")
    compiler = python_build.Compiler(sys.executable, "3.12.0")
    with pytest.raises(BuildError, match="bad.py"):
        python_build.compile_bytecode(tmp_path / "a", compiler, Runner(), jobs=1)


def test_the_compile_environment_fixes_the_hash_seed():
    env = Runner().env()
    assert env["PYTHONHASHSEED"] == "0" and env["SOURCE_DATE_EPOCH"] == "0"
    assert env["UV_NO_INSTALLER_METADATA"] == "1"


def _header(flags, magic=PYC_MAGIC_312):
    return magic + flags.to_bytes(4, "little") + b"\0" * 8


def test_the_bytecode_check_names_every_missing_or_wrong_pyc():
    files = {
        "var/task/ok.py": None,
        "var/task/__pycache__/ok.cpython-312.pyc": _header(1),
        "var/task/missing.py": None,
        "var/task/stamp.py": None,
        "var/task/__pycache__/stamp.cpython-312.pyc": _header(0),
        "var/task/checked.py": None,
        "var/task/__pycache__/checked.cpython-312.pyc": _header(3),
        "var/task/other.py": None,
        "var/task/__pycache__/other.cpython-312.pyc": _header(1, b"\x00\x00\r\n"),
        "var/task/data.json": None,
    }
    findings = bytecode_findings(files)
    assert len(findings) == 4
    assert any(f.startswith("var/task/missing.py: no") for f in findings)
    assert any("stamp.py" in f and "flags 0" in f for f in findings)
    assert any("checked.py" in f and "flags 3" in f for f in findings)
    assert any("other.py" in f and "magic" in f for f in findings)


# --------------------------------------------------------------------------- #
# Store
# --------------------------------------------------------------------------- #


def _oci_tar(path, payload=b"layer"):
    layer = gzip.compress(payload, mtime=0)
    config = b'{"architecture":"arm64"}'
    blobs = {hashlib.sha256(b).hexdigest(): b for b in (layer, config)}
    manifest = json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {
                "digest": "sha256:" + hashlib.sha256(config).hexdigest(),
                "size": len(config),
            },
            "layers": [
                {
                    "digest": "sha256:" + hashlib.sha256(layer).hexdigest(),
                    "size": len(layer),
                }
            ],
        }
    ).encode()
    digest = hashlib.sha256(manifest).hexdigest()
    blobs[digest] = manifest
    index = json.dumps(
        {
            "manifests": [
                {
                    "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "digest": "sha256:" + digest,
                }
            ]
        }
    ).encode()
    with tarfile.open(path, "w") as tar:
        for name, data in [
            ("index.json", index),
            *((f"blobs/sha256/{h}", b) for h, b in blobs.items()),
        ]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return "sha256:" + digest


def test_an_import_stores_each_blob_once_and_returns_the_manifest(tmp_path):
    store = Store(tmp_path / "oci")
    store.init()
    digest = _oci_tar(tmp_path / "a.tar")
    manifest = store.import_oci_tar(tmp_path / "a.tar")
    again = store.import_oci_tar(tmp_path / "a.tar")
    assert manifest.digest == again.digest == digest
    assert len(list(store.blob_dir.iterdir())) == 3 and store.complete(digest)


def test_a_blob_whose_bytes_do_not_match_its_name_is_refused(tmp_path):
    store = Store(tmp_path / "oci")
    store.init()
    with pytest.raises(BuildError, match="does not hash to its name"):
        store.put("sha256:" + "0" * 64, io.BytesIO(b"other bytes"))
    assert list(store.blob_dir.iterdir()) == []


def test_prune_keeps_exactly_the_listed_images(tmp_path):
    store = Store(tmp_path / "oci")
    store.init()
    keep = store.import_oci_tar(_write(tmp_path, b"one"))
    store.import_oci_tar(_write(tmp_path, b"two"))
    assert store.prune([keep.digest]) == 2  # the other image's manifest and layer
    assert store.complete(keep.digest)


def _write(tmp_path, payload):
    path = tmp_path / f"{payload.decode()}.tar"
    _oci_tar(path, payload)
    return path


# --------------------------------------------------------------------------- #
# Requirements of an extension project outside the checkout
# --------------------------------------------------------------------------- #


@pytest.fixture
def project(tmp_path_factory):
    """An out-of-tree extension project: a function directory and no lib/.

    Beside the ``checkout`` fixture's directory, not inside it.
    """
    root = tmp_path_factory.mktemp("ext-repo") / "features" / "my-ext"
    (root / "api").mkdir(parents=True)
    return root


def _project_requirements(project, checkout, text):
    (project / "api" / "requirements.txt").write_text(text)
    return read_requirements(project, "api", checkout)


@pytest.mark.parametrize(
    "line",
    [
        "${IDP_PLATFORM_CHECKOUT}/lib/idp_common_pkg[ocr,core]",
        "${IDP_PLATFORM_CHECKOUT}/lib/idp_common_pkg/[core, ocr]  # comment",
    ],
)
def test_the_checkout_placeholder_names_a_first_party_package_of_the_named_checkout(
    project, checkout, line
):
    parsed = _project_requirements(project, checkout, f"boto3>=1\n{line}\n")
    assert parsed.third_party == ("boto3>=1",)
    (first,) = parsed.first_party
    assert (first.directory, first.distribution, first.extras) == (
        "lib/idp_common_pkg",
        "idp_common",
        ("core", "ocr"),
    )


def test_the_checkout_placeholder_is_read_in_the_checkout_too(checkout):
    parsed = _requirements(checkout, "${IDP_PLATFORM_CHECKOUT}/lib/idp_sdk\n")
    assert [p.distribution for p in parsed.first_party] == ["idp-sdk"]


@pytest.mark.parametrize(
    "line, message",
    [
        # A path from an out-of-tree project points into its own repository.
        ("../../lib/idp_common_pkg[core]", "outside the accelerator checkout"),
        ("/abs/lib/idp_common_pkg", "outside the accelerator checkout"),
        ("file:../lib/idp_common_pkg", "outside the accelerator checkout"),
        ("${IDP_PLATFORM_CHECKOUT}/lib/not_a_package", "something other than"),
        ("${IDP_PLATFORM_CHECKOUT}/vendor/idp_common_pkg", "the variable forms"),
        ("${OTHER_CHECKOUT}/lib/idp_common_pkg", "the variable forms"),
        ("idp_common[core]", "first-party package"),
    ],
)
def test_an_out_of_tree_project_names_first_party_packages_only_by_the_placeholder(
    project, checkout, line, message
):
    with pytest.raises(RequirementsError, match=message):
        _project_requirements(project, checkout, line + "\n")


def test_a_checkout_function_built_for_an_out_of_tree_project_keeps_its_paths(
    project, checkout
):
    # The upgrade neutraliser's source is the checkout's, named
    # ${IDP_PLATFORM_CHECKOUT}/src/...; the engine resolves it to an absolute path.
    (checkout / "fn" / "requirements.txt").write_text("../lib/idp_common_pkg[cfn]\n")
    parsed = read_requirements(project, str(checkout / "fn"), checkout)
    assert [p.extras for p in parsed.first_party] == [("cfn",)]


# --------------------------------------------------------------------------- #
# The extension's own packages: ${IDP_EXTENSION_ROOT}/ and project-relative
# --------------------------------------------------------------------------- #


def _package(root: Path, relative: str, name: str) -> Path:
    directory = root / relative
    (directory / name.replace("-", "_")).mkdir(parents=True)
    (directory / "pyproject.toml").write_text(f'[project]\nname = "{name}"\n')
    return directory


@pytest.fixture
def repository(project):
    """The extension's repository: ``project`` is ``<repo>/features/my-ext``."""
    return project.parent.parent


def _ext_requirements(project, checkout, repository, text):
    (project / "api" / "requirements.txt").write_text(text)
    return read_requirements(project, "api", checkout, repository)


def test_an_extension_root_package_is_named_from_its_root_and_built_from_where_it_is(
    project, checkout, repository
):
    where = _package(repository, "lib/shared_pkg", "shared-pkg")
    parsed = _ext_requirements(
        project, checkout, repository, "${IDP_EXTENSION_ROOT}/lib/shared_pkg[a]\n"
    )
    (first,) = parsed.first_party
    assert (first.directory, first.distribution, first.extras) == (
        "${IDP_EXTENSION_ROOT}/lib/shared_pkg",
        "shared-pkg",
        ("a",),
    )
    assert first.location == str(where.resolve())


def test_a_project_relative_package_inside_the_project_is_built_too(
    project, checkout, repository
):
    _package(project, "ext_pkg", "ext-pkg")
    parsed = _ext_requirements(
        project, checkout, repository, "../ext_pkg[x]\n../ext_pkg[y]\n"
    )
    (first,) = parsed.first_party
    assert (first.directory, first.extras) == ("./ext_pkg", ("x", "y"))


def test_the_same_package_has_the_same_name_wherever_the_repository_is(
    checkout, tmp_path_factory
):
    names = []
    for base in ("one", "two/deeper"):
        repo = tmp_path_factory.mktemp("r") / base
        project = repo / "features" / "my-ext"
        (project / "api").mkdir(parents=True)
        _package(repo, "lib/shared_pkg", "shared-pkg")
        parsed = _ext_requirements(
            project, checkout, repo, "${IDP_EXTENSION_ROOT}/lib/shared_pkg\n"
        )
        names.append(parsed.first_party)
    assert names[0] == names[1]  # location is not compared


@pytest.mark.parametrize(
    "line, message",
    [
        ("../../../outside_pkg", "leads outside this extension project"),
        ("${IDP_EXTENSION_ROOT}/../outside_pkg", "stay inside the extension root"),
        ("${IDP_EXTENSION_ROOT}/lib/absent", "not a directory of the extension root"),
        ("${IDP_EXTENSION_ROOT}/lib/no_pyproject", "holds no pyproject.toml"),
        ("../not_a_dir", "not a directory of the extension project"),
        ("${IDP_EXTENSION_ROOT}/lib/clash", "name of a package of the accelerator"),
    ],
)
def test_an_extension_package_that_escapes_or_is_no_package_is_refused(
    project, checkout, repository, line, message
):
    (repository / "lib" / "no_pyproject").mkdir(parents=True)
    _package(repository, "lib/clash", "idp_common")
    with pytest.raises(RequirementsError, match=message):
        _ext_requirements(project, checkout, repository, line + "\n")


def test_the_extension_root_prefix_is_refused_inside_the_checkout(checkout):
    with pytest.raises(RequirementsError, match="variable forms"):
        _requirements(checkout, "${IDP_EXTENSION_ROOT}/lib/idp_common_pkg\n")


def test_without_an_extension_root_the_prefix_names_nothing(project, checkout):
    with pytest.raises(RequirementsError, match="only an extension project outside"):
        _ext_requirements(project, checkout, None, "${IDP_EXTENSION_ROOT}/lib/x\n")


def test_an_ignored_project_package_is_refused(project, checkout, repository):
    import subprocess

    _package(project, "ext_pkg", "ext-pkg")
    (repository / ".gitignore").write_text("ext_pkg/\n")
    subprocess.run(["git", "init", "-q", "."], cwd=repository, check=True)
    with pytest.raises(RequirementsError, match="git ignores"):
        _ext_requirements(project, checkout, repository, "../ext_pkg\n")
