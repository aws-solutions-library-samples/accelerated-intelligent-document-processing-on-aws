# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Stand-ins for ``docker``, ``uv`` and ``npm``, for the image-build unit tests.

``test_images_engine.py`` puts a ``docker``, a ``uv`` and an ``npm`` on ``PATH`` that
run this file as ``images_stub_tools.py <tool> <args...>``. Each appends one JSON line
(``argv``, the ``cwd`` and the environment variables the tests read) to
``$IMAGES_STUB_LOG``, then does just enough of the real tool's job for the build to
continue: ``docker buildx build`` writes a real OCI tarball whose layers are the
named build contexts, ``docker run`` (the Maven stage) writes a jar into the mounted
module, ``uv pip compile`` writes a hashed lock, ``uv pip install`` writes one package
directory per pin, and ``uv build`` writes a wheel. Every output is a function of the
inputs alone, so the build's own reproducibility can be tested on top of it.
"""

import base64
import gzip
import hashlib
import io
import json
import os
import re
import sys
import tarfile
import zipfile

RECORDED_ENV = (
    "UV_INDEX_URL",
    "PIP_INDEX_URL",
    "npm_config_registry",
    "NODE_MIRROR",
    "MAVEN_MIRROR_URL",
    "SOURCE_DATE_EPOCH",
    "PYTHONHASHSEED",
    "UV_NO_INSTALLER_METADATA",
    "BUILDKIT_IMAGE",
)


def record(tool, argv):
    with open(os.environ["IMAGES_STUB_LOG"], "a") as log:
        log.write(
            json.dumps(
                {
                    "tool": tool,
                    "argv": argv,
                    "cwd": os.getcwd(),
                    "env": {k: os.environ[k] for k in RECORDED_ENV if k in os.environ},
                }
            )
            + "\n"
        )


def option(argv: list, name: str) -> str:
    if name not in argv:
        sys.exit(f"stub: {name} missing from {argv}")
    return str(argv[argv.index(name) + 1])


def maybe_option(argv: list, name: str):
    return argv[argv.index(name) + 1] if name in argv else None


def options(argv, name):
    return [argv[i + 1] for i, a in enumerate(argv) if a == name]


# --------------------------------------------------------------------------- docker


def _tar_gz(entries):
    """A gzip'd tar of ``[(name, bytes, mode)]`` with every time and owner fixed."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for name, data, mode in sorted(entries):
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.mtime = len(data), mode, 0
            tar.addfile(info, io.BytesIO(data))
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=0) as gz:
        gz.write(raw.getvalue())
    return out.getvalue()


def _tree(root, prefix):
    entries = []
    for base, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            path = os.path.join(base, name)
            rel = os.path.relpath(path, root).replace(os.sep, "/")
            with open(path, "rb") as handle:
                entries.append(
                    (prefix + rel, handle.read(), os.stat(path).st_mode & 0o777)
                )
    return entries


