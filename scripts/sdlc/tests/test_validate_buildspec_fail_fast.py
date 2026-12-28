"""The buildspec gate refuses a loop that cannot report its own failure (#1310).

Two claims are pinned here, and they are worth keeping apart. (The shipped
image loops this file also ran against a stubbed `docker` were in the unified
pattern's buildspecs, which are gone: those images are built at publish time.)

1. **The gate's rule works.** A loop without errexit is an error; every spelling
   of errexit clears it; `set +e` before the loop re-opens it; a loop fed by a
   pipe or wrapped in a subshell is still a loop; a heredoc body is not shell.

2. **The gate is reached.** `make validate-buildspec` must hand it every
   buildspec in the tree, not the one the old `patterns/*/buildspec.yml` glob
   matched. Of the three files that glob skipped, two carried the #1310 defect;
   the glob did read the file the issue was filed against, so the discovery gap
   is a forward-looking fix rather than the diagnosis for #1310.
"""

import importlib.util
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[3]
VALIDATOR = REPO_ROOT / "scripts" / "sdlc" / "validate_buildspec.py"

# ⚠️ The universe is derived by CONTENT, not by the Makefile's filename regex.
# Restating that regex here made `test_every_tracked_buildspec_is_handed_to_the_gate`
# compare the rule against itself, so it stayed green on exactly the gap it
# exists to catch -- a `ui-buildspec.yml` satisfies neither side and would be
# reported by neither. A top-level `version: 0.1|0.2` plus `phases:` is the pair
# `validate_buildspec.py` itself requires, so it is the honest definition of
# "a buildspec", and it is what `cfn-lint`'s content discovery does for templates.
BUILDSPEC_NAME = re.compile(r"(?:^|/)buildspec[^/]*\.ya?ml$")


def _looks_like_a_buildspec(path: Path) -> bool:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    if not re.search(r"^version:\s*0\.[12]\s*$", text, re.MULTILINE):
        return False
    if not re.search(r"^phases:\s*$", text, re.MULTILINE):
        return False
    # A CloudFormation template can embed a buildspec as a string property; this
    # validator is given files, so only a file that IS one counts.
    return "AWSTemplateFormatVersion" not in text


def _run(tmp_path: Path, buildspec: dict) -> subprocess.CompletedProcess:
    path = tmp_path / "buildspec.yml"
    path.write_text(yaml.safe_dump(buildspec, default_flow_style=False))
    return subprocess.run(
        [sys.executable, str(VALIDATOR), str(path)],
        capture_output=True,
        text=True,
    )


def _spec(command: str) -> dict:
    return {"version": 0.2, "phases": {"build": {"commands": [command]}}}


LOOP_BODY = "  docker buildx build --push -t $REPO:$f .\ndone\n"


def test_a_loop_without_errexit_is_an_error(tmp_path: Path):
    result = _run(tmp_path, _spec("for f in a b c; do\n" + LOOP_BODY))
    assert result.returncode == 1, result.stdout
    assert "does not enable errexit" in result.stdout
    assert "#1310" in result.stdout


def test_errexit_before_the_loop_clears_it(tmp_path: Path):
    result = _run(tmp_path, _spec("set -e\nfor f in a b c; do\n" + LOOP_BODY))
    assert result.returncode == 0, result.stdout
    assert "errexit" not in result.stdout.replace(str(tmp_path), "")


@pytest.mark.parametrize("setline", ["set -eu", "set -euo pipefail", "set -o errexit"])
def test_the_other_spellings_of_errexit_count(tmp_path: Path, setline: str):
    result = _run(tmp_path, _spec(f"{setline}\nfor f in a b; do\n" + LOOP_BODY))
    assert result.returncode == 0, result.stdout


def test_pipefail_alone_is_not_errexit(tmp_path: Path):
    """`-o pipefail` changes how a *pipeline's* status is computed and does not
    make the shell exit on one, so it must not satisfy this check."""
    result = _run(tmp_path, _spec("set -o pipefail\nfor f in a b; do\n" + LOOP_BODY))
    assert result.returncode == 1, result.stdout
    assert "does not enable errexit" in result.stdout


def test_errexit_after_the_loop_does_not_count(tmp_path: Path):
    """Ordering is the whole point: a `set -e` the loop has already run past
    protects nothing, and a check that only asked whether the string appears
    anywhere in the block would pass this."""
    result = _run(tmp_path, _spec("for f in a b; do\n" + LOOP_BODY + "set -e\n"))
    assert result.returncode == 1, result.stdout


def test_a_single_line_loop_is_left_alone(tmp_path: Path):
    """CodeBuild judges a single-line command on its own exit status, so a
    one-line loop aborts the phase without errexit and needs no flag."""
    result = _run(tmp_path, _spec("for f in a b; do echo $f; done"))
    assert result.returncode == 0, result.stdout


