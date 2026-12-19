#!/usr/bin/env python3
# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Live check of the PII Anonymization extension's tokenize-and-restore mode.

Runs against a DEPLOYED host stack (``make stacktest-pii-tokenize``), and in CI as
the weekly variant-probe ``piitok`` on a throwaway host stack. It pushes one
synthetic document through a temporary tokenize-mode profile and checks, against
the real Textract and Comprehend calls the offline suites replace with fakes:

* the document completes;
* no synthetic value survives in any text artifact the pipeline wrote to the
  Output bucket for it (the page OCR artifacts, the section results, summaries);
* the extraction result holds tokens, and the address fields hold tokens of the
  right component type: a street split across lines is one address with a CITY,
  STATE and ZIP, and two unrelated streets on adjacent lines stay two ADDRESS
  tokens rather than one becoming a CITY;
* the restored copy in the extension's restricted bucket puts each value back in
  the field it was extracted into.

The document is generated, never a sample: every value on it is synthetic, and
each is distinctive enough that finding it in an artifact cannot be a
coincidence. Its layout reproduces the shapes the offline suites were written
for: a name whose given names and surname sit in separate table cells, an
address read one line at a time, and two unrelated street lines one above the
other. The profile turns on ``detect_on_parsed_text`` and
``detect_on_confidence_text``.

What it does not check: ``match_misread_names``. That setting acts only on words
Textract types as HANDWRITING, and a generated page has none, so it is left off
rather than reported as covered.

The check creates the profile ``pii-tokenize-live-<tag>`` and one document under
``pii-tokenize-live-<tag>/`` in the Input bucket, and removes both, and the
document's restored results, when it ends, whatever the outcome. The restricted
bucket is versioned, so a removed restored result leaves a noncurrent version that
the bucket's lifecycle rule expires a day later. ``--install``
installs the extension from this checkout when the host does not have it, or has
a version other than this checkout's ``feature.yaml``. ``--uninstall`` deletes
the extension stack afterwards, only if this run installed it, and then empties
and deletes the two buckets the extension's template retains on delete, which a
throwaway host would otherwise leak every run. The host stack is never touched.

The version gate compares version numbers, not code: an extension installed from
an earlier state of the checkout at the same ``feature.yaml`` version passes it.
The weekly probe installs fresh, so it always measures the checkout; a manual run
against a host whose extension may be stale should redeploy it first (``idp-feature-cli
deploy --from-code feature-platform/pii-anonymizer --host-stack-name <host>``).

Exit 0 = PASS, 1 = FAIL, 2 = could not run (a step aborted or was skipped).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parent))
from review_queues_live_check import (  # noqa: E402
    ERROR,
    SKIP,
    CheckAborted,
    CheckTimedOut,
    Report,
)

REPO = Path(__file__).resolve().parents[1]
FEATURE_ID = "pii-anonymizer"
EXTENSION_DIR = REPO / "feature-platform" / FEATURE_ID
EXTENSION_STACK_SUFFIX = f"-feature-{FEATURE_ID}"
KEY_PREFIX = "pii-tokenize-live"
CLASS_NAME = "Employee Transfer Record"

POLL_SECONDS = 15.0
PROCESS_TIMEOUT_SECONDS = 30 * 60

#: Host and extension stack outputs this check reads.
HOST_OUTPUTS = {
    "input_bucket": "S3InputBucketName",
    "output_bucket": "S3OutputBucketName",
}
EXTENSION_OUTPUTS = {
    "tokenizer_arn": "PiiTokenizerFunctionArn",
    "restricted_bucket": "RestrictedBucketName",
    "installed_version": "InstalledVersion",
}
#: The extension's buckets its template keeps on stack delete (``DeletionPolicy:
#: Retain``), by logical id. Emptied and deleted only after an uninstall of an
#: extension this run installed.
RETAINED_BUCKETS = ("RestrictedBucket", "RestrictedBucketAccessLogs")

#: Object suffixes read as text when scanning the Output bucket. Page images and
#: the source PDF are binary and are not scanned.
TEXT_SUFFIXES = (".json", ".md", ".txt", ".csv", ".jsonl", ".html")

