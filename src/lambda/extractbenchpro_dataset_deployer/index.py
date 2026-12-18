"""
Lambda function to deploy the ExtractBench Pro dataset from HuggingFace to the
TestSetBucket during stack deployment.

ExtractBench Pro (llamaindex/ExtractBenchPro, Apache-2.0) holds 100 synthetic
documents, 2,622 pages, in six challenge subsets. Every document has its own
JSON Schema and exact expected output. The deployer writes two test sets:

- ``extractbenchpro``: all 100 documents.
- ``extractbenchpro-stratified``: 26 documents chosen by ``stratified_sample``,
  about a quarter of each subset, for runs that need to finish quickly.

Both rows name the ``extractbenchpro`` configuration profile, which holds one
document class per document. Each class matches its document by file name, so
classification makes no model call and the runs measure extraction only.
"""

import json
import logging
import os
import tempfile
import urllib.request
from collections import defaultdict
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from idp_common.utils.log_sanitizer import sanitize_event_for_logging
from pypdf import PdfReader

from idp_common.cfn import custom_resource

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

# When S3_ENDPOINT_URL is set (private VPC mode), force virtual-host addressing
# so the SigV4 host header matches the VPC interface endpoint, as the FCC
# deployer does.
_s3_endpoint_url = os.environ.get("S3_ENDPOINT_URL") or None
_s3_addressing = "virtual" if _s3_endpoint_url else "path"
s3_client = boto3.client(
    "s3",
    endpoint_url=_s3_endpoint_url,
    config=Config(signature_version="s3v4", s3={"addressing_style": _s3_addressing}),
)
dynamodb = boto3.resource("dynamodb")

TESTSET_BUCKET = os.environ.get("TESTSET_BUCKET")
TRACKING_TABLE = os.environ.get("TRACKING_TABLE")

REPO_ID = "llamaindex/ExtractBenchPro"
# The dataset revision the managed configuration's classes were generated from
# (benchmarks/harness/extractbenchpro_config.py). Pinned so the documents, the
# expected values and the schemas stay in step.
REVISION = "fdf734a4d241a011bb262948b90cd7fbdf9d9ed7"
HF_BASE_URL = f"https://huggingface.co/datasets/{REPO_ID}/resolve/{REVISION}/"

SPLITS = (
    "interpretation_rules",
    "custom_terminology",
    "conditional_aggregation",
    "relational_diagrams",
    "charts_and_maps",
    "long_single_pages",
)

# The profile both test sets name, so Test Studio selects it for either one.
CONFIG_PROFILE = "extractbenchpro"
# The ``source`` this deployer stamps on its rows. A row carrying any other
# source is a set someone else created under the same id, and is never
# replaced or written into.
DATASET_SOURCE = f"huggingface:{REPO_ID}"

FULL_ID = "extractbenchpro"
STRATIFIED_ID = "extractbenchpro-stratified"
TEST_SETS = {
    FULL_ID: "ExtractBenchPro",
    STRATIFIED_ID: "ExtractBenchPro-Stratified",
}

DOWNLOAD_TIMEOUT_SECONDS = 120
# Time kept back for the sample copies, the rows and the CloudFormation response.
# Longer than one document's download timeout, so a slow download that starts
# just above it still ends with time to answer. A full deployment measured 91 s
# of the 900 s timeout on 2026-12-15.
RESERVE_MILLIS = 180_000


class OutOfTime(Exception):
    """Raised when the time left is down to RESERVE_MILLIS."""


def handler(event, context):
    """The custom-resource entry point (``idp_common.cfn.custom_resource``).

    Create and Update deploy both ExtractBench Pro test sets and never fail the
    stack. A Delete removes nothing in any stack status: the test sets outlive this
    resource, and the bucket is the stack's to empty.
    """
    logger.info(f"Event: {json.dumps(sanitize_event_for_logging(event))}")
    return custom_resource.run(event, context, create=deploy, remove_created=None)


