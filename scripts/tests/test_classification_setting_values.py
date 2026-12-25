# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""No tracked file may name a `classification.granularity` or `.strategy` value
the model rejects.

⚠️ **`granularity` is the one classification setting that raises rather than
falling back.** `validate_granularity` refuses an unrecognised value by design —
silently treating a typo as `page` is how a configuration asking for packet
behaviour runs page behaviour for a month — and `ClassificationService.__init__`
constructs `IDPConfig` from whatever dict it is handed, so a bad value is a
`ValidationError` on the first cell of a notebook rather than a warning in a log.

The migration converts a *legacy* config correctly (`classificationMethod:
textbasedHolisticClassification` → `granularity: packet`). The one edit that
defeats it is **renaming the key and keeping the old value**: `_has_legacy_markers`
does not fire, the long legacy string goes straight to the validator, and the
notebook stops loading. That is the shape this gate exists to catch, and it is a
plausible one every time these settings are swept — a key rename is mechanical and
the values are not.

⚠️ **Nothing else in the tree can see it.** `**/*.ipynb` is a scope exclusion for
both ruff and basedpyright (`CLAUDE.md`), and no suite loads a notebook's config
dict — so for notebooks this is the only gate, which is why the subject is derived
from `git ls-files` rather than from a path list.

The subject is **notebooks and YAML/JSON configuration**, and that is an inclusion
rather than an exemption: a `.py` or `.ts` file naming one of these settings is
already read by ruff, basedpyright and the suites, and a *test* naming a rejected
value is doing its job — `test_packet_granularity.py` passes `granularity:
holistic` precisely to assert the refusal. Scanning those would mean carving the
deliberate cases back out one line at a time, which is the shape of exemption this
repository treats as a defect in its own right.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml
from yaml.nodes import MappingNode, ScalarNode

REPO = Path(__file__).resolve().parents[2]

VALID_GRANULARITY = {"page", "packet"}
VALID_STRATEGY = {"combined", "split_then_classify"}

# `"granularity": "x"` (JSON and a notebook's `\"`-escaped source) and
# `granularity: x` (YAML). An empty value is legitimate: the validator accepts it
# and resolves it to `page`.
#
# ⚠️ The value must be **quoted, or a bare scalar running to end of line**. A
# looser rule that accepted any identifier after the colon read the prose
# "granularity: one call per page" in this repo's own default config as a setting
# of `one`; a gate whose findings are mostly sentences is one a reader learns to
# wave through.
_SETTING = re.compile(
    r"""\\?["']?\b(granularity|strategy)\b\\?["']?    # the key, possibly \"-escaped
        \s*:\s*                                       # YAML / JSON colon
        (?:
            \\?["']([^"'\\]*)\\?["']                  # a quoted value
          | ([A-Za-z_]\w*)\s*(?:\#|$)                 # or a bare YAML scalar
        )
    """,
    re.VERBOSE,
)

_VALID = {"granularity": VALID_GRANULARITY, "strategy": VALID_STRATEGY}


def _is_flat_classification_config(path: Path) -> bool:
    """Whether ``path`` is a pre-0.9 flat configuration the migration converts.

    Such a file is read through ``v08_to_v09``, which maps the v0.8 spellings of
    ``strategy`` (``EARLIER_STRATEGY_VALUES``) to the v0.9 values, so a v0.8 spelling
    in it is the format's own spelling rather than a stale one. A nested file is
    written in the current layout, so the same spelling there is still a finding:
    the reader would convert it, but a file in this tree that needs converting is
    one nobody updated.
    """
    from idp_common.config.migrations.v08_to_v09 import _has_flat_keys

    if path.suffix not in {".yaml", ".yml", ".json"}:
        return False
    try:
        doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - unparseable means "not a config"
        return False
    return isinstance(doc, dict) and _has_flat_keys(doc)


# GitLab uses the bare key `strategy` for how a trigger reports child status.
# Resolve the exact YAML key so other uses of `strategy: mirror` remain checked.
GITLAB_TRIGGER_STRATEGY_EXEMPTION = (
    ".gitlab-ci.yml",
    ("govcloud_validation", "trigger", "strategy"),
    "mirror",
)


def _gitlab_trigger_strategy_line(text: str) -> int | None:
    _, keys, expected = GITLAB_TRIGGER_STRATEGY_EXEMPTION
    try:
        node = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        return None
    line = None
    for key in keys:
        if not isinstance(node, MappingNode):
            return None
        pair = next(
            (
                (k, v)
                for k, v in node.value
                if isinstance(k, ScalarNode) and k.value == key
            ),
            None,
        )
        if pair is None:
            return None
        key_node, node = pair
        line = key_node.start_mark.line + 1
    return line if isinstance(node, ScalarNode) and node.value == expected else None