TOKEN_RE = re.compile(r"\[PII_([A-Z][A-Z0-9_]*)_\d{4,}\]")


@dataclass(frozen=True)
class Value:
    """One synthetic value: what is printed, the field it is extracted into, and
    the patterns that must not survive in any artifact."""

    field: str
    printed: str
    #: Regular expressions searched for in every text artifact. Words that are
    #: distinctive on their own are searched separately, so a value a detector
    #: caught only in part still shows up as the part it missed.
    needles: tuple[str, ...]
    #: The token type the tokenized extraction result must hold for this field,
    #: or ``None`` to accept any token.
    token_type: str | None = None


def _word(text: str) -> str:
    return rf"(?<![\w]){re.escape(text)}(?![\w])"


def _digits(text: str) -> str:
    # Not inside a longer number or a decimal, such as a confidence of 0.89052, but
    # still found at the end of a sentence.
    return rf"(?<!\d)(?<!\d\.){re.escape(text)}(?!\d)(?!\.\d)"


VALUES: tuple[Value, ...] = (
    Value(
        "EmployeeName",
        "Marisol Quennell Abernathy",
        (
            r"(?i)" + _word("Marisol"),
            r"(?i)" + _word("Quennell"),
            r"(?i)" + _word("Abernathy"),
        ),
        "NAME",
    ),
    Value("SSN", "219-09-9999", (_digits("219-09-9999"), _digits("219099999"))),
    Value("Email", "m.abernathy@example.com", (r"(?i)m\.abernathy@example\.com",)),
    Value(
        "HomeStreet", "2006 Upton Drive", (r"(?i)" + _word("Upton Drive"),), "ADDRESS"
    ),
    Value("HomeCity", "Henderson", (r"(?i)" + _word("Henderson"),), "CITY"),
    Value("HomeState", "NV", (_word("NV"),), "STATE"),
    Value("HomeZip", "89052", (_digits("89052"),), "ZIP"),
    Value(
        "BranchOffice1",
        "740 Larkspur Lane",
        (r"(?i)" + _word("Larkspur Lane"),),
        "ADDRESS",
    ),
    Value(
        "BranchOffice2",
        "918 Brindle Court",
        (r"(?i)" + _word("Brindle Court"),),
        "ADDRESS",
    ),
)


def value(field_name: str) -> Value:
    return next(v for v in VALUES if v.field == field_name)


# --------------------------------------------------------------------- document


def render_document(path: Path) -> None:
    """Write the one-page synthetic PDF.

    The given names and the surname are in separate cells of a ruled table, so
    Textract reads them as separate LINE blocks; the home address is three lines;
    the two branch offices are two street lines one above the other.
    """
    from PIL import Image, ImageDraw, ImageFont

    width, height = 1700, 2200  # US Letter at 200 dpi
    image = Image.new("RGB", (width, height), "white")
    draw = ImageDraw.Draw(image)
    title = ImageFont.load_default(size=56)
    body = ImageFont.load_default(size=40)
    x, y = 140, 150
    draw.text((x, y), "EMPLOYEE TRANSFER RECORD", font=title, fill="black")
    y += 120
    draw.text((x, y), "Record number: TR-4471", font=body, fill="black")
    y += 110

    columns = (x, x + 420, x + 1000, width - 140)
    rows = (
        ("Person", "Given names", "Surname"),
        ("Employee", "Marisol Quennell", "Abernathy"),
    )
    row_height = 90
    for r, cells in enumerate(rows):
        top = y + r * row_height
        for c, text in enumerate(cells):
            draw.text((columns[c] + 20, top + 22), text, font=body, fill="black")
    for r in range(len(rows) + 1):
        draw.line(
            (columns[0], y + r * row_height, columns[-1], y + r * row_height),
            fill="black",
            width=3,
        )
    for edge in columns:
        draw.line((edge, y, edge, y + len(rows) * row_height), fill="black", width=3)
    y += len(rows) * row_height + 100

    lines = (
        f"Social Security number: {value('SSN').printed}",
        f"Email: {value('Email').printed}",
        "",
        "Home address:",
        value("HomeStreet").printed,
        value("HomeCity").printed,
        f"{value('HomeState').printed} {value('HomeZip').printed}",
        "",
        "Branch offices:",
        value("BranchOffice1").printed,
        value("BranchOffice2").printed,
    )
    for line in lines:
        if line:
            draw.text((x, y), line, font=body, fill="black")
        y += 70
    image.save(path, "PDF", resolution=200.0)


