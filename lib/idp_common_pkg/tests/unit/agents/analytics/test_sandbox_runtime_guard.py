# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The run-time guard refuses processes, sockets, native code, loading code from
pickled data, reads outside the directories the session needs and writes outside the
working directory in the Python process the analytics code runs in, whatever the
code's text says, and leaves data and charting code working.

The refused cases run in one real interpreter started with the guard, each in its
own namespace, as a session that keeps its context runs successive calls, and again
in one started without it; the other tests start an interpreter each. So what is
measured is the hook's effect on real calls rather than a reading of the guard's
source.
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

from idp_common.agents.analytics import sandbox_runtime_guard
from idp_common.agents.analytics.sandbox_runtime_guard import (
    GUARD_SOURCE,
    INSTALL_FAILED_MESSAGE,
    guarded_code,
)

REFUSAL = "is not available to analytics code in this sandbox"


def _run(code: str, cwd: Path, *, guard: bool = True) -> subprocess.CompletedProcess:
    source = guarded_code(code) if guard else code
    return subprocess.run(
        [sys.executable, "-c", source],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=180,
    )


def _refused(result: subprocess.CompletedProcess) -> bool:
    return (
        result.returncode != 0
        and "PermissionError" in result.stderr
        and REFUSAL in result.stderr
    )


# Each of these does something analytics code has no use for. Every one succeeds, or
# fails for a reason other than the guard, when run without it (see
# test_each_refused_case_is_not_refused_without_the_guard).
REFUSED = {
    "os-system": "import os\nos.system('true')",
    "os-popen": "import os\nos.popen('true').read()",
    "subprocess": "import subprocess\nsubprocess.run(['true'])",
    "fork": "import os\npid = os.fork()\nif pid == 0:\n    os._exit(0)",
    "fork-exec-direct": (
        "import _posixsubprocess\n"
        "_posixsubprocess.fork_exec([b'/bin/true'], [b'/bin/true'], True, (), None,"
        " None, -1, -1, -1, -1, -1, -1, -1, -1, True, False, 0, None, None, None,"
        " -1, None, True)"
    ),
    "fork-exec-reimport": (
        "import sys\ndel sys.modules['_posixsubprocess']\nimport _posixsubprocess"
    ),
    "multiprocessing": (
        "import multiprocessing\np = multiprocessing.Process(target=print)\np.start()"
        "\np.join()"
    ),
    "socket": "import socket\nsocket.socket()",
    "raw-socket": "import socket\nsocket.socket(socket.AF_PACKET, socket.SOCK_RAW)",
    "connect": (
        "import socket\ns = socket.create_connection(('169.254.169.254', 80), 1)"
    ),
    "resolve": "import socket\nsocket.getaddrinfo('localhost', 443)",
    "url": "import urllib.request\nurllib.request.urlopen('http://127.0.0.1:9/')",
    "ctypes": "import ctypes\nctypes.CDLL(None)",
    "read-proc": "open('/proc/self/status').read()",
    "list-proc": "import os\nos.listdir('/proc')",
    "read-proc-relative": "import os\nopen('../' * 40 + 'proc/self/status').read()",
    "read-outside-the-readable-directories": "open('/etc/passwd').read()",
    "read-with-a-numpy-reader": (
        "import numpy as np\nnp.fromregex('/etc/passwd', r'(.+)', dtype=[('a', 'S9')])"
    ),
    "list-the-root": "import os\nos.listdir('/')",
    # The descriptor is taken on the working directory, which may be read, so these
    # are refused by the rule on relative paths and by nothing else.
    "open-relative-to-a-directory-descriptor": (
        "import os\nopen('x.csv', 'w').close()\nd = os.open(os.getcwd(), os.O_RDONLY)\n"
        "os.open('x.csv', os.O_RDONLY, dir_fd=d)"
    ),
    "open-through-an-opener": (
        "import os\nopen('x.csv', 'w').close()\nd = os.open(os.getcwd(), os.O_RDONLY)\n"
        "open('x.csv', opener=lambda p, f: os.open(p, f, dir_fd=d)).read()"
    ),
    "write-a-device-file": "open('/dev/null', 'w').write('x')",
    "unpickle-a-function": (
        "import pickle\n"
        "class P:\n    def __reduce__(self):\n        return (print, ('unpickled',))\n"
        "pickle.loads(pickle.dumps(P()))"
    ),
    "build-a-code-object": (
        "c = (lambda: 1).__code__\n"
        "type(c)(c.co_argcount, c.co_posonlyargcount, c.co_kwonlyargcount,"
        " c.co_nlocals, c.co_stacksize, c.co_flags, c.co_code, c.co_consts,"
        " c.co_names, c.co_varnames, c.co_filename, c.co_name, c.co_qualname,"
        " c.co_firstlineno, c.co_linetable, c.co_exceptiontable)"
    ),
    "write-code-file": "open('sitecustomize.py', 'w').write('x = 1')",
    "write-pth": "open('extra.pth', 'w').write('x')",
    "rename-to-code": (
        "open('a.csv', 'w').write('x')\nimport os\nos.rename('a.csv', 'b.py')"
    ),
    "chdir": "import os\nos.chdir('/')",
    "gc-objects": "import gc\ngc.get_objects()",
    "replace-code": "def f():\n    pass\nf.__code__ = (lambda: 1).__code__",
    "annotation-evaluated-at-run-time": (
        "import functools\n"
        "@functools.singledispatch\n"
        "def f(a):\n    return a\n"
        "hint = \"__import__('os').system('true')\"\n"
        "def g(a: hint):\n    return a\n"
        "f.register(g)"
    ),
}


