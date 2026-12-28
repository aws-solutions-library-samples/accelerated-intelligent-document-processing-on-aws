# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Contain each public SDK operation's deployment binding to the call.

The configuration operations bind the stack's configuration table, bucket and
Region with ``idp_common.deployment_env.bind`` once they have looked the stack up
(``ConfigOperation._configure_config_env``). That binding is a context variable,
not an environment variable, so it is already private to the thread or asyncio
task making the call. Running every public method inside
``deployment_env.isolated()`` also makes it end with the call: the caller's own
binding, and anything it reads through ``deployment_env`` afterwards, are as they
were before.
"""

import functools
import inspect
from typing import Any, Callable, TypeVar

_C = TypeVar("_C", bound=type)


def _isolated(fn: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            from idp_common import deployment_env
        except ImportError:
            # Without idp_common nothing can bind, so there is nothing to
            # contain, and an operation that answers a missing package itself
            # (`config.validate`) must still be reached.
            return fn(*args, **kwargs)

        with deployment_env.isolated():
            return fn(*args, **kwargs)

    return wrapper


def isolated_calls(cls: _C) -> _C:
    """Class decorator: every public method of ``cls`` runs isolated.

    Public means a function defined on the class whose name does not start with
    ``_``, whether a plain method, a ``staticmethod`` or a ``classmethod``: any of
    them can bind, through ``idp_common.deployment_env`` or an operation's
    ``_configure_config_env``, so each is wrapped (a static or class method keeps
    its descriptor).

    A public generator or coroutine function is refused with ``TypeError`` when
    the class is defined. Isolating its factory call would not contain it: the
    body runs later, at each ``next`` or ``await``, in whatever context the
    consumer has, so a binding it made would escape. Such a method needs its own
    scope (``idp_common.deployment_env.deployment_scope``) and a decision here,
    not a silent skip.
    """
    for name, member in list(vars(cls).items()):
        if name.startswith("_"):
            continue
        descriptor = (
            type(member) if isinstance(member, (staticmethod, classmethod)) else None
        )
        function = member.__func__ if descriptor is not None else member
        if not inspect.isfunction(function):
            continue
        if inspect.isgeneratorfunction(function) or inspect.iscoroutinefunction(
            function
        ):
            raise TypeError(
                f"{cls.__name__}.{name} is a generator or coroutine function, which "
                "isolated_calls cannot contain; make it a plain method, or bind "
                "its stack's values with idp_common.deployment_env.deployment_scope "
                "inside it and teach isolated_calls to leave it alone"
            )
        wrapped = _isolated(function)
        setattr(cls, name, descriptor(wrapped) if descriptor is not None else wrapped)
    return cls
