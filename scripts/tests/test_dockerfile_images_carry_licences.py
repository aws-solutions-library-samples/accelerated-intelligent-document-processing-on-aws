# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Every dockerfile-recipe image carries its upstream LICENSE and NOTICE files.

The release publishes the Strands Decider image and the Test Set Generator's
container, which hold upstream code and a model under their own licences. Each
image's ``image.json`` lists those files in ``requiredFiles``, and the image engine
refuses a built image that lacks any of them
(``lib/idp_sdk/tests/unit/test_images_remote.py::test_a_built_image_must_hold_its_required_files``).
This test fails if a descriptor stops requiring them, or if a required path stops
naming where the pinned build puts the file.
"""

import dataclasses
import json
import re
import subprocess
from pathlib import Path, PurePosixPath

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
DECIDER = "feature-platform/decision-model-decider/image/image.json"
GENERATOR = "feature-platform/idp-data-generator/agent-source/image.json"


def _dockerfile_descriptors() -> list[str]:
    tracked = subprocess.run(
        ["git", "ls-files", "*image.json"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    return sorted(
        path
        for path in tracked
        if "dockerfile" in json.loads((REPO_ROOT / path).read_text())
    )


def _load(path: str) -> dict:
    return json.loads((REPO_ROOT / path).read_text())


def test_the_two_released_images_are_the_dockerfile_recipe_ones():
    assert _dockerfile_descriptors() == sorted([DECIDER, GENERATOR])


@pytest.mark.parametrize("path", [DECIDER, GENERATOR])
def test_each_requires_a_licence_and_a_notice(path):
    names = [PurePosixPath(p).name for p in _load(path).get("requiredFiles", [])]
    assert any(n.upper().startswith("LICENSE") for n in names), names
    assert any("NOTICE" in n.upper() for n in names), names


def test_the_decider_requires_every_file_it_adds():
    """The upstream Dockerfile deletes the repository's LICENSE and carries no model
    licence, so the image holds them only because addFiles puts them there."""
    document = _load(DECIDER)
    added = [entry["to"] for entry in document["addFiles"]]
    assert set(added) <= set(document["requiredFiles"])
    assert "/licenses/strands-decider/LICENSE" in added
    assert "/licenses/strands-decider/THIRD_PARTY_NOTICES.md" in added


# --------------------------------------------------------------------------- #
# The decider's model files are built from the upstream weights, not copied, so
# the image states how: /licenses/MODIFICATIONS.md, written by the recipe from
# the pins it builds with.
# --------------------------------------------------------------------------- #

NOTICE = "/licenses/MODIFICATIONS.md"
DECIDER_DIR = PurePosixPath(DECIDER).parent.as_posix()
#: What the recipe reads from the upstream Dockerfile, which is not in this
#: repository: a stand-in with a distinct value for each, so the rendered notice
#: shows which ones the template names.
STAND_IN_DOCKERFILE_PINS = {
    "LLAMA_CPP_REV": "llama" + "0" * 35,
    "DECODER_PRECISION": "q8_0-stand-in",
    "VISION_PRECISION": "f16-stand-in",
}
STAND_IN_PIP_PINS = {"torch": "9.9.1", "transformers": "9.9.2"}
STAND_IN_DATES = ("2026-01-02", "2026-03-04")


def _stand_in_dockerfile() -> str:
    lines = ["ARG BASE=public.ecr.aws/lambda/python:3.12", "FROM ${BASE} AS llama"]
    lines += [f"ARG {name}={value}" for name, value in STAND_IN_DOCKERFILE_PINS.items()]
    lines.append(
        "RUN pip install "
        + " ".join(f"{name}=={value}" for name, value in STAND_IN_PIP_PINS.items())
    )
    return "\n".join(lines) + "\n"


def _hub_answers(document: dict):
    dates = dict(
        zip(
            [entry["revision"] for entry in document["huggingFaceModels"]],
            STAND_IN_DATES,
            strict=False,
        )
    )

    def fetch(url: str) -> dict:
        revision = url.rsplit("/", 1)[1]
        return {"sha": revision, "lastModified": f"{dates[revision]}T10:00:00.000Z"}

    return fetch


UPSTREAM_PINS = REPO_ROOT / "scripts/tests/fixtures/strands_decider_dockerfile_pins.txt"


def _render(tmp_path, dockerfile_text: str | None = None) -> str:
    from idp_sdk._core.images import dockerfile_build

    descriptor = dockerfile_build.read_descriptor(REPO_ROOT, DECIDER_DIR)
    context = tmp_path / "context"
    dockerfile = context / descriptor.dockerfile
    dockerfile.parent.mkdir(parents=True)
    dockerfile.write_text(dockerfile_text or _stand_in_dockerfile())
    # Only the notice is staged: the other entries are files of the upstream
    # source or URLs fetched at publish time, which this offline test has neither.
    template_only = dataclasses.replace(
        descriptor,
        add_files=tuple(e for e in descriptor.add_files if e[0] == NOTICE),
    )
    staged = dockerfile_build.stage_added_files(
        template_only,
        context,
        tmp_path / "cache",
        hub_fetch=_hub_answers(_load(DECIDER)),
        environ={},
    )
    assert staged is not None
    return (staged[0] / NOTICE.lstrip("/")).read_text(encoding="utf-8")


def test_the_decider_writes_a_modification_notice_from_a_template():
    document = _load(DECIDER)
    (entry,) = [e for e in document["addFiles"] if e["to"] == NOTICE]
    assert set(entry) == {"to", "template"}
    assert (REPO_ROOT / DECIDER_DIR / entry["template"]).is_file()
    assert NOTICE in document["requiredFiles"]


def test_the_base_model_pin_is_the_one_the_model_records():
    """The build reads the base revision from the model's provenance.json, so the
    pin the notice states is checked against that file at publish, and the base
    model's LICENSE is fetched at the same revision."""
    document = _load(DECIDER)
    model = document["buildArgs"]["MODEL"]
    (base,) = [e for e in document["huggingFaceModels"] if "recordedBy" in e]
    assert base["recordedBy"] == {
        "model": model,
        "file": "provenance.json",
        "key": "base_model_revision",
    }
    (pinned_model,) = [e for e in document["huggingFaceModels"] if e["model"] == model]
    assert pinned_model["revision"] == document["buildArgs"]["MODEL_REVISION"]
    (licence,) = [
        e
        for e in document["addFiles"]
        if e["to"] == "/licenses/Qwen3.5-2B-Base/LICENSE"
    ]
    assert f"/{base['model']}/resolve/{base['revision']}/" in licence["url"]


