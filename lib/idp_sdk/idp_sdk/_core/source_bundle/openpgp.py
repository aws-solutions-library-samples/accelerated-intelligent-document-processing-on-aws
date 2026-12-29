# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Just enough OpenPGP to verify Debian's signed ``InRelease`` files.

Debian signs each suite's ``InRelease`` (a clearsigned text) with RSA keys. The
publish verifies it here rather than with gpg, which a publishing host need not
have. A key is trusted only when the fingerprint computed from its key material is
in the caller's pinned set, so a key file altered in transit cannot be trusted, and
a signature counts only if it is a valid RSA signature by such a key over the
canonical form of the signed text.
"""

from __future__ import annotations

import base64
import hashlib
import re
import struct
from typing import Dict, Iterable, Iterator, List, Optional, Tuple

HASHES = {2: "sha1", 8: "sha256", 9: "sha384", 10: "sha512", 11: "sha224"}
DIGEST_INFO = {
    "sha1": bytes.fromhex("3021300906052b0e03021a05000414"),
    "sha224": bytes.fromhex("302d300d06096086480165030402040500041c"),
    "sha256": bytes.fromhex("3031300d060960864801650304020105000420"),
    "sha384": bytes.fromhex("3041300d060960864801650304020205000430"),
    "sha512": bytes.fromhex("3051300d060960864801650304020305000440"),
}


class SignatureError(ValueError):
    """A signed text carries no valid signature by a pinned key."""


def dearmor(text: str, block: str) -> bytes:
    """The binary body of the first ``-----BEGIN PGP <block>-----`` armour."""
    start = text.index(f"-----BEGIN PGP {block}-----")
    body = text[start:].split("\n", 1)[1]
    body = body.split("-----END", 1)[0]
    lines = [line.strip() for line in body.splitlines()]
    while lines and ":" in lines[0]:  # armour headers
        lines.pop(0)
    data = "".join(line for line in lines if line and not line.startswith("="))
    return base64.b64decode(data)


def packets(data: bytes) -> Iterator[Tuple[int, bytes]]:
    i = 0
    while i < len(data):
        tag_byte = data[i]
        i += 1
        if tag_byte & 0x40:
            tag, first = tag_byte & 0x3F, data[i]
            if first < 192:
                length, i = first, i + 1
            elif first < 224:
                length, i = ((first - 192) << 8) + data[i + 1] + 192, i + 2
            else:
                length, i = struct.unpack(">I", data[i + 1 : i + 5])[0], i + 5
        else:
            tag = (tag_byte >> 2) & 0x0F
            size = {0: 1, 1: 2, 2: 4}[tag_byte & 3]
            length = int.from_bytes(data[i : i + size], "big")
            i += size
        yield tag, data[i : i + length]
        i += length


def _mpi(data: bytes, i: int) -> Tuple[int, int]:
    bits = struct.unpack(">H", data[i : i + 2])[0]
    n = (bits + 7) // 8
    return int.from_bytes(data[i + 2 : i + 2 + n], "big"), i + 2 + n


def rsa_keys(armoured: str, pinned: Iterable[str]) -> Dict[str, Tuple[int, int]]:
    """``{key id: (n, e)}`` of the RSA keys in ``armoured`` whose fingerprint is pinned."""
    wanted = {f.replace(" ", "").upper() for f in pinned}
    keys: Dict[str, Tuple[int, int]] = {}
    for tag, body in packets(dearmor(armoured, "PUBLIC KEY BLOCK")):
        if tag in (6, 14) and body and body[0] == 4 and body[5] in (1, 2, 3):
            n, i = _mpi(body, 6)
            e, _ = _mpi(body, i)
            prefix = b"\x99" + struct.pack(">H", len(body))
            fingerprint = hashlib.sha1(prefix + body).hexdigest().upper()  # nosec B324 - v4 fingerprint
            if fingerprint in wanted:
                keys[fingerprint[-16:]] = (n, e)
    return keys


def _signature(sig: bytes) -> Tuple[Optional[str], str, bytes, int, int]:
    """``(issuer key id, hash, hashed trailer, s, public-key algorithm)``."""
    version = sig[0]
    if version == 3:
        keyid = sig[7:15].hex().upper()
        algo, hash_id = sig[15], sig[16]
        s, _ = _mpi(sig, 19)
        return keyid, HASHES.get(hash_id, ""), sig[2:7], s, algo
    if version != 4:
        raise SignatureError(f"signature version {version}")
    algo, hash_id = sig[2], sig[3]
    hashed_len = struct.unpack(">H", sig[4:6])[0]
    hashed = sig[6 : 6 + hashed_len]
    unhashed_len = struct.unpack(">H", sig[6 + hashed_len : 8 + hashed_len])[0]
    unhashed = sig[8 + hashed_len : 8 + hashed_len + unhashed_len]
    keyid = None
    for area in (hashed, unhashed):
        j = 0
        while j < len(area):
            first = area[j]
            if first < 192:
                length, j = first, j + 1
            elif first < 255:
                length, j = ((first - 192) << 8) + area[j + 1] + 192, j + 2
            else:
                length, j = struct.unpack(">I", area[j + 1 : j + 5])[0], j + 5
            subtype, value = area[j] & 0x7F, area[j + 1 : j + length]
            if subtype == 16:
                keyid = value.hex().upper()
            elif subtype == 33 and keyid is None:
                keyid = value[1:].hex().upper()[-16:]
            j += length
    s, _ = _mpi(sig, 8 + hashed_len + unhashed_len + 2)
    head = sig[: 6 + hashed_len]
    trailer = head + b"\x04\xff" + struct.pack(">I", len(head))
    return keyid, HASHES.get(hash_id, ""), trailer, s, algo


def verify(keys: Dict[str, Tuple[int, int]], sig: bytes, data: bytes) -> bool:
    """Whether ``sig`` is a valid RSA PKCS#1 v1.5 signature by one of ``keys``.

    ``sig`` is a signature packet's body, or the framed packet itself (as rpm
    stores ``RSAHEADER``).
    """
    if sig and sig[0] & 0x80:
        bodies = [body for tag, body in packets(sig) if tag == 2]
        if not bodies:
            return False
        sig = bodies[0]
    try:
        keyid, hash_name, trailer, s, algo = _signature(sig)
    except (SignatureError, IndexError, struct.error):
        return False
    if algo not in (1, 3) or keyid not in keys or hash_name not in DIGEST_INFO:
        return False
    n, e = keys[keyid]
    digest = hashlib.new(hash_name, data + trailer).digest()
    k = (n.bit_length() + 7) // 8
    if s >= n:
        return False
    encoded = pow(s, e, n).to_bytes(k, "big")
    t = DIGEST_INFO[hash_name] + digest
    return encoded == b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t


def clearsigned_text(document: str, keys: Dict[str, Tuple[int, int]]) -> str:
    """The signed text of a clearsigned ``document``; raises unless a pinned key signed it.

    The signed form is the text with dash-escaping removed, trailing whitespace
    stripped from each line, and lines joined with CR LF (RFC 4880 section 7.1).
    """
    marker = "-----BEGIN PGP SIGNED MESSAGE-----"
    if marker not in document:
        raise SignatureError("not a clearsigned document")
    rest = document.split(marker, 1)[1].lstrip("\r\n")
    header, _, rest = rest.partition("\n\n")
    if not re.match(r"^(Hash: [A-Za-z0-9, ]+\r?\n?)+$", header.strip() + "\n"):
        raise SignatureError("unexpected armour header")
    text, sep, signature_block = rest.partition("\n-----BEGIN PGP SIGNATURE-----")
    if not sep:
        raise SignatureError("no signature block")
    lines: List[str] = [
        line[2:] if line.startswith("- ") else line for line in text.split("\n")
    ]
    signed = "\r\n".join(line.rstrip(" \t\r") for line in lines).encode("utf-8")
    signatures = dearmor("-----BEGIN PGP SIGNATURE-----" + signature_block, "SIGNATURE")
    for tag, body in packets(signatures):
        if tag == 2 and verify(keys, body, signed):
            return "\n".join(lines) + "\n"
    raise SignatureError("no valid signature by a pinned key")
