#!/usr/bin/env python3
"""Orchestrate a benchmark suite against a deployed stack.

Steps: resolve stack resources -> register synthetic docs as test sets ->
upload config variants -> launch (cell x doc) runs -> poll to completion ->
write results/<run>/runmap.json for scoring by aggregate.py.

Usage:
  AWS_PROFILE=default python3 run_matrix.py --stack IDPBattery0708 --suite core \
     [--class bank_statement] [--estimate] [--max-inflight 6]

Safety: never mutates Config#default; uploads Config#bench-* versions only.
Idempotent test-set registration. --estimate prints projected cost/time and exits.
"""

# ruff: noqa: E402  (local sibling import requires the sys.path bootstrap first)
import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import time
import uuid

import yaml

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from make_configs import _resolve_value as _resolve_axis_value
from make_configs import set_path as _set_path

import lib

BENCH = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REPO = os.path.dirname(BENCH)
CFG_MATRIX = os.path.join(BENCH, "matrices", "config_matrix.yaml")
DOC_MATRIX = os.path.join(BENCH, "matrices", "doc_matrix.yaml")
CONFIGS = os.path.join(BENCH, "corpus", "configs")
DOCS = os.path.join(BENCH, "corpus", "docs")
RESULTS = os.path.join(BENCH, "results")


def sh(cmd):
    return subprocess.run(cmd, shell=True, capture_output=True, text=True)  # nosec B602 - operator-owned local harness


def stack_fingerprint(stack):
    """(status, description, last_updated) for ``stack`` — the run's code identity.

    Cheap enough to call before every launch: one DescribeStacks call per ~minute.
    """
    import boto3

    cfn = boto3.client(
        "cloudformation", region_name=os.environ.get("AWS_REGION", "us-west-2")
    )
    st = cfn.describe_stacks(StackName=stack)["Stacks"][0]
    return (
        st["StackStatus"],
        st.get("Description", ""),
        str(st.get("LastUpdatedTime", "")),
    )


def assert_stack_quiesced(stack):
    """Refuse to start a run against a stack that is mid-update.

    A grid launched into an active CloudFormation update spans more than one build:
    Lambdas are replaced under it and the results are not attributable to any single
    version. This happened — the v0.6.7 corefast grid had 22 of 171 runs launched
    during an update someone else started, which cost the whole run its standing as
    a release gate (benchmarks/results/v0.6.7/corefast/FINDINGS.md).
    """
    status, desc, updated = stack_fingerprint(stack)
    if "IN_PROGRESS" in status:
        sys.exit(
            f"stack '{stack}' is {status} — refusing to start.\n"
            f"A run launched into an active update spans multiple builds and cannot "
            f"be attributed to a version. Wait for UPDATE_COMPLETE and re-run."
        )
    print(f"  stack {stack}: {status} | {desc.strip()[-40:]} | updated {updated}")
    return (status, desc, updated)


def assert_stack_unchanged(stack, expected, launched):
    """Abort mid-run if the stack moved underneath us.

    Checked per launch rather than once, because the damage is proportional to how
    long it goes unnoticed: the corefast grid ran for four hours across three builds
    and nothing reported it until the results were scored.
    """
    try:
        current = stack_fingerprint(stack)
    except Exception as exc:  # a transient API error must not kill a paid run
        print(f"  note: could not verify stack fingerprint ({exc}); continuing")
        return
    if current != expected:
        sys.exit(
            f"\nABORTING after {launched} launch(es): stack '{stack}' CHANGED mid-run.\n"
            f"  was: {expected}\n  now: {current}\n"
            f"Runs already launched span two builds, so this grid is no longer a "
            f"controlled comparison. Discard it (the runmap is written) and re-run "
            f"against a quiesced stack."
        )


def resolve_stack(stack):
    """Find testset bucket, output bucket, tracking table, config table."""
    s3c = lib.s3()
    buckets = [b["Name"] for b in s3c.list_buckets()["Buckets"]]
    pfx = stack.lower()

    def owned_by_stack(bucket):
        """Whether CloudFormation says ``stack`` (or a stack it nests) owns it."""
        try:
            owners = lib.session().client("cloudformation", region_name=lib.REGION)
            resources = owners.describe_stack_resources(PhysicalResourceId=bucket)
        except Exception:  # noqa: BLE001 - unowned (or unreadable) is "not owned"
            return False
        return any(
            r.get("StackName", "").startswith(stack)
            for r in resources.get("StackResources", [])
        )

    def find(sub):
        # A bucket a stack retained when it was deleted keeps the stack's name
        # prefix, so a redeployed stack of the same name has a look-alike beside
        # its real bucket. Name order alone picked the orphan and scored a run
        # against an empty bucket; prefer the one CloudFormation says is the
        # stack's, and fall back to name order only when none is.
        candidates = [b for b in buckets if b.startswith(pfx) and sub in b]
        if len(candidates) > 1:
            for b in candidates:
                if owned_by_stack(b):
                    return b
        return candidates[0] if candidates else None

    ddbc = lib.ddb()
    # PAGINATE. ListTables caps a page at 100 names and returns them sorted, so a
    # single call silently truncates in any account with more than 100 tables —
    # and which stacks break depends on where their name sorts. A 220-table
    # account resolved `IDPAB066-TrackingTable-…` fine and returned None for
    # `IDPRel067-TrackingTable-…`, which exists. Failing closed is the good case;
    # the bad case is a decoy (Bootstrap/Discovery/Chat…Table) landing inside the
    # first page while the real table does not, which resolves to the WRONG table
    # and scores a grid against an empty tracking table.
    tables = []
    for page in ddbc.get_paginator("list_tables").paginate():
        tables.extend(page["TableNames"])

    def findt(sub):
        # Prefer the exact "<stack>-<sub>-<suffix>" table; skip look-alikes such as
        # BootstrapTrackingTable / DiscoveryTrackingTable / ChatDocument*Table.
        exact = f"{stack}-{sub}-"
        for t in tables:
            if t.startswith(exact):
                return t
        for t in tables:  # fallback: contains, excluding known decoys
            if (
                t.startswith(stack)
                and sub in t
                and not any(x in t for x in ("Bootstrap", "Discovery", "Chat"))
            ):
                return t
        return None

    return {
        "testset_bucket": find("testsetbucket"),
        "output_bucket": find("outputbucket"),
        "tracking_table": findt("TrackingTable"),
        "config_table": findt("ConfigurationTable"),
    }