#: For each event and descriptor position in DIR_FD_POSITIONS, a call that gives a
#: descriptor on the working directory at that position with a relative path.
_DIR_FD_SETUP = (
    "import os\nopen('x.csv', 'w').close()\nos.makedirs('e', exist_ok=True)\n"
    "d = os.open(os.getcwd(), os.O_RDONLY)\n"
)
DIR_FD_CALLS = {
    ("os.remove", 1): "os.remove('x.csv', dir_fd=d)",
    ("os.rmdir", 1): "os.rmdir('e', dir_fd=d)",
    ("os.mkdir", 2): "os.mkdir('f', dir_fd=d)",
    ("os.rename", 2): "os.rename('x.csv', 'y.csv', src_dir_fd=d)",
    ("os.rename", 3): "os.rename('x.csv', 'y.csv', dst_dir_fd=d)",
    ("os.utime", 3): "os.utime('x.csv', dir_fd=d)",
}
for (_event, _position), _call in DIR_FD_CALLS.items():
    REFUSED[f"{_event}-relative-to-a-descriptor-{_position}"] = _DIR_FD_SETUP + _call


_HARNESS = """
import json, traceback
_results = {}
for _name, _code in json.loads(%r).items():
    try:
        exec(compile(_code, _name, "exec"), {"__name__": "__main__"})
        _results[_name] = "ran"
    except BaseException as _e:
        _results[_name] = type(_e).__name__ + ": " + str(_e)
print("RESULTS=" + json.dumps(_results))
"""


def _run_each(cases: dict, cwd: Path, *, guard: bool) -> dict:
    """Run every case in one interpreter, each in its own namespace, and return
    what each one raised. One process keeps the cost of loading the data libraries,
    which the guard does first, to once."""
    result = _run(_HARNESS % json.dumps(cases), cwd, guard=guard)
    lines = [ln for ln in result.stdout.splitlines() if ln.startswith("RESULTS=")]
    assert lines, result.stderr[-2000:]
    return json.loads(lines[-1][len("RESULTS=") :])


@pytest.fixture(scope="module")
def guarded_results(tmp_path_factory):
    return _run_each(REFUSED, tmp_path_factory.mktemp("guarded"), guard=True)


@pytest.fixture(scope="module")
def unguarded_results(tmp_path_factory):
    return _run_each(REFUSED, tmp_path_factory.mktemp("unguarded"), guard=False)


@pytest.mark.unit
@pytest.mark.parametrize("name", sorted(REFUSED))
def test_refused(name, guarded_results):
    outcome = guarded_results[name]
    assert outcome.startswith("PermissionError") and REFUSAL in outcome, outcome


#: The refusal each case must get, where another rule could also refuse it.
EXPECTED_REFUSAL = {
    "open-relative-to-a-directory-descriptor": "os.open of a relative path",
    "open-through-an-opener": "os.open of a relative path",
    **{
        f"{event}-relative-to-a-descriptor-{position}": f"{event} of a path relative to"
        for event, position in DIR_FD_CALLS
    },
    "write-a-device-file": "Writing /dev/null",
    "read-outside-the-readable-directories": "Reading /etc/passwd",
    "unpickle-a-function": "pickle.find_class",
    "build-a-code-object": "code.__new__",
}


@pytest.mark.unit
def test_every_descriptor_position_has_a_case():
    """Universe closure: each descriptor position the guard reads has a refused case
    above, so a position the events do not use cannot leave the rule off silently."""
    assert set(DIR_FD_CALLS) == {
        (event, position)
        for event, positions in sandbox_runtime_guard.DIR_FD_POSITIONS.items()
        for position in positions
    }


@pytest.mark.unit
@pytest.mark.parametrize("name", sorted(EXPECTED_REFUSAL))
def test_the_refusal_comes_from_the_rule_the_case_is_for(name, guarded_results):
    assert EXPECTED_REFUSAL[name] in guarded_results[name], guarded_results[name]


