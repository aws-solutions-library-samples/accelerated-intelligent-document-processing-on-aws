# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Run a bytecode script under this interpreter, writing CPython 3.12 ``.pyc`` names.

    python3.x pyc_312_standin.py <script> <args...>

The engine tests stand this interpreter in for the CPython 3.12 bytecode compiler
(``python_build.find_compiler`` is patched). On 3.12 that is the real thing. On any
other minor version ``py_compile`` would name each file ``cpython-3XX.pyc`` and
stamp that version's magic number, and the image check, which looks only for
CPython 3.12 bytecode, would rightly report every file as missing. This wrapper
sets the two values ``py_compile`` takes from the interpreter, the cache tag that
names the file and the magic number that opens its header, to CPython 3.12's, and
then runs the script unchanged. Everything the script decides itself (which files,
the invalidation mode, the recorded source path) is untouched, so the image check
still fails on a missing ``.pyc`` or one that is not unchecked-hash.

The code object inside is still this interpreter's, so the files would not load on
3.12; nothing in the tests loads them.
"""

import importlib._bootstrap_external as bootstrap_external
import runpy
import sys

CACHE_TAG_312 = "cpython-312"
MAGIC_312 = (3531).to_bytes(2, "little") + b"\r\n"

sys.implementation.cache_tag = CACHE_TAG_312
bootstrap_external.MAGIC_NUMBER = MAGIC_312

script = sys.argv[1]
sys.argv = sys.argv[1:]
runpy.run_path(script, run_name="__main__")
