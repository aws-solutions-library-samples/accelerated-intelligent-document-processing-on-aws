# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Run each public SDK operation in its own copy of the caller's context.

The configuration operations bind the stack's configuration table, bucket and
Region with ``idp_common.deployment_env.bind`` once they have looked the stack up
(``ConfigOperation._configure_config_env``). That binding is a context variable,
not an environment variable, so it is already private to the thread or asyncio
task making the call. Running every public method in a copy of the caller's
context also makes it end with the call: the caller's own context, and anything
it reads through ``deployment_env`` afterwards, are as they were before.

Standard library only, so applying it costs nothing at import time.
"""

import contextvars
import functools
import inspect
from typing import Any, Callable, TypeVar

_C = TypeVar("_C", bound=type)


def _isolated(fn: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        return contextvars.copy_context().run(fn, *args, **kwargs)

    return wrapper


def isolated_calls(cls: _C) -> _C:
    """Class decorator: every public method of ``cls`` runs in a copied context.

    Public means a plain function defined on the class whose name does not start
    with ``_``. Static and class methods are left alone (none of them binds), and
    so are generators, whose body would run outside the copied context.
    """
    for name, member in list(vars(cls).items()):
        if name.startswith("_") or not inspect.isfunction(member):
            continue
        if inspect.isgeneratorfunction(member) or inspect.iscoroutinefunction(member):
            continue
        setattr(cls, name, _isolated(member))
    return cls