def buildx_build(argv):
    args = dict(a.split("=", 1) for a in options(argv, "--build-arg"))
    contexts = dict(c.split("=", 1) for c in options(argv, "--build-context"))
    dockerfile = open(option(argv, "--file")).read()
    output = dict(p.split("=", 1) for p in option(argv, "--output").split(","))
    if os.environ.get("IMAGES_STUB_FAIL_BUILD"):
        print("stub: build failed", file=sys.stderr)
        sys.exit(1)
    # A generated Dockerfile names its base BASE_IMAGE; a dockerfile-recipe image's
    # own Dockerfile may call the argument anything, so take the pinned one.
    base = args.get("BASE_IMAGE") or next(
        (v for v in args.values() if "@sha256:" in v), "none@sha256:" + "0" * 64
    )
    base_digest = base.rsplit("@", 1)[-1]
    layers = [_tar_gz([("base/image", base_digest.encode(), 0o644)])]
    labels = dict(lab.split("=", 1) for lab in options(argv, "--label"))
    if labels.get("org.idp.image.recipe") == "dockerfile":
        # What the Dockerfile's RUN and COPY steps would have produced: its context.
        layers.append(_tar_gz(_tree(argv[-1], "app/")))
    for line in dockerfile.splitlines():
        match = re.match(r"COPY --from=(\S+) (\S+) (\S+)", line)
        if not match:
            continue
        source, _, target = match.groups()
        if source == "adapter":
            ref = args["LAMBDA_ADAPTER_IMAGE"].rsplit("@", 1)[-1]
            layers.append(
                _tar_gz([("opt/extensions/lambda-adapter", ref.encode(), 0o755)])
            )
        else:
            layers.append(_tar_gz(_tree(contexts[source], target.lstrip("/"))))
    config = json.dumps(
        {
            "architecture": "arm64",
            "os": "linux",
            "created": "1970-01-01T00:00:00Z",
            "config": {"Dockerfile": dockerfile},
            "rootfs": {
                "type": "layers",
                "diff_ids": [
                    hashlib.sha256(gzip.decompress(layer)).hexdigest()
                    for layer in layers
                ],
            },
        },
        sort_keys=True,
    ).encode()
    blobs = {hashlib.sha256(b).hexdigest(): b for b in [config, *layers]}
    manifest = json.dumps(
        {
            "schemaVersion": 2,
            "mediaType": "application/vnd.oci.image.manifest.v1+json",
            "config": {
                "mediaType": "application/vnd.oci.image.config.v1+json",
                "digest": "sha256:" + hashlib.sha256(config).hexdigest(),
                "size": len(config),
            },
            "layers": [
                {
                    "mediaType": "application/vnd.oci.image.layer.v1.tar+gzip",
                    "digest": "sha256:" + hashlib.sha256(layer).hexdigest(),
                    "size": len(layer),
                }
                for layer in layers
            ],
        },
        sort_keys=True,
    ).encode()
    digest = hashlib.sha256(manifest).hexdigest()
    blobs[digest] = manifest
    index = json.dumps(
        {
            "schemaVersion": 2,
            "manifests": [
                {
                    "mediaType": "application/vnd.oci.image.manifest.v1+json",
                    "digest": "sha256:" + digest,
                    "size": len(manifest),
                }
            ],
        }
    ).encode()
    with tarfile.open(output["dest"], "w") as tar:
        for name, data in [
            ("oci-layout", b'{"imageLayoutVersion":"1.0.0"}'),
            ("index.json", index),
            *((f"blobs/sha256/{h}", b) for h, b in blobs.items()),
        ]:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


def maven_run(argv):
    module = next(
        v.split(":", 1)[0] for v in options(argv, "-v") if v.split(":", 1)[1] == "/src"
    )
    pom = open(os.path.join(module, "pom.xml"), "rb").read()
    with open(os.environ["IMAGES_STUB_LOG"] + ".maven-files", "w") as listing:
        for base, _, files in os.walk(module):
            for name in files:
                listing.write(os.path.relpath(os.path.join(base, name), module) + "\n")
    target = os.path.join(module, "target")
    os.makedirs(target, exist_ok=True)
    for name in ("dmn-engine-0.1.0.jar", "original-dmn-engine-0.1.0.jar"):
        with open(os.path.join(target, name), "wb") as jar:
            jar.write(hashlib.sha256(pom).digest())


def docker(argv):
    if argv[:1] == ["info"]:
        return
    if argv[:2] == ["buildx", "inspect"]:
        print("Name: idp-publish\nDriver: docker-container\nBuildKit version: v0.35.2")
        return
    if argv[:2] == ["buildx", "create"]:
        return
    if argv[:3] == ["buildx", "imagetools", "inspect"]:
        print(
            json.dumps(
                {"digest": "sha256:" + hashlib.sha256(argv[3].encode()).hexdigest()}
            )
        )
        return
    if argv[:2] == ["buildx", "build"]:
        buildx_build(argv)
        return
    if argv[:1] == ["run"]:
        maven_run(argv)
        return
    sys.exit(f"stub docker: unexpected {argv}")


# --------------------------------------------------------------------------- uv


def _dist_name(line):
    return re.split(r"[\[<>=!~; @]", line.strip(), 1)[0].strip()


def _record_hash(data):
    digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=")
    return "sha256=" + digest.decode()


