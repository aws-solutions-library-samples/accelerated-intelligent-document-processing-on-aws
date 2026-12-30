# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The ``dockerfile`` recipe (``idp_sdk/_core/images/dockerfile_build.py``).

The two feature images whose Dockerfiles run commands (the decision-model decider
and the Test Set Generator's AgentCore container) are built at publish time by this
recipe. These tests drive it through the stand-in ``docker`` of
``fixtures/images_stub_tools.py`` and read back what BuildKit was asked to do, and
test the descriptor, the arm64-execution check, the Hub check and the git source
directly. A real build of both images is a manual measurement, recorded in the
pull request that added the recipe, because one takes hours under QEMU.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from test_images_engine import LOCK, tools  # noqa: F401 - fixture

from idp_sdk._core.images import (
    BuildError,
    BuildOptions,
    ImageSpec,
    MirrorSettings,
    build_images,
    dockerfile_build,
)
from idp_sdk._core.images import __main__ as cli
from idp_sdk._core.images.settings import ImageRef, RegistryMirror
from idp_sdk._core.images.tools import Runner

SHA = "1" * 40


def _git(*args, cwd):
    subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def checkout(tmp_path):
    """A git checkout with one dockerfile-recipe image and a first-party package."""
    root = tmp_path / "src"
    (root / "images").mkdir(parents=True)
    shutil.copy(LOCK, root / "images" / "base-images.lock.json")
    package = root / "lib" / "pkg"
    (package / "pkg").mkdir(parents=True)
    (package / "pyproject.toml").write_text('[project]\nname = "pkg"\n')
    (package / "pkg" / "__init__.py").write_text("X = 1\n")
    (package / "tests").mkdir()
    (package / "tests" / "test_pkg.py").write_text("raise SystemExit\n")
    (package / "manual_tests" / "agents").mkdir(parents=True)
    (package / "manual_tests" / "agents" / "run.py").write_text("raise SystemExit\n")
    image = root / "features" / "f" / "runtime"
    (image / "runtime").mkdir(parents=True)
    (image / "Dockerfile").write_text(
        "ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nRUN apt-get update\n"
        "COPY --from=pkg . /app/pkg\nCOPY runtime/ /app/\n"
    )
    (image / "runtime" / "handler.py").write_text("print('serve')\n")
    (image / "local.env").write_text("SECRET=1\n")
    (image / ".gitignore").write_text("local.env\n")
    _descriptor(image)
    _git("init", "-q", ".", cwd=root)
    return root


def _descriptor(image: Path, **changes) -> None:
    document = {
        "schemaVersion": 1,
        "dockerfile": "Dockerfile",
        "context": {"path": "."},
        "contexts": {"pkg": "lib/pkg"},
        "baseImage": {"arg": "BASE_IMAGE", "lock": "lambda-python"},
        "buildArgs": {"MODE": "fast"},
        "qemuSafe": True,
    }
    document.update(changes)
    (image / dockerfile_build.DESCRIPTOR).write_text(json.dumps(document))


SPEC = ImageSpec("f/runtime", "dockerfile", "features/f/runtime")


def _build(root, tmp_path, name, specs=(SPEC,), **kwargs):
    kwargs.setdefault("arm64_execution", lambda: "emulated")
    kwargs.setdefault("verify_hub_revisions", lambda descriptor: None)
    logged: list[str] = []
    report = build_images(
        list(specs),
        BuildOptions(
            source_dir=root,
            work_dir=tmp_path / name / "work",
            store_dir=tmp_path / name / "oci",
            settings=kwargs.pop("settings", MirrorSettings()),
            log=logged.append,
            **kwargs,
        ),
    )
    return report, logged


def _buildx(tools):  # noqa: F811 - the fixture's call log
    (call,) = [c for c in tools("docker", ["buildx", "build"])]
    return call["argv"]


def _options(argv, name):
    return [argv[i + 1] for i, a in enumerate(argv) if a == name]


# --------------------------------------------------------------------------- #
# What BuildKit is asked to do
# --------------------------------------------------------------------------- #


def test_the_image_is_built_from_its_own_dockerfile_for_arm64(
    tools,  # noqa: F811
    checkout,
    tmp_path,
):
    report, logged = _build(checkout, tmp_path, "one")
    argv = _buildx(tools)
    lock = json.loads(LOCK.read_text())["images"]["lambda-python"]

    assert _options(argv, "--platform") == ["linux/arm64"]
    assert "--provenance=false" in argv and "--sbom=false" in argv
    assert f"BASE_IMAGE={lock['ref']}@{lock['digest']}" in _options(argv, "--build-arg")
    assert "MODE=fast" in _options(argv, "--build-arg")
    assert "SOURCE_DATE_EPOCH=0" in _options(argv, "--build-arg")
    assert _options(argv, "--label") == ["org.idp.image.recipe=dockerfile"]
    (output,) = _options(argv, "--output")
    assert output.startswith("type=oci,") and "rewrite-timestamp=true" in output
    (dockerfile,) = _options(argv, "--file")
    assert Path(dockerfile) == Path(argv[-1]) / "Dockerfile"
    (record,) = report.records
    assert (record["recipe"], record["baseImage"], record["lock"]) == (
        "dockerfile",
        lock["digest"],
        None,
    )
    assert any("QEMU emulation" in line for line in logged)


def test_the_contexts_carry_only_what_git_tracks_without_tests(
    tools,  # noqa: F811
    checkout,
    tmp_path,
):
    _build(checkout, tmp_path, "one")
    argv = _buildx(tools)
    main = Path(argv[-1])
    (named,) = _options(argv, "--build-context")
    name, _, path = named.partition("=")

    assert name == "pkg"
    assert sorted(
        p.relative_to(main).as_posix() for p in main.rglob("*") if p.is_file()
    ) == [
        ".gitignore",
        "Dockerfile",
        "image.json",
        "runtime/handler.py",
    ]
    assert sorted(
        p.relative_to(path).as_posix() for p in Path(path).rglob("*") if p.is_file()
    ) == ["pkg/__init__.py", "pyproject.toml"]


def test_a_second_build_with_nothing_changed_runs_no_build(
    tools,  # noqa: F811
    checkout,
    tmp_path,
):
    first, _ = _build(checkout, tmp_path, "one")
    second, _ = _build(checkout, tmp_path, "one")

    assert len(tools("docker", ["buildx", "build"])) == 1
    assert second.cached == ["f/runtime"] and second.records == first.records


@pytest.mark.parametrize(
    "change",
    [
        lambda root: _descriptor(
            root / "features/f/runtime", buildArgs={"MODE": "slow"}
        ),
        lambda root: (root / "features/f/runtime/runtime/handler.py").write_text("x\n"),
        lambda root: (root / "lib/pkg/pkg/__init__.py").write_text("X = 2\n"),
    ],
    ids=["build-argument", "context-file", "named-context-file"],
)
def test_a_changed_input_rebuilds(tools, checkout, tmp_path, change):  # noqa: F811
    _build(checkout, tmp_path, "one")
    change(checkout)
    _build(checkout, tmp_path, "one")

    assert len(tools("docker", ["buildx", "build"])) == 2


def test_an_ignored_file_does_not_change_the_cache_key(
    tools,  # noqa: F811
    checkout,
    tmp_path,
):
    _build(checkout, tmp_path, "one")
    (checkout / "features/f/runtime/local.env").write_text("SECRET=2\n")
    _build(checkout, tmp_path, "one")

    assert len(tools("docker", ["buildx", "build"])) == 1


def test_no_arm64_execution_fails_before_anything_is_built(
    tools,  # noqa: F811
    checkout,
    tmp_path,
):
    def refuse():
        raise BuildError("this x86_64 host cannot run the arm64 build steps")

    with pytest.raises(
        BuildError, match="f/runtime needs native arm64.*cannot run the arm64 build"
    ):
        _build(checkout, tmp_path, "one", arm64_execution=refuse)
    assert tools("docker", ["buildx", "build"]) == []


def test_a_cached_image_needs_no_arm64_execution(
    tools,  # noqa: F811
    checkout,
    tmp_path,
):
    """Only a cache miss runs arm64 code, so a host without QEMU reuses the cache."""
    _build(checkout, tmp_path, "one", arm64_execution=lambda: "native")

    def refuse():
        raise BuildError("this x86_64 host cannot run the arm64 build steps")

    report, _ = _build(checkout, tmp_path, "one", arm64_execution=refuse)
    assert report.cached == ["f/runtime"]


def test_a_native_host_builds_without_the_emulation_warning(
    tools,  # noqa: F811
    checkout,
    tmp_path,
):
    _, logged = _build(checkout, tmp_path, "one", arm64_execution=lambda: "native")

    assert not any("QEMU" in line for line in logged)
    assert any("arm64 steps native" in line for line in logged)


def test_the_hub_revisions_are_checked_before_the_build(
    tools,  # noqa: F811
    checkout,
    tmp_path,
):
    def refuse(descriptor):
        raise BuildError("Hub revision main of o/m resolves to 'abc'")

    with pytest.raises(BuildError, match="resolves to"):
        _build(checkout, tmp_path, "one", verify_hub_revisions=refuse)
    assert tools("docker", ["buildx", "build"]) == []


def test_a_registry_mirror_rewrites_a_descriptor_pinned_base(
    tools,  # noqa: F811
    checkout,
    tmp_path,
):
    digest = "sha256:" + "a" * 64
    _descriptor(
        checkout / "features/f/runtime",
        baseImage={
            "arg": "BASE_IMAGE",
            "ref": "public.ecr.aws/docker/library/python:3.12-slim",
            "digest": digest,
        },
    )
    mirrors = (RegistryMirror.parse("public.ecr.aws=mirror.example.com/ecr"),)
    _build(
        checkout,
        tmp_path,
        "one",
        settings=MirrorSettings(registry_mirrors=mirrors),
    )

    assert (
        f"BASE_IMAGE=mirror.example.com/ecr/docker/library/python:3.12-slim@{digest}"
        in _options(_buildx(tools), "--build-arg")
    )


def test_a_dockerfile_missing_from_its_context_is_refused(
    tools,  # noqa: F811
    checkout,
    tmp_path,
):
    _descriptor(checkout / "features/f/runtime", dockerfile="deploy/Dockerfile")

    with pytest.raises(BuildError, match="is not a file of its build context"):
        _build(checkout, tmp_path, "one")


def test_a_spec_without_a_descriptor_is_refused(tools, checkout, tmp_path):  # noqa: F811
    (checkout / "features/f/runtime/image.json").unlink()

    with pytest.raises(
        BuildError, match="image f/runtime: .*image.json does not exist"
    ):
        _build(checkout, tmp_path, "one")


# --------------------------------------------------------------------------- #
# The descriptor
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"schemaVersion": 2}, "schemaVersion"),
        ({"extra": 1}, "unknown keys"),
        ({"dockerfile": "../Dockerfile"}, "stay inside"),
        ({"context": {"git": {"repository": "http://x/r", "revision": SHA}}}, "https"),
        (
            {"context": {"git": {"repository": "https://u:p@x/r", "revision": SHA}}},
            "no credentials",
        ),
        (
            {"context": {"git": {"repository": "https://x/r", "revision": "main"}}},
            "full 40-character",
        ),
        ({"context": {"path": "nowhere"}}, "is not a directory"),
        ({"context": {"git": {}, "path": "."}}, "context must be"),
        ({"contexts": {"Bad Name": "lib/pkg"}}, "build-context name"),
        ({"contexts": {"pkg": "lib/none"}}, "not a directory of the checkout"),
        ({"baseImage": {"arg": "B"}}, "needs 'lock'"),
        ({"baseImage": {"arg": "B", "lock": "x", "ref": "r"}}, "either 'lock'"),
        (
            {
                "baseImage": {
                    "arg": "B",
                    "ref": "r@sha256:" + "0" * 64,
                    "digest": "sha256:" + "0" * 64,
                }
            },
            "carries a digest",
        ),
        (
            {"baseImage": {"arg": "B", "ref": "r", "digest": "sha256:short"}},
            "baseImage",
        ),
        ({"buildArgs": {"BASE_IMAGE": "x"}}, "set by the build itself"),
        ({"buildArgs": {"X": 1}}, "not a string"),
        ({"huggingFaceModels": [{"model": "o/m", "revision": "main"}]}, "commit SHA"),
        ({"huggingFaceModels": [{"model": "bad", "revision": SHA}]}, "Hub model id"),
        ({"timeoutMinutes": 0}, "positive integer"),
    ],
)
def test_a_bad_descriptor_is_refused_naming_the_file(checkout, changes, message):
    _descriptor(checkout / "features/f/runtime", **changes)

    with pytest.raises(BuildError, match=message) as raised:
        dockerfile_build.read_descriptor(checkout, "features/f/runtime")
    assert "features/f/runtime/image.json" in str(raised.value)