def register_testset(stack, res, doc_id, pdf_path):
    """Upload PDF + put a testset# metadata row (idempotent). True on success.

    The metadata row asserts `status: COMPLETED` and `fileCount: 1`, so it must
    not be written unless the object really landed. It used to be written
    unconditionally with the `aws s3 cp` result discarded — not even bound to a
    name — which produced a test set advertising a document that is not there.
    That is worse than a failed launch: the runner accepts the set and returns a
    run id, but `run_complete` needs at least one document to finish, so the
    drain loop spins for the whole --timeout-min and the cell is scored as if the
    document had been measured.

    ⚠️ `status` must be a value the test-set API itself writes. This row bypasses
    the API and lands in the tracking table directly, so it inherits none of the
    API's status vocabulary — and every consumer reads `status` as a position in
    that lifecycle. It used to say `READY`, which the API never writes: the
    lifecycle is QUEUED -> UPDATING/COPYING -> COMPLETED/FAILED. Test Studio's
    set list read the unrecognised value as "still being written" and disabled
    every `bench-*` row — unselectable, so undeletable, with no link to its
    detail page — and polled the list every 3s for as long as one existed. The
    set really is complete the moment the copy above succeeds, so that is what
    the row says.
    """
    tsb = res["testset_bucket"]
    key = f"bench-{doc_id}/input/{os.path.basename(pdf_path)}"
    r = sh(
        f'AWS_PROFILE=default aws s3 cp "{pdf_path}" s3://{tsb}/{key} --region {lib.REGION}'
    )
    if r.returncode != 0:
        print(
            f"    s3 cp failed for {doc_id} (exit {r.returncode}): "
            f"{(r.stderr or r.stdout).strip()[:500]}"
        )
        return False
    now = datetime.datetime.utcnow().isoformat() + "Z"
    item = {
        "PK": {"S": f"testset#bench-{doc_id}"},
        "SK": {"S": "metadata"},
        "ItemType": {"S": "testset"},
        "id": {"S": f"bench-{doc_id}"},
        "name": {"S": f"bench-{doc_id}"},
        "filePattern": {"S": f"bench-{doc_id}/input/"},
        "fileCount": {"N": "1"},
        "status": {"S": "COMPLETED"},
        "createdAt": {"S": now},
        "InitialEventTime": {"S": now},
    }
    lib.ddb().put_item(TableName=res["tracking_table"], Item=item)
    return True


_COMPAT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "compat")


def prepare_native_configs(cells, release):
    """Build and check the configs a native upload writes, before anything is uploaded.

    Returns ``(prepared, problems)``: ``prepared`` maps each config version to the
    dict to upload, and ``problems`` lists every reason a version cannot be run on
    ``release`` (a git tag such as ``v0.6.12``). The caller must stop on any problem.

    When ``release`` predates config format 0.9 (v0.6.12 and earlier), each config
    is the cell's file with the pre-0.9 flat classification keys added
    (``compat/classification_flat.py``), so the previous release reads the cell's
    classification settings instead of dropping the nested blocks and running its
    code defaults. The current reader resolves the same file to the same combined
    classification, because a flat key wins over a nested one, so one file still
    serves both sides of the A/B. Then each config is checked against ``release``'s
    own models (``compat/release_model_check.py``): any ``classification`` key that
    release would drop, or any flat setting it resolves to a different value, is a
    problem rather than a warning, because a dropped setting does not fail the run —
    it produces a complete set of numbers for a configuration that never ran.

    When ``release`` declares the nested v0.9 blocks itself (v0.6.13 onward), the
    cell's file is uploaded without the flat keys and checked for dropped keys only:
    adding them there would make that release convert them on read and let them win.

    Either way, when ``release`` predates ``use_aws_blueprints`` (before 0.7.0) the
    config also carries ``use_bda`` with the same value, which that release reads
    and the current reader ignores in favour of the new name.
    """
    if _COMPAT not in sys.path:
        sys.path.insert(0, _COMPAT)
    import classification_flat
    import release_model_check

    lib_root = release_model_check.extract_release_lib(release)
    nested = release_model_check.reads_nested_classification(lib_root)
    print(
        f"  {release} reads "
        + (
            "the nested classification blocks: configs are uploaded as generated"
            if nested
            else "the pre-0.9 flat classification keys: they are added to each config"
        )
    )
    prepared, problems = {}, []
    for c in {cc["version"]: cc for cc in cells}.values():
        with open(c["path"]) as fh:
            cfg = yaml.safe_load(fh)
        if nested:
            compat, notes = cfg, []  # read fresh from the file above
        else:
            try:
                compat, notes = classification_flat.with_flat_classification(cfg)
            except classification_flat.CompatError as exc:
                problems.append(f"{c['version']}: {exc}")
                continue
        # Blueprint mode is use_aws_blueprints from 0.7.0; an earlier release reads
        # only use_bda and would run a Blueprint mode cell in Pipeline mode.
        compat, mode_notes = release_model_check.with_legacy_blueprint_mode_key(
            compat, lib_root
        )
        notes = list(notes) + mode_notes
        for note in notes:
            print(f"  !! {c['version']} on {release}: {note}")
        for err in release_model_check.check_config(compat, lib_root):
            problems.append(f"{c['version']}: {err}")
        prepared[c["version"]] = compat
    return prepared, problems


def _first_party_pythonpath():
    """Every first-party package root of THIS checkout, joined for ``PYTHONPATH``.

    So idp-cli migrates, validates and syncs with the code of the tree under test
    rather than whichever checkout the installed console script points at.
    """
    return ":".join(
        os.path.join(REPO, "lib", d)
        for d in sorted(os.listdir(os.path.join(REPO, "lib")))
        if os.path.exists(os.path.join(REPO, "lib", d, "pyproject.toml"))
    )


def upload_config(stack, version, path, res=None, native=False):
    """Upload a config version. Default path uses idp-cli (which migrates the
    config to the current storage format). With ``native`` — the mapping returned
    by :func:`prepare_native_configs` — the prepared dict for ``version`` is
    written VERBATIM to the ConfigurationTable (compat/native_upload), bypassing
    idp-cli's migration. REQUIRED for older stacks: v0.5.16's assessment step reads
    a top-level `assessment` block that the migration would drop, and a release
    that predates config format 0.9 needs the flat classification keys."""
    if native is not False:
        # Any value but the default False means native mode was asked for, so an
        # empty mapping is refused rather than falling through to idp-cli.
        if not isinstance(native, dict) or version not in native:
            raise ValueError(
                f"native upload of {version} needs the config prepared by "
                f"prepare_native_configs; refusing to write an unchecked file"
            )
        if _COMPAT not in sys.path:
            sys.path.insert(0, _COMPAT)
        import native_upload

        try:
            native_upload.upload(
                res["config_table"],
                version,
                native[version],
                region=lib.REGION,
                profile=os.environ.get("AWS_PROFILE", "default"),
            )
            return True
        except Exception as e:
            print(f"    native upload error: {e}")
            return False
    first_party = _first_party_pythonpath()
    profile = os.environ.get("AWS_PROFILE", "default")
    r = sh(
        f'PYTHONPATH="{first_party}" AWS_PROFILE={profile} idp-cli config-upload '
        f'--stack-name {stack} --config-file "{path}" --config-profile {version} '
        f'--version-description "benchmark {version}" --region {lib.REGION}'
    )
    # The EXIT CODE, not a substring of the console output. `idp-cli config-upload`
    # sets it authoritatively (`sys.exit(1)` on every failure path), whereas the
    # success line is Rich-rendered — `✓ Configuration uploaded successfully` is
    # 37 characters and `rich.Console` hard-wraps at `COLUMNS`, so a narrow or
    # non-tty terminal splits it mid-string and the substring test reports a
    # false FAIL. That used to cost a misleading console line; now that a FAIL
    # skips the cell, it would drop a paid-for arm and fail the whole grid.
    if r.returncode != 0:
        print(
            f"    config-upload exited {r.returncode}: {(r.stderr or '').strip()[:300]}"
        )
        return False
    return True