def _tracked_text_files() -> list[Path]:
    out = subprocess.run(
        ["git", "ls-files", "-z"],
        cwd=REPO,
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    keep = {".ipynb", ".yaml", ".yml", ".json"}
    return [
        REPO / name for name in out.split("\0") if name and Path(name).suffix in keep
    ]


def _findings(
    paths: list[Path] | None = None, root: Path = REPO
) -> list[tuple[str, int, str, str]]:
    from idp_common.config.migrations.v08_to_v09 import EARLIER_STRATEGY_VALUES

    bad: list[tuple[str, int, str, str]] = []
    for path in _tracked_text_files() if paths is None else paths:
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if "granularity" not in text and "strategy" not in text:
            continue
        relative = path.relative_to(root).as_posix()
        gitlab_path, _, gitlab_strategy = GITLAB_TRIGGER_STRATEGY_EXEMPTION
        gitlab_line = (
            _gitlab_trigger_strategy_line(text) if relative == gitlab_path else None
        )
        flat: bool | None = None
        for lineno, line in enumerate(text.splitlines(), start=1):
            for key, quoted, bare in _SETTING.findall(line):
                value = quoted or bare
                if value == "" or value in _VALID[key]:
                    continue
                if (
                    lineno == gitlab_line
                    and key == "strategy"
                    and value == gitlab_strategy
                ):
                    continue
                if key == "strategy" and value in EARLIER_STRATEGY_VALUES:
                    if flat is None:
                        flat = _is_flat_classification_config(path)
                    if flat:
                        continue
                bad.append((relative, lineno, key, value))
    return bad


@pytest.mark.unit
def test_no_tracked_file_names_a_rejected_classification_value():
    bad = _findings()
    assert not bad, "values the config model rejects:\n" + "\n".join(
        f"  {p}:{n} — {k} = {v!r}" for p, n, k, v in bad
    )


@pytest.mark.unit
def test_gitlab_trigger_strategy_does_not_hide_a_classification_value(tmp_path):
    path = tmp_path / ".gitlab-ci.yml"
    path.write_text(
        "govcloud_validation:\n"
        "  trigger:\n"
        "    strategy: mirror\n"
        "  classification:\n"
        "    strategy: mirror\n",
        encoding="utf-8",
    )
    assert _findings([path], root=tmp_path) == [
        (".gitlab-ci.yml", 5, "strategy", "mirror")
    ]


@pytest.mark.unit
def test_gitlab_trigger_strategy_exemption_matches_the_repository():
    path, _, value = GITLAB_TRIGGER_STRATEGY_EXEMPTION
    text = (REPO / path).read_text(encoding="utf-8")
    line = _gitlab_trigger_strategy_line(text)
    assert line is not None, "GitLab trigger strategy exemption matched nothing"
    assert _SETTING.findall(text.splitlines()[line - 1]) == [("strategy", "", value)]


@pytest.mark.unit
def test_the_scan_would_catch_the_defect_it_was_written_for():
    """A non-vacuity check on the pattern rather than on the tree: the tree is
    clean by construction once the gate passes, so what has to be pinned is that
    the regex actually fires on the shape that got through — the renamed key with
    the legacy value, in a notebook's JSON-escaped source line."""
    notebook_line = (
        '    "        \\"granularity\\": \\"multimodalPageLevelClassification\\",\\n",'
    )
    found = _SETTING.findall(notebook_line)
    assert found == [("granularity", "multimodalPageLevelClassification", "")]
    assert found[0][1] not in VALID_GRANULARITY

    for spelling in (
        "granularity: textbasedHolisticClassification",
        '"granularity": "textbasedHolisticClassification"',
        '    "    \\"granularity\\": \\"textbasedHolisticClassification\\",\\n",',
    ):
        hits = _SETTING.findall(spelling)
        assert hits, spelling
        assert all((q or b) not in VALID_GRANULARITY for _, q, b in hits), spelling

    # It does not fire on a correct value, on the empty value the validator
    # accepts, or on prose that happens to put a word after the key.
    for ok in (
        "granularity: page",
        '"granularity": "packet"',
        'granularity: ""',
        "# granularity: one call per page, or one per packet",
    ):
        assert all(
            (q or b) in VALID_GRANULARITY or (q or b) == ""
            for _, q, b in _SETTING.findall(ok)
        ), ok


@pytest.mark.unit
def test_a_v08_strategy_spelling_is_accepted_only_in_a_flat_file(tmp_path):
    """The v0.8 spelling is accepted where the migration reads it, and nowhere
    else: the same line in a nested file is a stale spelling."""
    flat = tmp_path / "flat.yaml"
    flat.write_text("classification:\n  model: m\n  strategy: single_pass\n")
    nested = tmp_path / "nested.yaml"
    nested.write_text("classification:\n  combined: {}\n  strategy: single_pass\n")
    found = _findings([flat, nested], root=tmp_path)
    assert found == [("nested.yaml", 3, "strategy", "single_pass")]


@pytest.mark.unit
def test_every_notebook_is_still_valid_json():
    """A notebook is a JSON document, and the sweeps that touch these settings are
    text edits (`sed`, a scripted replace). A truncated or unbalanced notebook is
    unopenable, and no other gate in this repository reads these files, so a
    broken one would be found by a user rather than by CI."""
    broken = []
    for path in _tracked_text_files():
        if path.suffix != ".ipynb":
            continue
        try:
            json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            broken.append(f"  {path.relative_to(REPO)} — {exc}")
    assert not broken, "notebooks that no longer parse as JSON:\n" + "\n".join(broken)