def deploy(request):
    """Create and Update. Adopt-or-create: rows this deployer already wrote at this
    version are kept (descriptions refreshed), and a set it did not create is never
    written into."""
    context = request.context
    properties: Dict[str, Any] = {}
    try:
        properties = request.properties
        version = properties.get("DatasetVersion", "1.0")
        descriptions = {
            FULL_ID: properties.get("DatasetDescription", ""),
            STRATIFIED_ID: properties.get("StratifiedDescription", ""),
        }

        if all(check_existing_version(tid, version) for tid in TEST_SETS):
            logger.info(f"Dataset version {version} already deployed")
            for tid, description in descriptions.items():
                update_description_only(tid, description)
            return custom_resource.Created(
                data={"Message": f"Dataset version {version} already exists"}
            )

        # Claim both ids before the first file lands, so Test Studio neither
        # registers the folders as uploads nor lets a user take the ids.
        # Check both ids before claiming either, so a refusal of one leaves no
        # half-claimed row behind for the other.
        refused = [tid for tid in TEST_SETS if held_by_another_set(tid)]
        if not refused:
            refused = claim_all(version)
        if refused:
            message = (
                f"Test sets {', '.join(refused)} already exist and were not created "
                f"by this deployer; ExtractBench Pro was not deployed"
            )
            logger.warning(message)
            return custom_resource.Created(
                data={"Status": "ID_IN_USE", "Message": message}
            )

        remaining = getattr(context, "get_remaining_time_in_millis", None)
        result = deploy_dataset(version, descriptions, remaining)
        logger.info(f"Dataset deployment completed: {result}")
        return custom_resource.Created(data=result)

    except Exception as e:
        logger.error(f"Error deploying dataset: {str(e)}", exc_info=True)
        # A failed download must not fail the stack. A FAILED row shows the
        # error in Test Studio, and the next stack update retries.
        for tid in TEST_SETS:
            try:
                create_failed_testset_record(
                    tid, properties.get("DatasetVersion", "1.0"), str(e)
                )
            except Exception as record_err:
                logger.error(f"Failed to create error record for {tid}: {record_err}")
        return custom_resource.Created(
            data={
                "Status": "DEPLOYMENT_FAILED",
                "Message": f"Test set deployment failed (non-blocking): {str(e)[:200]}",
            }
        )


def count_values(value: Any) -> int:
    """Count the expected values (leaves) in an expected output."""
    if isinstance(value, dict):
        return sum(count_values(v) for v in value.values())
    if isinstance(value, list):
        return sum(count_values(v) for v in value)
    return 1


def stratified_sample(
    cases: List[Dict[str, Any]], fraction: float = 0.25, minimum: int = 2
) -> List[Dict[str, Any]]:
    """Choose about ``fraction`` of the documents of each challenge subset.

    The strata are the challenge subsets. A subset of n documents gets
    max(minimum, n * fraction rounded half up) documents. Within a subset the
    documents are sorted by their number of expected values, and the sample
    takes the document at the middle of each of k equal intervals, so it spans
    the subset's range of output sizes. Ties sort by pages, then by id, so the
    sample is the same on every deployment of a revision.

    Each case needs ``category``, ``id``, ``values`` and ``pages``.
    """
    by_split: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for case in cases:
        by_split[case["category"]].append(case)
    chosen: List[Dict[str, Any]] = []
    for split in sorted(by_split, key=_split_order):
        group = sorted(
            by_split[split], key=lambda c: (c["values"], c["pages"], c["id"])
        )
        k = min(len(group), max(minimum, int(len(group) * fraction + 0.5)))
        step = len(group) / k
        chosen.extend(group[int(step * (i + 0.5))] for i in range(k))
    return chosen


def _split_order(split: str) -> int:
    return SPLITS.index(split) if split in SPLITS else len(SPLITS)