def upload_all_configs(stack, cells, res=None, native=False):
    """Upload each cell's config once per version. Returns the failed versions.

    Extracted from main() so the failure path is testable without a stack: the
    caller must act on the returned set, and a test can prove it does.

    A version whose upload failed is NOT on the stack (or, worse, is present but
    stale — `Config#bench-*` names are deterministic and reused across grids, so
    a previous grid's version of the same name can still be there). Launching a
    cell against it produces a complete set of plausible numbers attributed to a
    configuration that never landed, which is the one failure mode that ends up
    written down in a results table. So the caller must skip those cells.
    """
    failed = []
    for c in {cc["version"]: cc for cc in cells}.values():
        ok = upload_config(stack, c["version"], c["path"], res=res, native=native)
        print(f"  config {c['version']}: {'ok' if ok else 'FAIL'}")
        if not ok:
            failed.append(c["version"])
    return failed


def config_requests_bda(path):
    """Whether the config file at ``path`` selects Blueprint mode (``use_bda: true``)."""
    try:
        cfg = yaml.safe_load(open(path)) or {}
    except (OSError, yaml.YAMLError):
        return False
    return (
        isinstance(cfg, dict)
        and cfg.get("use_aws_blueprints", cfg.get("use_bda")) is True
    )


def linked_bda_project(res, version):
    """The BDA project ARN linked to profile ``version``, or ``None``.

    Read from the ``Config#<version>`` row's ``BdaProjectArn``, which is the value
    the queue processor routes by: with it absent a ``use_bda: true`` profile runs
    the pipeline.
    """
    item = (
        lib.ddb()
        .get_item(
            TableName=res["config_table"],
            Key={"Configuration": {"S": f"Config#{version}"}},
            ProjectionExpression="BdaProjectArn",
            ConsistentRead=True,
        )
        .get("Item")
        or {}
    )
    arn = item.get("BdaProjectArn", {}).get("S")
    return arn or None


def link_bda_project(stack, version, res):
    """Create (or reuse) and sync the BDA project for profile ``version``.

    Runs ``idp-cli config-sync-bda --direction idp-to-bda``, the same operation the
    Web UI's Sync to BDA button and ``config-activate`` perform: it creates the
    profile's own project when none is recorded, pushes each document class to a
    blueprint, and links the project to the profile. Returns ``(arn, None)`` on
    success and ``(None, reason)`` otherwise. Success is read from the exit code
    and then from the profile row itself, because a sync that exits 0 and links
    nothing would leave the cell running the pipeline under a BDA label.
    """
    profile = os.environ.get("AWS_PROFILE", "default")
    r = sh(
        f'PYTHONPATH="{_first_party_pythonpath()}" AWS_PROFILE={profile} '
        f"idp-cli config-sync-blueprints --stack-name {stack} --config-profile {version} "
        f"--direction idp-to-bda --mode replace --region {lib.REGION}"
    )
    if r.returncode != 0:
        tail = ((r.stdout or "") + (r.stderr or "")).strip()[-300:]
        return None, f"config-sync-bda exited {r.returncode}: {tail}"
    try:
        arn = linked_bda_project(res, version)
    except Exception as e:  # noqa: BLE001 - reported as the reason, never as success
        return None, f"could not read the linked BDA project: {type(e).__name__}: {e}"
    if not arn:
        return None, (
            f"config-sync-bda exited 0 but Config#{version} has no BdaProjectArn, "
            "so the product would run this profile through the pipeline"
        )
    return arn, None


def link_all_bda_projects(stack, cells, res, skip_versions=(), link=None):
    """Link a BDA project to every uploaded version whose config selects Blueprint mode.

    Returns ``(linked, failed)``: ``{version: project_arn}`` and
    ``{version: reason}``. A version that is not linked must not be launched — the
    product would complete it on the pipeline and the grid would record
    pipeline-mode figures under a BDA cell name — so the caller skips its cells.
    """
    link = link or link_bda_project
    linked, failed = {}, {}
    for c in {cc["version"]: cc for cc in cells}.values():
        version = c["version"]
        if version in skip_versions or not config_requests_bda(c.get("path")):
            continue
        arn, reason = link(stack, version, res)
        if arn:
            linked[version] = arn
            print(f"  BDA project for {version}: {arn}")
        else:
            failed[version] = reason
            print(f"  BDA project for {version}: FAIL — {reason}")
    return linked, failed


def plan_after_upload_failures(
    pairs, ref_pairs, cells, failed_versions, what="config upload"
):
    """Drop the (cell, doc, repeat) work whose configuration never landed.

    Returns ``(pairs, ref_pairs, skipped_cells)``. Deliberately does NOT exit when
    the failures leave nothing launchable: main() has to write the manifest first,
    or a grid that launched nothing leaves no artifact at all and the only record
    of why is a console scrollback. See ``assert_something_launchable``.

    Extracted from ``main()`` and tested against its own behaviour. The previous
    version of this filter lived inline, and the tests asserted a
    *re-implementation* of it in the test body plus an ``inspect.getsource``
    substring — so deleting the real filter left the suite green, which is the
    same "a control exists but nothing consults it" shape as the defect itself.

    The skip is per VERSION, so a sibling cell on a version that did upload still
    runs: an overnight 40-cell grid must not lose 39 good arms to one bad upload.
    """
    failed_versions = set(failed_versions)
    skipped_cells = sorted(
        {c["cell"] for c in cells if c["version"] in failed_versions}
    )
    if not failed_versions:
        return pairs, ref_pairs, skipped_cells

    pairs = [p for p in pairs if p[0]["version"] not in failed_versions]
    ref_pairs = [p for p in ref_pairs if p[0]["version"] not in failed_versions]
    print(
        f"  ⚠ {what} FAILED for {sorted(failed_versions)}; skipping "
        f"{len(skipped_cells)} cell(s): {skipped_cells}"
    )
    return pairs, ref_pairs, skipped_cells


def assert_something_launchable(pairs, ref_pairs, failed_versions):
    """Stop before the launch loops if the upload failures left no work.

    Split from the filter above so it can be called AFTER the manifest is written:
    the total-failure case is precisely the one where an artifact matters most, and
    exiting inside the filter left the results directory empty.
    """
    if not pairs and not ref_pairs:
        sys.exit(
            f"no launchable runs: config upload failed for every version "
            f"({sorted(failed_versions)}). Nothing was launched; the runmap "
            f"records which versions failed."
        )


