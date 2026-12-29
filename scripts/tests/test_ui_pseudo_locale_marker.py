# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The pseudo-locale build marker reaches a deployed UI build and never reaches git.

`src/ui/.pseudo-locale` is an empty file. When it exists, the UI build compiles the
`en-XA` pseudo-locale (accented, bracket-padded English with every placeholder intact)
into the UI and lists it in the language switcher, so a test stack shows which text
bypasses the message catalog and which layouts clip (decision D21 of #1770). The
deployed UI is built once by the publisher, in `src/ui` itself, and the bundle it
produces is what every stack deployed from that publish serves; the marker is the one
way to flag such a build without a template change:

    touch src/ui/.pseudo-locale && idp-cli deploy --stack-name <name> --region <region> --from-code . --wait
    rm src/ui/.pseudo-locale

That only works while three facts about the tree hold, and each is pinned here against
the code that owns it rather than restated:

1. git never tracks the marker and ignores it (`src/ui/.gitignore`), so it cannot be
   committed by accident and turn a production build into a pseudo-locale build;
2. the publisher says the marker is present when it builds or reuses the bundle, so a
   forgotten one is announced;
3. the source checksum the bundle is cached under (`webui_bundle.source_checksum`)
   changes when the marker appears, so a flagged publish builds a new bundle (a new
   `BundleKey`, which updates the stack's `WebUIDeployment`) instead of reusing the
   unflagged one, while installed dependencies, build output and logs do not move it.

The tests run the real publisher and checksum against a synthetic `src/ui` under a
temporary directory, with npm replaced by a stub, so nothing here touches the network
or the real tree.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import gate_premises
import pytest

from idp_sdk._core import webui_bundle
from idp_sdk._core.publish import IDPPublisher

pytestmark = pytest.mark.unit

REPO_ROOT = gate_premises.REPO_ROOT

#: The marker, repo-relative, as the author's command creates it.
MARKER = "src/ui/.pseudo-locale"

#: The ignore file that must own the rule: the UI's own, beside `/build` and `.env*`.
UI_GITIGNORE = "src/ui/.gitignore"


def _stub_build(command, cwd, env):
    """The npm stub: the build step writes a minimal build directory, and the empty
    module graph src/ui/scripts/vite-plugin-module-graph.mjs writes when the bundle
    stage asks for one (IDP_UI_MODULE_GRAPH), and the THIRD-PARTY-LICENSES.txt
    src/ui/scripts/third-party-notices.mjs writes."""
    if command[-1] == "build:checked":
        build = Path(cwd) / "build"
        build.mkdir(exist_ok=True)
        (build / "index.html").write_text("<html></html>\n", encoding="utf-8")
        (build / "THIRD-PARTY-LICENSES.txt").write_text(
            "The GenAI IDP Accelerator web UI includes the following third-party "
            "software/licensing:\n",
            encoding="utf-8",
        )
        graph = env.get("IDP_UI_MODULE_GRAPH")
        if graph:
            Path(graph).write_text(
                '{"schemaVersion": 1, "modules": {}, "assets": []}\n', encoding="utf-8"
            )
    return 0


def _publisher(monkeypatch: pytest.MonkeyPatch) -> IDPPublisher:
    publisher = IDPPublisher()
    monkeypatch.setattr(publisher, "_run_ui_step", _stub_build)
    return publisher


def _synthetic_ui(root: Path) -> Path:
    """A `src/ui` with one file of each kind the publisher treats differently."""
    ui = root / "src" / "ui"
    (ui / "src" / "i18n").mkdir(parents=True)
    (ui / "package.json").write_text("{}\n", encoding="utf-8")
    (ui / "src" / "i18n" / "en.json").write_text("{}\n", encoding="utf-8")
    (ui / "node_modules").mkdir()
    (ui / "node_modules" / "dependency.js").write_text(
        "module.exports = 1;\n", encoding="utf-8"
    )
    (ui / "build").mkdir()
    (ui / "build" / "index.html").write_text("<html></html>\n", encoding="utf-8")
    (ui / ".aws-sam").mkdir()
    (ui / ".aws-sam" / "stale.zip").write_bytes(b"")
    (ui / ".env").write_text("VITE_X=1\n", encoding="utf-8")
    (ui / ".env.production").write_text("VITE_X=1\n", encoding="utf-8")
    return ui


def test_marker_is_not_tracked():
    assert not gate_premises.is_tracked(MARKER), (
        f"git tracks {MARKER}: every build of this tree would be a pseudo-locale build. "
        "Remove it with `git rm --cached` and keep it ignored."
    )


def test_marker_is_ignored_by_the_ui_gitignore():
    probed = subprocess.run(
        ["git", "-C", str(REPO_ROOT), "check-ignore", "-v", "--no-index", MARKER],
        capture_output=True,
        text=True,
    )
    assert probed.returncode == 0, (
        f"no ignore rule covers {MARKER}; add `.pseudo-locale` to {UI_GITIGNORE} so the marker "
        "can never be committed by accident"
    )
    rule = probed.stdout.split("\t", 1)[0]
    assert rule.startswith(f"{UI_GITIGNORE}:"), (
        f"{MARKER} is ignored by {rule!r}, not by a rule in {UI_GITIGNORE}; the UI's own ignore "
        "file owns it so the rule travels with the UI"
    )
    assert rule.endswith(":.pseudo-locale"), rule


def test_the_publisher_announces_the_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    ui = _synthetic_ui(tmp_path)
    (ui / ".pseudo-locale").touch()
    monkeypatch.chdir(tmp_path)

    _publisher(monkeypatch).build_ui_bundle()
    assert "src/ui/.pseudo-locale is present" in capsys.readouterr().out, (
        "the publisher must say the marker is riding along: the recipe's `rm` is the only "
        "thing keeping en-XA out of the next stack deployed from this checkout"
    )


def test_marker_changes_the_ui_source_checksum_so_the_bundle_is_rebuilt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    ui = _synthetic_ui(tmp_path)
    unflagged = webui_bundle.source_checksum(ui)
    assert unflagged == webui_bundle.source_checksum(ui), (
        "the UI source checksum is not stable across two reads"
    )

    # Installed dependencies, build output and logs must not change it; the marker must.
    for artifact in (
        "node_modules/other.js",
        "build/assets/x.js",
        "npm-debug.log",
        ".aws-sam/more.zip",
    ):
        (ui / artifact).parent.mkdir(parents=True, exist_ok=True)
        (ui / artifact).write_text("noise\n", encoding="utf-8")
        assert webui_bundle.source_checksum(ui) == unflagged, (
            f"{artifact} now changes the UI source checksum"
        )

    (ui / ".pseudo-locale").touch()
    flagged = webui_bundle.source_checksum(ui)
    assert flagged != unflagged, (
        "an empty .pseudo-locale does not change the UI source checksum, so the publisher "
        "would reuse the unflagged bundle for a flagged deploy"
    )

    # The cache slot is keyed on it, so the flagged publish runs the build again.
    monkeypatch.chdir(tmp_path)
    calls = []

    def runner(command, cwd, env):
        calls.append(command[-1])
        return _stub_build(command, cwd, env)

    cache = tmp_path / ".aws-sam" / "webui-bundle"
    (ui / ".pseudo-locale").unlink()
    webui_bundle.build_bundle(ui, cache, unflagged, lint=False, env={}, runner=runner)
    (ui / ".pseudo-locale").touch()
    _, built = webui_bundle.build_bundle(
        ui, cache, webui_bundle.source_checksum(ui), lint=False, env={}, runner=runner
    )
    assert built and calls.count("build:checked") == 2