def stem_of(case: Dict[str, Any]) -> str:
    """The document's file stem, e.g. ``wireline_log_01``; the class name too."""
    return case["id"].split("/", 1)[1]


def baseline_for(case: Dict[str, Any], expected: Any, page_count: int) -> dict:
    """The Test Studio baseline for one document: one section of its class."""
    return {
        "document_class": {"type": stem_of(case)},
        "split_document": {"page_indices": list(range(page_count))},
        "inference_result": expected,
    }


def _download(path_in_repo: str, destination: str) -> None:
    url = HF_BASE_URL + path_in_repo
    with urllib.request.urlopen(url, timeout=DOWNLOAD_TIMEOUT_SECONDS) as response:  # nosec B310 - fixed https HuggingFace URL
        with open(destination, "wb") as out:
            while True:
                chunk = response.read(8 * 1024 * 1024)
                if not chunk:
                    break
                out.write(chunk)


def load_cases(workdir: str) -> List[Dict[str, Any]]:
    """Download the six JSONL files; return their cases in subset order."""
    cases = []
    for split in SPLITS:
        path = os.path.join(workdir, f"{split}.jsonl")
        _download(f"{split}.jsonl", path)
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    cases.append(json.loads(line))
        os.remove(path)
    return cases


def deploy_dataset(
    version: str,
    descriptions: Dict[str, str],
    remaining_millis: Optional[Callable[[], int]] = None,
) -> Dict[str, Any]:
    """Upload the documents and baselines of both test sets; write their rows.

    ``remaining_millis`` is the Lambda context's clock. When the time left falls
    to RESERVE_MILLIS, the deployment stops with OutOfTime, and the handler
    writes FAILED rows and answers CloudFormation, so the next stack update
    deploys again.
    """
    workdir = tempfile.mkdtemp(dir="/tmp")  # nosec B108 - Lambda's writable directory
    cases = load_cases(workdir)
    logger.info(f"Loaded {len(cases)} cases from {REPO_ID}@{REVISION}")

    deployed = []
    skipped = 0
    for case in cases:
        if remaining_millis and remaining_millis() < RESERVE_MILLIS:
            raise OutOfTime(
                f"Stopped after {len(deployed)} of {len(cases)} documents to leave "
                f"time to answer CloudFormation; the next stack update deploys again"
            )
        stem = stem_of(case)
        try:
            pdf_path = os.path.join(workdir, f"{stem}.pdf")
            _download(case["pdf"], pdf_path)
            page_count = len(PdfReader(pdf_path).pages)
            expected = json.loads(case["expected_output"])
            s3_client.upload_file(
                pdf_path,
                TESTSET_BUCKET,
                f"{FULL_ID}/input/{stem}.pdf",
                ExtraArgs={"ContentType": "application/pdf"},
            )
            os.remove(pdf_path)
            s3_client.put_object(
                Bucket=TESTSET_BUCKET,
                Key=f"{FULL_ID}/baseline/{stem}.pdf/sections/1/result.json",
                Body=json.dumps(baseline_for(case, expected, page_count), indent=2),
                ContentType="application/json",
            )
            deployed.append(
                {
                    "id": case["id"],
                    "category": case["category"],
                    "stem": stem,
                    "pages": page_count,
                    "values": count_values(expected),
                }
            )
            logger.info(f"Deployed {case['id']} ({page_count} pages)")
        except Exception as e:
            logger.error(f"Error deploying {case.get('id')}: {e}")
            skipped += 1

    # The sample is drawn by rank within each subset, so one missing document
    # shifts every pick in its subset: a sample of a partial download would be a
    # different set under the same name, and its results would not compare with
    # another stack's. Draw it only from the complete set.
    sample: List[Dict[str, Any]] = []
    stratified_error = ""
    if skipped:
        stratified_error = (
            f"{skipped} of {len(cases)} documents could not be deployed, and the "
            f"stratified sample is drawn only from the complete set"
        )
    else:
        sample = stratified_sample(deployed)
        try:
            for doc in sample:
                for key in (
                    f"input/{doc['stem']}.pdf",
                    f"baseline/{doc['stem']}.pdf/sections/1/result.json",
                ):
                    s3_client.copy_object(
                        Bucket=TESTSET_BUCKET,
                        Key=f"{STRATIFIED_ID}/{key}",
                        CopySource={
                            "Bucket": TESTSET_BUCKET,
                            "Key": f"{FULL_ID}/{key}",
                        },
                    )
        except (ClientError, BotoCoreError) as e:
            # The full set is already in place; a failed copy costs only the sample.
            logger.error(f"Copying the stratified sample failed: {e}", exc_info=True)
            stratified_error = f"copying the sample failed: {e}"
            sample = []

    # A full set missing documents is still usable, so it is published, but its
    # row says so and records the gap, which check_existing_version reads as not
    # deployed: the next run of this deployer deploys it again.
    full_description = descriptions[FULL_ID]
    if skipped:
        full_description = (
            f"⚠️ Incomplete: {skipped} of {len(cases)} documents could not be "
            f"deployed; the next stack update that runs the deployer tries again. "
            f"{full_description}"
        ).strip()
    create_testset_record(
        FULL_ID, version, full_description, len(deployed), missing=skipped
    )
    if stratified_error:
        create_failed_testset_record(STRATIFIED_ID, version, stratified_error)
    else:
        create_testset_record(
            STRATIFIED_ID, version, descriptions[STRATIFIED_ID], len(sample)
        )
    return {
        "DatasetVersion": version,
        "FileCount": len(deployed),
        "StratifiedFileCount": len(sample),
        "SkippedCount": skipped,
        "TotalPages": sum(d["pages"] for d in deployed),
        "StratifiedPages": sum(d["pages"] for d in sample),
    }