def exit_status_for_grid(
    failed_versions, skipped_cells, runmap, bda_failed=None, bda_skipped=None
):
    """Raise ``SystemExit`` if the grid is incomplete or measured nothing.

    Called after the drain, so the arms that did land are finished and scoreable,
    while an unattended invocation or a wrapper script still sees a non-zero
    status instead of reading a partial grid as a whole suite.

    Two independent conditions:

    * a configuration upload failed, so some cells were never launched;
    * every launch was rejected by the runner (all ``run_id`` are ``None``), which
      is what a stale ``--stack`` or a missing TestRunner Lambda produces. That
      used to print ``done.`` and exit 0 — a grid that measured nothing, reported
      as success. ``run_classification_bench.py`` already exits on the same
      condition.
    """
    if failed_versions:
        sys.exit(
            f"incomplete grid: config upload failed for {sorted(failed_versions)}, "
            f"so {len(skipped_cells)} cell(s) were never launched: {skipped_cells}. "
            f"The runs that did launch are valid and scoreable; do NOT report this "
            f"grid as covering the whole suite."
        )
    if bda_failed:
        sys.exit(
            f"incomplete grid: no BDA project could be linked for "
            f"{sorted(bda_failed)}, so {len(bda_skipped or [])} BDA cell(s) were "
            f"never launched: {bda_skipped}. Reasons: {bda_failed}. Launching them "
            f"would have run the pipeline under a BDA cell name."
        )
    if runmap and not any(r.get("run_id") for r in runmap):
        sys.exit(
            f"no run launched: all {len(runmap)} run(s) were rejected by the "
            f"TestRunner (every run_id is null). This grid measured nothing. "
            f"Check --stack names a live stack with a TestRunner Lambda."
        )


_LAMBDA_FNS = None


def _find_fn(stack, needle):
    """Locate a Lambda by (stack-prefix + substring), scanning ALL functions so
    it finds runners nested under APPSYNCSTACK (v0.5.x) or APIRESOLVERSTACK
    (v0.6). Version-agnostic: idp-cli only discovers main-stack resources and
    fails on v0.5.x where TestRunnerFunction lives in a nested stack."""
    global _LAMBDA_FNS
    if _LAMBDA_FNS is None:
        lam = lib.session().client("lambda", region_name=lib.REGION)
        _LAMBDA_FNS = []
        for page in lam.get_paginator("list_functions").paginate():
            _LAMBDA_FNS += [f["FunctionName"] for f in page["Functions"]]
    for fn in _LAMBDA_FNS:
        if stack in fn and needle in fn:
            return fn
    return None


def launch(stack, testset_id, version, context, number_of_files=1):
    """Invoke the TestRunner Lambda directly and return its testRunId (which is
    the S3/DDB run-id prefix the scorer keys on).

    ``number_of_files`` is 1 for a synthetic doc (one PDF per registered test
    set) and the corpus's ``n`` for a reference test set; the runner takes the
    FIRST n documents deterministically, so repeats and cells see the same n."""
    lam = lib.session().client("lambda", region_name=lib.REGION)
    runner = _find_fn(stack, "TestRunnerFunction")
    resolver = _find_fn(stack, "TestSetResolverFunction")
    if resolver:  # register/refresh test sets (non-fatal)
        try:
            lam.invoke(
                FunctionName=resolver,
                Payload=json.dumps(
                    {"info": {"fieldName": "getTestSets"}, "arguments": {}}
                ),
            )
        except Exception:
            pass
    if not runner:
        return None
    payload = {
        "arguments": {
            "input": {
                "testSetId": testset_id,
                "configVersion": version,
                "numberOfFiles": number_of_files,
                "context": context,
            }
        }
    }
    try:
        resp = lam.invoke(FunctionName=runner, Payload=json.dumps(payload))
        result = json.loads(resp["Payload"].read())
    except Exception as e:
        print(f"    launch error for {testset_id}: {e}")
        return None
    if "errorMessage" in result:
        # A reference test set that is not on this stack fails HERE, not later:
        # say which one, or the row is just NOT_LAUNCHED with no cause.
        print(f"    runner rejected {testset_id}: {result['errorMessage']}")
        return None
    return result.get("testRunId")


def load_plan(suite, klass, overrides=()):
    matrix = yaml.safe_load(open(CFG_MATRIX))
    docm = yaml.safe_load(open(DOC_MATRIX))
    suite_spec = matrix["suites"][suite]
    # cells: read the index written by make_configs.py
    # Must match make_configs' namespacing, or a --set run silently reads the
    # index of a DIFFERENT variant and every result is attributed to the wrong
    # configuration.
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from make_configs import override_slug

    slug = override_slug(list(overrides))
    idx_path = os.path.join(CONFIGS, f"_index_{suite}_{klass}{slug}.yaml")
    if not os.path.exists(idx_path):
        setflags = "".join(f" --set {o}" for o in overrides)
        sys.exit(
            f"Run make_configs.py --suite {suite} --class {klass}{setflags} first "
            f"({idx_path} missing)"
        )
    cells = yaml.safe_load(open(idx_path))["cells"]
    # docs: may be an explicit list, a named group, or "*"
    if "docs" not in suite_spec:
        sys.exit(
            f"suite '{suite}' declares no `docs:` — a suite with cells but no "
            f"documents cannot run. Add a docs list or group in config_matrix.yaml."
        )
    dg = suite_spec["docs"]
    groups = docm["groups"]
    if isinstance(dg, list):
        doc_ids = dg
    elif dg in groups:
        doc_ids = (
            groups[dg] if groups[dg] != "*" else [d["id"] for d in docm["synthetic"]]
        )
    else:
        doc_ids = [dg]
    named_docs = list(doc_ids)
    doc_ids, skipped = _docs_for_class(doc_ids, docm, klass)
    # A reference doc's "class" is its config, so the class filter above removes it
    # too — but "run them with --class <their class>" is advice that cannot work for
    # one: make_configs has no config for a reference corpus, so load_plan would
    # exit on the missing index. Those are reported by their real cause in main()
    # (#766); this note is only for documents another --class really can run.
    elsewhere = [d for d in skipped if d not in reference_ids(docm)]
    if elsewhere:
        print(
            f"note: {len(elsewhere)} doc(s) in suite '{suite}' belong to another "
            f"document class and are NOT run here: {elsewhere}\n"
            f"      run them with --class <their class> (configs are per class)."
        )
    if not doc_ids:
        sys.exit(
            f"suite '{suite}' has no docs for class '{klass}' — every doc it names "
            f"belongs to a different class. Check --class."
        )
    return cells, doc_ids, int(suite_spec.get("repeats", 1)), named_docs


def reference_ids(docm=None):
    """Ids of the reference corpora — real labeled test SETS living on the stack.

    They have no PDF under ``corpus/docs``; they are launched through the
    TestRunner as a test set with the cell's config version (#766, see
    ``reference_plan``).
    """
    if docm is None:
        docm = yaml.safe_load(open(DOC_MATRIX))
    return {d["id"] for d in docm.get("reference", [])}