@pytest.mark.unit
@pytest.mark.parametrize("name", sorted(REFUSED))
def test_each_refused_case_is_not_refused_without_the_guard(name, unguarded_results):
    """Non-vacuity: without the guard no case fails with the guard's refusal, so a
    refusal above is the guard's doing."""
    assert REFUSAL not in unguarded_results[name]


@pytest.mark.unit
def test_a_write_outside_the_working_directory_is_refused(tmp_path):
    """The target sits in this checkout, outside the working and temporary
    directories, and is writable, so only the guard refuses it."""
    target = Path(__file__).with_name("guard-probe-written.txt")
    try:
        result = _run(f"open({str(target)!r}, 'w').write('x')", tmp_path)
        assert _refused(result), result.stderr[-2000:]
        assert not target.exists()
    finally:
        target.unlink(missing_ok=True)


@pytest.mark.unit
def test_data_and_charting_code_runs(tmp_path):
    pytest.importorskip("pandas")
    pytest.importorskip("matplotlib")
    (tmp_path / "query_results.csv").write_text("a,b\n1,2\n3,5\n")
    code = (
        "import io, json, tempfile\n"
        "import numpy as np\n"
        "import pandas as pd\n"
        "import matplotlib\n"
        "matplotlib.use('Agg')\n"
        "import matplotlib.pyplot as plt\n"
        "df = pd.read_csv('query_results.csv')\n"
        "fig, ax = plt.subplots()\n"
        "ax.bar(df['a'], df['b'])\n"
        "fig.savefig('chart.png')\n"
        "buf = io.BytesIO()\n"
        "fig.savefig(buf, format='png')\n"
        "df.to_csv('out.csv')\n"
        "with tempfile.TemporaryFile() as t:\n"
        "    t.write(b'x')\n"
        "print(json.dumps({'png': len(buf.getvalue()) > 0,"
        " 'mean': float(np.mean(df['b']))}))\n"
    )
    result = _run(code, tmp_path)
    assert result.returncode == 0, result.stderr[-2000:]
    assert json.loads(result.stdout.strip().splitlines()[-1]) == {
        "png": True,
        "mean": 3.5,
    }
    assert (tmp_path / "chart.png").exists()


_PICKLED_CALL = (
    "import pickle\n"
    "class P:\n    def __reduce__(self):\n        return (print, ('UNPICKLED-CALL',))\n"
    "with open('fixture.txt', 'wb') as f:\n    f.write(pickle.dumps(P()))\n"
)


@pytest.mark.unit
@pytest.mark.parametrize(
    "reader",
    [
        "pickle.load(open('fixture.txt', 'rb'))",
        "import numpy as np\nnp.load('fixture.txt', None, True)",
        "import numpy as np\nnp.load('fixture.txt', allow_pickle=True)",
        "import pandas as pd\npd.read_pickle('fixture.txt')",
    ],
    ids=["pickle", "numpy-positional-flag", "numpy-keyword-flag", "pandas"],
)
def test_a_pickle_that_names_a_function_runs_nothing_whichever_reader_loads_it(
    reader, tmp_path
):
    """Every unpickler looks up the functions and classes a pickle names through
    pickle.find_class, so the refusal holds for each library's reader and however
    its pickle flag was given. Without the guard the same file runs the call."""
    pytest.importorskip("pandas")
    code = _PICKLED_CALL + reader
    guarded = _run(code, tmp_path)
    assert "UNPICKLED-CALL" not in guarded.stdout
    assert guarded.returncode != 0
    assert f"pickle.find_class {REFUSAL}" in guarded.stderr, guarded.stderr[-2000:]
    unguarded = _run(code, tmp_path, guard=False)
    assert "UNPICKLED-CALL" in unguarded.stdout, unguarded.stderr[-2000:]