def _row(
    test_set_id: str,
    version: str,
    status: str,
    description: str,
    count: int,
    missing: int = 0,
):
    timestamp = datetime.utcnow().isoformat() + "Z"
    return {
        "PK": f"testset#{test_set_id}",
        "SK": "metadata",
        "ItemType": "testset",
        "InitialEventTime": timestamp,
        "id": test_set_id,
        "name": TEST_SETS[test_set_id],
        "filePattern": "",
        "fileCount": count,
        "status": status,
        "statusUpdatedAt": timestamp,
        "createdAt": timestamp,
        "datasetVersion": version,
        "source": DATASET_SOURCE,
        "configVersion": CONFIG_PROFILE,
        "description": description,
        # Documents that could not be deployed; 0 on a complete set.
        "missingCount": missing,
    }


def _put_own_row(table, item):
    """Write the row unless a set created by someone else holds the id."""
    table.put_item(
        Item=item,
        ConditionExpression="attribute_not_exists(PK) OR #source = :source",
        ExpressionAttributeNames={"#source": "source"},
        ExpressionAttributeValues={":source": DATASET_SOURCE},
    )


def held_by_another_set(test_set_id: str) -> bool:
    """True if a row under this id carries a source other than this deployer's."""
    table = dynamodb.Table(TRACKING_TABLE)  # type: ignore[attr-defined]
    item = table.get_item(Key={"PK": f"testset#{test_set_id}", "SK": "metadata"}).get(
        "Item"
    )
    return bool(item) and item.get("source") != DATASET_SOURCE


def claim_row(test_set_id: str, version: str) -> bool:
    """Write the row as UPDATING; False if another set holds the id.

    A run that dies leaves the row UPDATING, which check_existing_version does
    not count as deployed, so the next stack update deploys again.
    """
    table = dynamodb.Table(TRACKING_TABLE)  # type: ignore[attr-defined]
    item = _row(
        test_set_id,
        version,
        "UPDATING",
        "Deploying ExtractBench Pro from its source.",
        0,
    )
    try:
        _put_own_row(table, item)
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return False
        raise
    return True