def test_a_git_descriptor_reads_its_source_and_hub_pins(checkout):
    _descriptor(
        checkout / "features/f/runtime",
        context={"git": {"repository": "https://example.com/o/r", "revision": SHA}},
        contexts={},
        huggingFaceModels=[{"model": "o/m", "revision": SHA}],
        timeoutMinutes=600,
    )
    descriptor = dockerfile_build.read_descriptor(checkout, "features/f/runtime")

    assert (descriptor.git_repository, descriptor.git_revision) == (
        "https://example.com/o/r",
        SHA,
    )
    assert descriptor.context_path is None
    assert descriptor.hub_models == (("o/m", SHA),)
    assert descriptor.timeout_minutes == 600
    assert dockerfile_build.labels(descriptor)["org.idp.image.source-revision"] == SHA


# --------------------------------------------------------------------------- #
# addFiles templates
# --------------------------------------------------------------------------- #

OTHER_SHA = "2" * 40


def _template_descriptor(checkout, text, **changes):
    image = checkout / "features/f/runtime"
    (image / "NOTICE.in").write_text(text)
    document = {
        "context": {"git": {"repository": "https://example.com/o/r", "revision": SHA}},
        "contexts": {},
        "huggingFaceModels": [
            {"model": "o/m", "revision": SHA},
            {"model": "o/base", "revision": OTHER_SHA},
        ],
        "addFiles": [{"to": "/licenses/NOTICE.md", "template": "NOTICE.in"}],
    }
    document.update(changes)
    _descriptor(image, **document)
    return dockerfile_build.read_descriptor(checkout, "features/f/runtime")