def test_the_word_for_in_prose_is_not_a_loop(tmp_path: Path):
    """The pattern anchors on statement position. An echo that merely contains
    the word would otherwise demand errexit of every buildspec in the tree."""
    result = _run(
        tmp_path,
        _spec('echo "building images for every function"\necho "second line"\n'),
    )
    assert result.returncode == 0, result.stdout


# --- the rule's reach: shapes a naive anchor set would miss or over-flag -------
#
# Driven through the validator's own checker rather than the CLI, so a case can be
# stated in one line. `(name, command, expect_error)`.
RULE_CASES = [
    # A `while` fed by a PIPE is the most natural way to write this loop and
    # carries the identical defect, so it has to be a match.
    ("pipe-fed while", "cat l | while read f; do\n  docker build .\ndone\n", True),
    ("subshell loop", "( for f in a b; do\n  docker build .\ndone )\n", True),
    ("brace-group loop", "{ for f in a b; do\n  docker build .\ndone ; }\n", True),
    ("after a background job", "x & for f in a; do\n  docker build .\ndone\n", True),
    # errexit genuinely IS enabled here; rejecting it would tell a contributor to
    # add a `set -e` they already have.
    ("set -o pipefail -e", "set -o pipefail -e\nfor f in a; do\n b\ndone\n", False),
    ("set -ex", "set -ex\nfor f in a; do\n b\ndone\n", False),
    ("set -o errexit", "set -o errexit\nfor f in a; do\n b\ndone\n", False),
    # `-o pipefail` changes how a PIPELINE's status is computed; it does not make
    # the shell exit on one.
    ("pipefail alone", "set -o pipefail\nfor f in a; do\n b\ndone\n", True),
    # The realistic way this protection gets removed later.
    ("set -e then set +e", "set -e\nq\nset +e\nfor f in a; do\n b\ndone\n", True),
    (
        "set -e then +o errexit",
        "set -e\nset +o errexit\nfor f in a; do\n b\ndone\n",
        True,
    ),
    ("set +e then set -e", "set +e\nq\nset -e\nfor f in a; do\n b\ndone\n", False),
    # A heredoc body is data, and often another language. `set -e` is not a
    # remedy for an embedded Python loop, so demanding it would be unanswerable.
    ("heredoc python loop", "python3 - <<'EOF'\nfor i in r(3):\n  p(i)\nEOF\n", False),
    (
        "heredoc cannot supply errexit",
        "cat <<'EOF'\nset -e\nEOF\nfor f in a; do\n b\ndone\n",
        True,
    ),
    ("indented heredoc", "cat <<-EOF\n\tfor x in y; do\n\tdone\n\tEOF\n", False),
    ("comment is not a statement", "# for each function\necho hi\necho there\n", False),
    ("elif is not a loop", "if x; then\n  :\nelif y; then\n  :\nfi\n", False),
    # ⚠️ A FALSE heredoc match blanks every line after it, which switches the
    # check off for the rest of the command -- the most expensive direction for a
    # false positive here. Arithmetic shift is the realistic case: `sleep
    # $((1 << attempt))` is the natural next edit to buildspec.yml's retry ladder,
    # and it sits above the image loop.
    (
        "arithmetic shift is not a heredoc",
        "n=$((1 << N))\nfor f in a; do\n b\ndone\n",
        True,
    ),
    ("a herestring has no body", "cat <<<WORD\nfor f in a; do\n b\ndone\n", True),
    (
        "an unterminated heredoc restores its lines",
        "cat <<EOF\nhello\nfor f in a; do\n b\ndone\n",
        True,
    ),
    # ⚠️ The SILENT direction, and the reason errexit is read as `set`'s option
    # words rather than by a regex over the line: a pattern that skips arbitrary
    # text to reach a `-e`-shaped token takes both of these for `set -e`, so an
    # unguarded loop after either passed the gate clean.
    (
        "a quoted -e is not an option",
        'set -x; echo "-e"\nfor f in a; do\n b\ndone\n',
        True,
    ),
    (
        "grep -e is not set -e",
        "set -x && grep -e foo bar\nfor f in a; do\n b\ndone\n",
        True,
    ),
    # The mirror-image LOUD direction: a `set -e` that is not the first word on
    # its line was invisible, so the gate demanded one that was already there.
    (
        "set -e after a cd on one line",
        "cd /tmp && set -e\nfor f in a; do\n b\ndone\n",
        False,
    ),
    (
        "a commented-out set -e does not count",
        "# set -e\nfor f in a; do\n b\ndone\n",
        True,
    ),
    # A `-e` that only appears in a trailing comment never executed.
    (
        "errexit in a trailing comment",
        "set -x  # remember -e someday\nfor f in a; do\n b\ndone\n",
        True,
    ),
    # The regression this PR's own fix created: the retry helper's `until` loop
    # sits ABOVE the image loop, so a check that stopped at the first match
    # stopped reading before the loop it exists to protect.
    (
        "a second loop is judged too",
        "set -e\nuntil q; do\n r\ndone\nset +e\nfor f in a; do\n b\ndone\n",
        True,
    ),
    (
        "two guarded loops are both fine",
        "set -e\nuntil q; do\n r\ndone\nfor f in a; do\n b\ndone\n",
        False,
    ),
]


