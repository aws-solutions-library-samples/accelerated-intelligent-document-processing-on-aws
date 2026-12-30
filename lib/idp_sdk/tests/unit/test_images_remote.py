# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Where arm64 build steps run, and the remote arm64 builder's contract.

``idp_sdk/_core/images/remote.py`` decides per image between a native build, an
emulated one and the remote builder, stages the remote build's input, generates the
scripts that run in it, and checks what comes back. The engine side is driven here
through the stand-in ``docker`` with a remote builder that does, on this host, what
the CodeBuild buildspec does remotely: unpack the staged input, run the command line
it was handed (with the remote root mapped to a local directory) and describe the
export with the same ``result.py``. That makes the remote path comparable, byte for
byte, with a native local build of the same inputs.
"""

import io
import json
import re
import shlex
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest
import yaml
from test_images_dockerfile_recipe import (  # noqa: F401
    SPEC,
    _build,
    _descriptor,
    checkout,
)
from test_images_engine import tools  # noqa: F401 - fixture

from idp_sdk._core.images import BuildError, remote
from idp_sdk._core.images.store import Store

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[4]


# --------------------------------------------------------------------------- #
# Placement
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("mode", "host", "qemu_safe", "remote_ok", "expected"),
    [
        ("auto", "native", False, True, "native"),
        ("auto", "native", False, False, "native"),
        ("auto", "emulated", True, True, "emulated"),
        ("auto", "emulated", False, True, "remote"),
        ("auto", None, False, True, "remote"),
        ("auto", None, True, True, "remote"),
        ("always", "native", True, True, "remote"),
        ("always", "emulated", True, True, "remote"),
        ("never", "native", False, False, "native"),
        ("never", "emulated", True, True, "emulated"),
    ],
)
def test_the_placement_matrix(mode, host, qemu_safe, remote_ok, expected):
    problem = None if host else "this x86_64 host cannot run arm64 build steps"
    assert remote.place("k", qemu_safe, mode, host, problem, remote_ok) == expected


@pytest.mark.parametrize(
    ("mode", "host", "qemu_safe", "remote_ok", "names"),
    [
        # The decider on an x86_64 host with QEMU, remote forbidden.
        ("never", "emulated", False, True, ["not declare it qemuSafe", "forbidden"]),
        # No QEMU and no remote builder configured.
        ("auto", None, True, False, ["cannot run", "unavailable: why-not"]),
        ("never", None, False, True, ["cannot run", "forbidden"]),
        ("auto", "emulated", False, False, ["qemuSafe", "unavailable: why-not"]),
    ],
)
def test_a_refusal_names_the_cause_and_every_remedy(
    mode, host, qemu_safe, remote_ok, names
):
    problem = None if host else "this x86_64 host cannot run arm64 build steps"
    with pytest.raises(BuildError) as raised:
        remote.place("f/decider", qemu_safe, mode, host, problem, remote_ok, "why-not")
    message = str(raised.value)
    assert message.startswith("image f/decider needs native arm64 execution")
    for name in names:
        assert name in message
    for remedy in (
        "arm64 Linux host",
        "--remote-arm64-builder",
        "IDP_SKIP_DOCKERFILE_IMAGES=1",
    ):
        assert remedy in message


def test_always_without_a_remote_builder_is_refused():
    with pytest.raises(BuildError, match="always was given, but nothing here"):
        remote.place("k", True, "always", "native", None, False, "nothing here")


def test_an_unknown_mode_is_refused():
    with pytest.raises(BuildError, match="unknown remote arm64 builder mode"):
        remote.place("k", True, "sometimes", "native", None, True)


@pytest.mark.parametrize(
    ("flag", "environ", "expected"),
    [
        (None, {}, "auto"),
        (None, {"IDP_REMOTE_ARM64_BUILDER": "never"}, "never"),
        ("always", {"IDP_REMOTE_ARM64_BUILDER": "never"}, "always"),
        (" ALWAYS ", {}, "always"),
        ("", {"IDP_REMOTE_ARM64_BUILDER": ""}, "auto"),
    ],
)
def test_the_mode_comes_from_the_flag_then_the_environment(flag, environ, expected):
    assert remote.resolve_mode(flag, environ) == expected


def test_a_bad_mode_names_the_choices():
    with pytest.raises(BuildError, match="auto, always, never"):
        remote.resolve_mode(None, {"IDP_REMOTE_ARM64_BUILDER": "yes"})


# --------------------------------------------------------------------------- #
# The staged input and the scripts
# --------------------------------------------------------------------------- #


def _request(tmp_path, command=None, **changes):
    context = tmp_path / "ctx"
    (context / "sub").mkdir(parents=True, exist_ok=True)
    (context / "Dockerfile").write_text("FROM x\nRUN true\n")
    (context / "sub" / "tool.sh").write_text("echo hi\n")
    (context / "sub" / "tool.sh").chmod(0o755)
    link = context / "link"
    if not link.is_symlink():
        link.symlink_to("sub/tool.sh")
    named = tmp_path / "pkg"
    named.mkdir(exist_ok=True)
    (named / "a.py").write_text("A = 1\n")
    values = dict(
        key="f/decider",
        context=context,
        contexts={"pkg": named},
        command=tuple(
            command
            or [
                "docker",
                "buildx",
                "build",
                "--build-arg",
                "MODEL=o/m with space",
                "--output",
                f"type=oci,dest={remote.REMOTE_OUTPUT},rewrite-timestamp=true",
                str(remote.REMOTE_CONTEXT),
            ]
        ),
        buildkit_image="docker.io/moby/buildkit:v0.35.2@sha256:" + "a" * 64,
        timeout_minutes=60,
    )
    values.update(changes)
    return remote.RemoteBuildRequest(**values)


def test_the_input_holds_the_contexts_and_scripts_with_modes_and_links(tmp_path):
    request = _request(tmp_path)
    path = tmp_path / "in.tar.gz"
    digest = remote.stage_input(request, path)

    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    with tarfile.open(path) as archive:
        members = {m.name: m for m in archive.getmembers()}
        assert members["run.sh"].mode == 0o755
        assert members["context/sub/tool.sh"].mode & 0o111
        assert members["context/link"].issym()
        assert members["context/link"].linkname == "sub/tool.sh"
        assert archive.extractfile("contexts/pkg/a.py").read() == b"A = 1\n"
        assert archive.extractfile("result.py").read().decode() == remote.RESULT_SCRIPT
        assert {m.uid for m in members.values()} == {0}
        assert {m.mtime for m in members.values()} == {0}


def test_staging_the_same_request_twice_gives_the_same_bytes(tmp_path):
    request = _request(tmp_path)
    first = remote.stage_input(request, tmp_path / "a.tar.gz")
    second = remote.stage_input(request, tmp_path / "b.tar.gz")
    assert first == second


def test_run_sh_is_valid_bash_and_carries_the_command_quoted(tmp_path):
    request = _request(tmp_path)
    script = remote.run_script(request)
    checked = subprocess.run(
        ["bash", "-n"], input=script, text=True, capture_output=True
    )
    assert checked.returncode == 0, checked.stderr

    assert shlex.join(request.command) in script
    assert "'MODEL=o/m with space'" in script
    assert shlex.quote(f"image={request.buildkit_image}") in script
    assert "--driver docker-container" in script
    assert '[ "$(uname -m)" = aarch64 ]' in script


def test_run_sh_never_runs_a_command_spelled_in_the_image_key(tmp_path):
    """The key is printed, so it must be quoted as data, not interpolated."""
    marker = tmp_path / "ran"
    request = _request(tmp_path, key=f"f/x$(touch {marker})`touch {marker}`")
    line = next(
        x
        for x in remote.run_script(request).splitlines()
        if "remote arm64 build of" in x
    )
    out = subprocess.run(["bash", "-c", line], text=True, capture_output=True)
    assert out.returncode == 0, out.stderr
    assert f"$(touch {marker})" in out.stdout
    assert not marker.exists()


def test_run_sh_reads_the_buildkit_version_from_either_inspect_format(tmp_path):
    """Run the version-reading line against both formats docker buildx prints."""
    script = remote.run_script(_request(tmp_path))
    line = next(x for x in script.splitlines() if x.startswith("buildkit="))
    for inspect, expected in [
        ("Name: idp\nBuildKit version: v0.35.2\n", "v0.35.2"),
        ("Driver: docker-container\n Buildkit:  v0.12.6 extra\n", "v0.12.6"),
    ]:
        probe = f'inspect={shlex.quote(inspect)}\n{line}\necho "$buildkit"\n'
        out = subprocess.run(["bash", "-c", probe], text=True, capture_output=True)
        assert out.stdout.strip() == expected


def test_the_buildspec_checks_the_input_before_running_it():
    document = yaml.safe_load(remote.BUILDSPEC)
    (commands,) = document["phases"]["build"]["commands"]
    checked = subprocess.run(
        ["bash", "-n"], input=commands, text=True, capture_output=True
    )
    assert checked.returncode == 0, checked.stderr
    check = commands.index("sha256sum -c -")
    assert (
        check
        < commands.index("tar -xzf")
        < commands.index("bash /tmp/idp-remote-build/run.sh")
    )
    assert commands.index("run.sh") < commands.index("image.oci.tar")
    # The remote root the engine maps paths to is the one the buildspec unpacks into.
    assert f"-C {remote.REMOTE_ROOT}" in commands


def test_the_buildx_pin_is_the_setup_scripts():
    script = (REPO_ROOT / "scripts" / "setup_build_tools.sh").read_text()
    assert f"BUILDX_RELEASE={remote.BUILDX_RELEASE}\n" in script
    assert f"BUILDX_SHA256_ARM64={remote.BUILDX_SHA256_ARM64}\n" in script


# --------------------------------------------------------------------------- #
# result.py and the checks on what comes back
# --------------------------------------------------------------------------- #


def _oci_tar(path: Path, index_media_type=None) -> str:
    manifest = json.dumps({"schemaVersion": 2, "layers": []}).encode()
    import hashlib

    digest = "sha256:" + hashlib.sha256(manifest).hexdigest()
    blobs = {digest: manifest}
    top = {"mediaType": "application/vnd.oci.image.manifest.v1+json", "digest": digest}
    if index_media_type:
        index = json.dumps(
            {
                "manifests": [
                    {
                        "digest": "sha256:" + "f" * 64,
                        "platform": {"architecture": "amd64"},
                    },
                    {"digest": digest, "platform": {"architecture": "arm64"}},
                ]
            }
        ).encode()
        index_digest = "sha256:" + hashlib.sha256(index).hexdigest()
        blobs[index_digest] = index
        top = {"mediaType": index_media_type, "digest": index_digest}
    with tarfile.open(path, "w") as tar:
        for name, data in [
            ("index.json", json.dumps({"manifests": [top]}).encode()),
            *((f"blobs/sha256/{d.split(':')[1]}", b) for d, b in blobs.items()),
        ]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return digest


@pytest.mark.parametrize(
    "index_media_type", [None, "application/vnd.oci.image.index.v1+json"]
)
def test_result_py_reports_the_tarballs_hash_and_its_arm64_manifest(
    tmp_path, index_media_type
):
    tar = tmp_path / "image.oci.tar"
    digest = _oci_tar(tar, index_media_type)
    script = tmp_path / "result.py"
    script.write_text(remote.RESULT_SCRIPT)
    out = tmp_path / "result.json"
    run = subprocess.run(
        [sys.executable, "-I", str(script), str(tar), str(out), "v0.35.2"],
        capture_output=True,
        text=True,
    )
    assert run.returncode == 0, run.stderr
    assert "IDP_REMOTE_RESULT" in run.stdout

    result = remote.read_result(out.read_bytes(), "b:1")
    assert result.manifest_digest == digest
    assert result.tar_bytes == tar.stat().st_size
    assert result.buildkit_version == "v0.35.2"
    remote.verify_download(tar, result)
    remote.verify_import(digest, result)


def _result(**changes):
    document = {
        "schemaVersion": 1,
        "tarSha256": "a" * 64,
        "tarBytes": 10,
        "manifestDigest": "sha256:" + "b" * 64,
    }
    document.update(changes)
    return json.dumps(document).encode()


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        (b"not json", "is not JSON"),
        (b"[]", "is not an object"),
        (_result(schemaVersion=2), "schemaVersion 2"),
        (_result(manifestDigest="sha256:xyz"), "manifestDigest"),
        (_result(tarSha256="abc"), "tarSha256"),
        (_result(tarBytes=0), "tarBytes"),
        (_result(tarBytes=True), "tarBytes"),
    ],
)
def test_a_malformed_result_names_the_build(raw, message):
    with pytest.raises(
        BuildError, match=f"CodeBuild build b:9: result.json.*{message}"
    ):
        remote.read_result(raw, "b:9")


def test_a_download_whose_bytes_differ_is_refused(tmp_path):
    tar = tmp_path / "image.oci.tar"
    tar.write_bytes(b"0123456789")
    with pytest.raises(BuildError, match="build b:2: the downloaded image hashes to"):
        remote.verify_download(tar, remote.read_result(_result(), "b:2"))
    with pytest.raises(BuildError, match="is 10 bytes, and the build reported 11"):
        remote.verify_download(tar, remote.read_result(_result(tarBytes=11), "b:2"))


def test_an_import_of_another_manifest_is_refused():
    result = remote.read_result(_result(), "b:3")
    with pytest.raises(BuildError, match="build b:3: the image imported"):
        remote.verify_import("sha256:" + "c" * 64, result)


# --------------------------------------------------------------------------- #
# The engine with a remote builder
# --------------------------------------------------------------------------- #


class LocalStandIn:
    """Does here what the buildspec does remotely, against the stand-in ``docker``.

    It stages the input exactly as the CodeBuild builder does, unpacks it into a
    directory standing for the remote root, runs the request's command with that
    root's paths mapped, and describes the export with the same ``result.py``.
    ``tamper`` changes what it reports, to drive the engine's checks.
    """

    def __init__(self, root: Path, tamper=None):
        self.root = root
        self.tamper = tamper
        self.requests: list[remote.RemoteBuildRequest] = []

    def build(self, request, output, log):
        self.requests.append(request)
        unpack = self.root / f"remote-{len(self.requests)}"
        unpack.mkdir(parents=True)
        staged = self.root / f"input-{len(self.requests)}.tar.gz"
        remote.stage_input(request, staged)
        with tarfile.open(staged) as archive:
            archive.extractall(unpack, filter="data")
        mapped = [
            arg.replace(str(remote.REMOTE_ROOT), str(unpack)) for arg in request.command
        ]
        (unpack / "out").mkdir()
        subprocess.run(mapped, check=True, capture_output=True)
        result_json = unpack / "out" / "result.json"
        subprocess.run(
            [
                sys.executable,
                "-I",
                str(unpack / "result.py"),
                str(unpack / "out" / "image.oci.tar"),
                str(result_json),
                "v0.35.2",
            ],
            check=True,
            capture_output=True,
        )
        log("  [codebuild] built")
        raw = result_json.read_bytes()
        if self.tamper:
            raw = json.dumps({**json.loads(raw), **self.tamper}).encode()
        result = remote.read_result(raw, "idp-publish-arm64:abc")
        shutil.copyfile(unpack / "out" / "image.oci.tar", output)
        remote.verify_download(output, result)
        return result


def _qemu_unsafe(checkout):  # noqa: F811 - the fixture
    _descriptor(checkout / "features/f/runtime", qemuSafe=False)


def test_an_image_not_safe_under_qemu_is_built_remotely_as_a_native_build_would_be(
    tools,  # noqa: F811
    checkout,  # noqa: F811
    tmp_path,
):
    _qemu_unsafe(checkout)
    native, _ = _build(checkout, tmp_path, "native", arm64_execution=lambda: "native")
    local_argv = tools("docker", ["buildx", "build"])[0]["argv"]

    builder = LocalStandIn(tmp_path / "standin")
    report, logged = _build(
        checkout,
        tmp_path,
        "remote",
        arm64_execution=lambda: "emulated",
        remote_builder=builder,
    )

    # One remote build, and no second local BuildKit run.
    assert len(builder.requests) == 1
    assert len(tools("docker", ["buildx", "build"])) == 2  # the native one + stand-in
    (request,) = builder.requests
    assert request.key == "f/runtime"

    # The same command line a local build runs, with only its paths (and the name
    # of the builder it creates for itself) moved.
    def unmoved(argv, root, builder):
        kept = [a for a in argv if root not in a]
        return [a for a in kept if a != builder]

    assert unmoved(
        request.command[1:], str(remote.REMOTE_ROOT), remote.REMOTE_BUILDER
    ) == (unmoved(local_argv, str(tmp_path), "idp-publish"))
    assert request.command[request.command.index("--builder") + 1] == (
        remote.REMOTE_BUILDER
    )
    assert request.command[-1] == str(remote.REMOTE_CONTEXT)
    assert f"--file={remote.REMOTE_CONTEXT}/Dockerfile" not in request.command
    assert str(remote.REMOTE_CONTEXT / "Dockerfile") in request.command
    assert f"pkg={remote.remote_context('pkg')}" in request.command
    assert request.timeout_minutes == 120
    assert request.buildkit_image.startswith("docker.io/moby/buildkit:")

    # The layout records exactly what the native build recorded.
    assert report.records == native.records
    native_json = (tmp_path / "native" / "oci" / "images.json").read_bytes()
    remote_json = (tmp_path / "remote" / "oci" / "images.json").read_bytes()
    assert native_json == remote_json
    assert Store(tmp_path / "remote" / "oci").complete(report.records[0]["digest"])
    assert any("arm64 steps remote" in line for line in logged)
    assert any("CodeBuild build idp-publish-arm64:abc" in line for line in logged)
    assert "  [codebuild] built" in logged


def test_progress_goes_to_its_own_callback(
    tools,  # noqa: F811
    checkout,  # noqa: F811
    tmp_path,
):
    _qemu_unsafe(checkout)
    seen: list[str] = []
    _, logged = _build(
        checkout,
        tmp_path,
        "one",
        arm64_execution=lambda: "emulated",
        remote_builder=LocalStandIn(tmp_path / "s"),
        progress=seen.append,
    )
    assert seen == ["  [codebuild] built"]
    assert "  [codebuild] built" not in logged


def test_an_image_safe_under_qemu_is_built_locally_even_with_a_remote_builder(
    tools,  # noqa: F811
    checkout,  # noqa: F811
    tmp_path,
):
    builder = LocalStandIn(tmp_path / "standin")
    _, logged = _build(
        checkout,
        tmp_path,
        "one",
        arm64_execution=lambda: "emulated",
        remote_builder=builder,
    )
    assert builder.requests == []
    assert any("arm64 steps emulated" in line for line in logged)


def test_always_builds_remotely_on_an_arm64_host(
    tools,  # noqa: F811
    checkout,  # noqa: F811
    tmp_path,
):
    builder = LocalStandIn(tmp_path / "standin")
    _build(
        checkout,
        tmp_path,
        "one",
        arm64_execution=lambda: "native",
        remote_builder=builder,
        remote_arm64_builder="always",
    )
    assert len(builder.requests) == 1


def test_never_refuses_before_any_build_and_names_the_skip(
    tools,  # noqa: F811
    checkout,  # noqa: F811
    tmp_path,
):
    _qemu_unsafe(checkout)
    builder = LocalStandIn(tmp_path / "standin")
    with pytest.raises(BuildError, match="forbidden.*IDP_SKIP_DOCKERFILE_IMAGES=1"):
        _build(
            checkout,
            tmp_path,
            "one",
            arm64_execution=lambda: "emulated",
            remote_builder=builder,
            remote_arm64_builder="never",
        )
    assert builder.requests == []
    assert tools("docker", ["buildx", "build"]) == []


def test_a_cached_image_needs_no_remote_build(
    tools,  # noqa: F811
    checkout,  # noqa: F811
    tmp_path,
):
    _qemu_unsafe(checkout)
    _build(checkout, tmp_path, "one", arm64_execution=lambda: "native")
    builder = LocalStandIn(tmp_path / "standin")
    report, _ = _build(
        checkout,
        tmp_path,
        "one",
        arm64_execution=lambda: "emulated",
        remote_builder=builder,
        remote_arm64_builder="never",
    )
    assert report.cached == ["f/runtime"] and builder.requests == []


def test_a_remote_image_whose_digest_differs_from_the_reported_one_is_refused(
    tools,  # noqa: F811
    checkout,  # noqa: F811
    tmp_path,
):
    _qemu_unsafe(checkout)
    builder = LocalStandIn(
        tmp_path / "s", tamper={"manifestDigest": "sha256:" + "e" * 64}
    )
    with pytest.raises(
        BuildError, match="build idp-publish-arm64:abc: the image imported"
    ):
        _build(
            checkout,
            tmp_path,
            "one",
            arm64_execution=lambda: "emulated",
            remote_builder=builder,
        )
    # Nothing was recorded as built for that key.
    assert not (tmp_path / "one" / "work" / "cache" / "images").exists() or not any(
        (tmp_path / "one" / "work" / "cache" / "images").iterdir()
    )


def test_a_remote_buildkit_other_than_the_keys_is_noted(
    tools,  # noqa: F811
    checkout,  # noqa: F811
    tmp_path,
):
    _qemu_unsafe(checkout)
    builder = LocalStandIn(tmp_path / "s", tamper={"buildkitVersion": "v9.9.9"})
    _, logged = _build(
        checkout,
        tmp_path,
        "one",
        arm64_execution=lambda: "emulated",
        remote_builder=builder,
    )
    assert any("built remotely with BuildKit 9.9.9" in line for line in logged)


def test_an_interrupt_on_the_calling_thread_cancels_the_remote_builds(
    tools,  # noqa: F811
    checkout,  # noqa: F811
    tmp_path,
):
    """A remote build waits on a worker thread, which never sees an interrupt of
    the publish, so the engine cancels it from the calling thread."""
    import threading

    second = checkout / "features" / "f" / "second"
    shutil.copytree(checkout / "features" / "f" / "runtime", second)
    _descriptor(second, qemuSafe=False)
    _qemu_unsafe(checkout)
    released = threading.Event()

    class Blocking:
        cancelled = False

        def build(self, request, output, log):
            if request.key == "f/second":
                raise KeyboardInterrupt  # stands in for the interrupt the pool re-raises
            assert released.wait(30), "the engine never cancelled this build"
            raise BuildError("cancelled")

        def cancel(self):
            Blocking.cancelled = True
            released.set()

    # The interrupt surfaces first, as a real one would while the main thread waits.
    specs = (remote_spec("f/second", "features/f/second"), SPEC)
    with pytest.raises(KeyboardInterrupt):
        _build(
            checkout,
            tmp_path,
            "one",
            specs=specs,
            jobs=2,
            arm64_execution=lambda: "emulated",
            remote_builder=Blocking(),
        )
    assert Blocking.cancelled


def test_sigterm_cancels_the_remote_builds_and_the_handler_is_restored(
    tools,  # noqa: F811
    checkout,  # noqa: F811
    tmp_path,
):
    """A CI runner cancels with SIGTERM; it must stop a remote build like Ctrl-C."""
    import os
    import signal
    import threading
    import time

    _qemu_unsafe(checkout)
    released = threading.Event()
    before = signal.getsignal(signal.SIGTERM)

    class Terminated:
        cancelled = False

        def build(self, request, output, log):
            sent = time.monotonic()
            os.kill(os.getpid(), signal.SIGTERM)  # delivered to the main thread
            assert released.wait(30), "the engine never cancelled this build"
            Terminated.delay = time.monotonic() - sent
            raise BuildError("cancelled")

        def cancel(self):
            Terminated.cancelled = True
            released.set()

    with pytest.raises(KeyboardInterrupt, match="signal 15"):
        _build(
            checkout,
            tmp_path,
            "one",
            arm64_execution=lambda: "emulated",
            remote_builder=Terminated(),
        )
    assert Terminated.cancelled
    assert Terminated.delay < 5  # at once, not when a wait expired
    assert signal.getsignal(signal.SIGTERM) is before


def test_without_a_remote_builder_sigterm_is_left_alone(
    tools,  # noqa: F811
    checkout,  # noqa: F811
    tmp_path,
):
    import signal

    before = signal.getsignal(signal.SIGTERM)
    seen = {}

    def check(*_a):
        seen["handler"] = signal.getsignal(signal.SIGTERM)
        return "native"

    _build(checkout, tmp_path, "one", arm64_execution=check)
    assert seen["handler"] is before


def remote_spec(key, source):
    from idp_sdk._core.images import ImageSpec

    return ImageSpec(key, "dockerfile", source)


def test_without_a_remote_builder_the_refusal_says_how_to_configure_one(
    tools,  # noqa: F811
    checkout,  # noqa: F811
    tmp_path,
):
    _qemu_unsafe(checkout)
    with pytest.raises(BuildError, match="--remote-bucket"):
        _build(checkout, tmp_path, "one", arm64_execution=lambda: "emulated")


# --------------------------------------------------------------------------- #
# python -m idp_sdk._core.images build --remote-...
# --------------------------------------------------------------------------- #


def test_the_cli_builds_no_remote_builder_unless_given_a_bucket():
    from idp_sdk._core.images import __main__ as cli

    assert cli.remote_builder("auto", None, "us-west-2") is None
    assert cli.remote_builder("never", "b", "us-west-2") is None
    with pytest.raises(ValueError, match="--remote-bucket needs --region"):
        cli.remote_builder("auto", "b", None)


def test_the_cli_loads_the_codebuild_builder_by_name(monkeypatch):
    from idp_sdk._core import remote_arm64_builder
    from idp_sdk._core.images import __main__ as cli

    builder = cli.remote_builder("always", "my-bucket", "eu-central-1")
    assert isinstance(builder, remote_arm64_builder.CodeBuildArm64Builder)
    assert (builder.bucket, builder.region) == ("my-bucket", "eu-central-1")
    assert cli.REMOTE_BUILDER_MODULE == remote_arm64_builder.__name__


def test_the_cli_hands_its_mode_and_builder_to_the_engine(monkeypatch, tmp_path):
    from idp_sdk._core.images import __main__ as cli

    seen = {}

    def fake_build(specs, options):
        seen["options"] = options
        from idp_sdk._core.images import BuildReport

        return BuildReport([], tmp_path / "images.json", [], [], 0.0, 0, 0)

    monkeypatch.setattr(cli, "build_images", fake_build)
    monkeypatch.setattr(cli, "specs_from_inventory", lambda _s: [])
    monkeypatch.setattr(cli, "remote_builder", lambda m, b, r: ("builder", m, b, r))
    code = cli.main(
        [
            "build",
            "--store",
            str(tmp_path / "oci"),
            "--work",
            str(tmp_path / "w"),
            "--remote-arm64-builder",
            "always",
            "--remote-bucket",
            "bk",
            "--region",
            "us-west-2",
        ]
    )
    assert code == 0
    assert seen["options"].remote_arm64_builder == "always"
    assert seen["options"].remote_builder == ("builder", "always", "bk", "us-west-2")


# --------------------------------------------------------------------------- #
# addFiles: licence and notice files an upstream Dockerfile leaves out
# --------------------------------------------------------------------------- #

LICENSE_TEXT = b"Apache License\nVersion 2.0\n"


def _with_added_files(checkout, monkeypatch, extra=()):  # noqa: F811
    import hashlib

    from idp_sdk._core.images import dockerfile_build

    image = checkout / "features/f/runtime"
    (image / "LICENSE").write_text("upstream licence\n")
    monkeypatch.setattr(dockerfile_build, "fetch_bytes", lambda url: LICENSE_TEXT)
    _descriptor(
        image,
        qemuSafe=False,
        addFiles=[
            {"to": "/licenses/upstream/LICENSE", "context": "LICENSE"},
            {
                "to": "/licenses/model/LICENSE",
                "url": "https://example.com/LICENSE",
                "sha256": hashlib.sha256(LICENSE_TEXT).hexdigest(),
            },
            *extra,
        ],
    )


def _image_files(store_dir, digest):
    from idp_sdk._core.images.store import Store

    store = Store(store_dir)
    names = set()
    for layer, _ in store.manifest(digest).layers:
        import gzip

        with (
            gzip.open(store.blob_path(layer)) as raw,
            tarfile.open(fileobj=raw, mode="r|") as archive,
        ):
            names |= {m.name for m in archive}
    return names


def test_added_files_are_copied_into_the_final_stage(
    tools,  # noqa: F811
    checkout,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    _with_added_files(checkout, monkeypatch)
    report, _ = _build(checkout, tmp_path, "one", arm64_execution=lambda: "native")
    argv = tools("docker", ["buildx", "build"])[0]["argv"]
    dockerfile = Path(argv[argv.index("--file") + 1])
    text = dockerfile.read_text()
    assert text.startswith("ARG BASE_IMAGE\nFROM ${BASE_IMAGE}\n")
    assert text.rstrip().endswith("COPY --from=idp-added-files . /")
    assert any(a.startswith("idp-added-files=") for a in argv)
    files = _image_files(tmp_path / "one" / "oci", report.records[0]["digest"])
    assert {"licenses/upstream/LICENSE", "licenses/model/LICENSE"} <= files


def test_a_built_image_must_hold_its_required_files(
    tools,  # noqa: F811
    checkout,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    image = checkout / "features/f/runtime"
    _with_added_files(checkout, monkeypatch)
    document = json.loads((image / "image.json").read_text())
    document["requiredFiles"] = ["/licenses/upstream/LICENSE"]
    (image / "image.json").write_text(json.dumps(document))
    report, _ = _build(checkout, tmp_path, "ok", arm64_execution=lambda: "native")
    assert report.built == ["f/runtime"]

    document["requiredFiles"] = [
        "/licenses/upstream/LICENSE",
        "/licenses/upstream/NOTICE",
    ]
    (image / "image.json").write_text(json.dumps(document))
    with pytest.raises(
        BuildError, match="lacks /licenses/upstream/NOTICE.*requiredFiles"
    ):
        _build(checkout, tmp_path, "missing", arm64_execution=lambda: "native")
    # Refused before it was recorded: no images.json, and no cached result.
    assert not (tmp_path / "missing" / "oci" / "images.json").exists()


def _layer(path: Path, entries, compress=True):
    import gzip

    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name in entries:
            info = tarfile.TarInfo(name)
            if name.endswith("/"):
                info.type = tarfile.DIRTYPE
                info.name = name.rstrip("/")
                archive.addfile(info)
            else:
                archive.addfile(info, io.BytesIO(b""))
    data = buffer.getvalue()
    path.write_bytes(gzip.compress(data) if compress else data)
    return path


def test_image_paths_honours_whiteouts(tmp_path):
    from idp_sdk._core.images import dockerfile_build

    base = _layer(
        tmp_path / "1",
        ["licenses/", "licenses/a/LICENSE", "licenses/a/NOTICE", "opt/x/f", "opt/y"],
    )
    top = _layer(
        tmp_path / "2",
        ["licenses/a/.wh.NOTICE", "opt/x/.wh..wh..opq", "opt/x/g", "./etc/z"],
        compress=False,
    )
    assert dockerfile_build.image_paths([base, top]) == {
        "licenses/a/LICENSE",
        "opt/x/g",
        "opt/y",
        "etc/z",
    }
    gone = _layer(tmp_path / "3", ["licenses/.wh.a"])
    assert dockerfile_build.image_paths([base, gone]) == {"opt/x/f", "opt/y"}


@pytest.mark.parametrize(
    ("whiteout", "expected"),
    [
        # A root-level whiteout removes the whole /licenses tree.
        ([".wh.licenses"], {"etc/x"}),
        (["./.wh.licenses"], {"etc/x"}),
        (["licenses/.wh.llama.cpp"], {"etc/x"}),
        # The root opaque marker hides every lower layer; the same layer's entries stay.
        ([".wh..wh..opq", "etc/y"], {"etc/y"}),
        (["./.wh..wh..opq", "./etc/y"], {"etc/y"}),
    ],
)
def test_root_level_whiteouts_keep_their_leading_dot(tmp_path, whiteout, expected):
    from idp_sdk._core.images import dockerfile_build

    base = _layer(tmp_path / "1", ["licenses/llama.cpp/LICENSE", "etc/x"])
    top = _layer(tmp_path / "2", whiteout)
    assert dockerfile_build.image_paths([base, top]) == expected


def test_a_root_entry_and_dot_prefixed_files_are_read_as_paths(tmp_path):
    from idp_sdk._core.images import dockerfile_build

    layer = _layer(tmp_path / "1", ["./", "./.hidden", "/abs/f", ".profile"])
    assert dockerfile_build.image_paths([layer]) == {".hidden", "abs/f", ".profile"}


@pytest.mark.parametrize(
    "value",
    [["licenses/LICENSE"], ["/a", "/a"], ["/a/../b"], ["/dir/"], "/a", [1]],
)
def test_bad_required_files_are_refused(checkout, value):  # noqa: F811
    from idp_sdk._core.images import dockerfile_build

    _descriptor(checkout / "features/f/runtime", requiredFiles=value)
    with pytest.raises(BuildError, match="requiredFiles"):
        dockerfile_build.read_descriptor(checkout, "features/f/runtime")


def test_an_added_url_whose_bytes_differ_from_the_pin_is_refused(
    tools,  # noqa: F811
    checkout,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    from idp_sdk._core.images import dockerfile_build

    _with_added_files(checkout, monkeypatch)
    monkeypatch.setattr(dockerfile_build, "fetch_bytes", lambda url: b"other terms\n")
    with pytest.raises(BuildError, match="hashes to .* pins"):
        _build(checkout, tmp_path, "one", arm64_execution=lambda: "native")
    assert tools("docker", ["buildx", "build"]) == []


def test_a_changed_added_file_changes_the_cache_key(
    tools,  # noqa: F811
    checkout,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    _with_added_files(checkout, monkeypatch)
    _build(checkout, tmp_path, "one", arm64_execution=lambda: "native")
    (checkout / "features/f/runtime/LICENSE").write_text("upstream licence, revised\n")
    report, _ = _build(checkout, tmp_path, "one", arm64_execution=lambda: "native")
    assert report.built == ["f/runtime"]


def test_added_files_reach_a_remote_build_as_a_native_build_would(
    tools,  # noqa: F811
    checkout,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    _with_added_files(checkout, monkeypatch)
    native, _ = _build(checkout, tmp_path, "native", arm64_execution=lambda: "native")
    builder = LocalStandIn(tmp_path / "standin")
    report, _ = _build(
        checkout,
        tmp_path,
        "remote",
        arm64_execution=lambda: "emulated",
        remote_builder=builder,
    )
    (request,) = builder.requests
    assert request.dockerfile is not None
    command = list(request.command)
    assert command[command.index("--file") + 1] == str(remote.REMOTE_DOCKERFILE)
    assert report.records == native.records


def test_the_dockerfiles_own_ignore_file_moves_with_the_generated_dockerfile(
    tools,  # noqa: F811
    checkout,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    """BuildKit reads <Dockerfile>.dockerignore beside the Dockerfile it is given;
    without the companion, the whole context is sent (the decider's upstream keeps
    its context to a few paths that way)."""
    image = checkout / "features/f/runtime"
    (image / "Dockerfile.dockerignore").write_text("*\n!runtime/\n")
    _with_added_files(checkout, monkeypatch)
    _build(checkout, tmp_path, "one", arm64_execution=lambda: "native")
    argv = tools("docker", ["buildx", "build"])[0]["argv"]
    generated = Path(argv[argv.index("--file") + 1])
    assert (
        generated.with_name("Dockerfile.dockerignore").read_text() == "*\n!runtime/\n"
    )

    builder = LocalStandIn(tmp_path / "standin")
    _build(
        checkout,
        tmp_path,
        "two",
        arm64_execution=lambda: "emulated",
        remote_builder=builder,
    )
    (request,) = builder.requests
    staged = tmp_path / "staged.tar.gz"
    remote.stage_input(request, staged)
    with tarfile.open(staged) as archive:
        names = archive.getnames()
        ignore = archive.extractfile("dockerfile/Dockerfile.dockerignore").read()
    assert "dockerfile/Dockerfile" in names
    assert ignore == b"*\n!runtime/\n"


def test_an_added_context_file_that_is_a_link_is_refused(
    tools,  # noqa: F811
    checkout,  # noqa: F811
    tmp_path,
    monkeypatch,
):
    outside = tmp_path / "secret.txt"
    outside.write_text("not for the image\n")
    image = checkout / "features/f/runtime"
    (image / "LICENSE-link").symlink_to(outside)
    _with_added_files(
        checkout,
        monkeypatch,
        extra=[{"to": "/licenses/linked", "context": "LICENSE-link"}],
    )
    with pytest.raises(BuildError, match="is a link to .*outside features/f/runtime"):
        _build(checkout, tmp_path, "one", arm64_execution=lambda: "native")


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ({"to": "licenses/x", "context": "LICENSE"}, "absolute file path"),
        ({"to": "/a/../b", "context": "LICENSE"}, "absolute file path"),
        ({"to": "/a/", "context": "LICENSE"}, "absolute file path"),
        ({"to": "/a", "url": "http://e.com/x", "sha256": "0" * 64}, "https URL"),
        ({"to": "/a", "url": "https://u:p@e.com/x", "sha256": "0" * 64}, "https URL"),
        ({"to": "/a", "url": "https://e.com/x", "sha256": "abc"}, "64 lowercase hex"),
        ({"to": "/a", "url": "https://e.com/x"}, "is {'to', 'context'}"),
        ({"to": "/a", "context": "/etc/passwd"}, "must be relative"),
    ],
)
def test_a_bad_added_file_is_refused(checkout, entry, message):  # noqa: F811
    from idp_sdk._core.images import dockerfile_build

    _descriptor(checkout / "features/f/runtime", addFiles=[entry])
    with pytest.raises(BuildError, match=re.escape(message)):
        dockerfile_build.read_descriptor(checkout, "features/f/runtime")


def test_an_added_file_named_twice_and_the_reserved_context_are_refused(checkout):  # noqa: F811
    from idp_sdk._core.images import dockerfile_build

    image = checkout / "features/f/runtime"
    _descriptor(
        image,
        addFiles=[
            {"to": "/a", "context": "Dockerfile"},
            {"to": "/a", "context": "Dockerfile"},
        ],
    )
    with pytest.raises(BuildError, match="names /a twice"):
        dockerfile_build.read_descriptor(checkout, "features/f/runtime")
    _descriptor(image, contexts={"idp-added-files": "lib/pkg"})
    with pytest.raises(BuildError, match="is the build's own"):
        dockerfile_build.read_descriptor(checkout, "features/f/runtime")


def test_the_decider_image_carries_every_upstream_licence_and_notice():
    """Its upstream Dockerfile deletes the repository's LICENSE and ships no model
    licence, so the descriptor adds them, each pinned."""
    from idp_sdk._core.images import dockerfile_build

    decider = dockerfile_build.read_descriptor(
        REPO_ROOT, "feature-platform/decision-model-decider/image"
    )
    added = {to: (kind, value) for to, kind, value, _ in decider.add_files}
    assert added["/licenses/strands-decider/LICENSE"] == ("context", "LICENSE")
    assert added["/licenses/strands-decider/THIRD_PARTY_NOTICES.md"] == (
        "context",
        "THIRD_PARTY_NOTICES.md",
    )
    model = dict(decider.build_args)["MODEL_REVISION"]
    assert added["/licenses/strands-decider-2B-qwen3.5-v1-2610/LICENSE.md"][1].endswith(
        f"/resolve/{model}/LICENSE.md"
    )
    assert "/licenses/Qwen3.5-2B-Base/LICENSE" in added
    assert "/licenses/llama.cpp/LICENSE" in added
    assert all(
        kind in ("context", "template") or digest
        for _, kind, _, digest in decider.add_files
    )
    (notice,) = [e for e in decider.add_files if e[1] == "template"]
    assert notice[0] == "/licenses/MODIFICATIONS.md"


# --------------------------------------------------------------------------- #
# run.sh: the metadata endpoints, and private registries
# --------------------------------------------------------------------------- #


def test_run_sh_blocks_the_metadata_endpoints_or_refuses(tmp_path):
    script = remote.run_script(_request(tmp_path))
    for address in ("169.254.170.2/32", "169.254.169.254/32"):
        line = next(x for x in script.splitlines() if f"-d {address}" in x)
        assert line.startswith("iptables -I DOCKER-USER")
        assert "refusing to build" in line and "exit 1" in line
    # Before the builder exists, so no build container predates the rules.
    assert script.index("iptables -I") < script.index("docker buildx create")
    # IPv6 metadata: best effort, because without an IPv6 chain there is no route.
    (line,) = [x for x in script.splitlines() if "fd00:ec2::254/128" in x]
    assert line.startswith("ip6tables -I DOCKER-USER") and "exit 1" not in line
    assert script.index("ip6tables -I") < script.index("docker buildx create")


def test_a_context_link_to_a_directory_or_out_of_it_is_refused(tmp_path, monkeypatch):
    from idp_sdk._core.images import dockerfile_build

    root = tmp_path / "src" / "ctx"
    (root / "real").mkdir(parents=True)
    (root / "real" / "a.txt").write_text("a\n")
    (root / "dir-link").symlink_to("real")
    (tmp_path / "outside.txt").write_text("secret\n")
    (root / "out-link").symlink_to(tmp_path / "outside.txt")
    for name, match in (
        ("dir-link", "is a link to a directory"),
        ("out-link", "is a link to .*outside ctx"),
    ):
        monkeypatch.setattr(dockerfile_build, "_source_files", lambda _r, n=name: [n])
        with pytest.raises(BuildError, match=match):
            dockerfile_build.stage_tree(tmp_path / "src", "ctx", tmp_path / "cache")


def test_run_sh_signs_in_only_to_the_private_registries_it_pulls_from(tmp_path):
    ecr = "123456789012.dkr.ecr.eu-west-1.amazonaws.com"
    public = _request(tmp_path)
    assert "docker login" not in remote.run_script(public)
    private = _request(
        tmp_path, buildkit_image=f"{ecr}/mirror/moby/buildkit@sha256:" + "a" * 64
    )
    script = remote.run_script(private)
    assert f"--password-stdin {ecr}" in script
    assert "--region eu-west-1" in script
    assert script.index("docker login") < script.index("docker buildx create")


def test_the_two_shipped_descriptors_declare_their_qemu_safety():
    from idp_sdk._core.images import dockerfile_build

    decider = dockerfile_build.read_descriptor(
        REPO_ROOT, "feature-platform/decision-model-decider/image"
    )
    generator = dockerfile_build.read_descriptor(
        REPO_ROOT, "feature-platform/idp-data-generator/agent-source"
    )
    assert decider.qemu_safe is False  # its model conversion crashes under QEMU
    assert generator.qemu_safe is True  # built under QEMU in 663 s


@pytest.mark.parametrize("value", ["yes", 1, None])
def test_qemu_safe_must_be_a_boolean(checkout, value):  # noqa: F811
    from idp_sdk._core.images import dockerfile_build

    _descriptor(checkout / "features/f/runtime", qemuSafe=value)
    with pytest.raises(BuildError, match="qemuSafe must be true or false"):
        dockerfile_build.read_descriptor(checkout, "features/f/runtime")


def test_qemu_safe_defaults_to_false(checkout):  # noqa: F811
    from idp_sdk._core.images import dockerfile_build

    image = checkout / "features/f/runtime"
    document = json.loads((image / "image.json").read_text())
    document.pop("qemuSafe")
    (image / "image.json").write_text(json.dumps(document))
    assert (
        dockerfile_build.read_descriptor(checkout, "features/f/runtime").qemu_safe
        is False
    )


def test_an_out_of_tree_image_built_remotely_carries_the_checkout_contexts(
    tools,  # noqa: F811
    checkout,  # noqa: F811
    tmp_path,
):
    """An x86 host, qemuSafe false: the staged input holds the project's build
    context and every named context, the checkout's among them, and the one
    checkout file addFiles names."""
    from test_images_dockerfile_recipe import OOT_SPEC, make_out_of_tree_image

    project = make_out_of_tree_image(checkout, tmp_path / "ext", qemuSafe=False)
    builder = LocalStandIn(tmp_path / "standin")
    report, _ = _build(
        project,
        tmp_path,
        "remote",
        specs=(OOT_SPEC,),
        platform_dir=checkout,
        arm64_execution=lambda: "emulated",
        remote_builder=builder,
    )

    (request,) = builder.requests
    staged = tmp_path / "standin" / "input-1.tar.gz"
    with tarfile.open(staged) as archive:
        names = set(archive.getnames())
    assert "context/app/main.py" in names
    assert "contexts/pkg/pkg/__init__.py" in names
    assert "contexts/shared/util.py" in names
    assert "contexts/own/c.py" in names
    assert "contexts/idp-added-files/idp/template.yaml" in names
    # The checkout itself is not sent: only its named trees and the one file.
    assert "contexts/idp-added-files/idp/Dockerfile.copy" in names
    assert not any(n.endswith("base-images.lock.json") for n in names)
    assert f"pkg={remote.remote_context('pkg')}" in request.command
    (record,) = report.records
    assert record["source"] == "agent"
