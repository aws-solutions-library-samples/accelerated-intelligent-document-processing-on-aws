#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Generate ``docs/README.md`` from the docs site's sidebar.

The sidebar in ``docs-site/astro.config.mjs`` is the one index of the
documentation. ``docs/README.md`` is what GitHub shows for the ``docs/`` folder, so it
is generated from that sidebar rather than kept by hand: same groups, same order, same
labels, and each page's one-line ``description:`` from its own frontmatter.

Usage::

    python3 scripts/generate_docs_index.py          # rewrite docs/README.md
    python3 scripts/generate_docs_index.py --check  # exit 1 if it is stale

``make docs-index`` runs the first form. ``scripts/tests/test_docs_index.py`` runs the
check, and also fails when a published page is missing from the sidebar, is listed
twice, or when a sidebar slug names no page.

The sidebar is JavaScript, not JSON. It is read by extracting the ``sidebar: [...]``
array and converting that one literal to JSON: comments dropped, bare keys quoted and
trailing commas removed. The array holds only object, array, string and boolean
literals, and the conversion refuses anything else (a variable, a function call, a
template string) rather than guessing at it.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
ASTRO_CONFIG = REPO_ROOT / "docs-site" / "astro.config.mjs"
DOCS = REPO_ROOT / "docs"
INDEX = DOCS / "README.md"

#: The site's landing page is ``docs-site/src/content/docs/index.mdx``, not a page under
#: ``docs/``, so the index links it by its published URL.
SITE_URL = (
    "https://aws-solutions-library-samples.github.io/"
    "accelerated-intelligent-document-processing-on-aws/"
)
LANDING_SLUG = "index"

#: The group ``docs-site/sync-sidebar.mjs`` adds at build time for unplaced pages.
UNCATEGORIZED_LABEL = "New & Uncategorized"

#: Directories under ``docs/`` whose pages ``docs-site/setup.sh`` publishes. Top-level
#: ``docs/*.md`` pages are published too, except ``docs/README.md`` itself.
PUBLISHED_SUBDIRS = (
    "extensions",
    "benchmarking",
    "benchmarking/releases",
    "benchmarking/studies",
    "release-validation",
    "idp-fundamentals",
    "benchmark-guidance",
    "emulator-tests",
)

HEADER = """\
---
title: "GenAIIDP Documentation"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# GenAIIDP Documentation

This is the index of the GenAI Intelligent Document Processing documentation, in the
same groups and order as the [documentation site][site]. Start with **Get Started**,
use **Guides** for a task, **Concepts** to understand how the solution works, and
**Reference** to look something up.

[site]: {site}

<!-- Generated from docs-site/astro.config.mjs by `make docs-index`. Do not edit by hand. -->
"""

FOOTER = """\
## Adding a page

Add the page to exactly one group of the `sidebar` in `docs-site/astro.config.mjs`,
give it a one-line `description:` in its frontmatter, and run `make docs-index` to
regenerate this file. `scripts/tests/test_docs_index.py` fails if a published page is in
no group or in two, or if this file is out of date.
"""


class SidebarParseError(ValueError):
    """The sidebar literal holds something the JSON conversion does not support."""


# ---------------------------------------------------------------------------
# Reading the sidebar
# ---------------------------------------------------------------------------

