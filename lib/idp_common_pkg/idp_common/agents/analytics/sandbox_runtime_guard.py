# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
A run-time guard installed in the Code Interpreter session before analytics code runs.

:func:`~idp_common.agents.analytics.sandbox_code_checks.check_sandbox_code` reads the
text of the code. What the code does once it runs, including anything it builds from
data or evaluates while running, is outside what a text check can see. This module
adds a second layer inside the session's Python process itself: a
:func:`sys.addaudithook` hook that refuses, whatever code asks for it,

- starting or signalling a process (``os.system``, ``subprocess``, ``os.fork``,
  ``os.exec*``, ``os.posix_spawn``, ``pty``, ``os.kill``), including the
  ``_posixsubprocess.fork_exec`` call that raises no audit event of its own, which is
  replaced by a function that refuses;
- creating a socket or resolving a name, so the code has no network access at all;
- native code and memory access through ``ctypes``, and importing the modules that
  load native code or start a sub-interpreter (:data:`REFUSED_IMPORTS`) once the
  guard is in place;
- walking the garbage collector's object lists, which is how a running program would
  find the hook to tamper with it, and replacing a function's code;
- reading or listing ``/proc``, ``/sys`` and ``/dev`` (other than the few device files
  in :data:`DEVICE_FILES`), writing a file anywhere but the session's working
  directory and temporary directory, writing a file Python would import or run
  (:data:`CODE_SUFFIXES`) anywhere, and changing directory.

Each refusal raises :class:`PermissionError`, so a library that tries something
optional (a font lookup through a subprocess, a bytecode cache write) degrades the
way it would on a read-only system, and the code itself sees an ordinary error.

The guard is the first part of every ``executeCode`` call the analytics agent makes
(:func:`guarded_code`), not a call made once per session: if the session's Python
process is restarted, the next call installs the guard again before any of the
analytics code runs. It installs the hook once per process and is otherwise a no-op.
If the hook cannot be installed, the call raises before the analytics code runs.

The data, charting and computation libraries the analytics code may import are
imported before the hook is added, so their own import-time work is not refused.

