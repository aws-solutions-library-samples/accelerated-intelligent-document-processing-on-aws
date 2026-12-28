#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Benchmark multi-document discovery against a collection whose classes are known.

Multi-document discovery (docs/discovery.md, "Multi-Document Collection Discovery")
embeds each document's first page, clusters the embeddings, and has an agent propose a
class name and a JSON Schema per cluster. This script builds a collection from test sets
whose class of every document is known, runs discovery on it once, and scores what it
proposed against those classes. The method is on docs/benchmarking/index.md
("Discovery output quality").

The collection (`build`): `--per-class` documents of each class, chosen in name order
from the stack's test sets, so the same stack gives the same collection. Each file is
renamed to a hash of its test set and name, so no file name says its class:

    ocr-benchmark          the nine OmniAI formats, by each document's ground-truth
                           class (`baseline/<doc>/sections/1/result.json`)
    realkie-fcc-verified   Invoice
    fake-w2                W2

What is scored (`run`), all from discovery's own output:

    classes_true / classes_proposed
                        the true class count and the classes discovery proposed
                        (clusters with a schema; failed clusters are counted apart)
    noise_documents     documents clustered into no class (min_cluster_size)
    purity              the share of clustered documents in a cluster whose most
                        common true class is theirs
    classes_recovered   true classes with a cluster in which they are the most common
                        class and that holds at least half of their documents
    split_classes       true classes whose documents fall in more than one cluster
    merged_clusters     clusters holding documents of more than one true class
    adjusted_rand       the adjusted Rand index of the clustering against the true
                        classes (noise documents each their own cluster), 1 is
                        perfect and 0 is chance
    name_agrees         for each recovered class, whether the proposed name holds one
                        of the class's keywords (KEYWORDS), case and punctuation
                        ignored
    field_recall        for each recovered class, the share of the preset schema's
                        leaf fields whose normalized name equals, contains or is
                        contained in a leaf field name of the proposed schema (at
                        least four characters). A lexical lower bound: a synonym does
                        not match
    tokens, cost        the agent's and the reflection's Bedrock tokens, priced with
                        config_library/pricing.yaml; the embedding calls are counted,
                        not priced

Usage:
    AWS_PROFILE=... python3 benchmarks/harness/discovery_bench.py build \\
        --stack b71b-bench --region us-west-2 --per-class 4 --out ~/bench-work/discovery
    AWS_PROFILE=... python3 benchmarks/harness/discovery_bench.py run \\
        --collection ~/bench-work/discovery --region us-west-2 --release 0.7.1.dev1 \\
        --out benchmarks/results/v0.7.1.dev1/discovery/summary.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import threading
import time
import weakref
from collections import Counter
from pathlib import Path
from typing import Any

import yaml

REPO = Path(__file__).resolve().parents[2]
PRESETS = REPO / "config_library" / "unified"
PRICING = REPO / "config_library" / "pricing.yaml"

#: Test sets the collection draws on, the preset holding their classes, and the class
#: of every document when the test set holds one class only.
SOURCES = {
    "ocr-benchmark": {"preset": "ocr-benchmark", "class": None},
    "realkie-fcc-verified": {"preset": "realkie-fcc-verified", "class": "Invoice"},
    "fake-w2": {"preset": "fake-w2", "class": "W2"},
}

#: Words a proposed class name must hold one of to agree with a true class.
KEYWORDS = {
    "BANK_CHECK": ["check", "cheque"],
    "COMMERCIAL_LEASE_AGREEMENT": ["lease"],
    "CREDIT_CARD_STATEMENT": ["creditcard", "cardstatement"],
    "DELIVERY_NOTE": ["delivery", "packing", "shipping"],
    "EQUIPMENT_INSPECTION": ["inspection"],
    "GLOSSARY": ["glossary"],
    "PETITION_FORM": ["petition", "nomination"],
    "REAL_ESTATE": ["realestate", "property", "propertysales"],
    "SHIFT_SCHEDULE": ["schedule", "roster", "shift"],
    "Invoice": ["invoice", "order", "broadcast", "advertis"],
    "W2": ["w2", "wageandtax", "wage"],
}

MIN_FIELD_CHARS = 4


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


# --------------------------------------------------------------------------- build


def stack_bucket(stack: str, region: str) -> str:
    import boto3  # noqa: PLC0415

    cfn = boto3.client("cloudformation", region_name=region)
    for page in cfn.get_paginator("list_stack_resources").paginate(StackName=stack):
        for r in page["StackResourceSummaries"]:
            if r["LogicalResourceId"] == "TestSetBucket":
                return r["PhysicalResourceId"]
    raise SystemExit(f"{stack}: no TestSetBucket")