def _hub_dates(dates):
    def fetch(url):
        revision = url.rsplit("/", 1)[1]
        return {"sha": revision, "lastModified": f"{dates[revision]}T12:00:00.000Z"}

    return fetch


def test_a_template_is_written_from_the_pins(checkout, tmp_path):
    descriptor = _template_descriptor(
        checkout,
        "{{ date }} {{ source.repository }}@{{ source.revision }}\n"
        "{{ hub.o/base }} {{ arg.MODE }} {{ arg.TOOL_REV }} {{ pip.torch }} {{arg.MODE}}\n",
    )
    context = tmp_path / "context"
    context.mkdir()
    (context / "Dockerfile").write_text(
        "ARG MODE=slow\nARG TOOL_REV=abc\nFROM x AS a\nARG TOOL_REV=abc\n"
        "RUN pip install torch==2.1.0 xtorch==9.9\n"
    )
    fetch = _hub_dates({SHA: "2026-05-01", OTHER_SHA: "2026-04-01"})

    staged, content = dockerfile_build.stage_added_files(
        descriptor, context, tmp_path / "c", hub_fetch=fetch, environ={}
    )

    assert (staged / "licenses/NOTICE.md").read_text() == (
        f"2026-05-01 https://example.com/o/r@{SHA}\n{OTHER_SHA} fast abc 2.1.0 fast\n"
    )
    again = dockerfile_build.stage_added_files(
        descriptor, context, tmp_path / "c2", hub_fetch=fetch, environ={}
    )
    assert again is not None and again[1] == content


@pytest.mark.parametrize(
    ("text", "changes", "message"),
    [
        ("{{ nonsense }}", {}, "unknown placeholder"),
        ("{{ hub.o/other }}", {}, "does not pin"),
        ("{{ date }}", {"huggingFaceModels": []}, "pins none"),
        (
            "{{ source.revision }}",
            {"context": {"path": "."}},
            "needs a git context",
        ),
        ("{{ arg.bad-name }}", {}, "not a build-argument name"),
        ("a {{ stray", {}, "not a placeholder"),
    ],
)
def test_a_template_naming_what_the_descriptor_cannot_supply_is_refused(
    checkout, text, changes, message
):
    with pytest.raises(BuildError, match=message):
        _template_descriptor(checkout, text, **changes)