def _load_validator():
    spec = importlib.util.spec_from_file_location("validate_buildspec", VALIDATOR)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.BuildspecValidator


@pytest.mark.parametrize(
    ("name", "command", "expect_error"),
    [pytest.param(*c, id=c[0].replace(" ", "-")) for c in RULE_CASES],
)
def test_the_rule_reaches_these_shapes(name: str, command: str, expect_error: bool):
    cls = _load_validator()
    validator = cls("<probe>")
    validator._check_one_command("build", 1, cls._strip_heredocs(command))
    assert bool(validator.errors) is expect_error, f"{name}: errors={validator.errors}"


def test_a_loop_in_a_finally_block_is_checked_too(tmp_path: Path):
    """`finally` is a sibling command list CodeBuild also executes, and
    `PHASE_FIELDS` already knows it exists, so reading only `commands` would
    leave a real command list unchecked."""
    path = tmp_path / "buildspec.yml"
    path.write_text(
        yaml.safe_dump(
            {
                "version": 0.2,
                "phases": {
                    "build": {
                        "commands": ["echo hi"],
                        "finally": ["for f in a b; do\n" + LOOP_BODY],
                    }
                },
            }
        )
    )
    result = subprocess.run(
        [sys.executable, str(VALIDATOR), str(path)], capture_output=True, text=True
    )
    assert result.returncode == 1, result.stdout
    assert "build.finally" in result.stdout


