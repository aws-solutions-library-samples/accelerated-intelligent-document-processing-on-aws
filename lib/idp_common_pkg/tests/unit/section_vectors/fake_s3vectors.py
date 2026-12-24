# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""An in-memory stand-in for the S3 Vectors data-plane calls section_vectors makes.

moto has no S3 Vectors. This implements the measured behaviour the module relies
on (spike on #2176): PutVectors overwrites a key, DeleteVectors of a missing key
succeeds, a query returns at most 100 results a page with a ``nextToken`` while
more remain up to ``topK``, filters support ``$and``/``$eq``/``$in``/``$gt``, and
the dimension is enforced.
"""

from __future__ import annotations

import hashlib
from typing import Any, Dict, List, Optional

PAGE = 100


def _matches(meta: Dict[str, Any], flt: Optional[Dict[str, Any]]) -> bool:
    if not flt:
        return True
    for key, cond in flt.items():
        if key == "$and":
            if not all(_matches(meta, c) for c in cond):
                return False
            continue
        value = meta.get(key)
        for op, operand in cond.items():
            if op == "$eq" and value != operand:
                return False
            if op == "$in" and value not in operand:
                return False
            if op == "$gt" and not (value is not None and value > operand):
                return False
    return True


class FakeS3Vectors:
    def __init__(self, dimension: int = 1024):
        self.dimension = dimension
        self.vectors: Dict[str, Dict[str, Any]] = {}
        self.calls: List[str] = []
        self.fail_put = False

    def put_vectors(self, *, indexArn: str, vectors: List[Dict[str, Any]]):
        self.calls.append("put")
        if self.fail_put:
            raise RuntimeError("put refused")
        assert 1 <= len(vectors) <= 500
        for v in vectors:
            if len(v["data"]["float32"]) != self.dimension:
                raise ValueError("wrong dimension")
            self.vectors[v["key"]] = v
        return {}

    def delete_vectors(self, *, indexArn: str, keys: List[str]):
        self.calls.append("delete")
        assert 1 <= len(keys) <= 500
        for k in keys:
            self.vectors.pop(k, None)
        return {}

    def query_vectors(
        self,
        *,
        indexArn: str,
        topK: int,
        queryVector: Dict[str, Any],
        filter: Optional[Dict[str, Any]] = None,
        returnMetadata: bool = False,
        returnDistance: bool = False,
        nextToken: Optional[str] = None,
    ):
        self.calls.append("query")
        q = queryVector["float32"]
        assert len(q) == self.dimension
        hits = []
        for key in sorted(self.vectors):
            v = self.vectors[key]
            if not _matches(v.get("metadata") or {}, filter):
                continue
            d = 1.0 - sum(a * b for a, b in zip(q, v["data"]["float32"]))
            hits.append((d, key, v))
        hits.sort(key=lambda h: (h[0], h[1]))
        hits = hits[:topK]
        start = int(nextToken or 0)
        page = hits[start : start + PAGE]
        out: Dict[str, Any] = {"vectors": []}
        for d, key, v in page:
            item: Dict[str, Any] = {"key": key}
            if returnMetadata:
                item["metadata"] = dict(v.get("metadata") or {})
            if returnDistance:
                item["distance"] = d
            out["vectors"].append(item)
        if start + PAGE < len(hits):
            out["nextToken"] = str(start + PAGE)
        return out

    def list_vectors(
        self,
        *,
        indexArn: str,
        maxResults: int,
        returnMetadata: bool = False,
        nextToken: Optional[str] = None,
        segmentCount: Optional[int] = None,
        segmentIndex: Optional[int] = None,
    ):
        self.calls.append("list")
        keys = sorted(self.vectors)
        if segmentCount:
            # A key's segment is fixed, as the service's is: by a hash of the key.
            keys = [
                k
                for k in keys
                if int(hashlib.sha256(k.encode()).hexdigest(), 16) % segmentCount
                == segmentIndex
            ]
        start = int(nextToken or 0)
        page = keys[start : start + maxResults]
        out: Dict[str, Any] = {
            "vectors": [
                {
                    "key": k,
                    **(
                        {"metadata": dict(self.vectors[k].get("metadata") or {})}
                        if returnMetadata
                        else {}
                    ),
                }
                for k in page
            ]
        }
        if start + maxResults < len(keys):
            out["nextToken"] = str(start + maxResults)
        return out


class FakeEmbedder:
    """A SectionEmbedder stand-in: a deterministic unit vector per input."""

    model_id = "us.cohere.embed-v4:0"

    def __init__(self, fail_after: Optional[int] = None):
        import threading

        self._lock = threading.Lock()
        self.metering: Dict[str, Any] = {}
        self.calls = 0
        self.fail_after = fail_after

    @property
    def identity(self) -> str:
        from idp_common.section_vectors import embedding_identity

        return embedding_identity(self.model_id)

    def _vector(self, seed: str) -> List[float]:
        import hashlib

        raw = [b / 255.0 + 0.01 for b in hashlib.sha256(seed.encode()).digest()]
        vec = (raw * (1024 // len(raw) + 1))[:1024]
        n = sum(x * x for x in vec) ** 0.5
        return [x / n for x in vec]

    def _count(self) -> None:
        with self._lock:
            self.calls += 1
            if self.fail_after is not None and self.calls > self.fail_after:
                raise RuntimeError("throttled")
            key = "SectionVectors/bedrock/us.cohere.embed-v4:0"
            units = self.metering.setdefault(key, {"requests": 0, "inputTokens": 0})
            units["requests"] += 1
            units["inputTokens"] += 1000

    def embed(self, *, text=None, image_bytes=None, input_type) -> List[float]:
        self._count()
        return self._vector(text or "")

    def embed_section(self, document, page_ids, cfg):
        self._count()
        return self._vector(",".join(page_ids))
