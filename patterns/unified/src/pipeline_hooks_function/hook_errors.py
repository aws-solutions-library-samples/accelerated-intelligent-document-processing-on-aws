# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The error types the state machine routes on, shared by the dispatcher and any
code shipped alongside it in this Lambda package: :class:`HookFatalError`, which a
Catch routes to a Fail state, and :class:`HookConfigUnreadable`, which the hook
states and policy steps retry by name.

Step Functions matches a Task's error against ``Catch[*].ErrorEquals`` by NAME.
For a Lambda invoked through the optimized ``states:::lambda:invoke`` integration
that name is the ``errorType`` field of the function-error payload, which the
Python runtime sets to the raised exception's class ``__name__`` (not its module
path — verified against ``awslambdaric.bootstrap.build_fault_result`` inside the
``public.ecr.aws/lambda/python:3.12`` image). So the class name below IS the
string in ``workflow.asl.json``: renaming this class without renaming it there
silently restores the fail-open behaviour of #919.

Why a distinct type rather than the ``RuntimeError`` this used to raise: every
post-step hook state catches ``States.ALL``, and that catcher must not discard a
document whose expensive steps already succeeded over a fault in a hook that only
observes; it now routes to the point's policy step, which fails the document only
where a gate is configured or the check cannot complete. Before this name existed,
that catch-all also swallowed the ``onError: fail`` policy — the documented way for a
hook to GATE the pipeline — so a compliance or redaction hook that declared it
was ignored. A name of its own lets those states catch the fail policy FIRST and
route to a terminal Fail state, while still absorbing everything else.
"""

__all__ = ["HookConfigUnreadable", "HookFatalError"]


class HookFatalError(Exception):
    """A hook failed and its policy is ``onError: fail`` — abort the document.

    Raised ONLY for that policy. ``continue`` and ``skip-remaining`` never raise:
    they are recorded in the dispatcher's result and the pipeline proceeds.
    """


class HookConfigUnreadable(Exception):
    """The configuration naming this point's hooks could not be read.

    Raised instead of treating an unreadable row as "no hooks registered", which
    is how an ``onError: fail`` gate used to be skipped without trace whenever the
    ConfigurationTable read failed: the dispatcher logged a warning, returned a
    no-op, and the document went on as though nothing were configured.

    The state machine retries this name (``PreprocessingHook`` and every policy
    step), and no Catch names it. Once the retries are spent it reaches the
    ``States.ALL`` catcher: at ``preprocessing`` that is the terminal
    ``PreprocessingHookFailed``; at a post-step point it is the point's policy
    check, which reads the same row strictly, so a second failure fails the
    execution rather than guessing that no gate was configured.
    """
