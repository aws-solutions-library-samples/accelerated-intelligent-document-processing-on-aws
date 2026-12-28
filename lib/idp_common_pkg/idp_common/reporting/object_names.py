# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Names of the reporting bucket's objects and the section tables.

The reporting writer turns a document's id (its input key) and a section's
class into S3 object names, S3 prefixes and Glue table names. Each mapping here
is injective over the inputs it receives: two different document ids never
produce the same file name, and two classes that differ other than by letter
case never produce the same S3 prefix, so one document's write cannot replace
another's rows.

File names
    :func:`encode_name_component` keeps ``A-Z a-z 0-9 . -`` and writes every
    other byte of the UTF-8 encoding as ``~XX`` (two upper-case hex digits), as
    well as a leading ``.``, which Athena would otherwise treat as a hidden
    file. The output never contains ``_``, so ``_`` separates a name's parts
    unambiguously. A document id made only of the kept characters keeps the
    file name earlier releases gave it. An encoding longer than
    ``MAX_ENCODED_NAME`` characters, which a long key of non-ASCII characters
    can reach (each such byte takes three), is replaced by ``~h`` and the
    SHA-256 of the value, so the S3 key stays within S3's 1,024-byte limit.
    No escape starts ``~h``, so the two forms cannot meet.

Section prefixes
    :func:`section_type_prefix` lowercases the class (classes compare ignoring
    case throughout the solution) and writes ``/ \\ : * ? " < > | ~`` as ``~XX``,
    keeping every other character. Earlier releases wrote those characters as
    ``_``, which made ``a/b`` and ``a_b`` share a prefix; a class without them
    keeps the prefix earlier releases gave it.

Section tables
    :func:`legacy_section_table_name` is the table name earlier releases used.
    It cannot be injective while it keeps those names: both
    ``bank-statement`` and ``bank_statement`` already map to
    ``document_sections_bank_statement``. Which class owns that name is read
    from the table's location (see ``SaveReportingData``); a class whose
    legacy name belongs to another class's prefix uses
    :func:`alternate_section_table_name` instead.
"""

import hashlib
import re
from typing import Mapping, Optional, Tuple

# Characters a file-name component keeps as they are.
_NAME_KEPT = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789.-"
)

# Characters a section prefix writes as an escape. Earlier releases replaced
# all but ``~`` with ``_``; ``~`` is the escape character itself.
_PREFIX_ESCAPED = frozenset('/\\:*?"<>|~')

# The characters earlier releases replaced in a document id, a section prefix
# and a section table name.
_LEGACY_DOC_ID = re.compile(r"[/\\]")
_LEGACY_PREFIX = re.compile(r"[/\\:*?\"<>|]")
_LEGACY_TABLE = re.compile(r"[/\\:*?\"<>|-]")

SECTION_TABLE_PREFIX = "document_sections_"

# The S3 metadata key the writer records the SHA-256 of an object's document id
# under, which the readers that delete a document's objects check.
OWNER_METADATA_KEY = "idp-document-id-sha256"

# The longest encoded file-name part kept as is. S3 keys are at most 1,024
# bytes, and the rest of a reporting key takes well under 200.
MAX_ENCODED_NAME = 600


def _escape_bytes(char: str) -> str:
    return "".join(f"~{byte:02X}" for byte in char.encode("utf-8"))


def encode_name_component(value: str) -> str:
    """``value`` as one injective, ``_``-free part of an S3 file name."""
    out = []
    for index, char in enumerate(value):
        if char in _NAME_KEPT and not (index == 0 and char == "."):
            out.append(char)
        else:
            out.append(_escape_bytes(char))
    encoded = "".join(out)
    if len(encoded) > MAX_ENCODED_NAME:
        return "~h" + hashlib.sha256(value.encode("utf-8")).hexdigest()
    return encoded


def legacy_document_name(document_id: str) -> str:
    """The file-name part earlier releases derived from ``document_id``."""
    return _LEGACY_DOC_ID.sub("_", document_id)


def section_type_prefix(section_type: str) -> str:
    """The S3 prefix under ``document_sections/`` for a section class."""
    return "".join(
        _escape_bytes(char) if char in _PREFIX_ESCAPED else char
        for char in section_type.lower()
    )


def legacy_section_type_prefix(section_type: str) -> str:
    """The prefix earlier releases used for a section class."""
    return _LEGACY_PREFIX.sub("_", section_type.lower())


def legacy_section_table_name(section_type: str) -> str:
    """The Glue table name earlier releases used for a section class."""
    return SECTION_TABLE_PREFIX + _LEGACY_TABLE.sub("_", section_type.lower())


def alternate_section_table_name(section_type: str) -> str:
    """The table name for a class whose legacy name another class holds.

    The legacy name reduced to ``a-z 0-9 _`` plus 12 hex digits of a SHA-256
    over the lowercased class, so it is stable for the class and needs no
    quoting in Athena. The digest carries the uniqueness.
    """
    digest = hashlib.sha256(section_type.lower().encode("utf-8")).hexdigest()[:12]
    base = re.sub(r"[^a-z0-9_]", "_", legacy_section_table_name(section_type))
    return f"{base}_{digest}"


def section_table_location_path(section_type: str) -> str:
    """The key path, under the reporting bucket, of a class's section data."""
    return f"document_sections/{section_type_prefix(section_type)}"


def section_table_candidates(section_type: str) -> Tuple[str, str]:
    """The table names a class may use, in the order the writer tries them."""
    return (
        legacy_section_table_name(section_type),
        alternate_section_table_name(section_type),
    )


def location_key_path(location: str) -> str:
    """The key path of an ``s3://bucket/path/`` location, without the bucket."""
    path = location.split("://", 1)[-1]
    return path.split("/", 1)[1].rstrip("/") if "/" in path else ""


def table_belongs_to_class(location: object, section_type: str) -> bool:
    """Whether a table stored at ``location`` holds ``section_type``'s data.

    A table with no recorded location is treated as the class's own, as the
    writer treats it. Only the key path counts, so a table keeps belonging to
    its class after the reporting bucket is replaced.
    """
    if not isinstance(location, str) or not location:
        return True
    return location_key_path(location) == section_table_location_path(section_type)


def resolve_section_table_name(
    section_type: str, table_locations: Optional[Mapping[str, object]] = None
) -> Optional[str]:
    """The table that holds, or will hold, a class's section data.

    ``table_locations`` maps the section tables that exist to their storage
    locations. A table of either candidate name that already holds the class's
    data is returned first. Otherwise the result is the name the writer would
    create: the first candidate that does not exist. None means both names
    hold other classes' data, in which case the writer creates no table.
    With no listing, the legacy name is returned, which is the writer's choice
    whenever another class does not hold it.
    """
    candidates = section_table_candidates(section_type)
    if table_locations is None:
        return candidates[0]
    for name in candidates:
        if name in table_locations and table_belongs_to_class(
            table_locations[name], section_type
        ):
            return name
    # First come, first served, as in the writer: two colliding classes with
    # no table yet both get the first free name here, and which of them owns
    # it is settled when the writer creates it.
    for name in candidates:
        if name not in table_locations:
            return name
    return None
