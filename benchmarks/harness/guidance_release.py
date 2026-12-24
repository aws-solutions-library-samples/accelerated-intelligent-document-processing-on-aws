#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Re-measure the Benchmarks by Problem Set pages on a release, and compare Findings.

`make guidance-benchmarks` runs this. Three subcommands:

run
    Re-runs every measured benchmark of benchmarks/matrices/guidance_ablations.yaml (an
    ablation with a `set` list and a results file, that is neither `deprecated` nor
    derived from another) on the stack, for the named release, then renders the pages.
    For each benchmark it:

    1. copies the current results file to `<workdir>/previous/<ID>.json`, the side
       `compare` reads;
    2. starts a fresh run manifest when the manifest's release is not this one,
       carrying the results file's Finding (`verdict`) and its pin (finding_pin.py)
       into it, so the re-run keeps the Finding and the pin says it was written for
       the earlier results;
    3. runs run_guidance_ablation.py, which uploads one profile per value and run,
       starts the Test Studio runs, waits, and collects the results file. A runner
       resumes its manifest, so a run that was lost or failed its failure limit is
       started again on the next attempt (`--attempts`, default 2);
    4. runs the benchmark's follow-on analysis, when it has one (FOLLOW_ON).

    Then it renders both renderers and prints the `compare` report. A benchmark whose
    runs could not all finish keeps the runs that did; its page shows the sample it got.

