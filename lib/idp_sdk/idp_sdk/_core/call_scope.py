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
    with ``_``. Static and class methods are left alone (they take no ``self``,
    so they cannot reach the binding).

    A public generator or coroutine function is refused with ``TypeError`` when
    the class is defined. Running its factory call in a copied context would not
    contain it: the body runs later, at each ``next`` or ``await``, in whatever
    context the consumer has, so a binding it made would escape. Such a method
    needs its own scope (``idp_common.deployment_env.deployment_scope``) and a
    decision here, not a silent skip.
    """
    for name, member in list(vars(cls).items()):
        if name.startswith("_") or not inspect.isfunction(member):
            continue
        if inspect.isgeneratorfunction(member) or inspect.iscoroutinefunction(member):
            raise TypeError(
                f"{cls.__name__}.{name} is a generator or coroutine function, which "
                "isolated_calls cannot contain; make it a plain method, or bind "
                "its stack's values with idp_common.deployment_env.deployment_scope "
                "inside it and teach isolated_calls to leave it alone"
            )
        setattr(cls, name, _isolated(member))
    return cls