def _unpack_wheel(wheel, target):
    """Write each file of ``wheel`` under ``target``, refusing a path that leaves it."""
    root = os.path.realpath(target)
    with zipfile.ZipFile(wheel) as archive:
        for info in archive.infolist():
            destination = os.path.realpath(os.path.join(root, info.filename))
            if os.path.commonpath([root, destination]) != root:
                sys.exit(f"stub uv: {info.filename} would be written outside {target}")
            if info.is_dir():
                os.makedirs(destination, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            with archive.open(info) as source, open(destination, "wb") as out:
                out.write(source.read())


def uv(argv):
    if argv[:2] == ["python", "find"]:
        print(sys.executable)
        return
    if argv[:1] == ["build"]:
        out = option(argv, "--out-dir")
        source = argv[-1]
        text = open(os.path.join(source, "pyproject.toml")).read()
        name = (
            re.search(r'^name\s*=\s*"([^"]+)"', text, re.M).group(1).replace("-", "_")
        )
        os.makedirs(out, exist_ok=True)
        wheel = os.path.join(out, f"{name}-1.0.0-py3-none-any.whl")
        with zipfile.ZipFile(wheel, "w") as archive:
            archive.writestr(f"{name}/__init__.py", "VERSION = '1.0.0'\n")
            archive.writestr(f"{name}-1.0.0.dist-info/METADATA", f"Name: {name}\n")
        return
    if argv[:2] == ["pip", "compile"]:
        source, out = argv[2], option(argv, "-o")
        lines = []
        for line in open(source).read().splitlines():
            if "@ file:" in line:
                lines += [line + " \\", "    --hash=sha256:" + "0" * 64]
                pin = "pydantic==1.0 \\"
                if pin not in lines:
                    lines += [pin, "    --hash=sha256:" + "1" * 64]
            elif line.strip() == "pulls-first-party":
                # A dependency whose own requirements name a first-party package by
                # bare name, as idp_sdk's wheel names idp_common: an index answers.
                lines += ["idp-common==0.1.0 \\", "    --hash=sha256:" + "2" * 64]
            elif line.strip():
                name = _dist_name(line)
                lines += [
                    f"{name}==1.0 \\",
                    "    --hash=sha256:" + hashlib.sha256(name.encode()).hexdigest(),
                ]
        open(out, "w").write("\n".join(lines) + "\n")
        return
    if argv[:2] == ["pip", "install"]:
        target = option(argv, "--target")
        os.makedirs(os.path.join(target, "bin"), exist_ok=True)
        # A console script as uv writes it with a short interpreter path, and what uv
        # writes instead when the interpreter's path is longer than a shebang
        # line may be, as it is under a CI checkout: a /bin/sh launcher whose second
        # line, also a Python string literal, names the interpreter. Once as a console
        # script and once as a .py script, whose bytecode would carry the path too.
        launcher = f"#!/bin/sh\n'''exec' '{sys.executable}' \"$0\" \"$@\"\n' '''\n"
        scripts = {
            "bin/tool": f"#!{sys.executable}\nimport sys\n",
            "bin/long-tool": launcher + "import sys\n",
            "bin/data_script.py": launcher + "\nimport sys\n",
        }
        for name, text in scripts.items():
            with open(os.path.join(target, name), "w") as script:
                script.write(text)
        # The RECORD uv writes lists each script with the hash and size it wrote.
        dist_info = os.path.join(target, "stub_tools-1.0.dist-info")
        os.makedirs(dist_info, exist_ok=True)
        rows = [
            f"{name},{_record_hash(text.encode())},{len(text)}"
            for name, text in scripts.items()
        ]
        rows.append("stub_tools-1.0.dist-info/RECORD,,")
        with open(os.path.join(dist_info, "RECORD"), "w") as record_file:
            record_file.write("\n".join(rows) + "\n")
        with open(os.path.join(target, ".lock"), "w") as uv_lock:
            uv_lock.write("")
        lock = maybe_option(argv, "-r")
        if lock:
            for line in open(lock).read().splitlines():
                if line and not line.startswith((" ", "#")):
                    name = _dist_name(line).replace("-", "_")
                    os.makedirs(os.path.join(target, name), exist_ok=True)
                    with open(os.path.join(target, name, "__init__.py"), "w") as handle:
                        handle.write(f"NAME = {name!r}\nSEEN = {{'a', 'b', 'c'}}\n")
        else:
            _unpack_wheel(argv[-1], target)
        return
    sys.exit(f"stub uv: unexpected {argv}")


if __name__ == "__main__":
    tool, rest = sys.argv[1], sys.argv[2:]
    record(tool, rest)
    {"docker": docker, "uv": uv, "npm": lambda argv: None}[tool](rest)