def _own_row(test_set_id: str) -> Optional[dict]:
    table = dynamodb.Table(TRACKING_TABLE)  # type: ignore[attr-defined]
    return table.get_item(Key={"PK": f"testset#{test_set_id}", "SK": "metadata"}).get(
        "Item"
    )


def claim_all(version: str) -> List[str]:
    """Claim every id, or none: return the ids another set holds.

    A set can be created under the second id after the first is claimed. The
    first claim has then replaced this deployer's own row (on an update, a
    COMPLETED set) with UPDATING, so it is put back as it was, or removed if
    there was none, rather than left claimed by a deployment that never runs.
    """
    table = dynamodb.Table(TRACKING_TABLE)  # type: ignore[attr-defined]
    claimed: List[tuple] = []
    for test_set_id in TEST_SETS:
        before = _own_row(test_set_id)
        if not claim_row(test_set_id, version):
            for tid, previous in claimed:
                try:
                    if previous:
                        _put_own_row(table, previous)
                    else:
                        table.delete_item(
                            Key={"PK": f"testset#{tid}", "SK": "metadata"},
                            ConditionExpression="#source = :source",
                            ExpressionAttributeNames={"#source": "source"},
                            ExpressionAttributeValues={":source": DATASET_SOURCE},
                        )
                except ClientError as e:
                    logger.error(f"Could not release the claim on {tid}: {e}")
            return [test_set_id]
        claimed.append((test_set_id, before))
    return []


def check_existing_version(test_set_id: str, version: str) -> bool:
    """True when this version is deployed, COMPLETED, and its files exist."""
    try:
        table = dynamodb.Table(TRACKING_TABLE)  # type: ignore[attr-defined]
        item: Optional[dict] = table.get_item(
            Key={"PK": f"testset#{test_set_id}", "SK": "metadata"}
        ).get("Item")
        if not item or item.get("datasetVersion") != version:
            return False
        if item.get("status") != "COMPLETED" or item.get("missingCount"):
            return False
        listing = s3_client.list_objects_v2(
            Bucket=TESTSET_BUCKET, Prefix=f"{test_set_id}/input/", MaxKeys=1
        )
        return listing.get("KeyCount", 0) > 0
    except Exception as e:
        logger.warning(f"Error checking existing version of {test_set_id}: {e}")
        return False


def update_description_only(test_set_id: str, description: str):
    table = dynamodb.Table(TRACKING_TABLE)  # type: ignore[attr-defined]
    table.update_item(
        Key={"PK": f"testset#{test_set_id}", "SK": "metadata"},
        UpdateExpression="SET description = :desc",
        ConditionExpression="#source = :source",
        ExpressionAttributeNames={"#source": "source"},
        ExpressionAttributeValues={":desc": description, ":source": DATASET_SOURCE},
    )


def create_failed_testset_record(test_set_id: str, version: str, error_message: str):
    table = dynamodb.Table(TRACKING_TABLE)  # type: ignore[attr-defined]
    description = (
        f"⚠️ Deployment failed: {error_message[:500]}. "
        f"This test set could not be downloaded from its source. "
        f"It will be retried on the next stack update."
    )
    _put_own_row(table, _row(test_set_id, version, "FAILED", description, 0))


def create_testset_record(
    test_set_id: str, version: str, description: str, count: int, missing: int = 0
):
    table = dynamodb.Table(TRACKING_TABLE)  # type: ignore[attr-defined]
    _put_own_row(
        table,
        _row(
            test_set_id,
            version,
            "COMPLETED",
            description or f"{TEST_SETS[test_set_id]} from HuggingFace {REPO_ID}",
            count,
            missing,
        ),
    )
    logger.info(f"Created test set record {test_set_id} with {count} files")
