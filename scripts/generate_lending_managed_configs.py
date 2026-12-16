# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Write the three stack-managed lending-package profiles from the lending preset.

``config_library/unified/lending-package-sample/config.yaml`` is the lending
preset. The stack also deploys it three times as managed profiles, one per way
of processing it, so the same documents can be compared across them:

- ``lending-package-pipeline``: Pipeline mode, as the preset ships.
- ``lending-package-bda``: Blueprint mode on Amazon Bedrock Data Automation.
- ``lending-package-textract-insights``: Blueprint mode on Amazon Textract Insights.

Each managed file is the preset's text with a managed header and the mode
settings replaced, so its classes, prompts and model choices stay identical to
the preset's. Run with no argument to rewrite them, or ``--check`` to fail when
one differs from what this script would write (``scripts/tests`` runs the check).
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PRESET = REPO / "config_library" / "unified" / "lending-package-sample" / "config.yaml"
MANAGED = REPO / "config_library" / "managed_config"

PRESET_MODE_LINE = "use_aws_blueprints: false\n"
PRESET_NOTES_PREFIX = "notes: "

#: name -> (mode lines, description, notes)
PROFILES: dict[str, tuple[str, str, str]] = {
    "lending-package-pipeline": (
        "use_aws_blueprints: false\n",
        "Lending package in Pipeline mode: Textract OCR, then classification and "
        "extraction with Bedrock models",
        "Lending package sample (payslips, driver licenses, bank checks, bank "
        "statements, W2s and insurance applications) processed step by step in "
        "Pipeline mode. Same classes as lending-package-bda and "
        "lending-package-textract-insights, for comparing the three.",
    ),
    "lending-package-bda": (
        "use_aws_blueprints: true\nblueprint_service: bedrock-data-automation\n",
        "Lending package in Blueprint mode on Amazon Bedrock Data Automation. "
        "Choose Sync blueprints once before processing",
        "Lending package sample processed end to end by Amazon Bedrock Data "
        "Automation, with blueprints built from these classes by Sync blueprints. "
        "Same classes as lending-package-pipeline and "
        "lending-package-textract-insights, for comparing the three.",
    ),
    "lending-package-textract-insights": (
        "use_aws_blueprints: true\nblueprint_service: textract-insights\n",
        "Lending package in Blueprint mode on Amazon Textract Insights. "
        "Choose Sync blueprints once before processing",
        "Lending package sample processed end to end by Amazon Textract Insights, "
        "with blueprints built from these classes by Sync blueprints. Available in "
        "the Regions Textract Insights serves. Same classes as "
        "lending-package-pipeline and lending-package-bda, for comparing the three.",
    ),
}

HEADER = (
    "# Stack-managed configuration — overwritten on every stack update.\n"
    '# To customize, use "Save as Version" in the UI to create an editable copy.\n'
    "# Generated from config_library/unified/lending-package-sample/config.yaml by\n"
    "# scripts/generate_lending_managed_configs.py; edit the preset, not this file.\n"
    "managed: true\n"
)


def _quoted(text: str) -> str:
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def render(name: str, preset_text: str) -> str:
    """The managed file for ``name``, built from the preset's text."""
    mode, description, notes = PROFILES[name]
    if len(re.findall(r"^use_aws_blueprints: false$", preset_text, re.MULTILINE)) != 1:
        raise ValueError(f"{PRESET} must set {PRESET_MODE_LINE.strip()!r} exactly once")
    if any(line.startswith("description:") for line in preset_text.splitlines()):
        raise ValueError(f"{PRESET} has a description; it would override the profile's")
    lines = preset_text.splitlines(keepends=True)
    notes_lines = [
        i for i, line in enumerate(lines) if line.startswith(PRESET_NOTES_PREFIX)
    ]
    if len(notes_lines) != 1:
        raise ValueError(f"{PRESET} must have exactly one top-level notes line")
    value = lines[notes_lines[0]].split(":", 1)[1].strip()
    if not (len(value) >= 2 and value.startswith('"') and value.endswith('"')):
        raise ValueError(f"{PRESET} notes must be one double-quoted line")
    lines[notes_lines[0]] = f"notes: {_quoted(notes)}\n"
    body, substituted = re.subn(
        r"^use_aws_blueprints: false\n",
        mode,
        "".join(lines),
        count=1,
        flags=re.MULTILINE,
    )
    if substituted != 1:
        raise ValueError(f"{PRESET} mode line must end with a newline")
    # The licence header stays first, as in every other file.
    licence = ""
    while body.startswith(("# Copyright", "# SPDX-License-Identifier")):
        line, _, body = body.partition("\n")
        licence += line + "\n"
    return licence + HEADER + f"description: {_quoted(description)}\n" + body


def expected() -> dict[Path, str]:
    preset_text = PRESET.read_text()
    return {
        MANAGED / name / "config.yaml": render(name, preset_text) for name in PROFILES
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail on any difference")
    args = parser.parse_args(argv)
    stale = []
    for path, text in expected().items():
        current = path.read_text() if path.exists() else None
        if current == text:
            continue
        if args.check:
            stale.append(path.relative_to(REPO))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
            print(f"wrote {path.relative_to(REPO)}")
    if stale:
        print(
            "stale: "
            + ", ".join(str(p) for p in stale)
            + "; run python3 scripts/generate_lending_managed_configs.py",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