def test_a_template_that_is_missing_or_a_link_is_refused(checkout, tmp_path):
    image = checkout / "features/f/runtime"
    _descriptor(image, addFiles=[{"to": "/n", "template": "absent.in"}])
    with pytest.raises(BuildError, match="not a file of the descriptor's directory"):
        dockerfile_build.read_descriptor(checkout, "features/f/runtime")

    (tmp_path / "outside.in").write_text("x\n")
    (image / "linked.in").symlink_to(tmp_path / "outside.in")
    _descriptor(image, addFiles=[{"to": "/n", "template": "linked.in"}])
    with pytest.raises(BuildError, match="not a file of the descriptor's directory"):
        dockerfile_build.read_descriptor(checkout, "features/f/runtime")


@pytest.mark.parametrize(
    ("text", "dockerfile", "message"),
    [
        ("{{ arg.NONE }}", "FROM x\n", "has no value"),
        ("{{ arg.R }}", "ARG R=1\nFROM x\nARG R=2\n", "the defaults"),
        ("{{ pip.torch }}", "RUN pip install numpy==1\n", "no version"),
        ("{{ pip.torch }}", "RUN pip install torch==1 torch==2\n", r"\['1', '2'\]"),
    ],
)
def test_a_template_value_the_dockerfile_does_not_pin_is_refused(
    checkout, tmp_path, text, dockerfile, message
):
    descriptor = _template_descriptor(checkout, text)
    context = tmp_path / "context"
    context.mkdir()
    (context / "Dockerfile").write_text(dockerfile)

    with pytest.raises(BuildError, match=message):
        dockerfile_build.stage_added_files(
            descriptor, context, tmp_path / "c", hub_fetch=_hub_dates({}), environ={}
        )


@pytest.mark.parametrize(
    "answer",
    [{"sha": OTHER_SHA, "lastModified": "2026-01-01T00:00:00Z"}, {"sha": SHA}, []],
)
def test_a_date_the_hub_does_not_give_for_the_commit_is_refused(
    checkout, tmp_path, answer
):
    descriptor = _template_descriptor(
        checkout, "{{ date }}", huggingFaceModels=[{"model": "o/m", "revision": SHA}]
    )
    context = tmp_path / "context"
    context.mkdir()
    (context / "Dockerfile").write_text("FROM x\n")

    with pytest.raises(BuildError, match="no commit date"):
        dockerfile_build.stage_added_files(
            descriptor,
            context,
            tmp_path / "c",
            hub_fetch=lambda url: answer,
            environ={},
        )


def test_a_lock_name_the_lock_does_not_have_is_refused(checkout):
    _descriptor(
        checkout / "features/f/runtime", baseImage={"arg": "B", "lock": "nothing"}
    )
    descriptor = dockerfile_build.read_descriptor(checkout, "features/f/runtime")

    with pytest.raises(BuildError, match="not an image of"):
        dockerfile_build.base_image(
            descriptor, {"lambda-python": ImageRef("r", "sha256:" + "0" * 64)}
        )


@pytest.mark.parametrize(
    "source",
    [
        "feature-platform/decision-model-decider/image",
        "feature-platform/idp-data-generator/agent-source",
    ],
)
def test_the_repositorys_two_descriptors_are_valid(source):
    root = Path(__file__).resolve().parents[4]
    descriptor = dockerfile_build.read_descriptor(root, source)

    assert descriptor.base_arg in {"BASE", "BASE_IMAGE"}


# --------------------------------------------------------------------------- #
# arm64 execution, the Hub and git
# --------------------------------------------------------------------------- #


def test_an_arm64_host_is_native(tmp_path):
    assert dockerfile_build.arm64_execution("aarch64", tmp_path / "none") == "native"
    assert dockerfile_build.arm64_execution("arm64", tmp_path / "none") == "native"


def test_registered_qemu_is_emulated_and_its_absence_is_refused(tmp_path):
    binfmt = tmp_path / "qemu-aarch64"
    binfmt.write_text("enabled\ninterpreter /usr/bin/qemu-aarch64\n")
    assert dockerfile_build.arm64_execution("x86_64", binfmt) == "emulated"

    binfmt.write_text("disabled\n")
    with pytest.raises(BuildError, match="tonistiigi/binfmt"):
        dockerfile_build.arm64_execution("x86_64", binfmt)
    with pytest.raises(BuildError, match="arm64 Linux host"):
        dockerfile_build.arm64_execution("x86_64", tmp_path / "missing")


def _hub_descriptor(checkout):
    _descriptor(
        checkout / "features/f/runtime",
        huggingFaceModels=[{"model": "o/m", "revision": SHA}],
    )
    return dockerfile_build.read_descriptor(checkout, "features/f/runtime")


def test_a_hub_revision_that_is_a_commit_passes(checkout):
    urls = []

    def fetch(url):
        urls.append(url)
        return {"sha": SHA}

    dockerfile_build.verify_hub_revisions(_hub_descriptor(checkout), {}, fetch)
    assert urls == [f"https://huggingface.co/api/models/o/m/revision/{SHA}"]


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        ({"sha": "2" * 40}, "not a commit"),
        ([], "not a commit"),
        (OSError("down"), "could not check"),
    ],
)
def test_a_hub_revision_that_is_not_a_commit_is_refused(checkout, answer, message):
    def fetch(url):
        if isinstance(answer, Exception):
            raise answer
        return answer

    with pytest.raises(BuildError, match=message):
        dockerfile_build.verify_hub_revisions(_hub_descriptor(checkout), {}, fetch)