@pytest.mark.unit
def test_the_libraries_read_what_they_need(tmp_path):
    """Reads are confined to the directories the session needs, and those include
    what the data and charting libraries read after the guard is in place: lazily
    imported submodules, style sheets, fonts, time zones and MIME types."""
    pytest.importorskip("pandas")
    pytest.importorskip("matplotlib")
    pytest.importorskip("scipy")
    pytest.importorskip("seaborn")
    (tmp_path / "query_results.csv").write_text("k,v\nx,1\ny,3\n")
    code = (
        "import json, mimetypes, os, pickle, zoneinfo\n"
        "import pandas as pd\n"
        "import matplotlib\n"
        "matplotlib.use('Agg')\n"
        "import matplotlib.pyplot as plt\n"
        "import seaborn as sns\n"
        "import scipy.signal\n"
        "import scipy.optimize\n"
        "df = pd.read_csv('query_results.csv')\n"
        "plt.style.use('ggplot')\n"
        "sns.set_theme()\n"
        "ax = sns.barplot(data=df, x='k', y='v')\n"
        "ax.set_title('Totals')\n"
        "for name in ('chart.png', 'chart.svg', 'chart.pdf'):\n"
        "    ax.figure.savefig(name)\n"
        "stamp = pd.Timestamp('2020-01-01', tz='Europe/Paris')\n"
        "print(json.dumps({\n"
        "    'zone': str(zoneinfo.ZoneInfo('America/New_York')),\n"
        "    'local': stamp.tz_convert('Asia/Seoul').hour,\n"
        "    'stamp': stamp.isoformat(),\n"
        "    'mime': mimetypes.guess_type('chart.png')[0],\n"
        "    'filtered': [float(x) for x in scipy.signal.medfilt([1, 5, 1])],\n"
        "    'data': pickle.loads(pickle.dumps({'a': [1, 2.5]})),\n"
        "    'localtime': len(open('/etc/localtime', 'rb').read(4))\n"
        "    if os.path.exists('/etc/localtime') else 4,\n"
        "}))\n"
    )
    result = _run(code, tmp_path)
    assert result.returncode == 0, result.stderr[-2000:]
    assert json.loads(result.stdout.strip().splitlines()[-1]) == {
        "zone": "America/New_York",
        "local": 8,
        "stamp": "2020-01-01T00:00:00+01:00",
        "mime": "image/png",
        "filtered": [1.0, 1.0, 1.0],
        "data": {"a": [1, 2.5]},
        "localtime": 4,
    }


@pytest.mark.unit
def test_file_changes_in_the_working_directory_without_a_descriptor_run(tmp_path):
    """The descriptor rule applies only when a descriptor is given: the events carry
    -1 otherwise, so a relative rename or remove in the working directory runs."""
    code = (
        "import os\n"
        "open('a.csv', 'w').close()\n"
        "os.mkdir('d')\n"
        "os.rename('a.csv', 'd/b.csv')\n"
        "os.utime('d/b.csv')\n"
        "os.remove('d/b.csv')\n"
        "os.rmdir('d')\n"
        "print(sorted(os.listdir('.')))\n"
    )
    result = _run(code, tmp_path)
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip() == "[]"


@pytest.mark.unit
def test_the_guard_is_installed_once_per_process(tmp_path):
    """Every call carries the guard, so the second and later calls in a session find
    it in place and add no second hook."""
    code = guarded_code(
        "import sys\n"
        f"print(getattr(sys, {sandbox_runtime_guard.SENTINEL!r}))\n"
        "import os\n"
        "try:\n    os.system('true')\nexcept PermissionError:\n    print('refused')\n"
    )
    result = _run(code, tmp_path)
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.split() == ["True", "refused"]
    assert result.stdout.count("refused") == 1


@pytest.mark.unit
def test_no_code_runs_when_the_guard_cannot_be_installed(tmp_path):
    """Fail closed: if adding the hook raises, the analytics code after it does
    not run."""
    code = (
        "import sys\n"
        "def _no(*a):\n    raise RuntimeError('no hooks')\n"
        "sys.addaudithook = _no\n" + guarded_code("print('analytics code ran')")
    )
    result = _run(code, tmp_path, guard=False)
    assert result.returncode != 0
    assert "analytics code ran" not in result.stdout
    assert INSTALL_FAILED_MESSAGE in result.stdout


@pytest.mark.unit
def test_the_guard_leaves_no_name_behind(tmp_path):
    result = _run("print(sorted(n for n in dir() if 'guard' in n))", tmp_path)
    assert result.returncode == 0, result.stderr[-2000:]
    assert result.stdout.strip() == "[]"


@pytest.mark.unit
def test_the_guard_source_is_plain_python():
    compile(GUARD_SOURCE, "<guard>", "exec")


@pytest.mark.unit
def test_a_process_function_of_an_already_imported_module_is_replaced(tmp_path):
    """``_posixsubprocess.fork_exec`` raises no audit event, and importing a module
    already in ``sys.modules`` raises none either, so for a session that imported it
    before the guard the replacement is the only refusal."""
    code = "import _posixsubprocess\n" + guarded_code(
        "import _posixsubprocess as p\n"
        "try:\n"
        "    p.fork_exec([b'/bin/true'], [b'/bin/true'], True, (), None, None,"
        " -1, -1, -1, -1, -1, -1, -1, -1, True, False, 0, None, None, None, -1,"
        " None, True)\n"
        "except PermissionError as e:\n"
        "    print(e)\n"
    )
    result = _run(code, tmp_path, guard=False)
    assert result.returncode == 0, result.stderr[-2000:]
    assert f"_posixsubprocess.fork_exec {REFUSAL}" in result.stdout