def _tracked_yaml() -> list[str]:
    out = subprocess.run(
        ["git", "ls-files"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    return [p for p in out if p.endswith((".yml", ".yaml"))]


def _discovered_buildspecs() -> list[str]:
    """Every tracked file that IS a buildspec, by content."""
    return sorted(p for p in _tracked_yaml() if _looks_like_a_buildspec(REPO_ROOT / p))


def _detector_still_works(tmp: Path) -> bool:
    spec = tmp / "buildspec.yml"
    spec.write_text("version: 0.2\nphases:\n  build:\n    commands: [echo]\n")
    template = tmp / "template.yaml"
    template.write_text(
        "AWSTemplateFormatVersion: '2010-09-09'\nversion: 0.2\nphases:\n"
    )
    return _looks_like_a_buildspec(spec) and not _looks_like_a_buildspec(template)


def test_every_tracked_buildspec_is_handed_to_the_gate(tmp_path):
    """Universe closure: the gate must reach every buildspec in the tree.

    The universe is derived by content, so this is a real closure check rather
    than the Makefile's filename regex compared with a copy of itself.
    `patterns/*/buildspec.yml` matched one of four.
    """
    discovered = _discovered_buildspecs()
    # The tree may track no buildspec (every build moved to publish time). The
    # content detector is what makes an empty answer trustworthy, so it must still
    # recognise a buildspec and refuse a template that merely embeds one.
    assert _detector_still_works(tmp_path), "the buildspec detector recognises nothing"

    makefile = (REPO_ROOT / "Makefile").read_text()
    assert "BUILDSPEC_FILES = $(shell git ls-files" in makefile, (
        "validate-buildspec no longer derives its file set from git ls-files; a "
        "hardcoded glob is how three of four buildspecs went unread (#1310)"
    )

    result = subprocess.run(
        ["make", "validate-buildspec"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    if not discovered:
        assert "nothing to validate" in result.stdout, result.stdout
    for path in discovered:
        assert path in result.stdout, (
            f"{path} is a tracked buildspec that `make validate-buildspec` did not read"
        )

    # The two definitions agree today. If they ever diverge, the content one is
    # the universe and the Makefile's regex is what has to widen -- so this fails
    # naming the file rather than passing because both sides changed together.
    by_name = sorted(p for p in _tracked_yaml() if BUILDSPEC_NAME.search(p))
    assert by_name == discovered, (
        "filename discovery and content discovery disagree; the Makefile's "
        f"`buildspec*` regex sees {by_name} but the tree contains {discovered}"
    )


def test_every_tracked_buildspec_actually_passes_the_new_check():
    """Non-vacuity in the other direction: the check is only worth having if the
    tree currently satisfies it, so a regression in any buildspec fails here with
    the file named rather than inside a make target's output."""
    failures = []
    for path in _discovered_buildspecs():
        result = subprocess.run(
            [sys.executable, str(VALIDATOR), path],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            failures.append(f"{path}:\n{result.stdout}")
    assert not failures, "\n".join(failures)


# A retry helper's `until` loop above the image `for` loop, with errexit switched
# off between them: the shape the #1310 fix produced in the (since removed)
# unified buildspecs, kept as a fixture because it is what proves the gate reads
# every loop rather than stopping at the first one it meets.
RETRY_THEN_IMAGE_LOOP = """set -e
build_with_retry() {
  until docker buildx build "$@"; do
    sleep 1
  done
}
set +e
for func_var in A B; do
  build_with_retry "$func_var"
done
"""


def test_the_gate_reads_a_loop_below_a_retry_helpers_loop():
    cls = _load_validator()
    found = [m.group(1) for m in cls._LOOP.finditer(RETRY_THEN_IMAGE_LOOP)]
    assert found == ["until", "for"], found

    validator = cls("<probe>")
    validator._check_one_command("build", 1, RETRY_THEN_IMAGE_LOOP)
    assert len(validator.errors) == 1, validator.errors
    assert "re-disables errexit with 'set +e'" in validator.errors[0]
    assert "a 'for' loop" in validator.errors[0]

    clean = RETRY_THEN_IMAGE_LOOP.replace("set +e\n", "")
    validator = cls("<probe>")
    validator._check_one_command("build", 1, clean)
    assert validator.errors == []


@pytest.mark.parametrize("path", _discovered_buildspecs())
def test_every_tracked_buildspec_validates_in_process(path: str):
    """The same verdict as `make validate-buildspec`, read in this process."""
    cls = _load_validator()
    validator = cls(str(REPO_ROOT / path))
    assert validator.validate(), validator.errors


# --- the validator's structural checks, and its multi-file summary ------------


def _validate_text(tmp_path: Path, text: str):
    path = tmp_path / "buildspec.yml"
    path.write_text(text)
    validator = _load_validator()(str(path))
    return validator.validate(), validator


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("phases:\n  build:\n    commands: [echo]\n", "Missing required 'version'"),
        ("version: 9\nphases:\n  build:\n    commands: [echo]\n", "Invalid version"),
        ("version: 0.2\n", "Missing required 'phases'"),
        ("version: 0.2\nphases: [build]\n", "'phases' must be a dictionary"),
        (
            "version: 0.2\nphases:\n  build: echo\n",
            "Phase 'build' must be a dictionary",
        ),
        (
            "version: 0.2\nphases:\n  build:\n    commands: echo\n",
            "'commands' must be a list",
        ),
        (
            "version: 0.2\nphases:\n  build:\n    commands: [{a: 1}]\n",
            "must be a string",
        ),
        (
            "version: 0.2\nphases:\n  build:\n    commands: [echo]\nenv: [a]\n",
            "'env' must be a dictionary",
        ),
        (
            "version: 0.2\nphases:\n  build:\n    commands: [echo]\nartifacts: [a]\n",
            "'artifacts' must be a dictionary",
        ),
        ("version: 0.2\nphases: {build: {commands: [echo]}\n", "YAML parsing error"),
    ],
)
def test_a_malformed_buildspec_is_an_error(tmp_path: Path, text: str, error: str):
    valid, validator = _validate_text(tmp_path, text)
    assert not valid
    assert any(error in e for e in validator.errors), validator.errors


def test_unknown_sections_and_empty_artifacts_are_warnings(tmp_path: Path):
    valid, validator = _validate_text(
        tmp_path,
        "version: 0.2\n"
        "env:\n  variables: {A: b}\n  nonsense: {}\n"
        "phases:\n  prebuild:\n    commands: [echo]\n    oddity: 1\n"
        "artifacts:\n  name: x\n",
    )
    assert valid, validator.errors
    joined = " ".join(validator.warnings)
    for fragment in (
        "Unknown env section: 'nonsense'",
        "Unknown phase 'prebuild'",
        "unknown fields: oddity",
        "no 'files' specified",
    ):
        assert fragment in joined, validator.warnings


def test_several_files_get_one_summary_and_one_failure_fails_the_run(tmp_path: Path):
    good = tmp_path / "good.yml"
    good.write_text("version: 0.2\nphases:\n  build:\n    commands: [echo]\n")
    bad = tmp_path / "bad.yml"
    bad.write_text("phases:\n  build:\n    commands: [echo]\n")
    result = subprocess.run(
        [sys.executable, str(VALIDATOR), str(good), str(bad)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 1, result.stdout
    assert "OVERALL SUMMARY" in result.stdout
    assert "Valid: 1" in result.stdout and "Invalid: 1" in result.stdout


def test_no_argument_prints_usage_and_fails():
    result = subprocess.run(
        [sys.executable, str(VALIDATOR)], capture_output=True, text=True
    )
    assert result.returncode == 1
    assert "Usage:" in result.stdout