def test_the_hub_endpoint_follows_hf_endpoint_and_must_be_https(checkout):
    urls = []
    descriptor = _hub_descriptor(checkout)
    dockerfile_build.verify_hub_revisions(
        descriptor,
        {"HF_ENDPOINT": "https://hub.example.com/"},
        lambda url: urls.append(url) or {"sha": SHA},
    )
    assert urls[0].startswith("https://hub.example.com/api/models/o/m/")
    with pytest.raises(BuildError, match="not an https URL"):
        dockerfile_build.verify_hub_revisions(
            descriptor, {"HF_ENDPOINT": "http://hub"}, lambda url: {"sha": SHA}
        )


def _recorded_descriptor(checkout, **record):
    record = {"model": "o/m", "file": "provenance.json", "key": "base_rev", **record}
    _descriptor(
        checkout / "features/f/runtime",
        huggingFaceModels=[
            {"model": "o/m", "revision": SHA},
            {"model": "o/base", "revision": "2" * 40, "recordedBy": record},
        ],
    )
    return dockerfile_build.read_descriptor(checkout, "features/f/runtime")


def _hub_with_record(recorded):
    def fetch(url):
        if url.endswith("/provenance.json"):
            return {"base_rev": recorded}
        return {"sha": url.rsplit("/", 1)[1]}

    return fetch


def test_a_pin_another_model_records_must_match_that_record(checkout):
    descriptor = _recorded_descriptor(checkout)
    urls = []
    fetch = _hub_with_record("2" * 40)

    dockerfile_build.verify_hub_revisions(
        descriptor, {}, lambda url: urls.append(url) or fetch(url)
    )
    assert f"https://huggingface.co/o/m/resolve/{SHA}/provenance.json" in urls

    with pytest.raises(BuildError, match="the pin would name other weights"):
        dockerfile_build.verify_hub_revisions(
            descriptor, {}, _hub_with_record("3" * 40)
        )


@pytest.mark.parametrize(
    ("record", "message"),
    [
        ({"model": "o/other"}, "not another model huggingFaceModels pins"),
        ({"model": "o/base"}, "not another model huggingFaceModels pins"),
        ({"file": "../x.json"}, "stay inside"),
        ({"key": ""}, "recordedBy of o/base is"),
    ],
)
def test_a_bad_recorded_by_is_refused(checkout, record, message):
    with pytest.raises(BuildError, match=message):
        _recorded_descriptor(checkout, **record)


def test_a_record_the_hub_cannot_serve_is_refused(checkout):
    descriptor = _recorded_descriptor(checkout)
    fetch = _hub_with_record("2" * 40)

    def failing(url):
        if url.endswith("/provenance.json"):
            raise OSError("down")
        return fetch(url)

    with pytest.raises(BuildError, match="could not read provenance.json of o/m"):
        dockerfile_build.verify_hub_revisions(descriptor, {}, failing)


def test_a_template_swapped_for_a_link_after_reading_is_refused(checkout, tmp_path):
    descriptor = _template_descriptor(checkout, "x {{ arg.MODE }}\n")
    template = checkout / "features/f/runtime/NOTICE.in"
    template.unlink()
    (tmp_path / "elsewhere.in").write_text("host file\n")
    template.symlink_to(tmp_path / "elsewhere.in")
    context = tmp_path / "context"
    context.mkdir()
    (context / "Dockerfile").write_text("FROM x\n")

    with pytest.raises(BuildError, match="is a link or leads outside"):
        dockerfile_build.stage_added_files(descriptor, context, tmp_path / "c")


def test_a_template_date_needs_an_https_hub_that_answers(checkout, tmp_path):
    descriptor = _template_descriptor(checkout, "{{ date }}\n")
    context = tmp_path / "context"
    context.mkdir()
    (context / "Dockerfile").write_text("FROM x\n")

    with pytest.raises(BuildError, match="not an https URL"):
        dockerfile_build.stage_added_files(
            descriptor,
            context,
            tmp_path / "c",
            hub_fetch=_hub_dates({}),
            environ={"HF_ENDPOINT": "http://hub"},
        )

    def down(url):
        raise OSError("down")

    with pytest.raises(BuildError, match="could not read the date of revision"):
        dockerfile_build.stage_added_files(
            descriptor, context, tmp_path / "c", hub_fetch=down, environ={}
        )


def test_rendering_refuses_a_name_it_has_no_value_for(checkout):
    descriptor = _template_descriptor(checkout, "x\n", context={"path": "."})

    with pytest.raises(BuildError, match="no value for"):
        dockerfile_build.render_template(descriptor, "{{ source.revision }}", "")


@pytest.fixture
def upstream(tmp_path):
    """A repository with one commit on a branch and one reachable from nothing."""
    repo = tmp_path / "upstream"
    repo.mkdir()
    _git("init", "-q", "-b", "main", ".", cwd=repo)
    (repo / "Dockerfile").write_text("FROM x\n")
    (repo / "src").mkdir()
    (repo / "src" / "app.py").write_text("print(1)\n")
    _git("add", ".", cwd=repo)
    _git("commit", "-q", "-m", "one", cwd=repo)
    on_branch = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True
    ).stdout.strip()
    _git("checkout", "-q", "--detach", cwd=repo)
    (repo / "src" / "app.py").write_text("print(2)\n")
    _git("commit", "-q", "-am", "dangling", cwd=repo)
    dangling = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, capture_output=True, text=True
    ).stdout.strip()
    _git("checkout", "-q", "main", cwd=repo)
    return repo, on_branch, dangling