_TOKEN = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<comment>//[^\n]*|/\*.*?\*/)
  | (?P<string>"(?:[^"\\\n]|\\.)*")
  | (?P<ident>[A-Za-z_$][A-Za-z0-9_$]*)
  | (?P<number>-?\d+(?:\.\d+)?)
  | (?P<punct>[{}\[\],:])
    """,
    re.VERBOSE | re.DOTALL,
)


def _sidebar_literal(config_text: str) -> str:
    """Return the text of the ``sidebar: [...]`` array, brackets included."""
    match = re.search(r"\bsidebar:\s*\[", config_text)
    if not match:
        raise SidebarParseError("no `sidebar: [` in the astro config")
    start = match.end() - 1
    depth = 0
    i = start
    while i < len(config_text):
        char = config_text[i]
        if char == '"':
            end = re.compile(r'"(?:[^"\\\n]|\\.)*"').match(config_text, i)
            if not end:
                raise SidebarParseError(f"unterminated string at offset {i}")
            i = end.end()
            continue
        if config_text.startswith("//", i):
            newline = config_text.find("\n", i)
            i = len(config_text) if newline == -1 else newline
            continue
        if config_text.startswith("/*", i):
            close = config_text.find("*/", i + 2)
            if close == -1:
                raise SidebarParseError(f"unterminated comment at offset {i}")
            i = close + 2
            continue
        if char == "[":
            depth += 1
        elif char == "]":
            depth -= 1
            if depth == 0:
                return config_text[start : i + 1]
        i += 1
    raise SidebarParseError("the sidebar array is never closed")


def _literal_to_json(literal: str) -> str:
    """Convert a JS object/array literal of plain data to JSON text."""
    out: list[str] = []
    pos = 0
    while pos < len(literal):
        match = _TOKEN.match(literal, pos)
        if not match:
            raise SidebarParseError(
                f"unsupported syntax in the sidebar near {literal[pos : pos + 40]!r}"
            )
        pos = match.end()
        kind = match.lastgroup
        text = match.group()
        if kind in ("ws", "comment"):
            continue
        if kind == "ident":
            if text in ("true", "false", "null"):
                out.append(text)
                continue
            # A bare identifier is legal only as a key, so the next token must be ":".
            following = _TOKEN.match(literal, pos)
            while following and following.lastgroup in ("ws", "comment"):
                following = _TOKEN.match(literal, following.end())
            if not following or following.group() != ":":
                raise SidebarParseError(
                    f"the sidebar refers to {text!r}, which is not a plain value"
                )
            out.append(json.dumps(text))
            continue
        if kind == "punct" and text in "]}":
            if out and out[-1] == ",":
                out.pop()  # trailing comma
        out.append(text)
    return "".join(out)


def load_sidebar(config_text: str | None = None) -> list[dict]:
    """Return the sidebar as a list of Starlight sidebar entries."""
    if config_text is None:
        config_text = ASTRO_CONFIG.read_text(encoding="utf-8")
    literal = _sidebar_literal(config_text)
    try:
        sidebar = json.loads(_literal_to_json(literal))
    except json.JSONDecodeError as exc:
        raise SidebarParseError(f"the sidebar did not convert to JSON: {exc}") from exc
    if not isinstance(sidebar, list):
        raise SidebarParseError("the sidebar is not an array")
    return sidebar


# ---------------------------------------------------------------------------
# Pages
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Page:
    slug: str
    path: Path  # relative to docs/


def published_pages(docs: Path = DOCS) -> dict[str, Page]:
    """Map every published page's slug to its file, the way Starlight slugs it.

    A folder's ``index.md`` takes the folder's slug. A folder's ``README.md`` is only
    ever reached through an ``autogenerate`` entry, and is keyed as ``<dir>/readme``.
    """
    pages: dict[str, Page] = {}
    for path in sorted(docs.glob("*.md")):
        if path.name != "README.md":
            pages[path.stem.lower()] = Page(path.stem.lower(), path.relative_to(docs))
    for sub in PUBLISHED_SUBDIRS:
        for path in sorted((docs / sub).glob("*.md")):
            stem = path.stem.lower()
            slug = sub if stem == "index" else f"{sub}/{stem}"
            pages[slug] = Page(slug, path.relative_to(docs))
    return pages


def frontmatter_value(text: str, key: str) -> str | None:
    """Return a scalar from a page's leading YAML frontmatter, or None."""
    text = text.lstrip("\n")
    if not text.startswith("---\n"):
        return None
    end = text.find("\n---", 4)
    if end == -1:
        return None
    for line in text[4:end].splitlines():
        if line.startswith(f"{key}:"):
            value = line[len(key) + 1 :].strip()
            if value.startswith('"'):
                return json.loads(value)
            if value.startswith("'") and value.endswith("'"):
                return value[1:-1].replace("''", "'")
            return value or None
    return None


# ---------------------------------------------------------------------------
# Walking the sidebar
# ---------------------------------------------------------------------------


def iter_slugs(items: list[dict]):
    """Yield every explicit ``slug`` in the sidebar, in order."""
    for item in items:
        if "slug" in item:
            yield item["slug"]
        if "items" in item:
            yield from iter_slugs(item["items"])


def iter_autogenerate_dirs(items: list[dict]):
    """Yield every ``autogenerate`` directory in the sidebar."""
    for item in items:
        if "autogenerate" in item:
            yield item["autogenerate"]["directory"]
        if "items" in item:
            yield from iter_autogenerate_dirs(item["items"])


