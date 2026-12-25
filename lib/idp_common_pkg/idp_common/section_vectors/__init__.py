# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Per-section embeddings in Amazon S3 Vectors, and the search over them (#2176).

A stack deployed with ``SectionVectorSearch=ENABLED`` owns one S3 Vectors bucket
and one index, created by the root template, encrypted with the stack's KMS key,
and named to the functions that use it by ``SECTION_VECTOR_INDEX_ARN``. With that
variable unset, :func:`index_arn` is ``None`` and every entry point here does
nothing.

**What a vector is.** One vector per section of a classified document: the mean of
the unit embeddings of the section's first ``max_pages`` page images, normalised
again. The page images are the ones the pipeline already uses, so when the PII
Anonymizer's preprocessing hook redacted the document, they are the redacted pages.
The key is ``<document hash>#<section id>``, where the document hash is the first
32 hex digits of the SHA-256 of the object key, because an S3 object key can be
1,024 bytes long and filterable metadata on a CLASSIC index is limited to 2 KB.

**Metadata.** Filterable: ``doc`` (the document hash), ``section_id``, ``class``,
``config_version`` (the profile, which is the scope key), ``page_start``,
``page_end``, ``embedding`` (the model identity, :func:`embedding_identity`) and
``expires_at`` (the document's tracking-row expiry, or :data:`NEVER_EXPIRES`).
Non-filterable: ``document_id`` (the object key) and ``page_ids``. The index
declares the non-filterable keys, and they cannot change after it is created.

**Model and dimension pinning.** Vectors from different models, or the same model
at a different dimension, are not comparable. The stack pins one model,
:func:`model_id` (``SECTION_VECTOR_MODEL_ID``, by default the Region's Cohere
Embed v4 profile) at :data:`DIMENSION`, and the index is created with that
dimension, so a vector of any other length is refused by the service. Every vector
records its :func:`embedding_identity`, and every query filters on the identity of
the model it was embedded with, so a vector written under another model is never
compared with it. The cross-Region profiles of one model (``us.``, ``eu.``,
``global.``) produce the same vectors and share one identity.

**Lifecycle.** :func:`write_document_sections` writes the new vectors first and
then deletes only the keys the document's previous processing had and this one
does not, so a reprocessed document is replaced rather than added to, and a failed
embedding or write leaves the old vectors in place. :func:`delete_document_vectors` is called by
``idp_common.delete_documents.delete_single_document``, which is the delete path of
the web UI, the CLI and the SDK. A document that expires under
``DataRetentionInDays`` is never returned by a search after ``expires_at``, and its
vectors are removed by the daily sweep, :func:`sweep_expired`.

**Permissions.** Every data-plane call on a KMS-encrypted index needs
``kms:Decrypt`` on its key, ``DeleteVectors`` included, and a query that filters or
returns metadata needs ``s3vectors:GetVectors`` as well as ``QueryVectors``. Both
were measured in the spike recorded on #2176.
"""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, Dict, Iterable, List, Optional, Tuple

from idp_common import deployment_env

if TYPE_CHECKING:
    from idp_common.config.models import SectionVectorsConfig
    from idp_common.models import Document

logger = logging.getLogger(__name__)

#: The environment variable naming the index. Unset: the feature is off.
INDEX_ARN_ENV = "SECTION_VECTOR_INDEX_ARN"
#: The environment variable naming the pinned embedding model. Empty: the
#: Region's Cohere Embed v4 profile.
MODEL_ID_ENV = "SECTION_VECTOR_MODEL_ID"

#: The index's dimension. ``BedrockClient`` asks Cohere Embed v4 for 1,024.
DIMENSION = 1024
#: The metering context of the embedding calls made to store and search sections.
METERING_CONTEXT = "SectionVectors"
#: Cohere input types: a stored section is a document, a search is a query.
DOCUMENT_INPUT_TYPE = "search_document"
QUERY_INPUT_TYPE = "search_query"

#: ``expires_at`` of a document whose tracking row has no expiry (2286-11-20).
NEVER_EXPIRES = 9_999_999_999
#: Metadata the index stores but cannot filter on. Fixed when the index is
#: created; the root template's ``SectionVectorIndex`` declares the same list.
NON_FILTERABLE_KEYS = ("document_id", "page_ids")

#: Sections embedded at once. Each is one Bedrock call per embedded page.
EMBED_WORKERS = 8
#: The most seconds a document's embedding may take. It runs inside the
#: classification step's 900-second budget, so the store also stops
#: :data:`INVOCATION_MARGIN_SECONDS` before the invocation's own deadline when the
#: caller passes its remaining time, and gives up (keeping the document's previous
#: vectors) rather than let the step time out and lose its classification. At the
#: measured ~1 s per call and 8 at a time, 240 s is about 2,000 embedded pages.
EMBED_BUDGET_SECONDS = 240
#: Seconds left for the rest of the classification step (the write, the delete of
#: stale keys, persisting the document) when embedding stops early.
INVOCATION_MARGIN_SECONDS = 90
#: Vectors per PutVectors or DeleteVectors call (the service limit).
BATCH_SIZE = 500
#: Results per QueryVectors page (the service limit).
QUERY_PAGE = 100
#: The most results one QueryVectors request returns across its pages (the
#: service limit), and so the most sections of one document deletion can see in
#: one round.
MAX_SECTIONS_PER_DOCUMENT = 10_000
#: Rounds of query-then-delete before a document's deletion is reported unfinished.
MAX_DELETE_ROUNDS = 20
#: Profile recorded on a vector whose document has none. ``config_scope`` denies an
#: empty profile to every scoped caller, and so does a scope that lacks this name.
NO_PROFILE = ""

_REGION_PREFIXES = ("us.", "eu.", "apac.", "global.", "us-gov.", "ca.", "jp.", "au.")


class SectionVectorsUnavailable(RuntimeError):
    """The stack has no section-vector index (``SECTION_VECTOR_INDEX_ARN`` unset)."""


def index_arn(environ: Optional[Dict[str, str]] = None) -> Optional[str]:
    """The index ARN this function was given, or ``None`` when the feature is off."""
    value = (environ if environ is not None else os.environ).get(INDEX_ARN_ENV, "")
    return value.strip() or None


def model_id(region: Optional[str] = None) -> str:
    """The pinned embedding model, translated for ``region`` when unset."""
    configured = os.environ.get(MODEL_ID_ENV, "").strip()
    if configured:
        return configured
    # From regional_models, not discovery.regional_defaults: importing the
    # discovery package pulls in Pillow, which the agent processors' images do
    # not install.
    from idp_common.regional_models import EMBEDDING_MODEL_ID, regional_default

    return regional_default(EMBEDDING_MODEL_ID, region)


def embedding_identity(model: str, dimension: int = DIMENSION) -> str:
    """``<base model>@<dimension>``: one value for every profile of one model."""
    base = model.strip()
    for prefix in _REGION_PREFIXES:
        if base.startswith(prefix):
            base = base[len(prefix) :]
            break
    return f"{base}@{int(dimension)}"


def document_hash(object_key: str) -> str:
    """The fixed-length id a document's vectors are keyed and filtered by."""
    return hashlib.sha256(object_key.encode("utf-8")).hexdigest()[:32]


def vector_key(object_key: str, section_id: str) -> str:
    return f"{document_hash(object_key)}#{section_id}"


def normalise(vector: List[float]) -> List[float]:
    norm = sum(x * x for x in vector) ** 0.5
    if norm == 0:
        raise ValueError("the embeddings model returned a zero vector")
    return [x / norm for x in vector]


def mean_unit_vector(vectors: List[List[float]]) -> List[float]:
    if not vectors:
        raise ValueError("no vectors to average")
    size = len(vectors[0])
    total = [0.0] * size
    for vector in vectors:
        if len(vector) != size:
            raise ValueError("vectors of different lengths cannot be averaged")
        for i, x in enumerate(vector):
            total[i] += x
    return normalise(total)


def _client(region: Optional[str] = None, client: Any = None) -> Any:
    if client is not None:
        return client
    import boto3

    return boto3.client(
        "s3vectors", region_name=region or deployment_env.getenv("AWS_REGION")
    )


def _require_index(arn: Optional[str]) -> str:
    resolved = arn or index_arn()
    if not resolved:
        raise SectionVectorsUnavailable(
            "This stack has no section vector index: deploy it with "
            "SectionVectorSearch set to ENABLED."
        )
    return resolved


def _page_sort_key(page_id: str) -> Tuple[int, Any]:
    return (0, int(page_id)) if str(page_id).isdigit() else (1, str(page_id))


def section_page_range(page_ids: Iterable[str]) -> Tuple[int, int]:
    """First and last numeric page of a section (0, 0 when none is numeric)."""
    numbers = [int(p) for p in page_ids if str(p).isdigit()]
    if not numbers:
        return 0, 0
    return min(numbers), max(numbers)


# ── writing ──────────────────────────────────────────────────────────────────


def tracked_expiry(object_key: str, tracking_table: Any = None) -> int:
    """The tracking row's ``ExpiresAfter`` for ``object_key``, or NEVER_EXPIRES.

    A read failure is not swallowed into "never": the caller decides, and the
    classification step logs it and stores nothing for the document.
    """
    if tracking_table is None:
        table_name = os.environ.get("TRACKING_TABLE") or os.environ.get(
            "TRACKING_TABLE_NAME"
        )
        if not table_name:
            return NEVER_EXPIRES
        import boto3

        tracking_table = boto3.resource("dynamodb").Table(table_name)
    item = tracking_table.get_item(
        Key={"PK": f"doc#{object_key}", "SK": "none"},
        ProjectionExpression="ExpiresAfter",
    ).get("Item")
    expires = (item or {}).get("ExpiresAfter")
    try:
        return int(expires) if expires else NEVER_EXPIRES
    except (TypeError, ValueError):
        return NEVER_EXPIRES


class SectionEmbedder:
    """Embeds section page images with the pinned model, and meters the calls."""

    def __init__(self, region: Optional[str] = None, bedrock_client: Any = None):
        self.region = region or deployment_env.getenv("AWS_REGION")
        self.model_id = model_id(self.region)
        self._bedrock = bedrock_client
        self._lock = threading.Lock()
        self.metering: Dict[str, Any] = {}

    @property
    def identity(self) -> str:
        return embedding_identity(self.model_id)

    @property
    def bedrock(self) -> Any:
        with self._lock:
            if self._bedrock is None:
                from idp_common.bedrock.client import BedrockClient

                self._bedrock = BedrockClient(region=self.region, metrics_enabled=False)
            return self._bedrock

    def _meter(self, input_tokens: Optional[int]) -> None:
        from idp_common import utils
        from idp_common.bedrock.client import embedding_metering_key

        units: Dict[str, Any] = {"requests": 1}
        if input_tokens is not None:
            units["inputTokens"] = input_tokens
            units["totalTokens"] = input_tokens
        key = embedding_metering_key(METERING_CONTEXT, self.model_id)
        with self._lock:
            self.metering = utils.merge_metering_data(self.metering, {key: units})

    def embed(
        self,
        *,
        text: Optional[str] = None,
        image_bytes: Optional[bytes] = None,
        input_type: str,
    ) -> List[float]:
        usage: Dict[str, int] = {}
        vector = self.bedrock.generate_embedding(
            text=text,
            image_bytes=image_bytes,
            model_id=self.model_id,
            input_type=input_type,
            usage=usage,
            context=METERING_CONTEXT,
        )
        self._meter(usage.get("inputTokens"))
        if not vector:
            raise ValueError("the embeddings model returned no vector")
        if len(vector) != DIMENSION:
            raise ValueError(
                f"{self.model_id} returned {len(vector)} dimensions; the section "
                f"vector index holds {DIMENSION}"
            )
        return normalise(list(vector))

    def embed_section(
        self, document: "Document", page_ids: List[str], cfg: "SectionVectorsConfig"
    ) -> Optional[List[float]]:
        """The section's vector, or ``None`` when none of its pages has an image."""
        from idp_common import image

        side = int(cfg.max_image_dimension)
        vectors: List[List[float]] = []
        # The first max_pages pages that have an image, so a section whose first
        # page has none is still embedded from the next.
        with_images = [
            page_id
            for page_id in sorted(page_ids, key=_page_sort_key)
            if document.pages.get(page_id) is not None
            and document.pages[page_id].image_uri
        ]
        for page_id in with_images[: int(cfg.max_pages)]:
            page = document.pages[page_id]
            data = image.resize_image(image.prepare_image(page.image_uri), side, side)
            vectors.append(self.embed(image_bytes=data, input_type=DOCUMENT_INPUT_TYPE))
        return mean_unit_vector(vectors) if vectors else None


def _query_document_keys(
    client: Any, arn: str, doc: str, probe: List[float]
) -> List[str]:
    """Every key the index currently returns for the document hash ``doc``."""
    keys: List[str] = []
    token: Optional[str] = None
    while True:
        kwargs: Dict[str, Any] = {
            "indexArn": arn,
            "topK": MAX_SECTIONS_PER_DOCUMENT,
            "queryVector": {"float32": probe},
            "filter": {"doc": {"$eq": doc}},
        }
        if token:
            kwargs["nextToken"] = token
        response = client.query_vectors(**kwargs)
        keys.extend(v["key"] for v in response.get("vectors", []))
        token = response.get("nextToken")
        if not token:
            return keys


def _probe_vector() -> List[float]:
    # Any vector of the right length finds the filter's matches; a constant one is
    # deterministic and costs nothing to make.
    return normalise([1.0] * DIMENSION)


def delete_document_vectors(
    object_key: str,
    *,
    arn: Optional[str] = None,
    client: Any = None,
    keep: Iterable[str] = (),
) -> int:
    """Delete every vector of ``object_key`` (except the keys in ``keep``).

    S3 Vectors cannot list by metadata, so the document's vectors are found with a
    query filtered on its hash (paginated, up to
    :data:`MAX_SECTIONS_PER_DOCUMENT`), deleted, and the query repeated until it
    finds nothing to delete. Returns how many were deleted. A no-op returning 0 when the stack has
    no index. Raises when the rounds run out with vectors still found, so a caller
    reports the delete as unfinished rather than complete.
    """
    resolved = arn or index_arn()
    if not resolved:
        return 0
    sv = _client(client=client)
    doc = document_hash(object_key)
    kept = set(keep)
    deleted = 0
    probe = _probe_vector()
    for _ in range(MAX_DELETE_ROUNDS):
        keys = [
            k for k in _query_document_keys(sv, resolved, doc, probe) if k not in kept
        ]
        if not keys:
            return deleted
        for i in range(0, len(keys), BATCH_SIZE):
            sv.delete_vectors(indexArn=resolved, keys=keys[i : i + BATCH_SIZE])
        deleted += len(keys)
    raise RuntimeError(
        f"section vectors of {object_key} were still being found after "
        f"{MAX_DELETE_ROUNDS} rounds; {deleted} deleted so far"
    )


def build_section_records(
    document: "Document",
    cfg: "SectionVectorsConfig",
    embedder: SectionEmbedder,
    expires_at: int,
    budget_seconds: float = EMBED_BUDGET_SECONDS,
) -> List[Dict[str, Any]]:
    """One PutVectors record per section of ``document`` that has an image.

    Sections are embedded :data:`EMBED_WORKERS` at a time. The first failure is
    raised once every started call has finished, so the metering of every call that
    was made is in ``embedder.metering``.
    """
    object_key = document.input_key or document.id
    doc = document_hash(object_key)
    sections = [
        (section, [str(p) for p in (section.page_ids or [])])
        for section in document.sections or []
    ]
    sections = [(section, page_ids) for section, page_ids in sections if page_ids]
    deadline = time.monotonic() + budget_seconds

    def embed(page_ids: List[str]) -> Optional[List[float]]:
        if time.monotonic() > deadline:
            raise TimeoutError(
                f"embedding the sections took more than {budget_seconds:.0f} s; "
                "no section vector of this document was replaced"
            )
        return embedder.embed_section(document, page_ids, cfg)

    with ThreadPoolExecutor(max_workers=EMBED_WORKERS) as pool:
        futures = [pool.submit(embed, page_ids) for _, page_ids in sections]
    # Leaving the block waited for every call; .result() re-raises the first error.
    vectors = [future.result() for future in futures]
    records: List[Dict[str, Any]] = []
    for (section, page_ids), vector in zip(sections, vectors):
        if vector is None:
            logger.warning(
                "Section vectors: section %s of %s has no page image; not stored",
                section.section_id,
                object_key,
            )
            continue
        start, end = section_page_range(page_ids)
        records.append(
            {
                "key": f"{doc}#{section.section_id}",
                "data": {"float32": vector},
                "metadata": {
                    "doc": doc,
                    "section_id": str(section.section_id),
                    "class": str(section.classification or ""),
                    "config_version": str(document.config_version or NO_PROFILE),
                    "page_start": start,
                    "page_end": end,
                    "embedding": embedder.identity,
                    "expires_at": int(expires_at),
                    "document_id": object_key,
                    "page_ids": page_ids,
                },
            }
        )
    return records


def write_document_sections(
    document: "Document",
    cfg: "SectionVectorsConfig",
    *,
    arn: Optional[str] = None,
    client: Any = None,
    embedder: Optional[SectionEmbedder] = None,
    tracking_table: Any = None,
    remaining_seconds: Optional[float] = None,
) -> Dict[str, Any]:
    """Store ``document``'s section vectors, replacing any it already had.

    ``remaining_seconds`` is the calling invocation's remaining time; embedding then
    stops :data:`INVOCATION_MARGIN_SECONDS` before it, and is not started at all when
    that leaves nothing.

    Returns ``{"written": n, "deleted": m, "metering": {...}}``. Does nothing (and
    returns ``written: 0``) when the profile has not enabled it or the stack has no
    index; the second case is logged, because the profile asked for something the
    stack cannot do. Embedding happens before anything is deleted, so a failed
    embedding leaves the previous vectors in place.
    """
    result: Dict[str, Any] = {"written": 0, "deleted": 0, "metering": {}}
    if not cfg.enabled:
        return result
    resolved = arn or index_arn()
    if not resolved:
        logger.warning(
            "classification.section_vectors.enabled is set, but this stack was "
            "deployed without SectionVectorSearch, so no section vectors are stored"
        )
        return result
    budget = float(EMBED_BUDGET_SECONDS)
    if remaining_seconds is not None:
        budget = min(budget, float(remaining_seconds) - INVOCATION_MARGIN_SECONDS)
    if budget <= 0:
        raise TimeoutError(
            "too little of the invocation is left to embed the sections; no "
            "section vector of this document was replaced"
        )
    embedder = embedder or SectionEmbedder()
    object_key = document.input_key or document.id
    try:
        records = build_section_records(
            document,
            cfg,
            embedder,
            tracked_expiry(object_key, tracking_table),
            budget_seconds=budget,
        )
    finally:
        result["metering"] = embedder.metering
    if not records and document.sections:
        # Sections exist and none produced a vector (no page image anywhere).
        # Replacing would delete every vector the document had, so keep them.
        logger.warning(
            "Section vectors: no section of %s has a page image; its existing "
            "vectors are left in place",
            object_key,
        )
        return result
    sv = _client(client=client)
    for i in range(0, len(records), BATCH_SIZE):
        sv.put_vectors(indexArn=resolved, vectors=records[i : i + BATCH_SIZE])
    result["written"] = len(records)
    # Sections the previous processing of this document had and this one does not.
    result["deleted"] = delete_document_vectors(
        object_key, arn=resolved, client=sv, keep=[r["key"] for r in records]
    )
    return result


# ── searching ────────────────────────────────────────────────────────────────


def build_filter(
    *,
    identity: str,
    now: Optional[int] = None,
    document_class: Optional[str] = None,
    profiles: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """The QueryVectors filter: this model's vectors, unexpired, and the options."""
    clauses: List[Dict[str, Any]] = [
        {"embedding": {"$eq": identity}},
        {"expires_at": {"$gt": int(now if now is not None else time.time())}},
    ]
    if document_class:
        clauses.append({"class": {"$eq": document_class}})
    if profiles is not None:
        clauses.append({"config_version": {"$in": list(profiles)}})
    return {"$and": clauses}


def query_sections(
    vector: List[float],
    *,
    filter: Dict[str, Any],
    top_k: int,
    arn: Optional[str] = None,
    client: Any = None,
) -> List[Dict[str, Any]]:
    """The nearest sections, as ``{key, distance, metadata}``."""
    resolved = _require_index(arn)
    sv = _client(client=client)
    response = sv.query_vectors(
        indexArn=resolved,
        topK=max(1, min(int(top_k), QUERY_PAGE)),
        queryVector={"float32": vector},
        filter=filter,
        returnMetadata=True,
        returnDistance=True,
    )
    return list(response.get("vectors", []))


# ── expiry sweep ─────────────────────────────────────────────────────────────


def sweep_expired(
    *,
    arn: Optional[str] = None,
    client: Any = None,
    now: Optional[int] = None,
    deadline: Optional[float] = None,
    segment_index: Optional[int] = None,
    segment_count: Optional[int] = None,
) -> Dict[str, int]:
    """Delete every vector whose ``expires_at`` has passed.

    Lists the index with its metadata (1,000 vectors a call), or one of
    ``segment_count`` segments of it, and deletes the expired keys in batches.
    ``deadline`` is a ``time.monotonic()`` value after which it stops early and
    says so in ``complete``; the next day's run starts again from the beginning.
    """
    resolved = _require_index(arn)
    sv = _client(client=client)
    cutoff = int(now if now is not None else time.time())
    scanned = deleted = 0
    pending: List[str] = []
    token: Optional[str] = None
    complete = 1
    while True:
        kwargs: Dict[str, Any] = {
            "indexArn": resolved,
            "maxResults": 1000,
            "returnMetadata": True,
        }
        if segment_count:
            kwargs["segmentCount"] = int(segment_count)
            kwargs["segmentIndex"] = int(segment_index or 0)
        if token:
            kwargs["nextToken"] = token
        page = sv.list_vectors(**kwargs)
        for vector in page.get("vectors", []):
            scanned += 1
            expires = (vector.get("metadata") or {}).get("expires_at")
            if isinstance(expires, (int, float)) and expires <= cutoff:
                pending.append(vector["key"])
        while len(pending) >= BATCH_SIZE:
            sv.delete_vectors(indexArn=resolved, keys=pending[:BATCH_SIZE])
            deleted += BATCH_SIZE
            pending = pending[BATCH_SIZE:]
        token = page.get("nextToken")
        if not token:
            break
        if deadline is not None and time.monotonic() > deadline:
            complete = 0
            break
    if pending:
        sv.delete_vectors(indexArn=resolved, keys=pending)
        deleted += len(pending)
    return {"scanned": scanned, "deleted": deleted, "complete": complete}


# ── the classification step's entry point ────────────────────────────────────

#: The metric counted when a document's section vectors could not be stored.
WRITE_FAILURE_METRIC = "SectionVectorWriteFailures"


def store_after_classification(
    document: "Document", config: Any, remaining_seconds: Optional[float] = None
) -> Dict[str, Any]:
    """Store ``document``'s section vectors if its profile asks; return the metering.

    Called by the classification step once the document's sections are final. A
    failure is logged and counted (:data:`WRITE_FAILURE_METRIC`) and does not fail
    the document: the vectors serve search, not processing, and a document whose
    vectors could not be written is processed exactly as it would be without the
    feature. Its previous vectors, if any, are left in place, because embedding
    happens before anything is deleted. The embedding calls made before a failure
    are still returned for metering, because they were billed.
    """
    classification = getattr(config, "classification", None)
    cfg = getattr(classification, "section_vectors", None)
    if cfg is None or not cfg.enabled:
        return {}
    embedder = SectionEmbedder()
    try:
        result = write_document_sections(
            document, cfg, embedder=embedder, remaining_seconds=remaining_seconds
        )
        if result["written"] or result["deleted"]:
            logger.info(
                "Section vectors for %s: %d written, %d stale deleted",
                document.input_key,
                result["written"],
                result["deleted"],
            )
    except Exception as e:
        logger.error(
            "Could not store the section vectors of %s; the document is processed "
            "without them: %s",
            document.input_key,
            e,
            exc_info=True,
        )
        try:
            from idp_common import metrics

            metrics.put_metric(WRITE_FAILURE_METRIC, 1)
        except Exception:  # pragma: no cover - metrics are best effort
            logger.debug("could not put %s", WRITE_FAILURE_METRIC, exc_info=True)
    return embedder.metering