def test_a_commit_on_a_branch_is_archived_without_git_metadata(upstream, tmp_path):
    repo, on_branch, _ = upstream
    runner = Runner()
    context, content = dockerfile_build.fetch_git(
        str(repo), on_branch, tmp_path / "cache", runner
    )

    files = sorted(
        p.relative_to(context).as_posix() for p in context.rglob("*") if p.is_file()
    )
    assert files == ["Dockerfile", "src/app.py"]
    assert (context / "src" / "app.py").read_text() == "print(1)\n"
    again, again_content = dockerfile_build.fetch_git(
        str(repo), on_branch, tmp_path / "cache", runner
    )
    assert (again, again_content) == (context, content)


def test_a_commit_on_no_branch_or_tag_is_refused(upstream, tmp_path):
    repo, _, dangling = upstream

    with pytest.raises(BuildError, match="on no branch or tag"):
        dockerfile_build.fetch_git(str(repo), dangling, tmp_path / "cache", Runner())


# --------------------------------------------------------------------------- #
# The command line's selection
# --------------------------------------------------------------------------- #


def test_only_and_skip_recipe_narrow_the_build():
    specs = [
        ImageSpec("a", "python", "x"),
        ImageSpec("f/decider", "dockerfile", "y"),
        ImageSpec("f/ui", "python", "z"),
    ]

    assert [s.key for s in cli.select_specs(specs, None, ["dockerfile"])] == [
        "a",
        "f/ui",
    ]
    assert [s.key for s in cli.select_specs(specs, ["f/decider"], None)] == [
        "f/decider"
    ]
    assert cli.select_specs(specs, ["f/decider"], ["dockerfile"]) == []
    with pytest.raises(ValueError, match="do not exist"):
        cli.select_specs(specs, ["nope"], None)


# --------------------------------------------------------------------------- #
# A dockerfile-recipe image of an extension project outside the checkout
# --------------------------------------------------------------------------- #

CHECKOUT_TEMPLATE = "AWSTemplateFormatVersion: '2010-09-09'\n"


def make_out_of_tree_image(checkout: Path, where: Path, **changes) -> Path:
    """An out-of-tree project whose image takes trees and one file from ``checkout``."""
    (checkout / "template.yaml").write_text(CHECKOUT_TEMPLATE)
    (checkout / "src" / "lambda" / "shared").mkdir(parents=True, exist_ok=True)
    (checkout / "src" / "lambda" / "shared" / "util.py").write_text("U = 1\n")
    _git("add", "-A", cwd=checkout)
    project = where / "my-ext"
    image = project / "agent"
    (image / "app").mkdir(parents=True)
    (image / "Dockerfile").write_text(
        "ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\nRUN true\nCOPY --from=pkg . /pkg\n"
        "COPY --from=shared . /shared\nCOPY --from=own . /own\nCOPY app/ /app/\n"
    )
    (image / "app" / "main.py").write_text("print('agent')\n")
    (project / "common").mkdir()
    (project / "common" / "c.py").write_text("C = 1\n")
    document = {
        "contexts": {
            "pkg": "${IDP_PLATFORM_CHECKOUT}/lib/pkg",
            "shared": "${IDP_PLATFORM_CHECKOUT}/src/lambda/shared",
            "own": "common",
        },
        "addFiles": [
            {
                "to": "/idp/template.yaml",
                "context": "${IDP_PLATFORM_CHECKOUT}/template.yaml",
            },
            {"to": "/idp/Dockerfile.copy", "context": "Dockerfile"},
        ],
    }
    document.update(changes)
    _descriptor(image, **document)
    return project


OOT_SPEC = ImageSpec("my-ext/agent", "dockerfile", "agent")


def test_an_out_of_tree_descriptor_reads_each_path_from_the_repository_it_names(
    checkout, tmp_path
):
    project = make_out_of_tree_image(checkout, tmp_path / "ext")
    descriptor = dockerfile_build.read_descriptor(project, "agent", checkout)

    assert descriptor.context_path == "agent"  # the descriptor's own directory
    contexts = dict(descriptor.contexts)
    assert contexts["own"] == "common"  # the project's
    assert contexts["pkg"] == str(checkout.resolve() / "lib" / "pkg")
    assert contexts["shared"] == str(checkout.resolve() / "src/lambda/shared")
    kinds = {to: kind for to, kind, _value, _extra in descriptor.add_files}
    assert kinds == {
        "/idp/template.yaml": "checkout",
        "/idp/Dockerfile.copy": "context",
    }


@pytest.mark.parametrize(
    "changes, message",
    [
        (
            {"contexts": {"pkg": "${IDP_PLATFORM_CHECKOUT}/lib/gone"}},
            "not a directory of the platform checkout",
        ),
        (
            {"contexts": {"pkg": "${IDP_PLATFORM_CHECKOUT}/../outside"}},
            "must be relative and stay inside",
        ),
        (
            {"contexts": {"pkg": "${OTHER}/lib/pkg"}},
            "the variables a path may start with",
        ),
        ({"contexts": {"pkg": "lib/pkg"}}, "not a directory of the extension project"),
        (
            {
                "addFiles": [
                    {"to": "/x", "context": "${IDP_PLATFORM_CHECKOUT}/missing.yaml"}
                ]
            },
            "not a file of the platform checkout",
        ),
        (
            {"addFiles": [{"to": "/x", "context": "${IDP_PLATFORM_CHECKOUT}/lib/pkg"}]},
            "not a file of the platform checkout",
        ),
        (
            {"context": {"path": "${IDP_PLATFORM_CHECKOUT}/lib"}},
            "name a tree of the platform checkout",
        ),
    ],
)
def test_an_out_of_tree_descriptor_path_that_is_missing_or_escapes_is_refused(
    checkout, tmp_path, changes, message
):
    project = make_out_of_tree_image(checkout, tmp_path / "ext", **changes)
    with pytest.raises(BuildError, match=message):
        dockerfile_build.read_descriptor(project, "agent", checkout)


