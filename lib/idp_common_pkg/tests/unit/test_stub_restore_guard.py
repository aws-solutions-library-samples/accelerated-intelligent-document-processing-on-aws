# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The guard in tests/_stub_restore_guard.py reports a stub that outlives its patch.

Each test drives the guard directly and drains it with ``take_leaks()`` before
its own teardown, so the conftest hook that fails a leaking test sees nothing.
"""

import sys
import types
from unittest import mock

import pytest

from tests import _stub_restore_guard as guard


def _real():
    return "real"


def _stub():
    return "stub"


class Target:
    def method(self):
        return "real"


@pytest.fixture
def module_target(monkeypatch):
    """A throwaway module importable by dotted name, for string-form patches."""
    mod = types.ModuleType("stub_restore_guard_probe")
    mod.func = _real
    monkeypatch.setitem(sys.modules, mod.__name__, mod)
    guard.take_leaks()
    yield mod
    guard.take_leaks()


def _original_method():
    return Target.__dict__["method"]


@pytest.mark.unit
def test_monkeypatch_inside_a_patch_is_reported_and_repaired():
    """The #2469 shape: monkeypatch records the stub as the original."""
    original = _original_method()
    mp = pytest.MonkeyPatch()
    with mock.patch.object(Target, "method", _stub):
        mp.setattr(Target, "method", lambda self: "test")
    mp.undo()
    assert Target.__dict__["method"] is _stub  # the leak, without the guard
    leaks = guard.take_leaks()
    assert len(leaks) == 1 and "Target.method" in leaks[0], leaks
    assert Target.__dict__["method"] is original
    assert Target().method() == "real"


@pytest.mark.unit
def test_monkeypatch_outside_a_patch_is_not_reported():
    original = _original_method()
    mp = pytest.MonkeyPatch()
    mp.setattr(Target, "method", lambda self: "test")
    with mock.patch.object(Target, "method", _stub):
        pass
    mp.undo()
    assert guard.take_leaks() == []
    assert Target.__dict__["method"] is original


@pytest.mark.unit
def test_a_string_target_patch_started_and_stopped(module_target):
    mp = pytest.MonkeyPatch()
    patcher = mock.patch("stub_restore_guard_probe.func", _stub)
    patcher.start()
    mp.setattr("stub_restore_guard_probe.func", lambda: "test")
    patcher.stop()
    mp.undo()
    leaks = guard.take_leaks()
    assert len(leaks) == 1 and "func" in leaks[0], leaks
    assert module_target.func is _real


@pytest.mark.unit
def test_a_hand_written_restore_that_captured_the_stub_is_reported(module_target):
    """Who put the stub back does not matter, only that it is back."""
    with mock.patch.object(module_target, "func", _stub):
        saved = module_target.func
    module_target.func = saved
    assert len(guard.take_leaks()) == 1
    assert module_target.func is _real


@pytest.mark.unit
def test_patch_multiple_reports_each_attribute(module_target):
    module_target.other = _real
    mp = pytest.MonkeyPatch()
    with mock.patch.multiple(module_target, func=_stub, other=_stub):
        mp.setattr(module_target, "func", lambda: "test")
        mp.setattr(module_target, "other", lambda: "test")
    mp.undo()
    leaks = guard.take_leaks()
    assert len(leaks) == 2, leaks
    assert module_target.func is _real and module_target.other is _real


@pytest.mark.unit
def test_a_created_attribute_put_back_is_removed(module_target):
    mp = pytest.MonkeyPatch()
    with mock.patch.object(module_target, "created", _stub, create=True):
        mp.setattr(module_target, "created", lambda: "test")
    mp.undo()
    assert len(guard.take_leaks()) == 1
    assert not hasattr(module_target, "created")


@pytest.mark.unit
def test_the_same_stub_held_by_a_still_active_patch_is_not_reported(module_target):
    """A later patch, still active, that installed the very same object."""
    with mock.patch.object(module_target, "func", _stub):
        pass
    later = mock.patch.object(module_target, "func", _stub)
    later.start()
    try:
        assert module_target.func is _stub
        assert guard.take_leaks() == []
    finally:
        later.stop()
    assert guard.take_leaks() == []
    assert module_target.func is _real


@pytest.mark.unit
def test_a_mock_stub_is_reported(module_target):
    """The default ``patch`` stub, a MagicMock, is the common case."""
    mp = pytest.MonkeyPatch()
    with mock.patch.object(module_target, "func") as stub:
        mp.setattr(module_target, "func", lambda: "test")
    mp.undo()
    assert module_target.func is stub
    assert len(guard.take_leaks()) == 1
    assert module_target.func is _real


@pytest.mark.unit
def test_a_plain_value_stub_is_not_judged(module_target):
    """The stated residual: identity of a plain value proves nothing."""
    module_target.flag = False
    mp = pytest.MonkeyPatch()
    with mock.patch.object(module_target, "flag", True):
        mp.setattr(module_target, "flag", False)
    mp.undo()
    assert module_target.flag is True  # leaked, and not reported
    assert guard.take_leaks() == []


@pytest.mark.unit
def test_failure_text_names_the_test_and_the_attribute():
    text = guard.failure_text("tests/x.py::test_y", ["Target.method is still <stub>"])
    assert "tests/x.py::test_y" in text and "Target.method" in text


@pytest.mark.unit
def test_install_is_idempotent():
    enter = mock._patch.__enter__
    guard.install()
    assert mock._patch.__enter__ is enter


@pytest.mark.unit
def test_the_real_value_patched_back_under_an_outer_monkeypatch_is_not_reported(
    module_target,
):
    """An outer monkeypatch holds a stand-in, a patch puts the real value back for
    one call, and the outer undo rightly leaves the real value."""
    mp = pytest.MonkeyPatch()
    mp.setattr(module_target, "func", _stub)
    with mock.patch.object(module_target, "func", _real):
        pass
    mp.undo()
    assert module_target.func is _real
    assert guard.take_leaks() == []


@pytest.mark.unit
def test_the_conftest_teardown_hook_fails_a_test_that_leaks(module_target):
    """The wiring: the root conftest's teardown hook turns a leak into a failure,
    for a test with another one after it (not only for the last in a worker)."""
    import tests.conftest as root_conftest

    class _Item:
        nodeid = "tests/unit/example.py::test_leaks"

    hook = root_conftest.pytest_runtest_teardown(_Item(), _Item())
    next(hook)
    mp = pytest.MonkeyPatch()
    with mock.patch.object(module_target, "func", _stub):
        mp.setattr(module_target, "func", lambda: "test")
    mp.undo()
    with pytest.raises(pytest.fail.Exception, match="test_leaks left a unittest.mock"):
        hook.send(None)
    assert module_target.func is _real


@pytest.mark.unit
def test_an_instance_attribute_leak_is_repaired_by_removing_it():
    """The instance had no value of its own, so the repair must not leave one
    (a bound method in its __dict__ would shadow later patches of the class)."""
    instance = Target()
    mp = pytest.MonkeyPatch()
    with mock.patch.object(instance, "method", _stub):
        mp.setattr(instance, "method", lambda: "test")
    mp.undo()
    assert vars(instance) == {"method": _stub}
    assert len(guard.take_leaks()) == 1
    assert vars(instance) == {}
    assert instance.method() == "real"