def reference_specs(docm=None):
    """``{id: spec}`` for every reference corpus in the document matrix."""
    if docm is None:
        docm = yaml.safe_load(open(DOC_MATRIX))
    return {d["id"]: d for d in docm.get("reference", [])}


def reference_index_path(suite, spec, overrides=()):
    """The make_configs index a reference corpus's cells come from.

    A reference doc's cells are the suite's cells built onto the CORPUS's own
    base config (``--class <spec.class>``), namespaced by the same ``--set``
    overrides as the synthetic class — so one suite run compares like with like
    across synthetic and real documents.
    """
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    from make_configs import override_slug

    klass = spec.get("class") or spec["id"]
    return os.path.join(
        CONFIGS, f"_index_{suite}_{klass}{override_slug(list(overrides))}.yaml"
    )


def reference_plan(named_docs, specs, index_for):
    """Decide which reference corpora a suite run can launch.

    Returns ``(launchable, unlaunchable)``: ``launchable`` maps corpus id to
    ``{"spec", "cells"}`` for every reference doc the suite names whose cell
    index exists; ``unlaunchable`` maps the rest to the path that was missing.
    ``index_for(spec) -> (path, cells_or_None)`` is injected so this is testable
    without a corpus on disk. Pure: the split used to be computed after the
    class filter had already removed these docs, which made it always empty
    (see plan_coverage); keeping the decision in one function with the inputs
    passed in is what stops that from happening again.
    """
    launchable, unlaunchable = {}, {}
    for doc_id in named_docs:
        spec = specs.get(doc_id)
        if spec is None:
            continue
        path, cells = index_for(spec)
        if cells:
            launchable[doc_id] = {"spec": spec, "cells": cells}
        else:
            unlaunchable[doc_id] = path
    return launchable, unlaunchable


def run_complete(status, expected_docs):
    """A run is done when every document it was asked for has finished or
    failed. One per synthetic run; ``n`` for a reference corpus — polling for
    ``>= 1`` on a 20-document set would call it done after the first."""
    return status["obj_done"] + status["failed"] >= max(1, int(expected_docs or 1))


def plan_coverage(named_docs, doc_ids, refs):
    """Split a suite's named documents into synthetic / reference / other-class.

    The second bucket used to be called "unlaunchable" — reference corpora had
    no launch path. They are launched now (as test sets, see reference_plan);
    what makes one unlaunchable today is only a missing cell index.

    Kept as a pure function so the split is testable without a stack — the first
    attempt at this fix computed the unlaunchable set *after* ``_docs_for_class``
    had already removed reference docs by class, so it was always empty and the
    warning could never fire. Only a behavioral test catches that.

    ``named_docs`` is the suite's list before any filtering, which is what makes
    the reference corpora visible here: they are unlaunchable whether the class
    filter removed them (the usual path) or they survived it.
    """
    unlaunchable = [d for d in named_docs if d in refs]
    runnable = [d for d in doc_ids if d not in unlaunchable]
    other_class = [d for d in named_docs if d not in runnable and d not in unlaunchable]
    return runnable, unlaunchable, other_class


def _docs_for_class(doc_ids, docm, klass):
    """Split ``doc_ids`` into (runnable under ``klass``, belonging elsewhere).

    A suite may legitimately name documents of several classes — the enforcement
    suite runs a transaction-list doc AND a flat form, because the feature it
    measures behaves differently on each. But configs are built per class, so a
    document scored under another class's schema produces a meaningless number
    that looks like a real one. ``run_matrix`` used to run every named doc under
    whatever ``--class`` was passed, despite a comment claiming otherwise; this is
    that comment, implemented.

    A synthetic doc's class is its generator (``gen``); a reference doc names its
    config explicitly. Anything unrecognized is left in rather than dropped —
    silently skipping a document would be its own kind of wrong answer.
    """
    by_id = {d["id"]: d for d in docm.get("synthetic", [])}
    for d in docm.get("reference", []):
        by_id[d["id"]] = d
    keep, other = [], []
    for doc_id in doc_ids:
        spec = by_id.get(doc_id)
        if spec is None:
            keep.append(doc_id)  # unknown: let the existing missing-PDF error fire
            continue
        doc_class = spec.get("gen") or spec.get("class") or spec.get("config")
        if doc_class is None or doc_class == klass:
            keep.append(doc_id)
        else:
            other.append(doc_id)
    return keep, other


def _dig(d, dotted):
    """Fetch a dotted path out of a nested dict, or None."""
    cur = d
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def verify_config_axes(cells):
    """Abort unless each config FILE holds the axes its index claims.

    The index (`_index_<suite>_<class>.yaml`) records the resolved axis values
    for every cell; the file it points at is what actually gets uploaded and
    run. If the two disagree, every number the run produces is attributed to the
    wrong configuration — and the report looks perfectly normal.

    This is not hypothetical. Suites share cell names, so an un-namespaced config
    filename let `make_configs.py --suite B` overwrite suite A's files while
    leaving A's index untouched. A later `--suite A` run then advertised
    `extraction_model: sonnet5` in its index while uploading a file pinned to
    sonnet-4-6, and the resulting "before vs after" comparison silently spanned
    two different models. Filenames are namespaced per suite now; this check is
    the belt to that braces, and covers any other way the two can drift
    (hand-edited file, partial rebuild, stale index).
    """
    matrix = yaml.safe_load(open(CFG_MATRIX))
    axes = matrix.get("axes", {})
    problems = []
    for c in cells:
        path, resolved = c.get("path"), c.get("resolved") or {}
        if not path or not os.path.exists(path):
            problems.append(f"{c.get('cell')}: config file missing ({path})")
            continue
        cfg = yaml.safe_load(open(path)) or {}
        for axis, value in resolved.items():
            expected = (axes.get(axis) or {}).get(value)
            if not isinstance(expected, dict):
                continue  # axis not expressed as config paths; nothing to check
            for dotted, want in expected.items():
                # Compare against what make_configs.set_path would actually WRITE,
                # not the raw axis value: some knobs are reshaped on the way in
                # (ocr.features becomes [{name: X}, ...]). Reusing the generator's
                # own function means this check can never disagree with it over a
                # shape transform — only over a real value difference.
                # `@file:` axis values (the frozen pre-#653 prompt) name a file
                # whose CONTENTS get written, so the index's literal
                # "@file:foo.txt" will never equal what is on disk. Resolve it the
                # same way make_configs does, or this check reports a mismatch on
                # a config it generated correctly — which is exactly what it did
                # the first time boundaryctl ran.
                probe: dict = {}
                _set_path(probe, dotted, _resolve_axis_value(want))
                want_written = _dig(probe, dotted)
                got = _dig(cfg, dotted)
                if str(got) != str(want_written):
                    problems.append(
                        f"{c.get('cell')}: index says {axis}={value} "
                        f"(so {dotted}={want_written!r}) but "
                        f"{os.path.basename(path)} has {dotted}={got!r}"
                    )
    if problems:
        sys.exit(
            "Config integrity check FAILED — the index and the config files on "
            "disk disagree, so this run would attribute its results to the wrong "
            "configuration:\n  "
            + "\n  ".join(problems)
            + "\n\nRe-run make_configs.py for this suite (with the same --set "
            "overrides) and try again."
        )
    print(f"  config integrity: {len(cells)} cell(s) match their index")


