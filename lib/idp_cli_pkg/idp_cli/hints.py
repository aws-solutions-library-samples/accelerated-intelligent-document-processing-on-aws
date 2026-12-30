# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The ``idp-cli`` commands the CLI prints for the user to run next.

A printed follow-up command has to read the same deployment as the command that
printed it. ``--stack-name`` alone does not say which one: the same stack name in
another Region, or under another AWS profile, is a different stack, so a hint
without the ``--region`` and ``--profile`` the user ran with reads the stack of
that name in the default Region and account (#3128). Every ``idp-cli`` command
the CLI package composes is built here, by :func:`command`, so that it carries them;
``lib/idp_cli_pkg/tests/test_cli_hints.py`` fails on one spelled out elsewhere in
``idp_cli``. A message the SDK composes and the CLI prints as it is (an error text
naming ``idp-cli config-list``, say) is not built here and names no Region.
"""

from __future__ import annotations

from typing import Optional

from rich.markup import escape

#: The ``--profile`` the command was run with. ``main()`` removes it from the
#: arguments before Click parses them (it may appear anywhere on the command
#: line) and records it here, so a printed command can name it again.
_invocation_profile: Optional[str] = None


def set_invocation_profile(profile: Optional[str]) -> None:
    """Record the ``--profile`` the command was run with (``None`` for none)."""
    global _invocation_profile
    _invocation_profile = profile or None


def invocation_profile() -> Optional[str]:
    """The ``--profile`` the command was run with, or ``None``."""
    return _invocation_profile


def command(
    subcommand: str,
    *args: object,
    stack_name: Optional[str] = None,
    region: Optional[str] = None,
    markup: bool = True,
) -> str:
    """Return the ``idp-cli`` command a hint prints.

    ``idp-cli <subcommand> [--stack-name S] [--region R] [--profile P] <args>``:
    the stack, the Region and the AWS profile the running command was given come
    straight after the subcommand, so every hint names them the same way. Each is
    left out when the command was not given it; pass ``stack_name="<stack>"`` for a
    placeholder the user fills in.

    Args:
        subcommand: The command, with any group prefix (``"upgrade restore-shims"``).
        *args: The rest of the command, in order. Each is inserted as written, so
            placeholders such as ``<name>`` and ``...`` stay readable.
        stack_name: The stack the running command addressed, if any.
        region: The ``--region`` the running command was given, if any.
        markup: ``True`` (the default) escapes the result for a Rich
            ``console.print``, so brackets in a name are not read as a style tag and
            dropped from the command the user copies (#3046). ``False`` returns
            plain text, for a message printed without markup or escaped later.
    """
    parts = ["idp-cli", subcommand]
    if stack_name:
        parts += ["--stack-name", str(stack_name)]
    if region:
        parts += ["--region", str(region)]
    if _invocation_profile:
        parts += ["--profile", _invocation_profile]
    parts += [str(arg) for arg in args if arg is not None and str(arg) != ""]
    text = " ".join(parts)
    return escape(text) if markup else text