def test_a_checkout_link_out_of_the_checkout_is_refused(checkout, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("host file\n")
    (checkout / "linked.txt").symlink_to(secret)
    project = make_out_of_tree_image(
        checkout,
        tmp_path / "ext",
        addFiles=[{"to": "/x", "context": "${IDP_PLATFORM_CHECKOUT}/linked.txt"}],
    )
    with pytest.raises(BuildError, match="leads outside the platform checkout"):
        dockerfile_build.read_descriptor(project, "agent", checkout)


def test_an_ignored_checkout_file_is_refused(checkout, tmp_path):
    (checkout / ".gitignore").write_text("local.env\n")
    (checkout / "local.env").write_text("SECRET=1\n")
    project = make_out_of_tree_image(
        checkout,
        tmp_path / "ext",
        addFiles=[{"to": "/x", "context": "${IDP_PLATFORM_CHECKOUT}/local.env"}],
    )
    with pytest.raises(BuildError, match="git ignores"):
        dockerfile_build.read_descriptor(project, "agent", checkout)


def test_the_checkout_prefix_is_refused_inside_the_checkout(checkout):
    _descriptor(
        checkout / "features/f/runtime",
        contexts={"pkg": "${IDP_PLATFORM_CHECKOUT}/lib/pkg"},
    )
    with pytest.raises(BuildError, match="only an extension project outside"):
        dockerfile_build.read_descriptor(checkout, "features/f/runtime")


def test_an_out_of_tree_image_gets_the_checkout_trees_and_the_one_file(
    tools,  # noqa: F811
    checkout,
    tmp_path,
):
    project = make_out_of_tree_image(checkout, tmp_path / "ext")
    report, _ = _build(
        project, tmp_path, "oot", specs=(OOT_SPEC,), platform_dir=checkout
    )
    argv = _buildx(tools)
    named = dict(a.partition("=")[::2] for a in _options(argv, "--build-context"))

    def files(path):
        return sorted(
            p.relative_to(path).as_posix() for p in Path(path).rglob("*") if p.is_file()
        )

    assert files(named["pkg"]) == ["pkg/__init__.py", "pyproject.toml"]
    assert files(named["shared"]) == ["util.py"]
    assert files(named["own"]) == ["c.py"]
    added = Path(named[dockerfile_build.ADDED_FILES_CONTEXT])
    assert (added / "idp" / "template.yaml").read_text() == CHECKOUT_TEMPLATE
    # Only the one file of the checkout, not the checkout.
    assert files(added) == ["idp/Dockerfile.copy", "idp/template.yaml"]
    assert str(checkout) not in report.images_json.read_text()


def test_an_out_of_tree_dockerfile_image_has_the_same_key_wherever_the_checkout_is(
    tools,  # noqa: F811
    checkout,
    tmp_path,
):
    one = _build(
        make_out_of_tree_image(checkout, tmp_path / "e1"),
        tmp_path,
        "one",
        specs=(OOT_SPEC,),
        platform_dir=checkout,
    )[0]
    moved = tmp_path / "moved" / "deeper" / "src"
    shutil.copytree(checkout, moved, symlinks=True)
    two = _build(
        make_out_of_tree_image(moved, tmp_path / "e2" / "x"),
        tmp_path,
        "two",
        specs=(OOT_SPEC,),
        platform_dir=moved,
    )[0]
    # The image cache key, which every input feeds, is the same in both places.
    keys = [
        sorted(p.name for p in (tmp_path / n / "work" / "cache" / "images").iterdir())
        for n in ("one", "two")
    ]
    assert keys[0] == keys[1] and len(keys[0]) == 1
    assert one.images_json.read_bytes() == two.images_json.read_bytes()


def test_a_host_without_git_ignores_nothing(tmp_path, monkeypatch):
    def no_git(*_args, **_kwargs):
        raise OSError("git: not found")

    monkeypatch.setattr(subprocess, "run", no_git)
    assert dockerfile_build._ignored_by_git(tmp_path, "anything") is False


def test_a_checkout_file_is_checked_again_when_it_is_staged(checkout, tmp_path):
    """Read at plan time and copied later: a file swapped for a link, or removed,
    in between is refused rather than copied."""
    project = make_out_of_tree_image(checkout, tmp_path / "ext")
    descriptor = dockerfile_build.read_descriptor(project, "agent", checkout)
    staged_from = checkout / "template.yaml"

    staged_from.unlink()
    staged_from.symlink_to(tmp_path / "elsewhere.yaml")
    (tmp_path / "elsewhere.yaml").write_text("host file\n")
    with pytest.raises(BuildError, match="a link or leads outside its root"):
        dockerfile_build.stage_added_files(
            descriptor, project / "agent", tmp_path / "c"
        )

    staged_from.unlink()
    with pytest.raises(BuildError, match="not a file of its root"):
        dockerfile_build.stage_added_files(
            descriptor, project / "agent", tmp_path / "c"
        )


@pytest.mark.parametrize("which", ["named context", "context.path"])
def test_a_project_relative_context_linked_out_of_its_root_is_refused(
    checkout, tmp_path, which
):
    """'..' is refused when the descriptor is read; a link to a directory outside
    is refused too, rather than staged with what it reaches."""
    secret = tmp_path / "host-secret"
    secret.mkdir()
    (secret / "credentials").write_text("key\n")
    project = make_out_of_tree_image(checkout, tmp_path / "ext")
    if which == "named context":
        (project / "shared").symlink_to(secret)
        _descriptor(project / "agent", contexts={"shared": "shared"})
        message = "leads outside the extension project"
    else:
        (project / "agent" / "ctx").symlink_to(secret)
        _descriptor(project / "agent", context={"path": "ctx"}, contexts={})
        message = "leads outside the descriptor's directory"
    with pytest.raises(BuildError, match=message):
        dockerfile_build.read_descriptor(project, "agent", checkout)


def test_an_in_tree_named_context_linked_out_of_the_checkout_is_refused(
    checkout, tmp_path
):
    secret = tmp_path / "host-secret"
    secret.mkdir()
    (secret / "credentials").write_text("key\n")
    (checkout / "lib" / "linked").symlink_to(secret)
    _descriptor(checkout / "features/f/runtime", contexts={"pkg": "lib/linked"})
    with pytest.raises(BuildError, match="leads outside the checkout"):
        dockerfile_build.read_descriptor(checkout, "features/f/runtime")


def test_an_image_json_names_the_extension_root_for_trees_and_one_file(
    checkout, tmp_path
):
    project = make_out_of_tree_image(checkout, tmp_path / "ext")
    repo = project.parent
    (repo / "shared").mkdir()
    (repo / "shared" / "s.py").write_text("S = 1\n")
    (repo / "trust.json").write_text("{}\n")
    _descriptor(
        project / "agent",
        contexts={"shared": "${IDP_EXTENSION_ROOT}/shared"},
        addFiles=[
            {"to": "/opt/trust.json", "context": "${IDP_EXTENSION_ROOT}/trust.json"}
        ],
    )
    descriptor = dockerfile_build.read_descriptor(project, "agent", checkout, repo)
    assert dict(descriptor.contexts)["shared"] == str(repo.resolve() / "shared")
    ((to, kind, value, root),) = descriptor.add_files
    assert (to, kind, value, root) == (
        "/opt/trust.json",
        "checkout",
        str(repo.resolve() / "trust.json"),
        str(repo.resolve()),
    )
    staged, _ = dockerfile_build.stage_added_files(
        descriptor, project / "agent", tmp_path / "c"
    )
    assert (staged / "opt" / "trust.json").read_text() == "{}\n"
    with pytest.raises(BuildError, match="only an extension project outside"):
        dockerfile_build.read_descriptor(project, "agent", checkout, None)


def test_a_checkout_file_git_cannot_answer_for_is_refused(
    checkout, tmp_path, monkeypatch
):
    """The checkout's added files follow the one ignore policy: inside a work tree,
    an error from git check-ignore counts as ignored, so the check never fails open."""
    from types import SimpleNamespace

    project = make_out_of_tree_image(checkout, tmp_path / "ext")
    real_run = subprocess.run

    def fake_run(argv, **kwargs):
        if argv[:2] == ["git", "check-ignore"]:
            return SimpleNamespace(returncode=128, stdout="")
        return real_run(argv, **kwargs)

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(BuildError, match="git ignores"):
        dockerfile_build.read_descriptor(project, "agent", checkout)


def test_a_dockerfile_image_on_a_lambda_base_gets_the_notice_layer_last(
    tools,  # noqa: F811
    checkout,
    tmp_path,
):
    repo = Path(__file__).resolve().parents[4]
    shutil.copy(repo / "third-party-sources.json", checkout)
    shutil.copytree(repo / "images" / "notices", checkout / "images" / "notices")
    _build(checkout, tmp_path, "one")
    argv = _buildx(tools)
    contexts = dict(c.partition("=")[::2] for c in _options(argv, "--build-context"))
    tree = Path(contexts["idp-notices"])
    assert (tree / "usr/share/doc/idp/gdbm/COPYING").is_file()
    (dockerfile,) = _options(argv, "--file")
    assert Path(dockerfile).read_text().endswith("COPY --from=idp-notices . /\n")


def test_a_dockerfile_image_on_its_own_base_gets_no_notice_layer(
    tools,  # noqa: F811
    checkout,
    tmp_path,
):
    repo = Path(__file__).resolve().parents[4]
    shutil.copy(repo / "third-party-sources.json", checkout)
    shutil.copytree(repo / "images" / "notices", checkout / "images" / "notices")
    _descriptor(
        checkout / "features" / "f" / "runtime",
        baseImage={
            "arg": "BASE_IMAGE",
            "ref": "public.ecr.aws/docker/library/python:3.12-slim",
            "digest": "sha256:" + "4" * 64,
        },
    )
    _build(checkout, tmp_path, "one")
    argv = _buildx(tools)
    assert not any(
        c.startswith("idp-notices=") for c in _options(argv, "--build-context")
    )


def test_a_context_may_not_take_the_notice_layer_name(checkout):
    _descriptor(
        checkout / "features" / "f" / "runtime", contexts={"idp-notices": "lib/pkg"}
    )
    with pytest.raises(BuildError, match="is the build's own"):
        dockerfile_build.read_descriptor(checkout, "features/f/runtime")