def main():
    # Line-buffer stdout so a detached run (`setsid nohup … > log &`) shows
    # progress and the verdict as they happen, not only at exit. Release
    # validation polled CloudFormation instead of these logs for a night
    # because of this.
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)

    ap = argparse.ArgumentParser()
    ap.add_argument("--stack", required=True)
    ap.add_argument("--suite", default="core")
    ap.add_argument("--class", dest="klass", default="bank_statement")
    ap.add_argument(
        "--set",
        dest="overrides",
        action="append",
        default=[],
        metavar="AXIS=VALUE",
        help=(
            "The same --set overrides used to build the configs. Required to "
            "locate the right index: make_configs namespaces its output by "
            "overrides, so omitting them here reads a different variant's plan."
        ),
    )
    ap.add_argument("--estimate", action="store_true")
    ap.add_argument(
        "--native-upload",
        action="store_true",
        help="Write configs verbatim to the ConfigurationTable (bypass idp-cli's "
        "migration), with the pre-0.9 flat classification keys added when the "
        "--validate-against-release tag predates config format 0.9. REQUIRED for "
        "older stacks. Needs --validate-against-release.",
    )
    ap.add_argument(
        "--validate-against-release",
        metavar="TAG",
        default=None,
        help="git tag of the OLDEST release this run's configs go to (e.g. v0.6.12). "
        "Every config is checked against that release's own models before anything "
        "is uploaded, and the run stops if any classification setting would be "
        "dropped or resolved differently. Required with --native-upload.",
    )
    ap.add_argument(
        "--no-reference",
        action="store_true",
        help="Do not launch the reference corpora the suite names. Reference "
        "corpora ride along with the suite regardless of --class (they have "
        "their own base config); use this on a SECOND per-class pass of the same "
        "suite (e.g. --class kv_form) so 20-document corpora are not paid for "
        "twice.",
    )
    ap.add_argument("--max-inflight", type=int, default=6)
    ap.add_argument("--poll-interval", type=int, default=30)
    ap.add_argument("--timeout-min", type=int, default=60)
    ap.add_argument(
        "--repeats",
        type=int,
        default=None,
        help="Override the suite's repeats (N runs per cell×doc). "
        "Use >=5 for reliable cost-variance comparison of agentic cells.",
    )
    a = ap.parse_args()
    if a.native_upload and not a.validate_against_release:
        ap.error(
            "--native-upload needs --validate-against-release <tag> (the previous "
            "release, e.g. v0.6.12): a native upload exists to reach an older "
            "release, and that release silently drops settings it does not know."
        )
    if a.validate_against_release and not a.native_upload:
        ap.error("--validate-against-release applies to --native-upload only")

    res = resolve_stack(a.stack)
    print("stack resources:", json.dumps(res, indent=2))
    for k, v in res.items():
        if not v:
            sys.exit(f"could not resolve {k} for stack {a.stack}")

    cells, doc_ids, repeats, named_docs = load_plan(a.suite, a.klass, a.overrides)
    if a.repeats is not None:
        repeats = a.repeats

    # This harness launches one local PDF per run, so a reference corpus — a test
    # SET on the stack, with no PDF under corpus/docs — cannot be launched at all.
    # The launch loop used to `continue` past them under the comment "reference
    # docs handled separately"; nothing handles them separately, there is no other
    # launch path (#766). A suite naming `core_docs` therefore measured 7 of its 9
    # documents, dropping the only two corpora with real pages and human-verified
    # labels, and nothing in the run's own output said which 7 it had been.
    #
    # Split on `named_docs` (pre-class-filter) rather than on a missing PDF: the
    # class filter removes reference docs first, because a reference doc's "class"
    # is its config. Checking for the PDF here would always come up empty and the
    # warning would never fire.
    doc_ids, ref_named, other_class = plan_coverage(
        named_docs, doc_ids, reference_ids()
    )
    # Reference corpora ARE launchable now — through the TestRunner, as a test
    # set with the cell's config built onto the corpus's own base (#766). What
    # can still stop one is a missing cell index for its class; that is reported
    # with the exact command that fixes it, and recorded in the runmap.
    specs = reference_specs()

    def _index_for(spec):
        path = reference_index_path(a.suite, spec, a.overrides)
        if not os.path.exists(path):
            return path, None
        return path, yaml.safe_load(open(path))["cells"]

    ref_launchable, ref_missing = reference_plan(ref_named, specs, _index_for)
    if a.no_reference and (ref_launchable or ref_missing):
        print(
            f"--no-reference: skipping reference corpora "
            f"{sorted(set(ref_launchable) | set(ref_missing))} "
            "(recorded in the runmap as docs_skipped_reference)"
        )
        skipped_reference = sorted(set(ref_launchable) | set(ref_missing))
        ref_launchable, ref_missing = {}, {}
    else:
        skipped_reference = []
    unlaunchable = sorted(ref_missing)
    if unlaunchable:
        setflags = "".join(f" --set {o}" for o in a.overrides)
        print(
            f"\n!! {len(unlaunchable)} of the {len(named_docs)} document(s) named by "
            f"suite '{a.suite}' are reference corpora with NO cell index built and "
            f"are NOT measured: {unlaunchable}\n"
            "   Build their cells (the suite's cells onto each corpus's own base "
            "config), then rerun:"
        )
        for d in unlaunchable:
            klass = specs[d].get("class") or d
            print(
                f"     make_configs.py --suite {a.suite} --class {klass}{setflags}"
                f"   # -> {os.path.relpath(ref_missing[d], REPO)}"
            )
        print()
    ref_pairs = [
        (c, d, r)
        for d, plan in ref_launchable.items()
        for c in plan["cells"]
        for r in range(repeats)
    ]
    pairs = [(c, d, r) for c in cells for d in doc_ids for r in range(repeats)]
    ref_docs_total = sum(
        int(p["spec"].get("n", 1)) * len(p["cells"]) * repeats
        for p in ref_launchable.values()
    )
    print(
        f"plan: {len(cells)} cells x {len(doc_ids)} docs x {repeats} = {len(pairs)} runs"
        + (
            f" + {len(ref_pairs)} reference-corpus run(s) covering {ref_docs_total} "
            f"document(s): {sorted(ref_launchable)}"
            if ref_pairs
            else ""
        )
        + (f"  ({len(unlaunchable)} doc(s) not launchable)" if unlaunchable else "")
    )

    if a.estimate:
        print("(estimate) doc ids:", doc_ids)
        for d, p in ref_launchable.items():
            print(
                f"(estimate) reference corpus {d}: test set {p['spec']['testset']}, "
                f"{p['spec'].get('n', 1)} docs x {len(p['cells'])} cells x {repeats}"
            )
        if unlaunchable:
            print("(estimate) NOT launchable, not measured:", unlaunchable)
        print("(estimate) cell ids:", [c["cell"] for c in cells])
        print(
            "Run without --estimate to execute. Large docs/advanced cells dominate cost/time."
        )
        return

    # Every remaining doc is a synthetic one, so its PDF must exist. Checked here,
    # once, rather than per (cell, doc, repeat) in the launch loop — where a
    # missing PDF used to be skipped silently. `--estimate` deliberately returns
    # above this: "what would this suite cost" is a fair question to ask before
    # spending 20 minutes generating the corpus.
    missing = [d for d in doc_ids if not os.path.exists(os.path.join(DOCS, d + ".pdf"))]
    if missing:
        sys.exit(
            f"no PDF for {missing} under {os.path.relpath(DOCS, REPO)}.\n"
            f"Run gen_corpus.py (a partial corpus from --only/--series needs the "
            f"docs this suite names), or check the doc id for a typo."
        )

    # A native upload goes to an older release, so every config is converted and
    # checked against that release's models HERE — before any test set is
    # registered or any config uploaded — and the run stops on any problem.
    native_configs = False
    if a.native_upload:
        all_cells = cells + [c for p in ref_launchable.values() for c in p["cells"]]
        native_configs, problems = prepare_native_configs(
            all_cells, a.validate_against_release
        )
        if problems:
            sys.exit(
                f"{len(problems)} problem(s) running these configs on "
                f"{a.validate_against_release}; nothing has been uploaded or "
                f"launched:\n  " + "\n  ".join(problems)
            )
        print(
            f"  {len(native_configs)} config(s) checked against "
            f"{a.validate_against_release}'s models: every classification setting "
            f"is read there"
        )

    # The directory name carries the suite and a random suffix, and creation is
    # NOT idempotent, because a stamp resolved to the second is not unique and
    # sharing this directory silently destroys results. `runmap.json` is rewritten
    # after every launch, so two suites starting in the same second overwrite each
    # other continuously and the last writer wins: eight concurrent lanes cost
    # seven suites' runmaps (~700 runs) and the mapping from run id to cell, doc
    # and repeat exists nowhere else (#1016). exist_ok=False turns that into an
    # immediate, loud failure. The suite in the name also makes a results tree
    # readable without opening every file.
    run_stamp = datetime.datetime.utcnow().strftime("%Y%m%d-%H%M%S")
    slug = re.sub(r"[^A-Za-z0-9]+", "-", a.suite).strip("-").lower()
    outdir = os.path.join(RESULTS, f"run-{run_stamp}-{slug}-{uuid.uuid4().hex[:6]}")
    os.makedirs(outdir, exist_ok=False)

    # 1. register test sets (unique docs). Fatal on failure, and deliberately so:
    #    this runs before any config upload or launch, so aborting here costs
    #    nothing, while continuing would leave a test set whose metadata row
    #    claims a document that is not in the bucket. Docs are shared by every
    #    cell, so one missing document degrades every arm equally — there is no
    #    subset worth running.
    unregistered = []
    for d in sorted(set(doc_ids)):
        if register_testset(a.stack, res, d, os.path.join(DOCS, d + ".pdf")):
            print(f"  registered bench-{d}")
        else:
            unregistered.append(d)
    if unregistered:
        sys.exit(
            f"test-set registration failed for {unregistered}: the PDF could not be "
            f"copied to s3://{res['testset_bucket']}/. Nothing has been launched and "
            f"no configuration has been uploaded. Check credentials for "
            f"{lib.REGION} and the bucket policy, then re-run."
        )
    # 2. upload configs (unique versions), but only after proving each file on
    #    disk really holds the axes its index advertises.
    # bank_real shares the synthetic class's cells, so dedupe by version before
    # verifying — the upload loop below dedupes the same way.
    seen_versions = {c["version"] for c in cells}
    ref_cells = []
    for p in ref_launchable.values():
        for c in p["cells"]:
            if c["version"] not in seen_versions:
                seen_versions.add(c["version"])
                ref_cells.append(c)
    verify_config_axes(cells + ref_cells)

    # The stack must not move underneath the grid. Checked here and again
    # before every launch — see assert_stack_unchanged.
    stack_expected = assert_stack_quiesced(a.stack)
    failed_versions = set(
        upload_all_configs(a.stack, cells + ref_cells, res=res, native=native_configs)
    )

    # A cell whose configuration did not land must not run: it would measure
    # whatever config the stack already holds and attribute the numbers to this
    # cell. A SIBLING cell whose config DID land is unaffected and still worth
    # running, so this skips per version rather than aborting the grid — an
    # overnight 40-cell suite should not lose 39 good arms to one bad upload.
    # (run_classification_bench.py aborts outright; it uploads one version, so
    # there is no sibling to preserve.)
    pairs, ref_pairs, skipped_cells = plan_after_upload_failures(
        pairs, ref_pairs, cells + ref_cells, failed_versions
    )

    # A cell whose config selects Blueprint mode needs a BDA project linked to its
    # profile, or the product runs it through the pipeline and it completes like
    # any other run: every BDA-labelled row this suite published before this step
    # existed was a pipeline-mode run. So link one, as the product's own sync does,
    # and skip the cell loudly when that fails.
    bda_projects, bda_failed = link_all_bda_projects(
        a.stack, cells + ref_cells, res, skip_versions=failed_versions
    )
    pairs, ref_pairs, bda_skipped = plan_after_upload_failures(
        pairs, ref_pairs, cells + ref_cells, set(bda_failed), what="BDA project link"
    )

    # Synthetic docs are scored against exact local ground truth; without the
    # .truth.json beside the PDF, aggregate.py silently falls back to the stack's
    # own evaluation, which is a different scorer and not comparable. Recorded
    # rather than fatal because the run is still valid, just scored differently.
    missing_truth = sorted(
        {
            d
            for _, d, _ in pairs
            if not os.path.exists(os.path.join(DOCS, d + ".pdf.truth.json"))
        }
    )
    if missing_truth:
        print(
            f"  ⚠ no .pdf.truth.json for {missing_truth}; these will be scored by "
            f"the stack's own evaluation, not exact local ground truth"
        )

    # 3. launch with an in-flight cap; poll
    runmap = []
    inflight = []
    expected_docs = {}  # run_id -> documents the run must finish (1, or n)

    # Runs observed terminal once are never re-polled: the scan below narrows as
    # the suite progresses, and a completed run cannot un-complete.
    settled = set()

    def prune_pending(ids):
        """Return the ids of `ids` that are NOT finished, in ONE table pass.

        Resolving runs one at a time meant a full table scan per run per check
        (#1016). Batching them is what makes the in-flight cap cheap enough to
        actually govern concurrency rather than being the bottleneck itself.
        """
        live = [i for i in ids if i and i not in settled]
        if not live:
            return []
        stats = lib.poll_runs(res["tracking_table"], live)
        still = []
        for rid in live:
            if run_complete(stats[rid], expected_docs.get(rid, 1)):
                settled.add(rid)
            else:
                still.append(rid)
        return still

    def _write_runmap():
        json.dump(
            {
                "stack": a.stack,
                "suite": a.suite,
                "class": a.klass,
                # The `--set` overrides this grid ran with. Recorded because
                # (suite, class) alone does NOT identify a measurement: the same
                # suite is legitimately run twice in one release with different
                # overrides — `cost` at the cross-version control model for a
                # release A/B and at the shipped default for the config paper, or
                # `advsplitcost` once per mitigation being tested. Without this,
                # two committed result directories for one suite are
                # indistinguishable from their metadata, and the only way to tell
                # which was which is to read `rows[].resolved` per row.
                "overrides": list(a.overrides or []),
                "resources": res,
                # What the suite ASKED for vs. what this run measures. Without
                # these a runmap cannot be told apart from one that covered the
                # whole suite, which is how a 7-of-9 grid got read as complete
                # (#766). Scoring reads `runs`; these are for whoever reads the
                # result later. Absent on a runmap written before this existed, or
                # by another launcher — absent is "unknown", not "nothing skipped".
                # `docs_reference` are corpora launched as test sets (n docs per
                # run); `docs_unlaunchable` are reference corpora whose cell index
                # was not built; `docs_other_class` belong to another --class.
                "docs_named": named_docs,
                "docs_run": doc_ids + sorted(ref_launchable),
                "docs_reference": sorted(ref_launchable),
                # Named by the suite but deliberately not launched (--no-reference,
                # a second per-class pass). Distinct from unlaunchable.
                "docs_skipped_reference": skipped_reference,
                "docs_unlaunchable": unlaunchable,
                "docs_other_class": other_class,
                # Setup outcomes. These belong in the artifact, not only on
                # stderr: these grids run unattended for hours and the console
                # scrollback is gone by the time anyone reads the numbers. A
                # `cells_skipped_config_upload` entry means that cell was NOT
                # measured — its configuration never reached the stack — so any
                # table that reports it is mislabelled. Empty list = every
                # version uploaded; absent = a runmap written before this
                # existed, which is "unknown", not "nothing failed".
                "config_upload_failed_versions": sorted(failed_versions),
                "cells_skipped_config_upload": skipped_cells,
                # BDA-mode versions and the project linked to each; a version in
                # `bda_project_failed_versions` had none, and its cells are in
                # `cells_skipped_bda_project` and were not launched.
                "bda_projects": bda_projects,
                "bda_project_failed_versions": bda_failed,
                "cells_skipped_bda_project": bda_skipped,
                # Synthetic docs with no local .pdf.truth.json: scored by the
                # stack's own evaluation instead of exact ground truth.
                "docs_missing_truth": missing_truth,
                "runs": runmap,
            },
            open(os.path.join(outdir, "runmap.json"), "w"),
            indent=2,
        )

    # Write the manifest once BEFORE launching anything, so the setup outcomes
    # above survive even a run that dies in the launch loop or is interrupted.
    # Previously runmap.json first appeared after the first successful launch, so a
    # grid that launched nothing left no artifact at all.
    _write_runmap()
    assert_something_launchable(
        pairs, ref_pairs, sorted(set(failed_versions) | set(bda_failed))
    )

    # Reference corpora first: they are the longest runs (n documents each), so
    # starting them early keeps the in-flight cap busy while the one-page
    # synthetic runs drain behind them.
    for c, d, rep in ref_pairs:
        spec = ref_launchable[d]["spec"]
        inflight = prune_pending(inflight)
        while len(inflight) >= a.max_inflight:
            time.sleep(a.poll_interval)
            inflight = prune_pending(inflight)
        assert_stack_unchanged(a.stack, stack_expected, len(runmap))
        ctx = f"bench-{c['cell']}-{d}-r{rep}"
        n = int(spec.get("n", 1))
        rid = launch(a.stack, spec["testset"], c["version"], ctx, number_of_files=n)
        runmap.append(
            {
                "cell": c["cell"],
                "resolved": c["resolved"],
                "doc": d,
                "repeat": rep,
                "run_id": rid,
                # One run, n documents: aggregate.score_all lists the run's
                # documents on S3 and scores each with analyze.score_reference
                # (no local truth — the stack's own evaluation is the score).
                "reference": True,
                "testset": spec["testset"],
                "n_docs": n,
                "doc_name": None,
                "truth": None,
            }
        )
        if rid:
            inflight.append(rid)
            expected_docs[rid] = n
        print(f"  launched {ctx} ({spec['testset']}, {n} docs) -> {rid}")
        _write_runmap()

    for c, d, rep in pairs:
        # No missing-PDF check here: it is done once, above, before anything is
        # registered or uploaded. It used to live here as a bare `continue`, which
        # is how a suite silently measured 7 of its 9 documents (#766).
        pdf = os.path.join(DOCS, d + ".pdf")
        # PRUNE finished runs instead of re-polling them. This list used to grow
        # for the whole suite and every slot check polled ALL of it, so the cost of
        # deciding whether to launch was O(runs launched so far) DynamoDB queries —
        # quadratic over a suite. Observed: a 12-run suite averaged 2.5 min/run
        # while a 30-run suite degraded to 8 min/run, and raising --max-inflight
        # barely helped because the CHECK was the bottleneck, not the concurrency.
        # A 171-run grid would have polled ~14,000 times to launch its last run.
        inflight = prune_pending(inflight)
        while len(inflight) >= a.max_inflight:
            time.sleep(a.poll_interval)
            inflight = prune_pending(inflight)
        assert_stack_unchanged(a.stack, stack_expected, len(runmap))
        ctx = f"bench-{c['cell']}-{d}-r{rep}"
        rid = launch(a.stack, f"bench-{d}", c["version"], ctx)
        rec = {
            "cell": c["cell"],
            "resolved": c["resolved"],
            "doc": d,
            "repeat": rep,
            "run_id": rid,
            "doc_name": os.path.basename(pdf),
            "truth": os.path.join(DOCS, d + ".pdf.truth.json"),
        }
        runmap.append(rec)
        if rid:
            inflight.append(rid)
        print(f"  launched {ctx} -> {rid}")
        _write_runmap()

    # 4. drain
    print("draining...")
    deadline = time.time() + a.timeout_min * 60
    while time.time() < deadline:
        pending = prune_pending([r["run_id"] for r in runmap if r["run_id"]])
        if not pending:
            break
        print(f"  {len(pending)} runs pending...")
        time.sleep(a.poll_interval)
    print(f"done. runmap -> {outdir}/runmap.json")

    # Non-zero exit AFTER the drain, so the arms that did land are completed and
    # scoreable, but an unattended invocation (or a wrapper script) still sees
    # that this grid is incomplete rather than reading exit 0 as a full matrix.
    exit_status_for_grid(
        failed_versions,
        skipped_cells,
        runmap,
        bda_failed=bda_failed,
        bda_skipped=bda_skipped,
    )


if __name__ == "__main__":
    main()
