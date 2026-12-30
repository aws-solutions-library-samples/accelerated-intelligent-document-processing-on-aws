# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Read the packages of an rpm database copied out of an image layer, as data.

Amazon Linux 2023 keeps its rpm database as SQLite (``rpmdb.sqlite``), one header
blob per package in the ``Packages`` table. A header is the rpm v4 header
structure without the leading magic: two big-endian 32-bit counts (index entries,
data bytes), the index entries (tag, type, offset, count), then the data store.
Nothing from the image is executed: the database is opened read-only from a copy,
and the headers are parsed here.

What is read per package: name, epoch, version, release, arch, the ``License``
tag, vendor, source rpm and URL; whether the header carries a vendor signature
(the RSA or DSA header signature rpm stores in the database when the package was
installed from a signed repository) and the signing key's ID; and each file's
path, digest, flags and verify flags, so a caller can check the image's files against what the
package installed.
"""

from __future__ import annotations

import sqlite3
import struct
import tempfile
from typing import Any

# Header data types.
_INT16, _INT32, _STRING, _BIN, _STRING_ARRAY, _I18NSTRING = 3, 4, 6, 7, 8, 9

_STRING_TAGS = {
    1000: "name",
    1001: "version",
    1002: "release",
    1011: "vendor",
    1014: "license",
    1020: "url",
    1022: "arch",
    1044: "sourcerpm",
}
_EPOCH = 1003
_FILEFLAGS = 1037
_FILEVERIFYFLAGS = 1045
_FILEDIGESTS = 1035
_DIRINDEXES = 1116
_BASENAMES = 1117
_DIRNAMES = 1118
_FILEDIGESTALGO = 5011
#: The header signatures rpm keeps in the database (RPMSIGTAG_DSA, RPMSIGTAG_RSA,
#: and the OpenPGP v6 tag of rpm 4.20+).
_SIGNATURE_TAGS = (267, 268, 5096)

#: File flags (rpmfileAttrs).
FILE_CONFIG = 1 << 0
FILE_GHOST = 1 << 6
FILE_LICENSE = 1 << 7
#: Verify flags (rpmVerifyAttrs): whether ``rpm -V`` compares the file's digest.
VERIFY_DIGEST = 1 << 0

#: PGPHASHALGO values a file digest can be written with.
DIGEST_ALGORITHMS = {1: "md5", 2: "sha1", 8: "sha256", 9: "sha384", 10: "sha512"}


class RpmHeaderError(ValueError):
    """A header blob that cannot be parsed."""


def _strings(data: bytes, offset: int, count: int) -> list[str]:
    out = []
    for _ in range(count):
        end = data.index(b"\0", offset)
        out.append(data[offset:end].decode("utf-8", "replace"))
        offset = end + 1
    return out


def _ints(data: bytes, offset: int, count: int, size: int) -> list[int]:
    code = ">" + ("h" if size == 2 else "i") * count
    return list(struct.unpack_from(code, data, offset))


def signature_key_id(packet: bytes) -> str:
    """The issuer key ID of an OpenPGP signature packet, in hex, or ``""``.

    Reads the issuer (type 16) or issuer fingerprint (type 33) subpacket of a
    version 4 signature; a fingerprint's last 8 bytes are the key ID.
    """
    try:
        if not packet or not packet[0] & 0x80:
            return ""
        if packet[0] & 0x40:  # new format length
            first = packet[1]
            if first < 192:
                body = packet[2:]
            elif first < 224:
                body = packet[3:]
            else:
                body = packet[6:]
        else:
            length_type = packet[0] & 0x03
            body = packet[1 + (1, 2, 4, 0)[length_type] :]
        if body[0] == 3:
            return body[7:15].hex()
        if body[0] not in (4, 5):
            return ""
        size = 2 if body[0] == 4 else 4
        position = 4
        for _ in range(2):  # the hashed area, then the unhashed one
            length = int.from_bytes(body[position : position + size], "big")
            area = body[position + size : position + size + length]
            position += size + length
            index = 0
            while index < len(area):
                first = area[index]
                if first < 192:
                    sub_len, index = first, index + 1
                elif first < 255:
                    sub_len = ((first - 192) << 8) + area[index + 1] + 192
                    index += 2
                else:
                    sub_len = int.from_bytes(area[index + 1 : index + 5], "big")
                    index += 5
                kind = area[index] & 0x7F
                value = area[index + 1 : index + sub_len]
                if kind == 16 and len(value) == 8:
                    return value.hex()
                if kind == 33 and len(value) > 8:
                    return value[-8:].hex()
                index += sub_len
    except (IndexError, ValueError):
        return ""
    return ""


def parse_header(blob: bytes) -> dict[str, Any]:
    """One package from its header blob (see the module docstring)."""
    if len(blob) < 8:
        raise RpmHeaderError("header shorter than its counts")
    index_count, data_length = struct.unpack(">II", blob[:8])
    entries_end = 8 + 16 * index_count
    data = blob[entries_end : entries_end + data_length]
    if len(data) != data_length:
        raise RpmHeaderError("header data store is truncated")
    package: dict[str, Any] = {"epoch": None, "signed": False, "signer": ""}
    basenames: list[str] = []
    dirnames: list[str] = []
    dirindexes: list[int] = []
    digests: list[str] = []
    flags: list[int] = []
    verify: list[int] = []
    algorithm = 1
    for position in range(8, entries_end, 16):
        tag, kind, offset, count = struct.unpack(
            ">IIII", blob[position : position + 16]
        )
        if tag in _STRING_TAGS and kind in (_STRING, _I18NSTRING, _STRING_ARRAY):
            package[_STRING_TAGS[tag]] = _strings(data, offset, 1)[0]
        elif tag == _EPOCH and kind == _INT32:
            package["epoch"] = _ints(data, offset, 1, 4)[0]
        elif tag == _BASENAMES and kind == _STRING_ARRAY:
            basenames = _strings(data, offset, count)
        elif tag == _DIRNAMES and kind == _STRING_ARRAY:
            dirnames = _strings(data, offset, count)
        elif tag == _DIRINDEXES and kind == _INT32:
            dirindexes = _ints(data, offset, count, 4)
        elif tag == _FILEDIGESTS and kind == _STRING_ARRAY:
            digests = _strings(data, offset, count)
        elif tag == _FILEFLAGS and kind == _INT32:
            flags = _ints(data, offset, count, 4)
        elif tag == _FILEVERIFYFLAGS and kind == _INT32:
            verify = _ints(data, offset, count, 4)
        elif tag == _FILEDIGESTALGO and kind == _INT32:
            algorithm = _ints(data, offset, 1, 4)[0]
        elif tag in _SIGNATURE_TAGS and kind == _BIN:
            package["signed"] = True
            package["signer"] = package["signer"] or signature_key_id(
                data[offset : offset + count]
            )
    files = []
    for number, base in enumerate(basenames):
        index = dirindexes[number] if number < len(dirindexes) else -1
        if index >= len(dirnames):
            raise RpmHeaderError(
                f"file {base!r} names directory {index} of {len(dirnames)}"
            )
        directory = dirnames[index] if index >= 0 else ""
        files.append(
            [
                (directory + base).lstrip("/"),
                digests[number] if number < len(digests) else "",
                flags[number] if number < len(flags) else 0,
                verify[number] if number < len(verify) else -1,
            ]
        )
    package["digest_algorithm"] = DIGEST_ALGORITHMS.get(algorithm, str(algorithm))
    package["files"] = files
    return package


def read_sqlite_database(raw: bytes) -> list[dict[str, Any]]:
    """Every package of an ``rpmdb.sqlite`` given as bytes.

    A header that cannot be parsed is returned as ``{"error": ...}`` so that the
    caller lists it as an unreadable package instead of losing it.
    """
    with tempfile.NamedTemporaryFile(suffix=".sqlite") as copy:
        copy.write(raw)
        copy.flush()
        connection = sqlite3.connect(f"file:{copy.name}?mode=ro", uri=True)
        try:
            rows = connection.execute("SELECT blob FROM Packages").fetchall()
        finally:
            connection.close()
    packages = []
    for (blob,) in rows:
        try:
            packages.append(parse_header(bytes(blob)))
        except (RpmHeaderError, struct.error, ValueError, IndexError) as error:
            packages.append({"error": str(error)})
    return packages