def doc_class(s3: Any, bucket: str, testset: str, doc: str) -> str | None:
    key = f"{testset}/baseline/{doc}/sections/1/result.json"
    try:
        body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    except s3.exceptions.NoSuchKey:
        return None
    data = json.loads(body)
    info = data.get("document_class") or {}
    return info.get("type") if isinstance(info, dict) else str(info)


def cmd_build(args: argparse.Namespace) -> int:
    import boto3  # noqa: PLC0415

    s3 = boto3.client("s3", region_name=args.region)
    bucket = stack_bucket(args.stack, args.region)
    out = Path(args.out).expanduser()
    docs_dir = out / "documents"
    docs_dir.mkdir(parents=True, exist_ok=True)
    truth: dict[str, dict[str, str]] = {}
    for testset, src in SOURCES.items():
        keys: list[str] = []
        for page in s3.get_paginator("list_objects_v2").paginate(
            Bucket=bucket, Prefix=f"{testset}/input/"
        ):
            keys += [o["Key"] for o in page.get("Contents", [])]
        taken: Counter[str] = Counter()
        for key in sorted(keys):
            doc = key.split("/input/", 1)[1]
            cls = src["class"] or doc_class(s3, bucket, testset, doc)
            if not cls or taken[cls] >= args.per_class:
                continue
            # A neutral name: the agent may read file names, and the test set's name
            # or the source file's would tell it the class.
            digest = hashlib.sha256(f"{testset}/{doc}".encode()).hexdigest()[:12]
            name = f"doc-{digest}{Path(doc).suffix.lower()}"
            s3.download_file(bucket, key, str(docs_dir / name))
            truth[name] = {"class": cls, "testset": testset, "document": doc}
            taken[cls] += 1
        print(f"{testset}: {dict(taken)}")
    (out / "truth.json").write_text(json.dumps(truth, indent=2) + "\n", "utf-8")
    print(f"wrote {len(truth)} documents to {docs_dir}")
    return 0


# --------------------------------------------------------------------------- score


def leaves(
    schema: Any, root: Any = None, seen: frozenset[str] = frozenset()
) -> list[str]:
    """Leaf field names of a JSON Schema: `properties` and array `items` are followed,
    and so is a local `$ref` (`#/$defs/<name>` or `#/definitions/<name>`) into the
    schema's own definitions, so a line item defined once under `$defs` counts its own
    fields. A field with no fields of its own is a leaf, kept by its own name; a
    reference that cannot be resolved, or that refers back to a definition already
    being followed, is a leaf too."""
    root = schema if root is None else root
    out: list[str] = []
    if not isinstance(schema, dict):
        return out
    ref = schema.get("$ref")
    if isinstance(ref, str) and ref.startswith("#/") and ref not in seen:
        target: Any = root
        for part in ref[2:].split("/"):
            target = target.get(part) if isinstance(target, dict) else None
        if isinstance(target, dict):
            return leaves(target, root, seen | {ref})
        return out
    props = schema.get("properties")
    if isinstance(props, dict):
        for name, sub in props.items():
            inner = leaves(sub, root, seen)
            out += inner or [name]
    items = schema.get("items")
    if isinstance(items, dict):
        out += leaves(items, root, seen)
    return out


def preset_classes() -> dict[str, dict[str, Any]]:
    found: dict[str, dict[str, Any]] = {}
    for src in SOURCES.values():
        cfg = yaml.safe_load(
            (PRESETS / src["preset"] / "config.yaml").read_text(encoding="utf-8")
        )
        for cls in cfg.get("classes") or []:
            found[str(cls.get("$id") or cls.get("x-aws-idp-document-type"))] = cls
    return found


def field_recall(truth_schema: dict[str, Any], proposed: dict[str, Any]) -> float:
    want = {norm(n) for n in leaves(truth_schema) if len(norm(n)) >= MIN_FIELD_CHARS}
    have = {norm(n) for n in leaves(proposed) if len(norm(n)) >= MIN_FIELD_CHARS}
    if not want:
        return 0.0
    hit = sum(1 for w in want if any(w == h or w in h or h in w for h in have))
    return hit / len(want)


def adjusted_rand(true: list[str], pred: list[str]) -> float:
    from sklearn.metrics import adjusted_rand_score  # noqa: PLC0415

    return float(adjusted_rand_score(true, pred))