compare
    A report, never a gate: for each benchmark, whether its results moved since the
    Finding's pin was written, every number the Finding quotes, and every pair of
    values whose "measurable difference" verdict (|a - b| > 2 * sqrt(se_a^2 + se_b^2),
    the pages' rule) changed between the previous results and the current ones, on the
    plotted metric and on cost. It exits 0 whatever it finds; the release validation
    report carries it (.claude/skills/release-validation/SKILL.md, tier F5).

confirm
    Re-pins Findings to the current results once someone has re-read them against the
    new numbers, optionally with new text (`--verdict`), in both the results file and
    its manifest, and re-renders.

Usage:
    AWS_PROFILE=... python3 benchmarks/harness/guidance_release.py run \\
        --stack b71b-bench --region us-west-2 --release 0.7.1.dev1 \\
        --measured "December 2026" --checkout . [--only EX-02,DG-01|extraction]
    python3 benchmarks/harness/guidance_release.py compare [--only ...]
    python3 benchmarks/harness/guidance_release.py confirm EX-03 [--verdict "..."]
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import json
import math
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml
from finding_pin import fingerprint, is_current, pin_for

HARNESS = Path(__file__).resolve().parent
REPO = HARNESS.parents[1]
REGISTRY = REPO / "benchmarks" / "matrices" / "guidance_ablations.yaml"
RESULTS = REPO / "benchmarks" / "results" / "guidance"
MANIFESTS = RESULTS / "manifests"

#: Analyses some benchmarks' pages read beside their results file, re-derived from the
#: manifest after a re-run: (script, its arguments after the manifest path).
FOLLOW_ON: dict[str, list[tuple[str, list[str]]]] = {
    "SC-11": [
        (
            "analyze_splitting_approaches.py",
            ["--dataset", "docsplit", "--out", str(RESULTS / "SC-11-analysis.json")],
        )
    ],
    "SC-13": [
        (
            "analyze_splitting_approaches.py",
            [
                "--dataset",
                ds,
                "--out",
                str(RESULTS / f"SC-13-analysis-{ds}.json"),
            ],
        )
        for ds in ("docsplit_100", "docsplit_sameclass")
    ],
    "SC-14": [
        ("fit_length_breakeven.py", ["--out", str(RESULTS / "SC-14-breakeven.json")])
    ],
}

RENDERERS = ("render_guidance.py", "render_splitting_approaches.py")

#: Manifest keys that describe one set of runs, which a fresh manifest does not keep.
RUN_KEYS = {"runs", "cache_isolated", "stack", "region", "release", "measured"}


def default_workdir() -> Path:
    return Path(
        os.environ.get("GUIDANCE_WORKDIR", "~/bench-work/guidance-runs")
    ).expanduser()


def load_registry() -> dict[str, Any]:
    return yaml.safe_load(REGISTRY.read_text(encoding="utf-8"))


def measured(reg: dict[str, Any]) -> list[dict[str, Any]]:
    """The benchmarks a release re-run re-measures, in registry order."""
    return [
        ab
        for ab in reg["ablations"]
        if ab.get("set")
        and not ab.get("deprecated")
        and not ab.get("derives")
        and (RESULTS / f"{ab['id']}.json").exists()
    ]


def select(reg: dict[str, Any], only: str | None) -> list[dict[str, Any]]:
    """`--only`: comma-separated benchmark IDs and page slugs."""
    found = measured(reg)
    if not only:
        return found
    wanted = {w.strip() for w in only.split(",") if w.strip()}
    picked = [ab for ab in found if ab["id"] in wanted or ab.get("page") in wanted]
    known = {ab["id"] for ab in found} | {ab["page"] for ab in found if ab.get("page")}
    unknown = sorted(wanted - known)
    if unknown:
        raise SystemExit(f"--only names no measured benchmark or page: {unknown}")
    return picked


def read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def seed_manifest(ab_id: str, release: str) -> Path:
    """The benchmark's manifest for `release`: the existing one when it is for this
    release (a resumed run), else a fresh one carrying the Finding and its pin."""
    mpath = MANIFESTS / f"{ab_id}.json"
    old = read_json(mpath) if mpath.exists() else {}
    if old.get("release") == release:
        return mpath
    results = read_json(RESULTS / f"{ab_id}.json")
    # Keys set by hand in a manifest (such as `common_docs`, which changes how the
    # collector pools packet metrics) carry over, so a re-run measures what the
    # previous one did; what the runner writes for a run, and the runs, start fresh.
    fresh: dict[str, Any] = {
        k: v for k, v in old.items() if k not in RUN_KEYS | {"verdict", "finding"}
    }
    fresh.update(
        ablation=ab_id,
        verdict=results.get("verdict") or old.get("verdict") or "",
        runs={},
    )
    pin = results.get("finding") or pin_for(results)
    fresh["finding"] = pin
    MANIFESTS.mkdir(parents=True, exist_ok=True)
    write_json(mpath, fresh)
    return mpath


def complete(ab: dict[str, Any], reg: dict[str, Any], mpath: Path, runs: int) -> bool:
    """Whether the manifest has every run of every value of every dataset."""
    man = read_json(mpath)
    keys = [k for k in ab["datasets"] if reg["datasets"][k].get("testset")]
    return all(
        len(man["runs"].get(k, {}).get(v, [])) >= runs
        for k in keys
        for v in ab["values"]
    )


def run_one(args: argparse.Namespace, ab: dict[str, Any], reg: dict[str, Any]) -> str:
    ab_id = ab["id"]
    previous = Path(args.workdir) / "previous"
    previous.mkdir(parents=True, exist_ok=True)
    saved = previous / f"{ab_id}.json"
    current = RESULTS / f"{ab_id}.json"
    # The previous side is the results as they were before this release's first
    # attempt; a resumed run must not overwrite it with its own partial results.
    if not saved.exists() or read_json(saved).get("release") != args.release:
        if read_json(current).get("release") != args.release:
            shutil.copyfile(current, saved)
    mpath = seed_manifest(ab_id, args.release)
    runs = int(args.runs or ab["runs"])
    log = Path(args.workdir) / f"{ab_id}.log"
    for attempt in range(1, args.attempts + 1):
        cmd = [
            sys.executable,
            str(HARNESS / "run_guidance_ablation.py"),
            ab_id,
            "--stack",
            args.stack,
            "--region",
            args.region,
            "--checkout",
            str(Path(args.checkout).resolve()),
            "--release",
            args.release,
            "--measured",
            args.measured,
            "--workdir",
            str(args.workdir),
            "--concurrency",
            # A benchmark whose method needs it names its own (TU-06 times one run at
            # a time); the rest take the command's.
            str(ab.get("concurrency") or args.concurrency),
        ]
        if args.runs:
            cmd += ["--runs", str(args.runs)]
        with log.open("a", encoding="utf-8") as fh:
            fh.write(f"\n=== attempt {attempt}: {' '.join(cmd)}\n")
            fh.flush()
            rc = subprocess.run(cmd, stdout=fh, stderr=subprocess.STDOUT, check=False)
        if complete(ab, reg, mpath, runs):
            break
        print(f"{ab_id}: attempt {attempt} left runs missing (rc {rc.returncode})")
    for script, extra in FOLLOW_ON.get(ab_id, []):
        with log.open("a", encoding="utf-8") as fh:
            subprocess.run(
                [sys.executable, str(HARNESS / script), str(mpath), *extra],
                stdout=fh,
                stderr=subprocess.STDOUT,
                check=False,
            )
    state = "complete" if complete(ab, reg, mpath, runs) else "INCOMPLETE"
    return f"{ab_id}: {state} (log {log})"


def render() -> int:
    worst = 0
    for script in RENDERERS:
        rc = subprocess.run([sys.executable, str(HARNESS / script)], check=False)
        worst = max(worst, rc.returncode)
    return worst


def estimate(
    ab: dict[str, Any], reg: dict[str, Any], runs: int | None = None
) -> tuple[float, list[str]]:
    """What re-running a benchmark costs, from its committed results: each value's
    priced cost per document times the documents and runs it will run again. Values
    the results file has no usage for are named, unpriced."""
    results = read_json(RESULTS / f"{ab['id']}.json")
    costs = priced(results)
    runs = int(runs or ab.get("runs") or 3)
    total, missing = 0.0, []
    for ds_key in ab.get("datasets") or []:
        docs = int((reg["datasets"].get(ds_key) or {}).get("docs") or 0)
        if not docs:
            missing.append(f"{ds_key} (no document count)")
            continue
        for value in ab.get("values") or []:
            cell = costs.get(f"{ds_key}|{value}")
            if cell is None:
                missing.append(f"{ds_key}|{value}")
                continue
            total += cell["mean"] / 1000 * docs * runs
    return total, missing


def cmd_run(args: argparse.Namespace) -> int:
    reg = load_registry()
    picked = select(reg, args.only)
    # The spend first, from the committed results: a full pass is thousands of dollars.
    grand = 0.0
    for ab in picked:
        cost, missing = estimate(ab, reg, getattr(args, "runs", None))
        grand += cost
        note = f"; not priced: {', '.join(missing)}" if missing else ""
        print(f"  {ab['id']}: about ${cost:,.0f}{note}")
    print(f"estimated Bedrock, Textract and BDA spend: about ${grand:,.0f}")
    if not args.confirm_spend:
        print("nothing run: pass --confirm-spend (make: GUIDANCE_CONFIRM=1) to run")
        return 0
    print(f"re-measuring {len(picked)} benchmarks on {args.stack} for {args.release}")
    # A benchmark that times documents (`concurrency: 1`, TU-06) must have the stack to
    # itself, so it runs alone after the others, whatever `--parallel` says.
    alone = [ab for ab in picked if ab.get("concurrency") == 1]
    alone_ids = {ab["id"] for ab in alone}
    shared = [ab for ab in picked if ab["id"] not in alone_ids]
    with cf.ThreadPoolExecutor(max_workers=args.parallel) as pool:
        for line in pool.map(lambda ab: run_one(args, ab, reg), shared):
            print(line, flush=True)
    for ab in alone:
        print(f"{ab['id']}: running alone on the stack", flush=True)
        print(run_one(args, ab, reg), flush=True)
    rc = render()
    args.previous = Path(args.workdir) / "previous"
    print(compare_report(reg, picked, args.previous))
    return rc


# --------------------------------------------------------------------------- compare

NUMBER = re.compile(r"(?<![\w.])[-+]?\$?\d[\d,]*(?:\.\d+)?%?×?")


def numbers_in(text: str) -> list[str]:
    """The figures a Finding quotes: amounts, shares, counts and ratios."""
    return [m.group(0) for m in NUMBER.finditer(text or "")]


def relation(a: dict[str, float], b: dict[str, float]) -> str:
    """`>`, `<` or `=`: whether a beats b by more than twice the combined SE."""
    gap = a["mean"] - b["mean"]
    bar = 2 * math.sqrt(a.get("se", 0.0) ** 2 + b.get("se", 0.0) ** 2)
    if gap > bar:
        return ">"
    if -gap > bar:
        return "<"
    return "="


def plotted_metric(ab: dict[str, Any], results: dict[str, Any]) -> str | None:
    plot = ab.get("plot")
    if isinstance(plot, list):
        plot = plot[0] if plot else None
    if plot:
        return str(plot)
    for metric in ab.get("metrics") or []:
        if any(k.endswith(f"|{metric}") for k in results.get("cells") or {}):
            return str(metric)
    return None


def priced(results: dict[str, Any]) -> dict[str, dict[str, float]]:
    """Cost per 1,000 documents per `dataset|value`, as the page prices it."""
    sys.path.insert(0, str(HARNESS))
    import render_guidance as rg  # noqa: PLC0415

    costs, _, _ = rg.price_usage(
        results.get("usage") or {},
        results.get("cost_basis") or {},
        rg.long_context_surcharges(results),
    )
    return costs


def metric_cells(
    results: dict[str, Any], metric: str | None
) -> dict[str, dict[str, float]]:
    """`dataset|value` -> cell, for one metric ("cost" for the priced cost)."""
    if metric == "cost":
        return priced(results)
    if not metric:
        return {}
    return {
        k.rsplit("|", 1)[0]: v
        for k, v in (results.get("cells") or {}).items()
        if k.endswith(f"|{metric}") and isinstance(v, dict)
    }


def flips(
    old: dict[str, dict[str, float]], new: dict[str, dict[str, float]]
) -> list[str]:
    """Pairs of values, within one dataset, whose relation changed."""
    out = []
    keys = sorted(set(old) & set(new))
    for i, a in enumerate(keys):
        for b in keys[i + 1 :]:
            if a.split("|", 1)[0] != b.split("|", 1)[0]:
                continue
            before, after = relation(old[a], old[b]), relation(new[a], new[b])
            if before != after:
                out.append(f"{a} {before} {b.split('|', 1)[1]} became {after}")
    return out


def fmt(cell: dict[str, float] | None) -> str:
    if not cell:
        return "—"
    return f"{cell['mean']:.4g} ± {2 * cell.get('se', 0.0):.2g}"


def compare_one(
    ab: dict[str, Any], current: dict[str, Any], previous: dict[str, Any] | None
) -> list[str]:
    pin = current.get("finding") or {}
    if ab.get("feature"):
        # The page writes this Finding from the data on every render
        # (render_splitting_approaches.py), so it is current by construction.
        return [
            f"### {ab['id']} ({ab.get('page') or 'no page'})",
            "",
            f"- Results: {current.get('release')}, {current.get('measured')}; the "
            "page writes its Finding from them, so there is nothing to confirm",
            "",
        ]
    moved = not is_current(current)
    lines = [f"### {ab['id']} ({ab.get('page') or 'no page'})", ""]
    lines.append(
        f"- Results: {current.get('release')}, {current.get('measured')}, "
        f"data `{fingerprint(current)}`"
    )
    lines.append(
        f"- Finding pinned to: {pin.get('release') or 'no pin'}, "
        f"{pin.get('measured') or ''} `{pin.get('data') or ''}` "
        f"({'MOVED: re-read and confirm or rewrite' if moved else 'current'})"
    )
    quoted = numbers_in(current.get("verdict") or "")
    lines.append(
        "- Figures the Finding quotes: " + (", ".join(quoted) if quoted else "none")
    )
    noted = numbers_in(str(ab.get("notes") or ""))
    if noted:
        lines.append(
            "- Figures the registry `notes` quote (shown under the Finding): "
            + ", ".join(noted)
        )
    if previous is None:
        lines += ["- No previous results to compare.", ""]
        return lines
    for metric in dict.fromkeys((plotted_metric(ab, current), "cost")):
        if not metric:
            continue
        old, new = metric_cells(previous, metric), metric_cells(current, metric)
        changed = flips(old, new)
        lines.append(
            f"- `{metric}`: {len(changed)} measurable-difference verdicts changed"
            + (":" if changed else "")
        )
        lines += [f"  - {c}" for c in changed]
        rows = sorted(set(old) | set(new))
        if rows and moved:
            lines += ["", f"  | `{metric}` | previous | current |", "  |---|---|---|"]
            lines += [
                f"  | {k} | {fmt(old.get(k))} | {fmt(new.get(k))} |" for k in rows
            ]
            lines.append("")
    lines.append("")
    return lines


def compare_report(
    reg: dict[str, Any], picked: list[dict[str, Any]], previous: Path | None
) -> str:
    lines = [
        "## Benchmarks by Problem Set: Findings against the re-measured results",
        "",
        "A report, not a gate. A MOVED Finding was written for other results: re-read",
        "it against the numbers on its page, then run `guidance_release.py confirm`",
        "(with `--verdict` when it needs new text).",
        "",
    ]
    for ab in picked:
        current = read_json(RESULTS / f"{ab['id']}.json")
        old_path = (previous / f"{ab['id']}.json") if previous else None
        old = read_json(old_path) if old_path and old_path.exists() else None
        if old is not None and fingerprint(old) == fingerprint(current):
            old = None
        lines += compare_one(ab, current, old)
    return "\n".join(lines)


def cmd_compare(args: argparse.Namespace) -> int:
    reg = load_registry()
    print(compare_report(reg, select(reg, args.only), args.previous))
    return 0


def cmd_confirm(args: argparse.Namespace) -> int:
    if args.verdict and len(args.ids) != 1:
        raise SystemExit("--verdict rewrites one Finding; name one benchmark")
    for ab_id in args.ids:
        path = RESULTS / f"{ab_id}.json"
        results = read_json(path)
        if args.verdict:
            results["verdict"] = args.verdict
        results["finding"] = pin_for(results)
        # Keep the pin next to the verdict in the file.
        ordered: dict[str, Any] = {}
        for key, value in results.items():
            if key == "finding":
                continue
            ordered[key] = value
            if key == "verdict":
                ordered["finding"] = results["finding"]
        ordered.setdefault("finding", results["finding"])
        write_json(path, ordered)
        mpath = MANIFESTS / f"{ab_id}.json"
        if mpath.exists():
            man = read_json(mpath)
            man["verdict"] = results["verdict"]
            man["finding"] = results["finding"]
            write_json(mpath, man)
        print(f"{ab_id}: Finding pinned to {results['finding']}")
    return render()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="re-measure the benchmarks and render the pages")
    run.add_argument("--stack", required=True)
    run.add_argument("--region", required=True)
    run.add_argument("--release", required=True)
    run.add_argument("--measured", required=True, help='e.g. "December 2026"')
    run.add_argument("--checkout", default=str(REPO))
    run.add_argument("--workdir", type=Path, default=default_workdir())
    run.add_argument("--only", help="comma-separated benchmark IDs and page slugs")
    run.add_argument("--runs", type=int, help="override each benchmark's runs")
    run.add_argument("--concurrency", type=int, default=4, help="runs per benchmark")
    run.add_argument("--parallel", type=int, default=1, help="benchmarks at once")
    run.add_argument("--attempts", type=int, default=2)
    run.add_argument(
        "--confirm-spend",
        action="store_true",
        help="run after printing the estimate (without it, only the estimate prints)",
    )
    run.set_defaults(func=cmd_run)

    comp = sub.add_parser("compare", help="report Findings against their results")
    comp.add_argument("--only")
    comp.add_argument(
        "--previous",
        type=Path,
        default=default_workdir() / "previous",
        help="the results files before the re-run (written by `run`)",
    )
    comp.set_defaults(func=cmd_compare)

    conf = sub.add_parser("confirm", help="re-pin Findings to the current results")
    conf.add_argument("ids", nargs="+")
    conf.add_argument("--verdict", help="new text for the one Finding named")
    conf.set_defaults(func=cmd_confirm)

    args = parser.parse_args()
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