def coverage_findings(sidebar: list[dict], pages: dict[str, Page]) -> list[str]:
    """Return one line per page in no group or in two, and per dead slug.

    The group ``docs-site/sync-sidebar.mjs`` writes for pages nobody has placed does
    not count as a placement: its pages are reported, so running ``make docs-build``
    cannot turn an unplaced page into a placed one.
    """
    findings: list[str] = []
    parked = [g for g in sidebar if g.get("label") == UNCATEGORIZED_LABEL]
    for slug in iter_slugs(parked):
        findings.append(
            f"parked in {UNCATEGORIZED_LABEL!r} by sync-sidebar.mjs, not placed: {slug}"
        )
    sidebar = [g for g in sidebar if g.get("label") != UNCATEGORIZED_LABEL]
    slugs = list(iter_slugs(sidebar))
    autodirs = list(iter_autogenerate_dirs(sidebar))
    seen: dict[str, int] = {}
    for slug in slugs:
        seen[slug] = seen.get(slug, 0) + 1
    for slug, count in sorted(seen.items()):
        if count > 1:
            findings.append(f"listed {count} times in the sidebar: {slug}")
        if slug != LANDING_SLUG and slug not in pages:
            findings.append(f"sidebar slug names no page under docs/: {slug}")
        if any(slug.startswith(d + "/") for d in autodirs):
            findings.append(f"listed and also autogenerated: {slug}")
    for slug, page in sorted(pages.items()):
        if slug in seen or any(slug.startswith(d + "/") for d in autodirs):
            continue
        findings.append(f"published but in no sidebar group: docs/{page.path}")
    return findings


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _description(page: Page, docs: Path) -> str | None:
    return frontmatter_value(
        (docs / page.path).read_text(encoding="utf-8"), "description"
    )


def _link_line(label: str, target: str, description: str | None) -> str:
    line = f"[{label}]({target})"
    return f"{line} - {description}" if description else line


def _render_items(
    items: list[dict], pages: dict[str, Page], docs: Path, depth: int
) -> list[str]:
    lines: list[str] = []
    indent = "  " * depth
    for item in items:
        if "slug" in item:
            slug = item["slug"]
            if slug == LANDING_SLUG:
                lines.append(f"{indent}- {_link_line(item['label'], SITE_URL, None)}")
                continue
            page = pages[slug]
            target = f"./{page.path.as_posix()}"
            lines.append(
                f"{indent}- {_link_line(item['label'], target, _description(page, docs))}"
            )
        elif "items" in item:
            children = item["items"]
            auto = [c for c in children if "autogenerate" in c]
            if auto and len(children) == 1:
                directory = auto[0]["autogenerate"]["directory"]
                readme = docs / directory / "README.md"
                rel = readme.relative_to(docs).as_posix()
                description = frontmatter_value(
                    readme.read_text(encoding="utf-8"), "description"
                )
                lines.append(
                    f"{indent}- {_link_line(item['label'], './' + rel, description)}"
                )
                continue
            lines.append(f"{indent}- **{item['label']}**")
            lines.extend(_render_items(children, pages, docs, depth + 1))
        else:
            raise SidebarParseError(f"sidebar entry with no slug or items: {item!r}")
    return lines


def render_index(sidebar: list[dict], pages: dict[str, Page], docs: Path = DOCS) -> str:
    parts = [HEADER.format(site=SITE_URL)]
    for group in sidebar:
        parts.append(f"## {group['label']}\n")
        parts.append("\n".join(_render_items(group["items"], pages, docs, 0)) + "\n")
    parts.append(FOOTER)
    return "\n".join(parts)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--check", action="store_true", help="exit 1 if docs/README.md is stale"
    )
    args = parser.parse_args(argv)

    sidebar = load_sidebar()
    pages = published_pages()
    findings = coverage_findings(sidebar, pages)
    if findings:
        for finding in findings:
            print(finding, file=sys.stderr)
        print(
            "Place each published page in exactly one group of the sidebar in "
            "docs-site/astro.config.mjs.",
            file=sys.stderr,
        )
        return 1
    rendered = render_index(sidebar, pages)
    if args.check:
        if INDEX.read_text(encoding="utf-8") != rendered:
            print(
                "docs/README.md is out of date with the sidebar; run `make docs-index`.",
                file=sys.stderr,
            )
            return 1
        return 0
    INDEX.write_text(rendered, encoding="utf-8")
    print(f"wrote {INDEX.relative_to(REPO_ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
