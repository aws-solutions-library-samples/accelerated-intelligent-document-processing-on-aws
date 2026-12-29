# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What a compiled binary records about the code compiled into it, read as data.

- **Go** binaries carry ``.go.buildinfo``: the main module, and every dependency
  module with its version and the ``h1:`` hash of its module zip, which is what
  ``go.sum`` records and what :func:`go_dirhash` checks a downloaded zip against.
- **Rust** binaries built with cargo-auditable carry ``.dep-v0``: a zlib-compressed
  JSON list of every crate compiled in.

Only the ELF section headers are parsed; nothing is executed.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import struct
import zipfile
import zlib
from typing import Any, Dict, List, Optional, Tuple

GO_MAGIC = b"\xff Go buildinf:"


def elf_sections(data: bytes) -> Dict[str, bytes]:
    """``{section name: contents}`` of an ELF file, or ``{}`` for anything else."""
    if data[:4] != b"\x7fELF" or len(data) < 64:
        return {}
    wide, little = data[4] == 2, data[5] == 1
    order = "<" if little else ">"
    try:
        if wide:
            (shoff,) = struct.unpack_from(order + "Q", data, 0x28)
            shentsize, shnum, shstrndx = struct.unpack_from(order + "HHH", data, 0x3A)
        else:
            (shoff,) = struct.unpack_from(order + "I", data, 0x20)
            shentsize, shnum, shstrndx = struct.unpack_from(order + "HHH", data, 0x2E)
        headers = []
        for i in range(shnum):
            base = shoff + i * shentsize
            if wide:
                name, _kind, _flags, _addr, offset, size = struct.unpack_from(
                    order + "IIQQQQ", data, base
                )
            else:
                name, _kind, _flags, _addr, offset, size = struct.unpack_from(
                    order + "IIIIII", data, base
                )
            headers.append((name, offset, size))
        _n, str_offset, str_size = headers[shstrndx]
        names = data[str_offset : str_offset + str_size]
        out = {}
        for name, offset, size in headers:
            end = names.find(b"\0", name)
            label = names[name:end].decode("ascii", "replace")
            if label in (".go.buildinfo", ".dep-v0"):
                out[label] = data[offset : offset + size]
        return out
    except (struct.error, IndexError):
        return {}


def _uvarint(data: bytes, i: int) -> Tuple[int, int]:
    value, shift = 0, 0
    while True:
        byte = data[i]
        i += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, i
        shift += 7


def go_modules(buildinfo: bytes) -> Optional[Dict[str, Any]]:
    """The main module and the dependencies of a ``.go.buildinfo`` section (Go 1.18+)."""
    at = buildinfo.find(GO_MAGIC)
    if at < 0 or len(buildinfo) < at + 32:
        return None
    flags = buildinfo[at + 15]
    if not flags & 0x2:
        return None  # pre-1.18 pointer-based layout
    i = at + 32
    try:
        length, i = _uvarint(buildinfo, i)
        go_version = buildinfo[i : i + length].decode("utf-8", "replace")
        i += length
        length, i = _uvarint(buildinfo, i)
        modinfo = buildinfo[i : i + length].decode("utf-8", "replace")
    except IndexError:
        return None
    # The module text is framed by 16 bytes of sentinel on each side.
    text = modinfo[16:-16] if len(modinfo) > 32 else modinfo
    main = None
    deps: List[Dict[str, str]] = []
    for line in text.splitlines():
        parts = line.split("\t")
        if parts[0] == "mod" and len(parts) >= 3:
            main = {"path": parts[1], "version": parts[2]}
        elif parts[0] == "dep" and len(parts) >= 3:
            deps.append(
                {
                    "path": parts[1],
                    "version": parts[2],
                    "sum": parts[3] if len(parts) > 3 else "",
                }
            )
        elif parts[0] == "=>" and deps and len(parts) >= 3:
            deps[-1].update(
                path=parts[1], version=parts[2], sum=parts[3] if len(parts) > 3 else ""
            )
    return {"go": go_version, "main": main, "deps": deps}


def rust_crates(section: bytes) -> List[Dict[str, str]]:
    """The crates.io crates a ``.dep-v0`` section lists (cargo-auditable)."""
    try:
        data = json.loads(zlib.decompress(section))
    except (zlib.error, ValueError):
        return []
    out = []
    for package in data.get("packages", []):
        if (
            package.get("source") == "crates.io"
            and package.get("kind", "runtime") == "runtime"
        ):
            out.append({"name": package["name"], "version": package["version"]})
    return out


#: A crate's source path as rustc embeds it (panic locations, debug strings).
REGISTRY_PATH = re.compile(
    rb"index\.crates\.io-[0-9a-f]{16}/([A-Za-z0-9_.+\-]{1,200})/"
)


def rust_registry_paths(data: bytes) -> List[Dict[str, str]]:
    """Crates a Rust binary without cargo-auditable data names in its embedded paths.

    rustc embeds the source path of each panic location and similar strings, so
    every crate whose code can panic is named with its exact version. A crate that
    embeds no path is not found this way.
    """
    found = set()
    for match in REGISTRY_PATH.finditer(data):
        parts = match.group(1).decode("ascii", "replace").split("-")
        # <name>-<version>: the version starts at the first part after the name
        # that begins with a digit; split rather than matched, so it stays linear.
        for i, part in enumerate(parts[1:], start=1):
            if part[:1].isdigit():
                found.add(("-".join(parts[:i]), "-".join(parts[i:])))
                break
    return [{"name": n, "version": v} for n, v in sorted(found)]


def go_escape(path: str) -> str:
    """A module path as the module proxy spells it (an upper-case letter is ``!x``)."""
    return "".join(f"!{c.lower()}" if c.isupper() else c for c in path)


def go_dirhash(zip_bytes: bytes) -> str:
    """The ``h1:`` hash of a module zip, as ``go.sum`` records it."""
    archive = zipfile.ZipFile(io.BytesIO(zip_bytes))
    lines = []
    for name in sorted(n for n in archive.namelist() if not n.endswith("/")):
        lines.append(f"{hashlib.sha256(archive.read(name)).hexdigest()}  {name}\n")
    return (
        "h1:"
        + base64.b64encode(hashlib.sha256("".join(lines).encode()).digest()).decode()
    )
