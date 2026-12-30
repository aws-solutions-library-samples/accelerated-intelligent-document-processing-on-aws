# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Semantic search over stored section embeddings, as the signed-in caller (#2176).

The Analytics agent is given :func:`search_document_sections` only on a stack whose
functions have ``SECTION_VECTOR_INDEX_ARN`` (``SectionVectorSearch=ENABLED``). The
search text is embedded with the stack's pinned model
(``idp_common.section_vectors.model_id``) and matched against the index, filtered to
vectors of that model that have not expired.

**Scope.** The tool's role can read every vector, so the caller's limits are applied
here, in two layers. The query itself filters on the caller's
``allowedConfigVersions`` when the scope holds only literal profile names (a pattern
cannot be expressed as an S3 Vectors filter, so a scope with one is filtered after
the query instead). Then every hit passes :func:`caller_context.authorize_document`,
the ``getDocument`` check, before it is returned: the document's profile, read from
its tracking row, must be in scope, and a Test Studio run's document is withheld
from a caller without Test Studio. A hit refused there, or whose document no longer
exists, is dropped without saying why. A turn with no recorded caller is refused
before anything is read.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

from strands import tool

from idp_common import section_vectors
from idp_common.config_scope import is_pattern, scope_allows

from ...common import caller_context

logger = logging.getLogger(__name__)

#: The most results the tool returns.
MAX_RESULTS = 25
#: How many candidates are read per result returned, so that results dropped by the
#: scope checks still leave a full answer for a caller who may read most of them.
OVERFETCH = 3
#: The longest search text accepted (the embedding model takes far more; a longer
#: text is a sign the model is passing a document rather than a question).
MAX_SEARCH_TEXT = 2000

REFUSED = (
    "The search was not run: the access limits of the user this question is for "
    "could not be determined."
)


def _profiles_filter(scope: Optional[List[str]]) -> Optional[List[str]]:
    """The profile list to filter on in the query, or ``None`` to filter afterwards."""
    if scope is None:
        return None
    if any(is_pattern(entry) for entry in scope):
        return None
    return list(scope)


def search_sections(
    search_text: str,
    document_class: str = "",
    max_results: int = 10,
    *,
    embedder: Any = None,
    client: Any = None,
) -> Dict[str, Any]:
    """The search, without the Strands wrapper (see :func:`search_document_sections`)."""
    text = (search_text or "").strip()
    if not text:
        return {"success": False, "error": "search_text is empty."}
    if len(text) > MAX_SEARCH_TEXT:
        return {
            "success": False,
            "error": f"search_text is longer than {MAX_SEARCH_TEXT} characters.",
        }
    if not section_vectors.index_arn():
        return {
            "success": False,
            "error": "Section search is not enabled on this stack.",
        }
    try:
        limits = caller_context.reporting_limits()
    except PermissionError:
        return {"success": False, "error": REFUSED}
    wanted = max(1, min(int(max_results or 10), MAX_RESULTS))
    scope = limits.config_scope
    embedder = embedder or section_vectors.SectionEmbedder()
    vector = embedder.embed(text=text, input_type=section_vectors.QUERY_INPUT_TYPE)
    hits = section_vectors.query_sections(
        vector,
        filter=section_vectors.build_filter(
            identity=embedder.identity,
            document_class=(document_class or "").strip() or None,
            profiles=_profiles_filter(scope),
        ),
        top_k=wanted * OVERFETCH,
        client=client,
    )
    results: List[Dict[str, Any]] = []
    decided: Dict[str, bool] = {}
    withheld = 0
    for hit in hits:
        meta = hit.get("metadata") or {}
        object_key = str(meta.get("document_id") or "")
        if not object_key:
            withheld += 1
            continue
        if scope is not None and not scope_allows(scope, meta.get("config_version")):
            withheld += 1
            continue
        if object_key not in decided:
            # Once per document: several of its sections often match.
            try:
                caller_context.authorize_document(object_key)
                decided[object_key] = True
            except PermissionError:
                decided[object_key] = False
        if not decided[object_key]:
            withheld += 1
            continue
        distance = hit.get("distance")
        results.append(
            {
                "document_id": object_key,
                "section_id": meta.get("section_id"),
                "class": meta.get("class"),
                "page_start": meta.get("page_start"),
                "page_end": meta.get("page_end"),
                "configuration_profile": meta.get("config_version") or None,
                # Cosine distance is 1 - similarity.
                "similarity": None
                if distance is None
                else round(1.0 - float(distance), 4),
            }
        )
        if len(results) >= wanted:
            break
    if withheld:
        logger.info(
            "Section search withheld %d hit(s) outside the caller's limits", withheld
        )
    answer: Dict[str, Any] = {
        "success": True,
        "results": results,
        "count": len(results),
    }
    if withheld and len(results) < wanted:
        # Results outside the caller's limits were dropped and the list is short
        # of what was asked for, so there may be readable sections it did not
        # reach. Say so rather than present a short list as the whole.
        answer["incomplete"] = True
        answer["note"] = (
            "Some matches are outside what this user may read and were left out, "
            "so there may be more matching sections than listed. Narrow the search "
            "with document_class to see more of the ones this user may read."
        )
    return answer


@tool
def search_document_sections(
    search_text: str, document_class: str = "", max_results: int = 10
) -> Dict[str, Any]:
    """
    Find document sections whose page images look like a description, across every
    processed document the signed-in user may read.

    Each processed section is stored as an embedding of its first page images, so
    this finds sections by what they show ("a W-2 with a large state tax amount",
    "a hand-signed letter on company letterhead"), not by extracted field values;
    use Athena for exact values, counts and totals. Results are ranked by
    similarity (1.0 is identical) and are limited to documents the user may read.

    Args:
        search_text: What the section should look like or contain, in words.
        document_class: Optional. Only return sections classified as this class.
        max_results: How many sections to return (1 to 25, default 10).

    Returns:
        Dict with ``results``: a list of {document_id, section_id, class,
        page_start, page_end, configuration_profile, similarity}, or ``error``.
        ``incomplete`` is true when matches the user may not read were left out
        and the list is shorter than asked for; say so in the answer.
    """
    try:
        return search_sections(search_text, document_class, max_results)
    except Exception as e:
        logger.error("Section search failed: %s", e, exc_info=True)
        return {"success": False, "error": f"Section search failed: {type(e).__name__}"}
