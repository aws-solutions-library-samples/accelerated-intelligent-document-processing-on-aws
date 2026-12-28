# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Fail a test after which a ``unittest.mock`` stub is back in place.

A ``patch``/``patch.object`` restores the original attribute when it exits. If
something else then puts the patch's stub back, every later test in the same
pytest worker runs against the stub. The shape that shipped here: an autouse
fixture held ``patch.object(BedrockClient, "_backoff_within_invocation", ...)``
while a test ``monkeypatch.setattr``-ed the same attribute. ``monkeypatch``
recorded the stub as the original, the fixture's patch exited first, and
``monkeypatch``'s undo then reinstalled the zero-backoff stub for the rest of the
worker, so a later backoff assertion could pass while testing nothing.

The check is about the outcome, not about who caused it: after each test's
teardown, any patch that exited during it whose stub is still the stored value
of its attribute is reported, and the original is put back so that the failure
does not spread to the tests after it. It does not matter whether a
``monkeypatch`` undo, a hand-written ``X.attr = saved`` or anything else put the
stub back.

Two things that look the same are not reported. A stub that is still installed
because another patch that is *still active* installed the same object. And a
"stub" that is the attribute's real value: a patch may put the real value back
while an outer ``monkeypatch`` holds a stand-in (``no_outbound_aws`` replaces
botocore's transport, and a helper patches the real one back for one call), and
the outer undo then rightly leaves the real value. To tell that apart the guard
also records, through ``MonkeyPatch.setattr``, the value each attribute held
when a patch or ``monkeypatch`` first touched it.

Not covered: ``patch.dict`` (a different restore mechanism); a stub that is a
plain value (``None``, a bool, number, string or bytes), because code under
test can store an identical object of its own and identity then proves nothing;
attributes assigned directly with no ``patch`` involved; a patch that is
started and never stopped, which never exits and so is never checked; a stub put
back only in a *later* test than the one its patch exited in (a class- or
module-scoped ``monkeypatch`` undone after the patch, or a stub saved in one
test and assigned in the next), because the record of exited patches is cleared
after each test; and suites whose ``conftest.py`` does not install this guard.
"""

from __future__ import annotations

import inspect
import types
import unittest.mock as _mock

_ABSENT = object()

#: Patches currently entered: id(patch) -> (target, attribute, stub, original).
_active: dict[int, tuple[object, str, object, object]] = {}
#: Patches that exited since the last check: (target, attribute, stub, original).
_exited: list[tuple[object, str, object, object]] = []

#: Stub types whose identity says nothing about where a value came from: code
#: under test may store an equal ``None``, ``True``, small int or interned string
#: of its own, and that is the same object. A leak of one of these is not
#: detected (stated as a residual in the module docstring).
_VALUE_TYPES = (type(None), bool, int, float, complex, str, bytes)

#: The value each (target, attribute) held when a patch or ``monkeypatch`` first
#: touched it in this process: (id(target), attribute) -> (target, value). A stub
#: that is this value is the original coming back, not a leak: a test may patch
#: an attribute back to its real value while an outer ``monkeypatch`` holds a
#: stand-in, and the outer undo then rightly restores the real value.
_first_seen: dict[tuple[int, str], tuple[object, object]] = {}

_installed = False


def _note_first(target: object, attribute: str, value: object) -> None:
    key = (id(target), attribute)
    known = _first_seen.get(key)
    if known is None or known[0] is not target:
        _first_seen[key] = (target, value)


def _original_of(target: object, attribute: str, fallback: object) -> object:
    known = _first_seen.get((id(target), attribute))
    if known is not None and known[0] is target:
        return known[1]
    return fallback


def stored(target: object, attribute: str) -> object:
    """The object stored under ``attribute``, read the way ``patch`` writes it.

    For a class this is its own ``__dict__`` entry, so a function attribute
    compares as the function rather than as a fresh bound or unbound wrapper.
    """
    if inspect.isclass(target):
        return target.__dict__.get(attribute, _ABSENT)
    own = getattr(target, "__dict__", None)
    if isinstance(own, dict) and attribute in own:
        return own[attribute]
    if not isinstance(target, types.ModuleType) and any(
        attribute in vars(klass) for klass in type(target).__mro__
    ):
        # An instance with no value of its own: what it shows is its class's, and
        # ``getattr`` would return a fresh bound method rather than a stored object.
        return _ABSENT
    return getattr(target, attribute, _ABSENT)


def install() -> None:
    """Wrap ``_patch.__enter__``/``__exit__`` and ``MonkeyPatch.setattr`` once."""
    global _installed
    if _installed:
        return
    import pytest

    patch_class = _mock._patch
    original_enter = patch_class.__enter__
    original_exit = patch_class.__exit__
    original_setattr = pytest.MonkeyPatch.setattr
    # The record monkeypatch undoes from. Refuse to run blind if pytest renames it.
    assert isinstance(getattr(pytest.MonkeyPatch(), "_setattr", None), list), (
        "pytest.MonkeyPatch no longer keeps its undo list in `_setattr`; "
        "tests/_stub_restore_guard.py needs updating"
    )

    def setattr(self, *args, **kwargs):  # noqa: A001 - mirrors the wrapped name
        count = len(self._setattr)
        result = original_setattr(self, *args, **kwargs)
        if len(self._setattr) > count:
            target, attribute, old = self._setattr[-1]
            _note_first(target, attribute, old)
        return result

    def __enter__(self):
        try:
            target = self.getter()
        except Exception:  # noqa: BLE001 - let the real __enter__ raise it
            target = None
        before = _ABSENT if target is None else stored(target, self.attribute)
        if target is not None:
            _note_first(target, self.attribute, before)
        result = original_enter(self)
        if target is not None:
            stub = stored(target, self.attribute)
            _active[id(self)] = (target, self.attribute, stub, before)
        return result

    def __exit__(self, *exc_info):
        entry = _active.pop(id(self), None)
        try:
            return original_exit(self, *exc_info)
        finally:
            if entry is not None:
                _exited.append(entry)

    patch_class.__enter__ = __enter__
    patch_class.__exit__ = __exit__
    pytest.MonkeyPatch.setattr = setattr
    _installed = True


def take_leaks() -> list[str]:
    """Report and repair every exited patch whose stub is installed again.

    Clears the record of exited patches. Each returned line names the attribute
    and the stub; the original object is put back before returning.
    """
    still_active = {(id(t), a, id(s)) for t, a, s, _ in _active.values()}
    leaks: list[str] = []
    pending = list(_exited)
    _exited.clear()
    for target, attribute, stub, before in pending:
        original = _original_of(target, attribute, before)
        if stub is _ABSENT or stub is original or isinstance(stub, _VALUE_TYPES):
            continue
        if stored(target, attribute) is not stub:
            continue
        if (id(target), attribute, id(stub)) in still_active:
            continue
        owner = getattr(target, "__qualname__", None) or getattr(
            target, "__name__", type(target).__name__
        )
        leaks.append(f"{owner}.{attribute} is still {stub!r}"[:300])
        if before is _ABSENT:
            try:
                delattr(target, attribute)
            except AttributeError:
                pass
        else:
            setattr(target, attribute, before)
    return leaks


def failure_text(nodeid: str, leaks: list[str]) -> str:
    return (
        f"{nodeid} left a unittest.mock stub installed after its patch exited, so "
        "every later test in this worker would have run against it (it has been put "
        "back now):\n  - "
        + "\n  - ".join(leaks)
        + "\nThe usual cause is monkeypatch.setattr on an attribute a patch()/"
        "patch.object() currently holds: monkeypatch records the stub as the "
        "original and reinstalls it on undo, after the patch has exited. Patch the "
        "attribute one way only (see tests/_stub_restore_guard.py)."
    )