⚠️ This is a guard inside the process the code runs in, not an isolation boundary:
code that can corrupt the interpreter's memory could remove it. The boundary is the
Code Interpreter's own isolation. The guard narrows what a program that got past the
text check can do in that session to the data computation the tool exists for.
"""

from __future__ import annotations

#: The events the hook refuses whatever their arguments.
REFUSED_EVENTS = (
    # Processes.
    "os.system",
    "os.exec",
    "os.fork",
    "os.forkpty",
    "os.posix_spawn",
    "os.spawn",
    "os.startfile",
    "os.kill",
    "os.killpg",
    "signal.pthread_kill",
    "subprocess.Popen",
    "pty.spawn",
    # Network.
    "socket.__new__",
    "socket.bind",
    "socket.connect",
    "socket.getaddrinfo",
    "socket.gethostbyaddr",
    "socket.gethostbyname",
    "socket.gethostname",
    "socket.getnameinfo",
    "socket.sendmsg",
    "socket.sendto",
    "socket.sethostname",
    "urllib.Request",
    "http.client.connect",
    "ftplib.connect",
    "smtplib.connect",
    "poplib.connect",
    "imaplib.open",
    "nntplib.connect",
    "telnetlib.Telnet.open",
    "webbrowser.open",
    # Finding and changing running code.
    "gc.get_objects",
    "gc.get_referrers",
    "gc.get_referents",
    "sys._current_frames",
    "sys._current_exceptions",
    "sys.setprofile",
    "sys.settrace",
    "sys.monitoring.register_callback",
    # Filesystem changes that would move a later check.
    "os.chdir",
    "os.chroot",
    "os.symlink",
    "os.link",
    "os.chmod",
    "os.chown",
    "shutil.chown",
    "os.mknod",
    "os.mkfifo",
)

#: Event-name prefixes the hook refuses: every ``ctypes`` operation.
REFUSED_EVENT_PREFIXES = ("ctypes.",)

#: Modules the code may not import once the guard is installed, because they load
#: native code, start a process, or start a sub-interpreter that carries none of the
#: process's audit hooks.
REFUSED_IMPORTS = (
    "_posixsubprocess",
    "ctypes",
    "_ctypes",
    "cffi",
    "_cffi_backend",
    "_xxsubinterpreters",
    "_xxinterpchannels",
    "_interpreters",
    "_interpchannels",
    "_interpqueues",
    "_testcapi",
    "_testinternalcapi",
    "_testmultiphase",
    "_testsinglephase",
    "_lsprof",
    "_tracemalloc",
    "faulthandler",
    "_multiprocessing",
    "_posixshmem",
)

#: Directories the code may not read, list or write.
REFUSED_DIRECTORIES = ("/proc", "/sys", "/dev")

#: File suffixes the code may not write anywhere, because Python would import or run
#: such a file when a process starts in, or imports from, the directory holding it.
CODE_SUFFIXES = (".py", ".pyc", ".pyo", ".pyw", ".pth", ".so", ".pyd")

#: Device files that stay readable, because the standard library and the data
#: libraries open them.
DEVICE_FILES = ("/dev/null", "/dev/urandom", "/dev/random", "/dev/zero")

#: Functions replaced by one that refuses, in modules already imported when the
#: guard is installed. ``_posixsubprocess.fork_exec`` starts a process and raises no
#: audit event; the sub-interpreter entry points start an interpreter the hook does
#: not apply to.
REPLACED_FUNCTIONS = {
    "_posixsubprocess": ("fork_exec",),
    "_xxsubinterpreters": ("create", "run_string", "exec", "run_func"),
    "_interpreters": ("create", "run_string", "exec", "run_func", "call"),
}

#: Modules imported before the hook is added, so their import-time work (loading
#: native extensions, building font caches) is done while nothing is refused.
PRELOADED_MODULES = (
    "numpy",
    "pandas",
    "matplotlib",
    "matplotlib.pyplot",
    "scipy",
    "scipy.stats",
    "seaborn",
)

#: Set in ``sys`` once the hook is in place in a process.
SENTINEL = "_idp_analytics_guard_installed"

#: Printed when installing the guard fails; the call then raises before the code.
INSTALL_FAILED_MESSAGE = "The analytics sandbox guard could not be installed."

_GUARD_TEMPLATE = """
def _idp_install_analytics_guard():
    import sys
    if getattr(sys, {sentinel!r}, False):
        return
    import os
    import importlib
    import tempfile
    for _name in {preloaded!r}:
        try:
            importlib.import_module(_name)
        except Exception:
            pass
    refused_events = frozenset({events!r})
    refused_prefixes = tuple({prefixes!r})
    refused_imports = frozenset({imports!r})
    refused_dirs = tuple({dirs!r})
    device_files = frozenset({devices!r})
    code_suffixes = tuple({suffixes!r})
    writable_roots = tuple(
        os.path.realpath(p) for p in (os.getcwd(), tempfile.gettempdir())
    )
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC
    realpath = os.path.realpath
    fspath = os.fspath
    cwd = writable_roots[0]

    def _refuse(what):
        raise PermissionError(
            what + " is not available to analytics code in this sandbox"
        )

    def _inside(path, roots):
        return any(path == r or path.startswith(r + "/") for r in roots)

    def _resolved(path):
        if isinstance(path, int):
            return None
        try:
            path = fspath(path)
        except TypeError:
            return None
        if isinstance(path, bytes):
            path = path.decode("utf-8", "surrogateescape")
        if type(path) is not str:
            path = str.__str__(path)
        if not path.startswith("/"):
            path = cwd + "/" + path
        return realpath(path)

    def _check_path(path, writing):
        resolved = _resolved(path)
        if resolved is None:
            return
        if _inside(resolved, refused_dirs) and resolved not in device_files:
            _refuse("Reading " + resolved)
        if writing and (
            not _inside(resolved, writable_roots)
            or resolved.lower().endswith(code_suffixes)
            or "/__pycache__" in resolved
        ):
            _refuse("Writing " + resolved)

    def _hook(event, args):
        if event in refused_events or event.startswith(refused_prefixes):
            _refuse(event)
        if event == "open":
            path, mode, flags = (tuple(args) + (None, None, None))[:3]
            if isinstance(mode, str):
                writing = any(c in mode for c in "wax+")
            elif isinstance(flags, int):
                writing = bool(flags & write_flags)
            else:
                writing = False
            _check_path(path, writing)
        elif event in ("os.listdir", "os.scandir"):
            if args and args[0] is not None:
                _check_path(args[0], False)
        elif event in (
            "os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.truncate",
            "os.utime", "shutil.rmtree", "shutil.move", "shutil.copyfile",
            "shutil.copytree",
        ):
            for arg in args[:2]:
                if isinstance(arg, (str, bytes)) or hasattr(arg, "__fspath__"):
                    _check_path(arg, True)
        elif event == "import":
            name = args[0] if args else ""
            if isinstance(name, str) and name.split(".")[0] in refused_imports:
                _refuse("Importing " + name)
        elif event == "object.__setattr__":
            if len(args) > 1 and args[1] in ("__code__", "__globals__"):
                _refuse("Replacing a function's code")

    for _module_name, _functions in {replaced!r}.items():
        _module = sys.modules.get(_module_name)
        if _module is None:
            continue
        for _function in _functions:
            if hasattr(_module, _function):
                def _refused(*_args, _what=_module_name + "." + _function, **_kw):
                    _refuse(_what)
                setattr(_module, _function, _refused)

    sys.addaudithook(_hook)
    setattr(sys, {sentinel!r}, True)


try:
    _idp_install_analytics_guard()
except Exception:
    print({failed!r})
    raise
finally:
    del _idp_install_analytics_guard
"""

#: The guard's source, run at the start of every analytics ``executeCode`` call.
GUARD_SOURCE = _GUARD_TEMPLATE.format(
    sentinel=SENTINEL,
    preloaded=PRELOADED_MODULES,
    events=REFUSED_EVENTS,
    prefixes=REFUSED_EVENT_PREFIXES,
    imports=REFUSED_IMPORTS,
    dirs=REFUSED_DIRECTORIES,
    devices=DEVICE_FILES,
    suffixes=CODE_SUFFIXES,
    replaced=REPLACED_FUNCTIONS,
    failed=INSTALL_FAILED_MESSAGE,
)


def guarded_code(code: str) -> str:
    """``code`` preceded by the guard, as sent to the Code Interpreter."""
    return GUARD_SOURCE + "\n" + code