def score(
    truth: dict[str, dict[str, str]],
    assignment: dict[str, int],
    classes: list[dict[str, Any]],
    presets: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """Score discovery's clustering and classes against the true classes.

    `assignment` is each clustered document's cluster ID, -1 for noise.
    """
    true_classes = sorted({t["class"] for t in truth.values()})
    by_cluster: dict[int, Counter[str]] = {}
    for doc, cid in assignment.items():
        if cid >= 0:
            by_cluster.setdefault(cid, Counter())[truth[doc]["class"]] += 1
    clustered = sum(sum(c.values()) for c in by_cluster.values())
    purity = (
        sum(c.most_common(1)[0][1] for c in by_cluster.values()) / clustered
        if clustered
        else 0.0
    )
    sizes = Counter(t["class"] for t in truth.values())
    proposed = {int(c.get("cluster_id", -2)): c for c in classes}
    recovered: dict[str, int] = {}
    for cid, counts in by_cluster.items():
        top, n = counts.most_common(1)[0]
        if n * 2 >= sizes[top] and (
            top not in recovered or n > by_cluster[recovered[top]][top]
        ):
            recovered[top] = cid
    per_class = []
    for cls in true_classes:
        cid = recovered.get(cls)
        row: dict[str, Any] = {
            "class": cls,
            "documents": sizes[cls],
            "clusters": sorted({cid2 for cid2, c in by_cluster.items() if c.get(cls)}),
            "recovered": cid is not None,
        }
        if cid is not None:
            found = proposed.get(cid) or {}
            name = str(found.get("classification") or "")
            row["cluster"] = cid
            row["proposed_name"] = name
            row["name_agrees"] = any(k in norm(name) for k in KEYWORDS.get(cls, []))
            schema = found.get("json_schema") or {}
            row["proposed_fields"] = len(leaves(schema))
            row["preset_fields"] = len(leaves(presets.get(cls) or {}))
            row["field_recall"] = round(field_recall(presets.get(cls) or {}, schema), 4)
            row["documents_in_cluster"] = by_cluster[cid][cls]
            row["cluster_size"] = sum(by_cluster[cid].values())
        per_class.append(row)
    noise = [d for d, c in assignment.items() if c < 0]
    labels_true = [truth[d]["class"] for d in assignment]
    labels_pred = [
        str(c) if c >= 0 else f"noise-{i}" for i, c in enumerate(assignment.values())
    ]
    good = [c for c in classes if not c.get("error")]
    recov = [r for r in per_class if r["recovered"]]
    return {
        "classes_true": len(true_classes),
        "classes_proposed": len(good),
        "clusters_failed": len(classes) - len(good),
        "documents": len(truth),
        "documents_clustered": clustered,
        "noise_documents": len(noise),
        "failed_embeddings": len(truth) - len(assignment),
        "purity": round(purity, 4),
        "adjusted_rand": round(adjusted_rand(labels_true, labels_pred), 4),
        "classes_recovered": len(recov),
        "split_classes": sum(1 for r in per_class if len(r["clusters"]) > 1),
        "merged_clusters": sum(1 for c in by_cluster.values() if len(c) > 1),
        "names_agree": sum(1 for r in recov if r.get("name_agrees")),
        "mean_field_recall": round(
            sum(r["field_recall"] for r in recov) / len(recov), 4
        )
        if recov
        else None,
        "per_class": per_class,
        "clusters": {
            str(cid): {
                "proposed_name": str((proposed.get(cid) or {}).get("classification")),
                "true_classes": dict(counts),
            }
            for cid, counts in sorted(by_cluster.items())
        },
    }


# --------------------------------------------------------------------------- run


class Usage:
    """Bedrock tokens the run used, by model, from the agent results and the
    reflection call's metering."""

    def __init__(self) -> None:
        self.by_model: dict[str, Counter[str]] = {}
        self.embedding_calls = 0
        # Discovery analyses clusters on several threads at once.
        self.lock = threading.Lock()

    def add(self, model: str, usage: dict[str, Any]) -> None:
        with self.lock:
            tally = self.by_model.setdefault(model, Counter())
            for key in ("inputTokens", "outputTokens", "cacheReadInputTokens"):
                tally[key] += int(usage.get(key) or 0)
            tally["cacheWriteInputTokens"] += int(
                usage.get("cacheWriteInputTokens") or usage.get("cacheWriteTokens") or 0
            )

    def priced(self) -> tuple[float, list[str]]:
        prices = {
            e["name"]: {u["name"]: float(u["price"]) for u in e.get("units") or []}
            for e in yaml.safe_load(PRICING.read_text(encoding="utf-8"))["pricing"]
        }
        total, unpriced = 0.0, []
        for model, tally in self.by_model.items():
            entry = prices.get(f"bedrock/{model}") or {}
            for unit, n in tally.items():
                if not n:
                    continue
                if unit not in entry:
                    unpriced.append(f"bedrock/{model}|{unit}")
                    continue
                total += n * entry[unit]
        return total, unpriced


def cmd_run(args: argparse.Namespace) -> int:
    from idp_common.discovery.multi_document_discovery import (  # noqa: PLC0415
        MultiDocumentDiscovery,
    )

    collection = Path(args.collection).expanduser()
    truth = json.loads((collection / "truth.json").read_text(encoding="utf-8"))
    discovery = MultiDocumentDiscovery(region=args.region, config={})
    usage = Usage()
    analysis_model = str(discovery.analysis_model_id)

    import strands  # noqa: PLC0415

    original_call = strands.Agent.__call__

    # An agent's `accumulated_usage` is cumulative over its lifetime, so each call
    # books only what it added since the agent's previous call. What was booked is
    # kept on the agent itself: an id() can be reused once an agent is collected.
    booked: weakref.WeakKeyDictionary[Any, dict[str, int]] = weakref.WeakKeyDictionary()

    def counted_call(self: Any, *a: Any, **kw: Any) -> Any:
        result = original_call(self, *a, **kw)
        metrics = getattr(result, "metrics", None)
        acc = {
            k: int(v or 0)
            for k, v in dict(getattr(metrics, "accumulated_usage", None) or {}).items()
            if isinstance(v, (int, float))
        }
        before = booked.get(self, {})
        usage.add(analysis_model, {k: v - before.get(k, 0) for k, v in acc.items()})
        booked[self] = acc
        return result

    strands.Agent.__call__ = counted_call  # type: ignore[method-assign]
    from idp_common.bedrock.client import BedrockClient  # noqa: PLC0415

    original_invoke = BedrockClient.invoke_model

    def counted_invoke(self: Any, *a: Any, **kw: Any) -> Any:
        response = original_invoke(self, *a, **kw)
        for key, value in (response.get("metering") or {}).items():
            if isinstance(value, dict) and "bedrock/" in key:
                usage.add(key.split("bedrock/", 1)[1], value)
        return response

    BedrockClient.invoke_model = counted_invoke  # type: ignore[method-assign]

    seen: dict[str, Any] = {}

    def progress(step: str, data: Any = None) -> None:
        if step in ("embeddings_complete", "clustering_complete"):
            seen[step] = data
        if step == "embedding_progress":
            usage.embedding_calls = int((data or {}).get("done") or 0)
        print(f"  {step}", flush=True)

    started = time.time()
    try:
        result = discovery.run_local_pipeline(
            document_dir=str(collection / "documents"), progress_callback=progress
        )
    finally:
        # The counters replace library methods on the class; put them back.
        strands.Agent.__call__ = original_call  # type: ignore[method-assign]
        BedrockClient.invoke_model = original_invoke  # type: ignore[method-assign]
    seconds = time.time() - started
    for stage in ("embeddings_complete", "clustering_complete"):
        if stage not in seen:
            raise SystemExit(f"discovery reported no {stage} step; nothing to score")
    valid = [Path(k).name for k in seen["embeddings_complete"]["valid_keys"]]
    labels = [int(x) for x in seen["clustering_complete"]["cluster_labels"]]
    assignment = dict(zip(valid, labels, strict=True))
    scores = score(truth, assignment, result.discovered_classes, preset_classes())
    cost, unpriced = usage.priced()
    out = {
        "benchmark": "discovery-output-quality",
        "release": args.release,
        "measured": args.measured,
        "region": args.region,
        "embedding_model": discovery.embedding_model_id,
        "analysis_model": analysis_model,
        "min_cluster_size": discovery.min_cluster_size,
        "seconds": round(seconds, 1),
        "tokens": {m: dict(t) for m, t in usage.by_model.items()},
        "embedding_calls": usage.embedding_calls,
        "cost_usd": round(cost, 4),
        "cost_unpriced": unpriced,
        "pricing_note": "Bedrock tokens of the agent and the reflection, priced "
        "with config_library/pricing.yaml; embedding calls are counted, not priced",
        **scores,
        "proposed_classes": [
            {
                "cluster_id": c.get("cluster_id"),
                "classification": c.get("classification"),
                "document_count": c.get("document_count"),
                "fields": len(leaves(c.get("json_schema") or {})),
                "error": c.get("error"),
            }
            for c in result.discovered_classes
        ],
        "assignment": assignment,
        "truth": {d: t["class"] for d, t in truth.items()},
    }
    path = Path(args.out)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in out.items() if not isinstance(v, (list, dict))}))
    print(f"wrote {path}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    b = sub.add_parser("build", help="download a collection with known classes")
    b.add_argument("--stack", required=True)
    b.add_argument("--region", required=True)
    b.add_argument("--per-class", type=int, default=4)
    b.add_argument("--out", required=True)
    b.set_defaults(func=cmd_build)
    r = sub.add_parser("run", help="run discovery once and score it")
    r.add_argument("--collection", required=True)
    r.add_argument("--region", required=True)
    r.add_argument("--release", required=True)
    r.add_argument("--measured", default="December 2026")
    r.add_argument("--out", required=True)
    r.set_defaults(func=cmd_run)
    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