def test_the_notice_names_every_pinned_model_input(tmp_path):
    """Every pin the build reads appears in the file the recipe writes: the source
    commit, each Hub model and revision, each build argument, and the llama.cpp
    commit, precisions and package versions the Dockerfile pins."""
    document = _load(DECIDER)
    notice = _render(tmp_path)

    pins = [
        document["context"]["git"]["repository"],
        document["context"]["git"]["revision"],
        *document["buildArgs"].values(),
        *STAND_IN_DOCKERFILE_PINS.values(),
        *STAND_IN_PIP_PINS.values(),
    ]
    for entry in document["huggingFaceModels"]:
        pins += [entry["model"], entry["revision"]]
    missing = [pin for pin in pins if pin not in notice]
    assert not missing, missing
    assert "{{" not in notice and "}}" not in notice
    # Dated by the latest pinned Hub commit, never by the clock.
    assert f"Date: {max(STAND_IN_DATES)}." in notice
    assert notice == _render(tmp_path / "again")


def test_the_upstream_dockerfile_supplies_every_value_the_notice_reads(tmp_path):
    """The notice's arg. and pip. values come from the upstream Dockerfile, which
    this repository does not hold. The lines they come from are recorded, for the
    source commit the descriptor pins, and the notice renders from them: a name
    upstream does not define, or a package it does not pin once, fails here
    rather than at a release publish."""
    document = _load(DECIDER)
    recorded = UPSTREAM_PINS.read_text(encoding="utf-8")
    (revision,) = re.findall(r"^# source-revision: ([0-9a-f]{40})$", recorded, re.M)
    assert revision == document["context"]["git"]["revision"], (
        "image.json moved to another source commit: copy the lines again from "
        f"deploy/lambda/Dockerfile at it into {UPSTREAM_PINS.name}"
    )
    notice = _render(tmp_path, recorded)

    (llama,) = re.findall(r"^ARG LLAMA_CPP_REV=([0-9a-f]{40})$", recorded, re.M)
    assert f"commit\n  {llama}:" in notice
    (licence,) = [
        e for e in document["addFiles"] if e["to"] == "/licenses/llama.cpp/LICENSE"
    ]
    assert f"/llama.cpp/{llama}/LICENSE" in licence["url"]
    assert "Quantized it to q8_0 " in notice
    assert "PyTorch 2.14.1 " in notice and "Transformers\n  5.20.2," in notice


