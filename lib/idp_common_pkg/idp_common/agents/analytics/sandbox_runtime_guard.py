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
- creating a socket or resolving a name from Python;
- the ``ctypes`` operations that raise an audit event, and importing the modules that
  load native code or start a sub-interpreter (:data:`REFUSED_IMPORTS`) once the
  guard is in place;
- loading code from data: unpickling anything that names a function or a class
  (every pickle reader looks such a name up through ``pickle.find_class``, whichever
  library calls it and however its pickle flag was set) and building a code object;
- walking the garbage collector's object lists, which is how a running program would
  find the hook to tamper with it, and replacing a function's code;
- reading or listing any file outside the directories the session needs (the
  working and temporary directories, the directories Python and the loaded libraries
  import from, matplotlib's data, font, configuration and cache directories, the
  time zone database, and the files in :data:`READABLE_FILES`), and always ``/proc``,
  ``/sys`` and ``/dev``; a path given to ``os.open`` that is not absolute, because it
  may be relative to a directory descriptor the guard cannot see, and a relative path
  given with a descriptor to the file changes in :data:`DIR_FD_POSITIONS`; writing a
  file anywhere but the working and temporary directories, writing a file Python
  would import or run (:data:`CODE_SUFFIXES`) anywhere, and changing directory.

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

⚠️ This is a guard inside the process the code runs in, not an isolation boundary.
Audit events do not cover every native operation, and ``ctypes`` is already loaded
in the session (numpy imports it). So the guard's refusals of native code and of the
network hold for code that cannot run arbitrary Python, which the two layers together
keep the analytics code from doing: the text check refuses evaluation and lookup by
name (``exec``, ``eval``, ``compile``, ``getattr``) and this guard refuses loading code
from data, which the text check cannot see. Code
that did run arbitrary Python could reach native code, through it the network the
session itself has, and could remove the guard. The boundary is the Code
Interpreter's own isolation. The guard narrows what a program that got past the text
check can do in that session to the data computation the tool exists for.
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
    # Loading code from data.
    "pickle.find_class",
    "code.__new__",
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

#: Event-name prefixes the hook refuses: every ``ctypes`` operation that raises an
#: audit event.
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

#: Files outside the readable directories that stay readable: the device files, and
#: the local time zone, which dateutil reads when no zone is named. Only reading them
#: is allowed; a write is refused as anywhere outside the working and temporary
#: directories.
READABLE_FILES = (*DEVICE_FILES, "/etc/localtime")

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
    "mimetypes",
    "zoneinfo",
)

#: For the events of file changes that take a directory descriptor, the positions of
#: the descriptors in the event's arguments (``-1`` when none was given). A path is
#: resolved against the working directory, so a relative path given with a descriptor
#: is refused, as for ``os.open``.
DIR_FD_POSITIONS = {
    "os.remove": (1,),
    "os.rmdir": (1,),
    "os.mkdir": (2,),
    "os.rename": (2, 3),
    "os.utime": (3,),
}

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
    try:
        # Reads the system's MIME type files now, while they are readable.
        sys.modules["mimetypes"].init()
    except Exception:
        pass
    refused_events = frozenset({events!r})
    refused_prefixes = tuple({prefixes!r})
    refused_imports = frozenset({imports!r})
    refused_dirs = tuple({dirs!r})
    readable_files = frozenset(os.path.realpath(p) for p in {readable!r})
    code_suffixes = tuple({suffixes!r})
    dir_fd_positions = {dir_fds!r}
    realpath = os.path.realpath
    fspath = os.fspath
    writable_roots = tuple(
        realpath(p) for p in (os.getcwd(), tempfile.gettempdir())
    )
    cwd = writable_roots[0]

    def _inside(path, roots):
        return any(path == r or path.startswith(r + "/") for r in roots)

    # Where the session's Python reads from: the import path, the directory of every
    # loaded module's top-level package (lazy imports and data files of the
    # libraries), matplotlib's data, font, configuration and cache directories and
    # the time zone database. Computed once, before the hook, from the process's own
    # state rather than from anything the analytics code says.
    _roots = set(writable_roots)
    _candidates = [p for p in sys.path if isinstance(p, str) and p.startswith("/")]
    for _module in list(sys.modules.values()):
        _file = getattr(_module, "__file__", None)
        if not isinstance(_file, str) or not _file.startswith("/"):
            continue
        _name = getattr(_module, "__name__", None)
        _dir = os.path.dirname(_file)
        if isinstance(_name, str) and "." in _name:
            _top = _dir
            _package = os.path.basename(_file).startswith("__init__.")
            for _ in range(_name.count(".") - (0 if _package else 1)):
                _top = os.path.dirname(_top)
            if os.path.basename(_top) == _name.split(".")[0]:
                _dir = _top
        _candidates.append(_dir)
    _mpl = sys.modules.get("matplotlib")
    if _mpl is not None:
        for _getter in ("get_data_path", "get_configdir", "get_cachedir"):
            try:
                _candidates.append(getattr(_mpl, _getter)())
            except Exception:
                pass
    _fonts = sys.modules.get("matplotlib.font_manager")
    _manager = getattr(_fonts, "fontManager", None)
    for _font in getattr(_manager, "ttflist", []) + getattr(_manager, "afmlist", []):
        _fname = getattr(_font, "fname", None)
        if isinstance(_fname, str) and _fname.startswith("/"):
            _candidates.append(os.path.dirname(_fname))
    _zoneinfo = sys.modules.get("zoneinfo")
    _candidates += [p for p in getattr(_zoneinfo, "TZPATH", ()) if p.startswith("/")]
    for _candidate in _candidates:
        _resolved_root = realpath(_candidate)
        if _resolved_root != "/" and not _inside(_resolved_root, refused_dirs):
            _roots.add(_resolved_root)
    readable_roots = tuple(sorted(_roots))
    write_flags = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC

    def _refuse(what):
        raise PermissionError(
            what + " is not available to analytics code in this sandbox"
        )

    def _text(path):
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
        return path

    def _resolved(path):
        path = _text(path)
        if path is None:
            return None
        if not path.startswith("/"):
            path = cwd + "/" + path
        return realpath(path)

    def _check_path(path, writing):
        resolved = _resolved(path)
        if resolved is None:
            return
        action = "Writing " if writing else "Reading "
        if resolved in readable_files:
            if writing:
                _refuse(action + resolved)
            return
        if _inside(resolved, refused_dirs) or not _inside(resolved, readable_roots):
            _refuse(action + resolved)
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
            if mode is None:
                # os.open, which may be relative to a directory descriptor
                # (dir_fd, or an opener) that the event does not carry.
                text = _text(path)
                if text is not None and not text.startswith("/"):
                    _refuse("os.open of a relative path")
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
            for position in dir_fd_positions.get(event, ()):
                if len(args) > position and args[position] not in (None, -1):
                    for arg in args[:2]:
                        text = _text(arg)
                        if text is not None and not text.startswith("/"):
                            _refuse(event + " of a path relative to a descriptor")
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
    readable=READABLE_FILES,
    dir_fds=DIR_FD_POSITIONS,
    suffixes=CODE_SUFFIXES,
    replaced=REPLACED_FUNCTIONS,
    failed=INSTALL_FAILED_MESSAGE,
)


def guarded_code(code: str) -> str:
    """``code`` preceded by the guard, as sent to the Code Interpreter."""
    return GUARD_SOURCE + "\n" + code
