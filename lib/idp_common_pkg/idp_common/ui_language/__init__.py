# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The web UI's language, for the models that answer a chat in it.

The web UI runs in English, French (Canada) or Korean, and sends the language it is
in with every chat request (``locale``). The request body is untrusted, so the value
is used only when it is exactly one of the translated languages this release ships
(:func:`resolve_ui_locale`); anything else, including English, a value of another
type or an unknown tag, reads as English and changes nothing.

For a translated language, :func:`language_instruction` gives the text added to an
agent's system prompt: reply in that language, and name screens, menu items, settings
and extensions by the labels that user's screens show. Those labels come from
``labels.json`` beside this module, which ``scripts/generate_agent_ui_labels.py``
writes from the UI's own message catalogs and the extension catalog's translations;
``scripts/tests/test_agent_ui_labels.py`` fails when it is out of date. For English
the instruction is empty, so an English turn's prompt is unchanged.

:func:`tool_agent_language_instruction` is the variant for the specialized agents
that query data with tools (the Analytics and Error Analyzer agents): the text the
user reads is written in the language, and everything a tool receives or a result
format defines is written as it would be in English.
"""

from __future__ import annotations

import json
import logging
import re
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger(__name__)

LABELS_FILE = Path(__file__).with_name("labels.json")

_LINE_BREAKS = re.compile(r"[\r\n\v\f\x85\u2028\u2029]+")


@lru_cache(maxsize=1)
def _labels() -> dict:
    """The generated labels, or none when the file cannot be read.

    This is read on every chat turn, so a missing or unreadable file must not take
    chat down: it is logged, and every language then reads as English.
    """
    try:
        data = json.loads(LABELS_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.warning("UI labels unavailable (%s); replying in English", exc)
        return {"locales": {}}
    if not isinstance(data, dict) or not isinstance(data.get("locales"), dict):
        logger.warning("UI labels file has no locales; replying in English")
        return {"locales": {}}
    return data


def supported_ui_locales() -> tuple[str, ...]:
    """The translated UI languages this release ships, such as ``fr-CA`` and ``ko``.

    English is not listed: it is what every other value reads as.
    """
    return tuple(_labels()["locales"])


def resolve_ui_locale(value: Any) -> Optional[str]:
    """``value`` when it is exactly a translated UI language; otherwise ``None``.

    The match is exact (same string, same case), as the UI's own allow-list is, so
    the value that reaches a prompt is always one of :func:`supported_ui_locales`.
    ``None`` means English.
    """
    # A value that cannot be a translated language never reads the file, so an
    # English turn does not depend on it.
    if not isinstance(value, str) or not value or value == "en":
        return None
    if value in _labels()["locales"]:
        return value
    return None


def _quote(text: str) -> str:
    """``text`` on one line, in double quotes: each line break becomes a space, so a
    label cannot start a line of its own in the prompt. Other spacing, such as the
    no-break space French puts before a colon, is kept as the UI shows it."""
    return '"' + _LINE_BREAKS.sub(" ", text.replace('"', "'")) + '"'


def language_instruction(locale: Any, *, ui_labels: bool = True) -> str:
    """The system prompt text that sets the reply language for ``locale``.

    Empty for English and for any value :func:`resolve_ui_locale` does not accept.
    With ``ui_labels`` (the agents that tell the user where things are), it also
    lists the labels the user's screens show for each screen, setting and extension
    the agents' prompts name in English.
    """
    tag = resolve_ui_locale(locale)
    if tag is None:
        return ""
    entry = _labels()["locales"][tag]
    language = f"{entry.get('displayName') or tag} ({tag})"
    if ui_labels:
        # The agents' own prompts are English and say nothing about language.
        rule = (
            f"Write every reply in {language}, whatever language these "
            "instructions, tool results or earlier messages are in, unless the "
            "user asks you to use another language."
        )
    else:
        # The document chat's prompt is the profile's, which an Author may have
        # written to ask for a language; that request stands.
        rule = (
            f"Write every reply in {language}, unless the instructions above or "
            "the user ask for another language."
        )
    lines = [
        "",
        "# Language",
        f"The user's web UI is in {language}. {rule} Keep exactly as they are: "
        "names and values that come from tools or from the user's documents "
        "(configuration profile, document class, field and sample names, file "
        "names), and any JSON you are told to return exactly as received.",
    ]
    if ui_labels:
        lines += [
            "",
            "These instructions name screens, menu items, settings and extensions "
            "by their English labels. This user's screens show them under the "
            "labels below. Whenever you name one of them, use the label on the "
            "right exactly as written, even where it is still in English, and do "
            "not translate a label yourself. In a menu path such as "
            '"Configuration > View/Edit Configuration", use the label of each part.',
        ]
        lines += [
            f"- {_quote(item['en'])}: {_quote(item['label'])}"
            for item in entry.get("labels") or []
            if isinstance(item, dict)
            and isinstance(item.get("en"), str)
            and isinstance(item.get("label"), str)
        ]
        lines += [
            "",
            "Extensions, by the English name list_available_extensions returns, "
            "and the name this user sees:",
        ]
        lines += [
            f"- {_quote(item['en'])}: {_quote(item['label'])}"
            for item in entry.get("extensions") or []
            if isinstance(item, dict)
            and isinstance(item.get("en"), str)
            and isinstance(item.get("label"), str)
        ]
    return "\n".join(lines) + "\n"


def tool_agent_language_instruction(locale: Any) -> str:
    """The system prompt text that sets the reply language of a tool-using agent.

    For the specialized agents that answer from data they query with tools: the
    Analytics agent (SQL and Python) and the Error Analyzer (log, trace and record
    searches), on the Document Analytics page, in the Troubleshoot dialog, and as
    Agent Chat's sub-agents. Only the text the user reads moves to the language;
    tool calls and their arguments, result-format keys and values, and names and
    values from tools stay as they would be in English, so a translated turn calls
    its tools the way an English one does.

    Empty for English and for any value :func:`resolve_ui_locale` does not accept.
    """
    tag = resolve_ui_locale(locale)
    if tag is None:
        return ""
    entry = _labels()["locales"][tag]
    language = f"{entry.get('displayName') or tag} ({tag})"
    return (
        "\n".join(
            [
                "",
                "# Language",
                f"The user's web UI is in {language}. Write the text the user reads in "
                f"{language}: your answers, including the content of a text response, "
                "the headings and recommendations you write, and the titles, axis "
                "labels, legends and column headings of the tables and charts you "
                "build, unless the instructions above or the user ask for another "
                "language.",
                "Write everything else exactly as you would in English: the tools you "
                "call and every argument you pass them (such as SQL queries, Python "
                "code and search patterns), the JSON keys and fixed values a result "
                'format defines (such as "responseType" and its values), and names and '
                "values that come from tools or from the user's documents (table, "
                "column, document class, field and file names, log lines and error "
                "messages). Name every column alias, variable and other identifier "
                "you make up in a query or in code in English, with only the letters "
                "a-z, digits and underscores; put the translated wording only in the "
                "labels and titles the user reads.",
            ]
        )
        + "\n"
    )
