# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The Test Set Generator's AgentCore image installs what its README describes.

``feature-platform/idp-data-generator/agent-source/Dockerfile`` builds the runtime
that runs SEED. Its README records SEED's per-agent tool inventory for one release,
and the synthesis adapter's render policy needs an ``xhtml2pdf`` that has
``ResourceAccessPolicy``. These tests read the Dockerfile as text, because building
the image takes the publish-time dockerfile recipe, an arm64 host or QEMU, and the
network. The last tests here hold the recipe's inputs to the Dockerfile: the build
context it copies from and the base image it is pinned to.
"""

import ast
import json
import re
import shlex
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
EXT = ROOT / "feature-platform" / "idp-data-generator"
DOCKERFILE = EXT / "agent-source" / "Dockerfile"
README = EXT / "README.md"
RUNTIME_DIR = EXT / "agent-source" / "runtime"

# xhtml2pdf releases read for the render policy: 0.2.27 and 0.2.28 ship
# xhtml2pdf/config/resources.py with ResourceAccessPolicy, 0.2.17 does not.
FIRST_XHTML2PDF_WITH_POLICY = (0, 2, 27)


def _instructions():
    """Dockerfile instructions with comments dropped and continuations joined."""
    text = re.sub(r"\\\n", " ", DOCKERFILE.read_text(encoding="utf-8"))
    out = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        keyword, _, rest = line.partition(" ")
        out.append((keyword.upper(), rest.strip()))
    return out


def _stages():
    """The instructions of each build stage: ``(name or None, [(keyword, rest)])``."""
    stages = []
    for keyword, rest in _instructions():
        if keyword == "FROM":
            words = rest.split()
            name = words[2] if len(words) == 3 and words[1].upper() == "AS" else None
            stages.append((name, []))
        elif stages:
            stages[-1][1].append((keyword, rest))
    assert stages, "no FROM instruction"
    return stages


def _stage_run_words(instructions):
    words = []
    for keyword, rest in instructions:
        if keyword == "RUN":
            words.extend(shlex.split(rest))
    return words


def _run_words():
    """Every shell word of every RUN instruction."""
    return _stage_run_words(_instructions())


def _normalise(word):
    """pip's name normalisation: ``seed_data``, ``Seed.Data`` and ``seed-data`` match."""
    return re.sub(r"[-_.]+", "-", word).lower()


def _pin(name):
    """The one exact ``name[extras]==version`` in any RUN, with no other mention.

    Matching words rather than ``pip install`` commands covers ``pip3``,
    ``python -m pip``, ``uv pip`` and a later ``pip install -U <name>``: any RUN
    word naming the package other than the single exact pin fails here.
    """
    pattern = re.compile(rf"^{re.escape(name)}(\[[^\]]*\])?==([\w-]+)$")
    words = [_normalise(w) for w in _run_words()]
    # The lookahead excludes `-` as well, so `strands-agents-tools` is not a
    # mention of `strands-agents`.
    mentions = [w for w in words if re.match(rf"^{re.escape(name)}(?![a-z0-9-])", w)]
    pins = [m for w in mentions if (m := pattern.match(w))]
    assert len(pins) == 1 and len(mentions) == 1, mentions
    return pins[0].group(1) or "", pins[0].group(2).replace("-", ".")


def _final(keyword):
    values = [rest for k, rest in _instructions() if k == keyword]
    assert values, f"no {keyword} instruction"
    return values[-1]


def test_seed_is_pinned_exactly_with_the_augment_extra():
    extras, _ = _pin("seed-data")
    assert "augment" in extras.strip("[]").split(",")


def test_readme_inventory_names_the_pinned_seed_release():
    _, version = _pin("seed-data")
    assert f"`seed-data` **{version}**" in README.read_text(encoding="utf-8")


def test_xhtml2pdf_is_pinned_to_a_release_with_the_access_policy():
    _, version = _pin("xhtml2pdf")
    assert _version(version) >= FIRST_XHTML2PDF_WITH_POLICY