def test_the_model_files_and_steps_are_the_ones_upstream_writes():
    """The /opt/model paths requiredFiles names, and the steps the notice states,
    are the ones the recorded upstream lines write and run."""
    document = _load(DECIDER)
    recorded = UPSTREAM_PINS.read_text(encoding="utf-8")
    assert "COPY --from=model /model /opt/model" in recorded
    model_files = [
        p.removeprefix("/opt/model/")
        for p in document["requiredFiles"]
        if p.startswith("/opt/model/")
    ]
    for name in model_files:
        if name.startswith("assets/"):
            assert "mv /tmp/out/assets /model/" in recorded
            assert f'"{name.removeprefix("assets/")}"' in recorded, name
        else:
            assert re.search(rf"/model/(?:{re.escape(name)})?[\s;]", recorded), name
    template = (REPO_ROOT / DECIDER_DIR / "MODIFICATIONS.md.in").read_text()
    for step in ("merge_and_unload", "convert_hf_to_gguf.py", "llama-quantize"):
        assert step in recorded and step in template, step
    assert "--mmproj" in recorded and "--mmproj" in template
    # vision.gguf is written only with VISION=true, so it is required only then.
    assert ("/opt/model/vision.gguf" in document["requiredFiles"]) == (
        document["buildArgs"]["VISION"] == "true"
    )


def test_the_notice_maps_every_model_file_to_its_licence(tmp_path):
    """Each file under /opt/model has a section naming its licence, and the files
    described are the ones the build requires the image to hold."""
    document = _load(DECIDER)
    notice = _render(tmp_path)
    sections = re.split(r"^### ", notice, flags=re.MULTILINE)[1:]
    described = {s.splitlines()[0].strip(): s for s in sections}
    required = {p for p in document["requiredFiles"] if p.startswith("/opt/model/")}
    assert set(described) == required
    assert "/opt/model/assets/tokenizer.json" in required
    for path, section in described.items():
        assert re.search(r"^Licence: \S", section, re.MULTILINE), path


def test_the_generators_paths_follow_the_versions_its_dockerfile_pins():
    document = _load(GENERATOR)
    dockerfile = (REPO_ROOT / GENERATOR).with_name("Dockerfile").read_text()
    (seed,) = re.findall(r'"seed-data\[augment\]==([0-9.]+)"', dockerfile)
    python = re.fullmatch(
        r".*/python:(\d+\.\d+)-slim-bookworm", document["baseImage"]["ref"]
    )
    assert python
    site = (
        f"/usr/local/lib/python{python.group(1)}/site-packages/"
        f"seed_data-{seed}.dist-info/licenses"
    )
    required = document["requiredFiles"]
    assert [p for p in required if "/site-packages/" in p] == [
        f"{site}/LICENSE",
        f"{site}/NOTICE",
    ]
    # The rest are the Scribbles font and its licence, which the Dockerfile copies.
    assert [p for p in required if "/site-packages/" not in p] == [
        "/home/appuser/fonts/IndieFlower-Regular.ttf",
        "/usr/share/doc/idp/indie-flower/OFL.txt",
    ]
