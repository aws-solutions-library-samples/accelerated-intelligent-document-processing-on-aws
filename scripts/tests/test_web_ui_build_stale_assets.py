# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The UI build re-encrypts earlier builds' assets in place, and deletes nothing.

Vite names every asset after a hash of its content, so a build never overwrites an
earlier build's assets. On a stack upgraded from a release whose web UI bucket used
SSE-S3 those stayed SSE-S3 although the bucket now encrypts with the deployment's
key (#2626). They cannot simply be deleted: a browser tab opened before the build
still loads chunks lazily (pdf.js and its worker, the French catalogues), and
CloudFront turns a missing object into ``index.html``, so a deleted chunk breaks
that tab. The post-build step therefore copies each asset not under the key onto
itself with the key.

This runs the buildspec's own ``post_build`` commands against a fake ``aws`` that
keeps the bucket's state in a file, so what is pinned is behaviour: every object
under ``assets/`` ends under the key and still exists, ``features/`` (the
extensions' bundles) is untouched, nothing is deleted, and a second run copies
nothing. The build role's grants are pinned to what that needs.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from gate_premises import load_template

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
BUCKET = "webui-bucket"
KEY = "arn:aws:kms:us-east-1:111122223333:key/1234abcd-12ab-34cd-56ef-1234567890ab"

FAKE_AWS = r"""
import json, os, sys
state_path = os.environ["FAKE_S3_STATE"]
state = json.load(open(state_path))
args = sys.argv[1:]
state["calls"].append(args)

def opt(name):
    return args[args.index(name) + 1]

def save():
    json.dump(state, open(state_path, "w"))

if args[:2] == ["s3", "cp"] and "--recursive" in args:
    src, dst = args[3], args[4]
    prefix = dst.split("/", 3)[3] if dst.count("/") >= 3 else ""
    for root, _, files in os.walk(src):
        for f in files:
            rel = os.path.relpath(os.path.join(root, f), src)
            state["objects"][prefix + rel] = {"sse": "aws:kms", "kid": os.environ["DEFAULT_KEY"]}
elif args[:2] == ["s3api", "list-objects-v2"]:
    # As AWS CLI v2 answers: without --no-paginate it pages and merges the
    # responses, and the merged result has no KeyCount, so `--query KeyCount`
    # prints None whether or not anything matched. With --no-paginate it is one
    # response, which always has KeyCount.
    if opt("--prefix") in os.environ.get("FAKE_FAIL_LIST", "").split(","):
        save()
        sys.stderr.write("An error occurred (AccessDenied) when calling ListObjectsV2\n")
        sys.exit(254)
    keys = [k for k in state["objects"] if k.startswith(opt("--prefix"))]
    query = opt("--query")
    if query == "KeyCount":
        print(len(keys) if "--no-paginate" in args else "None")
    elif query == "Contents[].Key":
        print("\t".join(keys) if keys else "None")
    else:
        sys.stderr.write(f"fake aws: unhandled query {query}\n")
        sys.exit(2)
elif args[:2] == ["s3api", "head-object"]:
    o = state["objects"][opt("--key")]
    print(f"{o['sse']}\t{o['kid'] or 'None'}")
elif args[:2] == ["s3api", "copy-object"]:
    key = opt("--key")
    if key in os.environ.get("FAKE_FAIL_COPY", "").split(","):
        save()
        sys.stderr.write("An error occurred (AccessDenied) when calling CopyObject\n")
        sys.exit(254)
    assert opt("--copy-source") == f"{opt('--bucket')}/{key}"
    assert opt("--metadata-directive") == "COPY"
    state["objects"][key] = {"sse": opt("--server-side-encryption"), "kid": opt("--ssekms-key-id")}
    print("{}")
elif args[:2] == ["s3api", "put-object"]:
    assert "--body" not in args
    state["objects"][opt("--key")] = {
        "sse": opt("--server-side-encryption"),
        "kid": opt("--ssekms-key-id"),
        "cache": opt("--cache-control"),
    }
    print("{}")
elif args[:2] == ["cloudfront", "create-invalidation"]:
    pass
else:
    sys.stderr.write(f"fake aws: unhandled {args}\n")
    sys.exit(2)
save()
"""


def _resources() -> dict:
    return load_template(REPO / "template.yaml")["Resources"]


def _post_build() -> list[str]:
    spec = _resources()["UICodeBuildProject"]["Properties"]["Source"]["BuildSpec"]
    return yaml.safe_load(spec)["phases"]["post_build"]["commands"]


def _run(
    tmp_path: Path, objects: dict, fail_copy: str = "", fail_list: str = ""
) -> dict:
    (tmp_path / "build" / "assets").mkdir(parents=True)
    (tmp_path / "build" / "index.html").write_text("<html></html>")
    (tmp_path / "build" / "assets" / "index-NEW.js").write_text("new")
    state = tmp_path / "state.json"
    state.write_text(json.dumps({"objects": objects, "calls": []}))
    bindir = tmp_path / "bin"
    bindir.mkdir()
    aws = bindir / "aws"
    aws.write_text(f"#!{sys.executable}\n{FAKE_AWS}")
    aws.chmod(0o755)
    script = tmp_path / "post_build.sh"
    script.write_text("set -e\n" + "\n".join(_post_build()) + "\n")
    result = subprocess.run(  # noqa: S603 - fixed argv
        ["bash", str(script)],
        cwd=tmp_path,
        env={
            "PATH": f"{bindir}:/usr/bin:/bin",
            "WEBAPP_BUCKET": BUCKET,
            "WEBAPP_KMS_KEY_ARN": KEY,
            "DEFAULT_KEY": KEY,
            "WEB_UI_HOSTING": "CloudFront",
            "CLOUDFRONT_DISTRIBUTION_ID": "E123",
            "FAKE_S3_STATE": str(state),
            "FAKE_FAIL_COPY": fail_copy,
            "FAKE_FAIL_LIST": fail_list,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(state.read_text())


UPGRADED = {
    "index.html": {"sse": "AES256", "kid": None},
    "assets/index-OLD.js": {"sse": "AES256", "kid": None},
    "assets/pdf.worker-OLD.mjs": {"sse": "AES256", "kid": None},
    "assets/fr-CA-OTHERKEY.js": {
        "sse": "aws:kms",
        "kid": "arn:aws:kms:us-east-1:111122223333:key/other",
    },
    "assets/all.fr-DONE.js": {"sse": "aws:kms", "kid": KEY},
    "features/sample/ui-bundle.js": {"sse": "AES256", "kid": None},
}


def test_earlier_assets_end_under_the_key_and_still_exist(tmp_path):
    state = _run(tmp_path, json.loads(json.dumps(UPGRADED)))
    objects = state["objects"]
    for key in UPGRADED:
        assert key in objects, f"{key} was removed; an open tab still loads it"
    for key, obj in objects.items():
        if key.startswith("assets/") or key == "index.html":
            assert {k: obj[k] for k in ("sse", "kid")} == {
                "sse": "aws:kms",
                "kid": KEY,
            }, key
    assert (
        objects["features/sample/ui-bundle.js"]
        == UPGRADED["features/sample/ui-bundle.js"]
    )


def test_nothing_is_deleted_and_only_what_needs_it_is_copied(tmp_path):
    state = _run(tmp_path, json.loads(json.dumps(UPGRADED)))
    flat = [" ".join(c) for c in state["calls"]]
    assert not [
        c for c in flat if "delete" in c or " rm " in f" {c} " or " sync " in f" {c} "
    ]
    copied = sorted(
        c[c.index("--key") + 1] for c in state["calls"] if c[1] == "copy-object"
    )
    assert copied == [
        "assets/fr-CA-OTHERKEY.js",
        "assets/index-OLD.js",
        "assets/pdf.worker-OLD.mjs",
    ]


def test_a_second_build_copies_nothing(tmp_path):
    first = _run(tmp_path / "a", json.loads(json.dumps(UPGRADED)))
    second = _run(tmp_path / "b", first["objects"])
    assert not [c for c in second["calls"] if c[1] == "copy-object"]


def test_an_empty_assets_prefix_is_not_an_error(tmp_path):
    state = _run(tmp_path, {})
    assert "assets/index-NEW.js" in state["objects"]


def test_the_build_role_can_read_and_list_assets_only():
    role = _resources()["UICodeBuildServiceRole"]["Properties"]
    statements = [
        st
        for policy in role["Policies"]
        for st in policy["PolicyDocument"]["Statement"]
        if isinstance(st, dict) and "WebUIBucket" in str(st.get("Resource"))
    ]
    lists = [st for st in statements if st.get("Action") == "s3:ListBucket"]
    assert lists and all(
        st["Condition"] == {"StringLike": {"s3:prefix": "assets/*"}} for st in lists
    )
    reads = [st for st in statements if st.get("Action") == "s3:GetObject"]
    assert reads, "the UI build role cannot read the assets it re-encrypts"
    for st in reads:
        assert "${WebUIBucket}/assets/*" in str(st["Resource"]), st


# Named from a hash of the key ARN, not the key id: CloudFront serves assets/ to
# anyone, so the name must not disclose which key encrypts the bucket.
MARKER = "assets/.encrypted-" + hashlib.sha256(KEY.encode()).hexdigest()[:16]


def _calls(state, op):
    return [c for c in state["calls"] if c[:2] == ["s3api", op]]


def test_a_clean_pass_writes_a_marker_under_the_key(tmp_path):
    state = _run(tmp_path, json.loads(json.dumps(UPGRADED)))
    assert state["objects"][MARKER] == {
        "sse": "aws:kms",
        "kid": KEY,
        "cache": "no-store",
    }


def test_a_second_build_makes_no_head_object_calls(tmp_path):
    """The walk runs once per key; later builds pay one list call, not one
    head-object per asset ever written."""
    first = _run(tmp_path / "a", json.loads(json.dumps(UPGRADED)))
    assert _calls(first, "head-object"), "the first build walked nothing"
    second = _run(tmp_path / "b", first["objects"])
    assert _calls(second, "head-object") == []
    assert _calls(second, "copy-object") == []


def test_a_failed_copy_leaves_no_marker_and_the_next_build_retries(tmp_path):
    first = _run(
        tmp_path / "a",
        json.loads(json.dumps(UPGRADED)),
        fail_copy="assets/fr-CA-OTHERKEY.js",
    )
    assert MARKER not in first["objects"]
    assert first["objects"]["assets/index-OLD.js"]["sse"] == "aws:kms"
    second = _run(tmp_path / "b", first["objects"])
    retried = [c[c.index("--key") + 1] for c in _calls(second, "copy-object")]
    assert retried == ["assets/fr-CA-OTHERKEY.js"]
    assert MARKER in second["objects"]


def test_the_build_role_cannot_delete_from_the_web_ui_bucket():
    """Nothing the build runs deletes an object (the re-encryption copies in
    place), so the role is not granted s3:DeleteObject there."""
    role = _resources()["UICodeBuildServiceRole"]["Properties"]
    for policy in role["Policies"]:
        for st in policy["PolicyDocument"]["Statement"]:
            if not isinstance(st, dict) or "WebUIBucket" not in str(st.get("Resource")):
                continue
            actions = st.get("Action")
            actions = actions if isinstance(actions, list) else [actions]
            assert "s3:DeleteObject" not in actions, st


def test_a_failed_listing_leaves_no_marker_and_the_next_build_retries(tmp_path):
    """The listing used to be piped into the loop, so its failure was lost and
    the marker was written over an unwalked prefix, skipping it for good."""
    first = _run(tmp_path / "a", json.loads(json.dumps(UPGRADED)), fail_list="assets/")
    assert MARKER not in first["objects"]
    assert first["objects"]["assets/index-OLD.js"]["sse"] == "AES256"
    second = _run(tmp_path / "b", first["objects"])
    assert second["objects"]["assets/index-OLD.js"]["sse"] == "aws:kms"
    assert MARKER in second["objects"]


def test_the_marker_name_does_not_disclose_the_key_id(tmp_path):
    state = _run(tmp_path, {})
    names = [k for k in state["objects"] if k.startswith("assets/.")]
    assert names == [MARKER]
    assert KEY.rsplit("/", 1)[1] not in MARKER