# What SEED's document generator (seed_data/stages/document.py) imports when its
# module loads, read from the pinned seed-data wheel:
# `from strands_tools import file_write, shell, editor`. strands-agents-tools 0.9.0
# made all three modules raise ImportError on import, so an image that resolves
# 0.9.0 fails every generation job before it writes a document (#3235).
SEED_IMPORTED_TOOLS = {"strands-agents-tools": ("file_write", "editor", "shell")}
TOOLS_REMOVED_IN = {"strands-agents-tools": (0, 9, 0)}
# SEED 0.0.7 requires strands-agents-tools>=0.8.
SEED_TOOLS_FLOOR = {"strands-agents-tools": (0, 8)}
# Packages pinned beside seed-data so that a later release cannot change the image.
SEED_COMPANION_PACKAGES = ("strands-agents-tools", "strands-agents")


def _version(text):
    return tuple(int(p) for p in text.split("."))


@pytest.mark.parametrize("package", sorted(SEED_IMPORTED_TOOLS))
def test_every_package_seed_imports_tools_from_is_pinned_before_their_removal(package):
    """An unpinned tools package resolves the newest release, whatever it removed."""
    extras, version = _pin(package)
    assert not extras, extras
    assert SEED_TOOLS_FLOOR[package] <= _version(version) < TOOLS_REMOVED_IN[package]


@pytest.mark.parametrize("package", SEED_COMPANION_PACKAGES)
def test_packages_pinned_with_seed_are_pinned_exactly_and_named_in_the_readme(package):
    _, version = _pin(package)
    readme = README.read_text(encoding="utf-8")
    assert f"`{package}=={version}`" in readme, (package, version)


def test_readme_pin_paragraph_names_every_tool_seed_imports_from_the_package():
    """The paragraph explaining a pin names each tool the pin exists to keep."""
    paragraphs = README.read_text(encoding="utf-8").split("\n\n")
    for package, tools in SEED_IMPORTED_TOOLS.items():
        _, version = _pin(package)
        found = [p for p in paragraphs if f"`{package}=={version}`" in p]
        assert len(found) == 1, (package, version)
        for tool in tools:
            assert f"`{tool}`" in found[0], (package, tool)


def test_app_directory_is_not_handed_to_the_runtime_user():
    """A denylist of the usual ways to give the runtime user write access.

    It catches chown/chmod/setfacl, coreutils ``install`` as a command and
    ``COPY``/``ADD --chown``; it does not parse every shell construct (a
    ``mkdir -m 777`` or a heredoc ``RUN``, for example).
    """
    for keyword, rest in _instructions():
        if keyword == "RUN":
            # chown/chmod/setfacl anywhere, or coreutils `install` as a command
            # (`install -d -o appuser ...`); `pip install` and `apt-get install`
            # are arguments, not commands, so they do not match.
            assert not re.search(r"\b(chown|chmod|setfacl)\b", rest), rest
            assert not re.search(r"(^|&&|;|\|\|?)\s*install\s", rest), rest
        if keyword in ("COPY", "ADD"):
            assert "--chown" not in rest and "--chmod" not in rest, rest
    user = _final("USER")
    assert not re.match(r"^(0|root)\b", user), user


def test_runtime_starts_outside_app_in_the_users_home():
    """augraphy creates ``augraphy_cache`` in the working directory on each call."""
    user = _final("USER")
    assert _final("WORKDIR") == f"/home/{user}"
    assert not [rest for k, rest in _instructions() if k == "ENTRYPOINT"]
    assert json.loads(_final("CMD")) == ["python", "/app/handler.py"]


def test_script_directory_is_kept_off_the_import_path():
    envs = [rest for keyword, rest in _instructions() if keyword == "ENV"]
    values = [
        m.group(1) for e in envs for m in re.finditer(r"\bPYTHONSAFEPATH=(\S*)", e)
    ]
    assert values and values[-1] == "1", values