# ---------------------------------------------------------------------- profile


def document_class() -> dict:
    described = {
        "EmployeeName": "The employee's full name: given names followed by surname",
        "SSN": "The employee's Social Security number",
        "Email": "The employee's email address",
        "HomeStreet": "Street line of the employee's home address (number and street)",
        "HomeCity": "City of the employee's home address",
        "HomeState": "State of the employee's home address",
        "HomeZip": "ZIP code of the employee's home address",
        "BranchOffice1": "The first street line listed under Branch offices",
        "BranchOffice2": "The second street line listed under Branch offices",
    }
    note = (
        " Values on this document may be tokens such as [PII_NAME_0001]; copy a token"
        " exactly, brackets included, and never combine two tokens into one field"
        " unless they make up the value together."
    )
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": CLASS_NAME,
        "type": "object",
        "x-aws-idp-document-type": CLASS_NAME,
        "description": "An employee transfer record with the employee's details",
        "properties": {
            name: {"type": "string", "description": text + "." + note}
            for name, text in described.items()
        },
    }


def build_profile(tokenizer_arn: str) -> dict:
    """The tokenize-mode profile, built the way the Config Pairing wizard builds one
    (``feature-ui/src/tokenizeConfig.ts``), over the system defaults."""
    hook = {"arn": tokenizer_arn, "featureId": FEATURE_ID, "onError": "fail"}
    args = [
        {"key": "detection_methods", "value": "comprehend,regex"},
        {"key": "image_mode", "value": "text_only"},
        {"key": "detect_on_parsed_text", "value": "true"},
        {"key": "detect_on_confidence_text", "value": "true"},
    ]
    return {
        "notes": "Temporary profile of scripts/pii_tokenize_live_check.py.",
        "use_aws_blueprints": False,
        "classes": [document_class()],
        "classification": {"modality": {"images": False}},
        # A low-confidence field would park the document in human review, where it
        # never completes; review routing is not what this check is about.
        "hitl": {"enabled": False},
        "preprocessing": {"enabled": True, **hook, "args": []},
        "ocr": {
            "backend": "textract",
            "features": [
                {"name": "LAYOUT"},
                {"name": "TABLES"},
                {"name": "SIGNATURES"},
            ],
            "postHook": [{**hook, "order": 0, "enabled": True, "args": args}],
        },
        "postprocessing": {"enabled": True, **hook, "args": []},
        "value_protection": {
            "enabled": True,
            "arn": tokenizer_arn,
            "featureId": FEATURE_ID,
        },
    }


# ---------------------------------------------------------------------- checks


def normalized(text: Any) -> str:
    return re.sub(r"[^0-9a-z@]+", " ", str(text or "").casefold()).strip()


def find_leaks(text: str) -> list[str]:
    """Each needle of :data:`VALUES` found in ``text``, as ``"<field>: <needle>"``."""
    found = []
    for v in VALUES:
        for needle in v.needles:
            if re.search(needle, text):
                found.append(f"{v.field}: /{needle}/")
    return found


def token_types(text: Any) -> list[str]:
    return TOKEN_RE.findall(str(text or ""))


def inference(result: Any) -> dict:
    data = result.get("inference_result") if isinstance(result, dict) else None
    return data if isinstance(data, dict) else {}


# ------------------------------------------------------------------------ deps


def _default_upload_profile(
    stack: str, region: str, profile: str, config: dict
) -> None:
    import yaml

    from idp_sdk import IDPClient

    with tempfile.NamedTemporaryFile("w", suffix=".yaml", delete=False) as f:
        yaml.safe_dump(config, f)
        path = f.name
    try:
        result = IDPClient(stack_name=stack, region=region).config.upload(
            path, config_profile=profile, validate=False
        )
    finally:
        os.unlink(path)
    if not result.success:
        raise CheckAborted(f"profile upload failed: {result.error}")


