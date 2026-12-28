# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Every CloudFormation template in the repository is pure ASCII.

CloudFormation's ``GetTemplate`` returns each non-ASCII character of a stored
template as ``?``, while the stack itself deploys the right characters. A template
read back with ``GetTemplate`` and resubmitted therefore differs from the deployed
one in every value that held such a character, and the resubmission updates those
resources: a custom resource that persists its properties stores the ``?``. The
configuration schema the unified pattern writes at deploy time is one of them, so
a single em dash in an editor label is enough to corrupt stored configuration.

The templates are found by content with ``scripts/discover_templates.sh cfn``,
the discovery ``make cfn-lint`` and ``make check-arn-partitions`` use, and each one
is checked twice by ``idp_sdk._core.template_ascii``: every raw character
(comments included, because templates outside the publisher are deployed with
their comments intact) and every parsed key and value (because an escape such as
``"\\u2014"`` in a double-quoted string is ASCII on disk and not in the value).
The publisher runs the same check over packaged templates before it uploads them.

No template is exempt. To fix a failure, replace the character with an ASCII
equivalent: ``-`` for a dash, ``->`` for an arrow, ``...`` for an ellipsis.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from idp_sdk._core.template_ascii import (
    NonAsciiTemplateError,
    check_template_file,
    check_template_text,
    non_ascii_findings,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DISCOVER = REPO_ROOT / "scripts" / "discover_templates.sh"

pytestmark = pytest.mark.unit


def _templates() -> list[str]:
    out = subprocess.run(
        [str(DISCOVER), "cfn"],
        cwd=REPO_ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    return [line for line in out.splitlines() if line]


TEMPLATES = _templates()


def test_discovery_finds_the_main_templates():
    """Non-vacuity: an empty or truncated discovery would pass every case below."""
    for expected in (
        "template.yaml",
        "patterns/unified/template.yaml",
        "nested/api-resolvers/template.yaml",
    ):
        assert expected in TEMPLATES, f"{expected} was not discovered"


@pytest.mark.parametrize("template", TEMPLATES)
def test_template_is_ascii(template):
    check_template_file(REPO_ROOT / template)


EM_DASH_DESCRIPTION = (
    "AWSTemplateFormatVersion: '2010-09-09'\n"
    "Description: Rollup Lambda — populates the tables\n"
    "Resources: {}\n"
)


def test_an_em_dash_in_a_value_fails():
    with pytest.raises(NonAsciiTemplateError) as excinfo:
        check_template_text(EM_DASH_DESCRIPTION, "probe.yaml")
    message = str(excinfo.value)
    assert "probe.yaml" in message
    assert "line 2, column 28: U+2014 EM DASH" in message
    assert "value Description: U+2014 EM DASH" in message


def test_an_escaped_character_is_caught_by_parsing():
    """``sam package`` writes non-ASCII as escapes, so the raw text is ASCII."""
    text = (
        "AWSTemplateFormatVersion: '2010-09-09'\n"
        'Description: "Rollup Lambda \\u2014 populates"\n'
        "Resources: {}\n"
    )
    assert text.isascii()
    assert non_ascii_findings(text) == ["value Description: U+2014 EM DASH"]


def test_a_comment_and_a_key_are_checked():
    text = (
        "AWSTemplateFormatVersion: '2010-09-09'\n"
        "# Section → note\n"
        "Resources:\n"
        "  Café:\n"
        "    Type: AWS::SNS::Topic\n"
    )
    findings = non_ascii_findings(text)
    assert "line 2, column 11: U+2192 RIGHTWARDS ARROW" in findings
    assert "key Resources.Café: U+00E9 LATIN SMALL LETTER E WITH ACUTE" in findings


@pytest.mark.parametrize("codepoint", [0x85, 0x2028, 0x2029])
@pytest.mark.parametrize(
    "shape",
    ["Description: 'a{ch}b'\n", "Description: |\n  a{ch}b\n"],
    ids=["quoted", "block"],
)
def test_a_unicode_line_separator_in_a_value_is_caught(codepoint, shape):
    """``str.splitlines()`` drops these and YAML folds U+0085 into a line break.

    So a check that splits the text into lines, or reads only parsed values,
    passes a template that still holds one. Inside a block scalar U+2028 and
    U+2029 end the block, so that shape does not parse and is refused as such.
    """
    text = "AWSTemplateFormatVersion: '2010-09-09'\n" + shape.format(ch=chr(codepoint))
    with pytest.raises(NonAsciiTemplateError) as excinfo:
        check_template_text(text, "probe.yaml")
    message = str(excinfo.value)
    assert f"U+{codepoint:04X}" in message or "could not be parsed" in message


def test_intrinsic_values_are_walked():
    text = (
        "AWSTemplateFormatVersion: '2010-09-09'\n"
        "Resources:\n"
        "  Alarm:\n"
        "    Type: AWS::CloudWatch::Alarm\n"
        "    Properties:\n"
        '      AlarmDescription: !Sub "${AWS::StackName} \\u2026 stalled"\n'
    )
    assert non_ascii_findings(text) == [
        "value Resources.Alarm.Properties.AlarmDescription.!Sub: "
        "U+2026 HORIZONTAL ELLIPSIS"
    ]


def test_an_ascii_template_passes():
    check_template_text(EM_DASH_DESCRIPTION.replace("—", "-"), "probe.yaml")


def test_an_unparseable_template_is_refused():
    with pytest.raises(NonAsciiTemplateError, match="could not be parsed"):
        check_template_text("Resources: [unclosed\n", "broken.yaml")


def test_the_gate_goes_red_on_a_real_template(tmp_path):
    """The parametrised case above fails on an em dash inserted into a real template."""
    source = (REPO_ROOT / "template.yaml").read_text(encoding="utf-8")
    marker = "\nDescription: "
    assert marker in source
    probe = tmp_path / "template.yaml"
    probe.write_text(source.replace(marker, marker + "— ", 1), encoding="utf-8")
    with pytest.raises(NonAsciiTemplateError, match="U\\+2014 EM DASH"):
        check_template_file(probe)
