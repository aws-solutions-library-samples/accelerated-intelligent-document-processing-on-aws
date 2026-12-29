# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Read rpm headers as data: an image's rpm database, and a source rpm's signature.

The database is ``var/lib/rpm/rpmdb.sqlite`` (with its write-ahead log), read on a
temporary copy. A source rpm is checked the way ``rpmkeys --checksig`` checks it:
the SHA-256 of its main header must equal the signature header's ``SHA256HEADER``,
and its ``RSAHEADER`` must be a valid signature over the same bytes by a pinned key.
"""

from __future__ import annotations

import hashlib
import os
import sqlite3
import struct
import tempfile
from typing import Any, Dict, List, Tuple

from .openpgp import verify

MAGIC = b"\x8e\xad\xe8\x01\x00\x00\x00\x00"
LEAD_SIZE = 96
TAGS = {
    268: "rsaheader", 273: "sha256header", 1000: "name", 1001: "version", 1002: "release",
    1014: "license", 1035: "filedigests", 1044: "sourcerpm", 5011: "digestalgo",
    5092: "payloaddigest", 5093: "payloaddigestalgo",
}  # fmt: skip
SIZES = {2: 1, 3: 2, 4: 4, 5: 8}


class RpmError(ValueError):
    """A header or package is malformed or its signature does not verify."""


def parse(blob: bytes) -> Dict[str, Any]:
    """The tags of :data:`TAGS` from a header blob (``il``, ``dl``, entries, data)."""
    il, dl = struct.unpack(">II", blob[:8])
    entries = blob[8 : 8 + 16 * il]
    data = blob[8 + 16 * il : 8 + 16 * il + dl]
    out: Dict[str, Any] = {}
    for k in range(il):
        tag, kind, offset, count = struct.unpack(">IIiI", entries[16 * k : 16 * k + 16])
        name = TAGS.get(tag)
        if name is None:
            continue
        if kind == 6 or (kind == 9 and count == 1):
            out[name] = data[offset : data.index(b"\0", offset)].decode(
                "utf-8", "replace"
            )
        elif kind in (8, 9):
            values, position = [], offset
            for _ in range(count):
                end = data.index(b"\0", position)
                values.append(data[position:end].decode("utf-8", "replace"))
                position = end + 1
            out[name] = values
        elif kind == 7:
            out[name] = data[offset : offset + count]
        elif kind in SIZES:
            size = SIZES[kind]
            fmt = {1: "B", 2: "H", 4: "I", 8: "Q"}[size]
            values_int = struct.unpack(
                f">{count}{fmt}", data[offset : offset + size * count]
            )
            out[name] = (
                values_int[0]
                if name in ("digestalgo", "payloaddigestalgo")
                else list(values_int)
            )
    return out


def read_database(database: bytes, wal: bytes = b"") -> List[Dict[str, Any]]:
    """Every header of an ``rpmdb.sqlite`` (and its write-ahead log)."""
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "rpmdb.sqlite")
        with open(path, "wb") as handle:
            handle.write(database)
        if wal:
            with open(path + "-wal", "wb") as handle:
                handle.write(wal)
        connection = sqlite3.connect(path)
        try:
            rows = connection.execute("SELECT blob FROM Packages").fetchall()
        finally:
            connection.close()
    return [parse(bytes(row[0])) for row in rows]


def _header_at(data: bytes, offset: int) -> Tuple[bytes, int]:
    """The header starting at ``offset`` (with magic) and the offset after it."""
    if data[offset : offset + 8] != MAGIC:
        raise RpmError("no header magic")
    il, dl = struct.unpack(">II", data[offset + 8 : offset + 16])
    end = offset + 16 + 16 * il + dl
    return data[offset:end], end


def verify_package(path: str, keys: Dict[str, Tuple[int, int]]) -> Dict[str, Any]:
    """The main header's tags of the rpm at ``path``, once its signature checks out.

    The signature covers the main header, and the main header records the SHA-256
    of the payload, so both are checked.
    """
    with open(path, "rb") as handle:
        data = handle.read()
    if data[:4] != b"\xed\xab\xee\xdb":
        raise RpmError("not an rpm package")
    signature, end = _header_at(data, LEAD_SIZE)
    end += (8 - end % 8) % 8
    main, payload_start = _header_at(data, end)
    tags = parse(signature[8:])
    if tags.get("sha256header") != hashlib.sha256(main).hexdigest():
        raise RpmError(
            "the header's SHA-256 differs from the one its signature header records"
        )
    rsa = tags.get("rsaheader")
    if not isinstance(rsa, bytes) or not verify(keys, rsa, main):
        raise RpmError(
            "the header signature is not a valid signature by the pinned key"
        )
    header = parse(main[8:])
    digests = header.get("payloaddigest") or []
    if header.get("payloaddigestalgo") != 8 or not digests:
        raise RpmError("the header records no SHA-256 payload digest")
    if hashlib.sha256(data[payload_start:]).hexdigest() != digests[0]:
        raise RpmError(
            "the payload's SHA-256 differs from the one its signed header records"
        )
    return header