def _default_delete_profile(stack: str, region: str, profile: str) -> None:
    from idp_sdk import IDPClient

    IDPClient(stack_name=stack, region=region).config.delete(config_profile=profile)


def _default_document_status(stack: str, region: str, key: str) -> tuple[str, str]:
    from idp_sdk import IDPClient

    status = IDPClient(stack_name=stack, region=region).document.get_status(key)
    state = getattr(status.status, "value", status.status)
    return str(state), str(status.error or "")


def _default_delete_document(stack: str, region: str, key: str) -> None:
    from idp_sdk import IDPClient

    IDPClient(stack_name=stack, region=region).document.delete(key)


def _default_client(service: str, region: str) -> Any:
    import boto3

    return boto3.client(service, region_name=region)


#: ``idp-feature-cli`` run from this interpreter rather than from ``PATH``, so the
#: install uses the CLI of the checkout ``make`` pins, not whichever copy a
#: virtual environment elsewhere on the machine put on ``PATH``.
FEATURE_CLI = (sys.executable, "-c", "from idp_feature_sdk.cli import main; main()")


def _default_install(
    host: str, region: str, bucket_basename: str | None, identity: "HostIdentity"
) -> None:
    command = [
        *FEATURE_CLI,
        "deploy",
        "--from-code",
        str(EXTENSION_DIR),
        "--host-stack-name",
        host,
        "--region",
        region,
        "--wait",
    ]
    if bucket_basename:
        command += ["--bucket-basename", bucket_basename]
    if identity.role_arn:
        command += ["--role-arn", identity.role_arn]
    if identity.permissions_boundary_arn:
        command += ["--permissions-boundary-arn", identity.permissions_boundary_arn]
    print("Installing:", " ".join(command), flush=True)
    subprocess.run(command, check=True)  # nosec B603 - fixed argv, no shell


@dataclass(frozen=True)
class HostIdentity:
    """How the host stack was deployed, which the extension is installed with too.

    A host deployed with a CloudFormation service role (``idp-cli deploy
    --role-arn``, as CI deploys every stack) records it as ``RoleARN``, and that
    role usually requires its permissions boundary on every role it creates. The
    deploying identity itself may be able to create neither the feature's
    resources nor its roles, so the install uses the same role and boundary.
    """

    role_arn: str = ""
    permissions_boundary_arn: str = ""


def host_identity(cloudformation: Any, stack: str) -> HostIdentity:
    described = cloudformation.describe_stacks(StackName=stack)["Stacks"][0]
    parameters = {
        p["ParameterKey"]: p.get("ParameterValue", "")
        for p in described.get("Parameters") or []
    }
    return HostIdentity(
        role_arn=described.get("RoleARN") or "",
        permissions_boundary_arn=parameters.get("PermissionsBoundaryArn") or "",
    )


@dataclass
class Deps:
    """Everything that touches AWS, injectable for tests."""

    client: Callable[[str, str], Any] = _default_client
    install: Callable[[str, str, "str | None", HostIdentity], None] = _default_install
    upload_profile: Callable[..., None] = _default_upload_profile
    delete_profile: Callable[..., None] = _default_delete_profile
    document_status: Callable[..., tuple] = _default_document_status
    delete_document: Callable[..., None] = _default_delete_document
    render: Callable[[Path], None] = render_document
    sleep: Callable[[float], None] = time.sleep
    monotonic: Callable[[], float] = time.monotonic
    rand: Callable[[], str] = lambda: secrets.token_hex(4)


def checkout_version() -> str:
    for line in (EXTENSION_DIR / "feature.yaml").read_text().splitlines():
        if line.startswith("version:"):
            return line.split(":", 1)[1].strip().strip("'\"")
    raise CheckAborted("feature.yaml has no version line")