def test_runtime_entrypoint_imports_no_sibling_module():
    """PYTHONSAFEPATH=1 drops /app from sys.path, which only works while this holds."""
    siblings = {p.stem for p in RUNTIME_DIR.glob("*.py")}
    for path in RUNTIME_DIR.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name.split(".")[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0, (path.name, "relative import")
                names = [(node.module or "").split(".")[0]]
            else:
                continue
            assert not siblings.intersection(names), (path.name, names)


def test_runtime_requirements_do_not_restate_the_pinned_packages():
    """A second spec in requirements.txt would be installed after the pins."""
    req = (EXT / "agent-source" / "requirements.txt").read_text(encoding="utf-8")
    lines = [ln.split("#")[0].strip() for ln in req.splitlines()]
    for name in ("seed-data", "xhtml2pdf", *SEED_COMPANION_PACKAGES):
        hits = [
            ln for ln in lines if re.match(rf"^{name}(?![a-z0-9-])", _normalise(ln))
        ]
        assert not hits, hits


DESCRIPTOR = DOCKERFILE.parent / "image.json"
TEMPLATE = EXT / "template.yaml"


def test_the_image_is_built_by_the_dockerfile_recipe_from_this_directory():
    """The template's runtime names this directory, and the descriptor builds it."""
    text = TEMPLATE.read_text(encoding="utf-8")
    assert (
        "IdpImage: {source: feature-platform/idp-data-generator/agent-source, "
        "recipe: dockerfile}" in text
    )
    descriptor = json.loads(DESCRIPTOR.read_text(encoding="utf-8"))
    assert descriptor["dockerfile"] == DOCKERFILE.name
    assert descriptor["context"] == {"path": "."}


def test_every_copy_source_is_in_a_context_the_recipe_sends():
    """A COPY of a path the context does not hold fails the build at publish time."""
    contexts = json.loads(DESCRIPTOR.read_text(encoding="utf-8")).get("contexts", {})
    stage_names = {name for name, _ in _stages() if name}
    assert not stage_names & set(contexts), "a stage name shadows a named context"
    for keyword, rest in _instructions():
        if keyword != "COPY":
            continue
        words = shlex.split(rest)
        named = [w.split("=", 1)[1] for w in words if w.startswith("--from=")]
        sources = [w for w in words if not w.startswith("--")][:-1]
        if named and named[0] in stage_names:
            continue
        if named:
            assert named[0] in contexts, (rest, sorted(contexts))
            assert (ROOT / contexts[named[0]]).is_dir(), contexts[named[0]]
        else:
            for source in sources:
                matches = list(DOCKERFILE.parent.glob(source))
                assert matches, (rest, source)


def test_the_base_image_is_a_build_argument_the_descriptor_pins():
    """Nothing pulls a moving tag: FROM takes the argument the build sets by digest."""
    base = json.loads(DESCRIPTOR.read_text(encoding="utf-8"))["baseImage"]
    froms = [rest for keyword, rest in _instructions() if keyword == "FROM"]
    pinned = "${" + base["arg"] + "}"
    assert froms and all(
        re.fullmatch(rf"{re.escape(pinned)}( AS \w+)?", f) for f in froms
    )
    assert froms[-1] == pinned, froms
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", base["digest"]), base


# Debian packages of a compiler toolchain. The builder stage may install them to
# compile a wheel; the published stage must not, because they are not needed at
# run time and are GPL software the image would otherwise redistribute.
TOOLCHAIN_PACKAGES = re.compile(
    r"^(build-essential|gcc|g\+\+|cpp|binutils|make|clang|gfortran|libc6-dev)(-[\w.+]+)*$"
)
# The exact pins the image was last built and checked with. Moving one means
# building the image again, checking it as the README describes, and updating
# this table and the README together.
VERIFIED_RELEASES = {
    "seed-data": "0.0.7",
    "xhtml2pdf": "0.2.28",
    "strands-agents-tools": "0.8.12",
    "strands-agents": "1.71.0",
}


def test_the_published_stage_installs_no_compiler_toolchain():
    _name, final = _stages()[-1]
    words = [w.split("=")[0] for w in _stage_run_words(final)]
    found = [w for w in words if TOOLCHAIN_PACKAGES.match(w)]
    assert not found, found


def test_the_image_is_built_in_a_named_builder_stage_and_a_published_stage():
    """The multi-stage build is what keeps the toolchain out, so it stays one."""
    stages = _stages()
    assert len(stages) >= 2, "the image must be built in stages"
    for name, _body in stages[:-1]:
        assert name, "every stage but the published one is named"


def _stages_the_published_one_copies_from():
    """Stage names the published stage copies from, each copy checked to be /usr/local."""
    stage_names = {name for name, _ in _stages() if name}
    _name, final = _stages()[-1]
    copied = []
    for keyword, rest in final:
        if keyword != "COPY":
            continue
        words = shlex.split(rest)
        named = [w.split("=", 1)[1] for w in words if w.startswith("--from=")]
        if named and named[0] in stage_names:
            paths = [w for w in words if not w.startswith("--")]
            assert paths == ["/usr/local", "/usr/local"], rest
            copied.append(named[0])
    return copied


def test_the_published_stage_copies_only_installed_packages_from_a_stage():
    """Copying the builder's whole tree, or /usr, would bring the toolchain back."""
    copied = _stages_the_published_one_copies_from()
    assert copied, "the published stage copies nothing from the builder"


def test_the_pinned_packages_are_installed_in_the_stage_the_published_one_copies():
    stages = _stages()
    _name, final = stages[-1]
    assert not [w for w in _stage_run_words(final) if "==" in w], "pip in final stage"
    for package in VERIFIED_RELEASES:
        holders = [
            name
            for name, instructions in stages[:-1]
            if any(
                re.match(rf"^{re.escape(package)}(\[[^\]]*\])?==", _normalise(w))
                for w in _stage_run_words(instructions)
            )
        ]
        assert len(holders) == 1, (package, holders)
        assert holders[0] in _stages_the_published_one_copies_from(), holders


@pytest.mark.parametrize("package", sorted(VERIFIED_RELEASES))
def test_the_pins_have_not_moved(package):
    _, version = _pin(package)
    assert version == VERIFIED_RELEASES[package], (package, version)


# The font augraphy's Scribbles draws text with, copied unmodified from
# ofl/indieflower/ of github.com/google/fonts at commit
# 0b58fb370093f9a9f4ff785d94405710b79de67c (git blob 547ca580... and 5d36552c...).
FONT_FILES = {
    "IndieFlower-Regular.ttf": "ccc94b22b156e9c5dfe50fd051f01b097600b252c24473e624bb43a143140a94",
    "OFL.txt": "d9cdb075679d15a99bab2a8541b9c4fdc71347502111fbe9affd1d462219d96b",
}


def test_the_scribbles_font_and_its_licence_are_the_pinned_upstream_files():
    import hashlib

    fonts = EXT / "agent-source" / "fonts"
    assert sorted(p.name for p in fonts.iterdir()) == sorted(FONT_FILES)
    for name, sha256 in FONT_FILES.items():
        assert hashlib.sha256((fonts / name).read_bytes()).hexdigest() == sha256
    assert "SIL Open Font License, Version 1.1" in (fonts / "OFL.txt").read_text()


def test_the_font_is_where_scribbles_looks_and_the_adapter_is_pointed_at_it():
    """Scribbles globs ``fonts/*.ttf`` under the working directory, so the font is
    under the runtime user's WORKDIR (root-owned and readable, like /app), and
    IDP_SYNTHESIS_FONT_DIR names the same directory for the adapter's guard; the
    licence is beside the image's other notices, and image.json refuses a build
    that lacks either."""
    steps = _instructions()
    copies = [rest for keyword, rest in steps if keyword == "COPY" and "fonts/" in rest]
    assert (
        "fonts/IndieFlower-Regular.ttf /home/appuser/fonts/IndieFlower-Regular.ttf"
        in copies
    )
    assert "fonts/OFL.txt /usr/share/doc/idp/indie-flower/OFL.txt" in copies
    assert ("ENV", "IDP_SYNTHESIS_FONT_DIR=/home/appuser/fonts") in steps
    assert _final("WORKDIR") == "/home/appuser"
    required = json.loads((EXT / "agent-source" / "image.json").read_text())[
        "requiredFiles"
    ]
    assert "/home/appuser/fonts/IndieFlower-Regular.ttf" in required
    assert "/usr/share/doc/idp/indie-flower/OFL.txt" in required


def test_svglib_is_pinned_to_the_version_whose_source_is_published():
    """svglib is LGPL-3.0 and its source is published at the exact version the image
    holds, so the Dockerfile pins it to the version third-party-sources.json lists."""
    pins = [
        rest
        for keyword, rest in _instructions()
        if keyword == "RUN" and "pip install" in rest
    ]
    spec = json.loads((ROOT / "third-party-sources.json").read_text())
    listed = [p["version"] for p in spec["packages"] if p["name"] == "svglib"]
    assert listed and any(f'"svglib=={listed[0]}"' in s for s in pins)