def stack_outputs(cloudformation: Any, stack: str) -> dict[str, str] | None:
    """A stack's outputs by key, or ``None`` when the stack does not exist."""
    try:
        stacks = cloudformation.describe_stacks(StackName=stack)["Stacks"]
    except Exception as e:  # noqa: BLE001 - botocore's ClientError, by message
        if "does not exist" in str(e):
            return None
        raise
    return {o["OutputKey"]: o["OutputValue"] for o in stacks[0].get("Outputs") or []}


def iter_keys(s3: Any, bucket: str, prefix: str) -> Iterable[str]:
    for page in s3.get_paginator("list_objects_v2").paginate(
        Bucket=bucket, Prefix=prefix
    ):
        for item in page.get("Contents") or []:
            yield item["Key"]


def read_text(s3: Any, bucket: str, key: str) -> str:
    return (
        s3.get_object(Bucket=bucket, Key=key)["Body"].read().decode("utf-8", "replace")
    )


def empty_and_delete_bucket(s3: Any, bucket: str) -> None:
    """Delete every object version and delete marker, then the bucket."""
    for page in s3.get_paginator("list_object_versions").paginate(Bucket=bucket):
        doomed = [
            {"Key": v["Key"], "VersionId": v["VersionId"]}
            for v in (page.get("Versions") or []) + (page.get("DeleteMarkers") or [])
        ]
        for start in range(0, len(doomed), 1000):
            s3.delete_objects(
                Bucket=bucket,
                Delete={"Objects": doomed[start : start + 1000], "Quiet": True},
            )
    s3.delete_bucket(Bucket=bucket)


# ----------------------------------------------------------------------- check


@dataclass
class LiveCheck:
    stack: str
    region: str
    deps: Deps
    report: Report
    install: bool = False
    uninstall: bool = False
    bucket_basename: str | None = None
    keep: bool = False
    tag: str = ""
    installed_here: bool = False
    profile_uploaded: bool = False
    document_key: str = ""
    out: dict[str, str] = field(default_factory=dict)
    retained: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.tag = self.tag or self.deps.rand()
        self.profile = f"{KEY_PREFIX}-{self.tag}"
        self.cfn = self.deps.client("cloudformation", self.region)
        self.s3 = self.deps.client("s3", self.region)

    @property
    def extension_stack(self) -> str:
        return f"{self.stack}{EXTENSION_STACK_SUFFIX}"

    # -------------------------------------------------------------- resolve
    def resolve(self) -> None:
        host = stack_outputs(self.cfn, self.stack)
        if host is None:
            raise CheckAborted(
                f"host stack {self.stack} does not exist in {self.region}"
            )
        for name, key in HOST_OUTPUTS.items():
            if not host.get(key):
                raise CheckAborted(f"host stack {self.stack} has no {key} output")
            self.out[name] = host[key]

        wanted = checkout_version()
        extension = stack_outputs(self.cfn, self.extension_stack)
        have = (extension or {}).get(EXTENSION_OUTPUTS["installed_version"], "")
        if extension is None or have != wanted:
            state = (
                "not installed"
                if extension is None
                else f"version {have or '?'} installed"
            )
            if not self.install:
                raise CheckAborted(
                    f"the extension is {state} on {self.stack} and this checkout is "
                    f"{wanted}; pass --install (INSTALL=1) to install it from the "
                    "checkout, or the check would measure other code"
                )
            self.installed_here = extension is None
            identity = host_identity(self.cfn, self.stack)
            if identity.role_arn:
                print(f"  installing with the host's service role {identity.role_arn}")
            self.deps.install(self.stack, self.region, self.bucket_basename, identity)
            extension = stack_outputs(self.cfn, self.extension_stack)
            have = (extension or {}).get(EXTENSION_OUTPUTS["installed_version"], "")
            if extension is None or have != wanted:
                raise CheckAborted(
                    f"after installing, the extension reports version {have or '?'}, not {wanted}"
                )
        for name, key in EXTENSION_OUTPUTS.items():
            if not extension.get(key):
                raise CheckAborted(f"{self.extension_stack} has no {key} output")
            self.out[name] = extension[key]
        if self.installed_here:
            for logical in RETAINED_BUCKETS:
                physical = self.cfn.describe_stack_resource(
                    StackName=self.extension_stack, LogicalResourceId=logical
                )["StackResourceDetail"]["PhysicalResourceId"]
                self.retained[logical] = physical
        print(
            f"  extension {wanted} on {self.stack}; tokenizer {self.out['tokenizer_arn']}"
        )

    # -------------------------------------------------------------- process
    def process(self) -> None:
        self.deps.upload_profile(
            self.stack,
            self.region,
            self.profile,
            build_profile(self.out["tokenizer_arn"]),
        )
        self.profile_uploaded = True
        print(f"  profile {self.profile} uploaded")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "employee-transfer-record.pdf"
            self.deps.render(path)
            self.document_key = f"{KEY_PREFIX}-{self.tag}/{path.name}"
            self.s3.put_object(
                Bucket=self.out["input_bucket"],
                Key=self.document_key,
                Body=path.read_bytes(),
                Metadata={"config-version": self.profile},
            )
        print(f"  uploaded {self.document_key}")

        deadline = self.deps.monotonic() + PROCESS_TIMEOUT_SECONDS
        state, error = "", ""
        while self.deps.monotonic() < deadline:
            try:
                state, error = self.deps.document_status(
                    self.stack, self.region, self.document_key
                )
            except Exception as e:  # noqa: BLE001 - not tracked yet reads as an error
                state, error = "", str(e)
            if state in ("COMPLETED", "FAILED", "ABORTED"):
                break
            self.deps.sleep(POLL_SECONDS)
        else:
            raise CheckTimedOut(
                f"{self.document_key} did not finish in {PROCESS_TIMEOUT_SECONDS // 60} "
                f"minutes (last status {state or 'unknown'})"
            )
        if not self.report.check(
            "document-completes",
            state == "COMPLETED",
            f"status {state}" + (f": {error}" if error else ""),
        ):
            raise CheckAborted(
                "the document did not complete, so its results prove nothing"
            )

    # --------------------------------------------------------------- verify
    def verify(self) -> None:
        bucket = self.out["output_bucket"]
        keys = list(iter_keys(self.s3, bucket, self.document_key + "/"))
        scanned = [k for k in keys if k.endswith(TEXT_SUFFIXES)]
        leaks = {}
        for key in scanned:
            found = find_leaks(read_text(self.s3, bucket, key))
            if found:
                leaks[key[len(self.document_key) + 1 :]] = found
        self.report.check(
            "no-value-in-output-artifacts",
            bool(scanned) and not leaks,
            f"{len(scanned)} text artifacts scanned, none holds a synthetic value"
            if scanned and not leaks
            else (
                "no text artifacts found"
                if not scanned
                else json.dumps(leaks, sort_keys=True)
            ),
        )

        sections = sorted(
            k for k in scanned if re.search(r"/sections/[^/]+/result\.json$", k)
        )
        if not sections:
            self.report.add(
                "tokenized-fields", ERROR, "the document has no section result"
            )
            return
        if len(sections) > 1:
            self.report.add(
                "tokenized-fields",
                ERROR,
                f"expected one section, found {len(sections)}",
            )
            return
        section_key = sections[0]
        tokenized = inference(json.loads(read_text(self.s3, bucket, section_key)))
        wrong = []
        for v in VALUES:
            types = token_types(tokenized.get(v.field))
            if not types:
                wrong.append(f"{v.field} holds no token ({tokenized.get(v.field)!r})")
            elif v.token_type and v.token_type not in types:
                wrong.append(f"{v.field} holds {'+'.join(types)}, not {v.token_type}")
        self.report.check(
            "tokenized-fields",
            not wrong,
            "every field holds a token of its type" if not wrong else "; ".join(wrong),
        )

        section_id = section_key.rsplit("/", 2)[-2]
        restored_key = (
            f"detokenized/{self.document_key}/sections/{section_id}/result.json"
        )
        try:
            restored = inference(
                json.loads(
                    read_text(self.s3, self.out["restricted_bucket"], restored_key)
                )
            )
        except Exception as e:  # noqa: BLE001 - a missing restored result is the finding
            self.report.check(
                "restored-fields", False, f"no restored result at {restored_key}: {e}"
            )
            return
        mismatched = [
            f"{v.field}: expected {v.printed!r}, restored {restored.get(v.field)!r}"
            for v in VALUES
            if normalized(restored.get(v.field)) != normalized(v.printed)
        ]
        self.report.check(
            "restored-fields",
            not mismatched,
            "every field restored to its value"
            if not mismatched
            else "; ".join(mismatched),
        )

    # -------------------------------------------------------------- cleanup
    def cleanup(self) -> None:
        """Best effort, every step attempted; a failed step is reported as ERROR."""

        def attempt(name: str, action: Callable[[], None]) -> None:
            try:
                action()
            except Exception as e:  # noqa: BLE001 - the remaining steps still run
                self.report.add(f"cleanup-{name}", ERROR, str(e))

        if self.keep:
            kept = f"{self.document_key or 'no document'}, its restored results and profile {self.profile}"
            if self.installed_here:
                kept += (
                    f", and the extension stack {self.extension_stack} this run installed"
                    " with its retained buckets (--keep overrides --uninstall)"
                )
            print(f"  --keep: nothing was removed; left {kept}")
            return
        if self.document_key:
            attempt(
                "document",
                lambda: self.deps.delete_document(
                    self.stack, self.region, self.document_key
                ),
            )
            if self.out.get("restricted_bucket"):

                def restored() -> None:
                    bucket = self.out["restricted_bucket"]
                    for key in list(
                        iter_keys(self.s3, bucket, f"detokenized/{self.document_key}/")
                    ):
                        self.s3.delete_object(Bucket=bucket, Key=key)

                attempt("restored-results", restored)
        if self.profile_uploaded:
            attempt(
                "profile",
                lambda: self.deps.delete_profile(self.stack, self.region, self.profile),
            )
        if self.uninstall and self.installed_here:

            def uninstall() -> None:
                print(f"  uninstalling: deleting {self.extension_stack}", flush=True)
                self.cfn.delete_stack(StackName=self.extension_stack)
                self.cfn.get_waiter("stack_delete_complete").wait(
                    StackName=self.extension_stack
                )
                for physical in self.retained.values():
                    empty_and_delete_bucket(self.s3, physical)

            attempt("uninstall", uninstall)
        elif self.uninstall:
            print("  --uninstall ignored: this run did not install the extension")

    def run(self) -> int:
        try:
            self.resolve()
            self.process()
            self.verify()
        except CheckTimedOut as e:
            self.report.check("document-completes", False, str(e))
        except CheckAborted as e:
            self.report.add("aborted", SKIP, str(e))
        finally:
            self.cleanup()
        return self.report.exit_code()


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--stack-name", required=True, help="host stack")
    ap.add_argument(
        "--region",
        default=os.environ.get("AWS_REGION") or os.environ.get("AWS_DEFAULT_REGION"),
    )
    ap.add_argument(
        "--install",
        action="store_true",
        help="install the extension from this checkout when needed",
    )
    ap.add_argument(
        "--uninstall",
        action="store_true",
        help="remove an extension this run installed, and its retained buckets",
    )
    ap.add_argument(
        "--bucket-basename", help="artifacts bucket basename for the install"
    )
    ap.add_argument(
        "--keep",
        action="store_true",
        help="remove nothing afterwards, to inspect the document's artifacts",
    )
    args = ap.parse_args(argv)
    if not args.region:
        ap.error("--region is required (or set AWS_REGION / AWS_DEFAULT_REGION)")
    return args


def main(argv: list[str] | None = None, deps: Deps | None = None) -> int:
    args = parse_args(argv)
    report = Report()
    print(f"PII tokenize live check on {args.stack_name} ({args.region})")
    code = LiveCheck(
        stack=args.stack_name,
        region=args.region,
        deps=deps or Deps(),
        report=report,
        install=args.install,
        uninstall=args.uninstall,
        bucket_basename=args.bucket_basename,
        keep=args.keep,
    ).run()
    passed = sum(c.outcome == "PASS" for c in report.checks)
    print(f"{passed}/{len(report.checks)} PASS")
    return code


if __name__ == "__main__":
    sys.exit(main())
