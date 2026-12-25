# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""What ``OrphanedResourceCleanup`` does when a Region's ListStacks fails part-way.

Discovery keeps the stacks of the pages it read before the failure, so a deleted
IDP stack can be recorded while the live stack that holds its name again, on a
page never read, is missing. The name then reads as DELETED, and every sweep
that attributes resources by name would remove that live stack's resources.

Each test seeds ``moto`` and makes one Region's listing return a first page and
then fail with ``Throttling``, the way a real paginated ListStacks fails, and
reads the fake back afterwards: what must be kept is still there, and what was
refused is reported under ``errors``.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, List

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from idp_sdk._core.cleanup_orphaned import OrphanedResourceCleanup

IDP_TEMPLATE = json.dumps(
    {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": "AWS GenAI IDP Accelerator - test fixture",
        "Resources": {"Queue": {"Type": "AWS::SQS::Queue", "Properties": {}}},
    }
)

REGION = "us-east-1"
OTHER_REGION = "us-west-2"

# A deleted IDP stack, and the live stack that holds its name again with a
# different case. S3 bucket names are lower case, so both stacks' buckets carry
# the same name, and stacks are matched to resources case-insensitively.
DELETED = "IDP-dup"
LIVE = "IDP-DUP"
# A deleted stack with no live successor.
DEAD = "IDP-dead"


@pytest.fixture
def aws(aws_credentials):
    with mock_aws():
        yield aws_credentials


def seed_stack(region: str, name: str, *, deleted: bool = False) -> None:
    cfn = boto3.client("cloudformation", region_name=region)
    cfn.create_stack(StackName=name, TemplateBody=IDP_TEMPLATE)
    if deleted:
        cfn.delete_stack(StackName=name)


class _PartialPaginator:
    """Yields one page of the real listing, filtered, then fails like a throttle."""

    def __init__(self, real, keep: Callable[[Dict[str, Any]], bool]):
        self.real, self.keep = real, keep

    def paginate(self, **_kwargs):
        summaries = [
            s
            for page in self.real.get_paginator("list_stacks").paginate()
            for s in page.get("StackSummaries", [])
            if self.keep(s)
        ]
        yield {"StackSummaries": summaries}
        raise ClientError(
            {"Error": {"Code": "Throttling", "Message": "Rate exceeded"}},
            "ListStacks",
        )


class _PartialCfn:
    def __init__(self, real, keep):
        self.real, self.keep = real, keep

    def get_paginator(self, name):
        assert name == "list_stacks"
        return _PartialPaginator(self.real, self.keep)

    def __getattr__(self, name):
        return getattr(self.real, name)


def fail_listing_after_first_page(
    instance: OrphanedResourceCleanup,
    monkeypatch,
    region: str,
    keep: Callable[[Dict[str, Any]], bool],
) -> None:
    real = instance._get_cfn_client

    def client(r: str):
        return _PartialCfn(real(r), keep) if r == region else real(r)

    monkeypatch.setattr(instance, "_get_cfn_client", client)


def deleted_only(summary: Dict[str, Any]) -> bool:
    """The first page held the deleted instance; the live one was on the next."""
    return summary["StackStatus"] == "DELETE_COMPLETE"


def distribution_config(comment: str, reference: str) -> Dict[str, Any]:
    return {
        "CallerReference": reference,
        "Comment": comment,
        "Enabled": True,
        "Origins": {
            "Quantity": 1,
            "Items": [
                {
                    "Id": "origin1",
                    "DomainName": "example.com",
                    "CustomOriginConfig": {
                        "HTTPPort": 80,
                        "HTTPSPort": 443,
                        "OriginProtocolPolicy": "http-only",
                    },
                }
            ],
        },
        "DefaultCacheBehavior": {
            "TargetOriginId": "origin1",
            "ViewerProtocolPolicy": "allow-all",
            "ForwardedValues": {"QueryString": False, "Cookies": {"Forward": "none"}},
            "MinTTL": 0,
        },
    }


def seed_resources(stack: str, region: str = REGION) -> Dict[str, str]:
    """One resource of each name-matched class, named after ``stack``."""
    s3 = boto3.client("s3", region_name=REGION)
    bucket = f"{stack.lower()}-inputbucket-abc123"
    s3.create_bucket(Bucket=bucket)
    table = f"{stack}-TrackingTable-ABC123"
    boto3.client("dynamodb", region_name=region).create_table(
        TableName=table,
        KeySchema=[{"AttributeName": "PK", "KeyType": "HASH"}],
        AttributeDefinitions=[{"AttributeName": "PK", "AttributeType": "S"}],
        BillingMode="PAY_PER_REQUEST",
    )
    policy = f"{stack}-PermissionsBoundary"
    boto3.client("iam").create_policy(
        PolicyName=policy,
        PolicyDocument=json.dumps(
            {
                "Version": "2012-10-17",
                "Statement": [{"Effect": "Deny", "Action": "*", "Resource": "*"}],
            }
        ),
    )
    api = f"{stack}-api"
    boto3.client("appsync", region_name=region).create_graphql_api(
        name=api, authenticationType="API_KEY"
    )
    distribution = boto3.client("cloudfront", region_name=REGION).create_distribution(
        DistributionConfig=distribution_config(
            f"Web app cloudfront distribution {stack}", stack
        )
    )["Distribution"]["Id"]
    return {
        "bucket": bucket,
        "table": table,
        "policy": policy,
        "api": api,
        "distribution": distribution,
    }


def buckets() -> set:
    return {
        b["Name"]
        for b in boto3.client("s3", region_name=REGION).list_buckets()["Buckets"]
    }


def tables(region: str = REGION) -> set:
    return set(boto3.client("dynamodb", region_name=region).list_tables()["TableNames"])


def policies() -> set:
    return {
        p["PolicyName"]
        for p in boto3.client("iam").list_policies(Scope="Local")["Policies"]
    }


def apis(region: str = REGION) -> set:
    return {
        a["name"]
        for a in boto3.client("appsync", region_name=region).list_graphql_apis()[
            "graphqlApis"
        ]
    }


def distribution_enabled(distribution_id: str) -> bool:
    return boto3.client("cloudfront", region_name=REGION).get_distribution(
        Id=distribution_id
    )["Distribution"]["DistributionConfig"]["Enabled"]


def refused(results: Dict[str, List[str]], resource: str) -> bool:
    return any(
        e.startswith(f"Not deleted {resource}") and "could not all be listed" in e
        for e in results["errors"]
    )


# ---------------------------------------------------------------------------
# A live stack on a page that was never read
# ---------------------------------------------------------------------------


@pytest.fixture
def partial(aws, monkeypatch) -> Dict[str, Any]:
    """``IDP-dup`` deleted, ``IDP-DUP`` live and on the page the listing lost."""
    seed_stack(REGION, DELETED, deleted=True)
    seed_stack(REGION, LIVE)
    names = seed_resources(LIVE)
    instance = OrphanedResourceCleanup(region=REGION)
    fail_listing_after_first_page(instance, monkeypatch, REGION, deleted_only)
    instance.discover_idp_stacks(regions=[REGION])
    # The premise: the partial listing makes the live stack's name read DELETED.
    assert instance.get_stack_state(LIVE)[0] == "DELETED"
    return {"instance": instance, **names}


@pytest.mark.unit
def test_the_live_stacks_bucket_is_kept(partial):
    results = partial["instance"].cleanup_s3_buckets(auto_approve=True)

    assert partial["bucket"] in buckets()
    assert results["deleted"] == []
    assert refused(results, partial["bucket"])


@pytest.mark.unit
def test_the_live_stacks_table_is_kept(partial):
    results = partial["instance"].cleanup_dynamodb_tables(auto_approve=True)

    assert partial["table"] in tables()
    assert results["deleted"] == []
    assert refused(results, partial["table"])


@pytest.mark.unit
def test_the_live_stacks_iam_policy_is_kept(partial):
    results = partial["instance"].cleanup_iam_policies(auto_approve=True)

    assert partial["policy"] in policies()
    assert results["deleted"] == []
    assert refused(results, partial["policy"])


@pytest.mark.unit
def test_the_live_stacks_appsync_api_is_kept(partial):
    results = partial["instance"].cleanup_appsync_apis(auto_approve=True)

    assert partial["api"] in apis()
    assert results["deleted"] == []
    assert refused(results, partial["api"])


@pytest.mark.unit
def test_the_live_stacks_distribution_stays_enabled(partial):
    """Disabling it takes the live deployment's web UI offline."""
    results = partial["instance"].cleanup_cloudfront_distributions(auto_approve=True)

    assert distribution_enabled(partial["distribution"]) is True
    assert results["disabled"] == [] and results["deleted"] == []
    assert refused(results, partial["distribution"])


@pytest.mark.unit
def test_run_cleanup_reports_the_region_and_keeps_everything(partial):
    results = partial["instance"].run_cleanup(auto_approve=True, regions=[REGION])

    assert partial["bucket"] in buckets()
    assert partial["table"] in tables()
    assert partial["policy"] in policies()
    assert partial["api"] in apis()
    assert distribution_enabled(partial["distribution"]) is True
    errors = results["stack_discovery"]["errors"]
    assert len(errors) == 1
    assert REGION in errors[0] and "Throttling" in errors[0]


# ---------------------------------------------------------------------------
# Regional against global resources
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_a_failed_region_refuses_global_resources_but_not_another_regions(
    aws, monkeypatch
):
    """``IDP-dead`` is deleted in a Region listed in full; another Region failed.

    Its table in the complete Region does not depend on the failed listing and
    is removed. Its IAM policy is global, so the failed Region refuses it.
    """
    seed_stack(REGION, DEAD, deleted=True)
    names = seed_resources(DEAD)
    instance = OrphanedResourceCleanup(region=REGION)
    fail_listing_after_first_page(instance, monkeypatch, OTHER_REGION, lambda s: True)
    instance.discover_idp_stacks(regions=[REGION, OTHER_REGION])

    table_results = instance.cleanup_dynamodb_tables(auto_approve=True)
    policy_results = instance.cleanup_iam_policies(auto_approve=True)
    bucket_results = instance.cleanup_s3_buckets(auto_approve=True)

    assert names["table"] not in tables()
    assert table_results["errors"] == []
    assert names["policy"] in policies()
    assert refused(policy_results, names["policy"])
    assert OTHER_REGION in policy_results["errors"][0]
    assert names["bucket"] in buckets()
    assert refused(bucket_results, names["bucket"])


@pytest.mark.unit
def test_a_regional_resource_is_refused_when_the_stacks_own_region_failed(
    aws, monkeypatch
):
    """The deleted stack was recorded from the failed Region's partial listing.

    A table of that name in the cleanup's own Region, listed in full, is not
    removed either: the stack's verdict came from a listing that was cut short.
    """
    seed_stack(OTHER_REGION, DEAD, deleted=True)
    names = seed_resources(DEAD, region=REGION)
    instance = OrphanedResourceCleanup(region=REGION)
    fail_listing_after_first_page(instance, monkeypatch, OTHER_REGION, lambda s: True)
    instance.discover_idp_stacks(regions=[REGION, OTHER_REGION])
    assert instance.get_stack_state(DEAD)[0] == "DELETED"

    results = instance.cleanup_dynamodb_tables(auto_approve=True)

    assert names["table"] in tables()
    assert refused(results, names["table"])


@pytest.mark.unit
def test_a_regional_resource_in_a_region_never_scanned_is_refused(aws):
    """The cleanup's own Region was not listed at all, so it may hold a live
    stack of that name."""
    seed_stack(OTHER_REGION, DEAD, deleted=True)
    names = seed_resources(DEAD, region=REGION)
    instance = OrphanedResourceCleanup(region=REGION)
    instance.discover_idp_stacks(regions=[OTHER_REGION])

    results = instance.cleanup_dynamodb_tables(auto_approve=True)

    assert names["table"] in tables()
    assert any(
        e.startswith(f"Not deleted {names['table']}")
        and "not among the Regions checked" in e
        for e in results["errors"]
    )


# ---------------------------------------------------------------------------
# What is recorded, and when the command fails
# ---------------------------------------------------------------------------


@pytest.mark.unit
def test_a_later_full_listing_clears_the_region(aws, monkeypatch):
    seed_stack(REGION, DEAD, deleted=True)
    instance = OrphanedResourceCleanup(region=REGION)
    real = instance._get_cfn_client
    fail_listing_after_first_page(instance, monkeypatch, REGION, lambda s: True)
    instance.discover_idp_stacks(regions=[REGION])
    assert REGION in instance._regions_incomplete

    monkeypatch.setattr(instance, "_get_cfn_client", real)
    instance.discover_idp_stacks(regions=[REGION])

    assert instance._regions_incomplete == {}
    assert instance._discovery_gap(DEAD, REGION) == ""
    assert instance._discovery_gap(DEAD) == ""


@pytest.mark.unit
def test_nothing_to_clean_is_still_an_error_with_a_failed_region(aws, monkeypatch):
    """A partial scan cannot show there is nothing to clean: a deleted IDP stack
    may be on a page never read. So the Region is an error (the CLI exits 1)
    even when no deleted IDP stack was found."""
    seed_stack(REGION, LIVE)
    instance = OrphanedResourceCleanup(region=REGION)
    fail_listing_after_first_page(instance, monkeypatch, REGION, lambda s: True)

    results = instance.run_cleanup(auto_approve=True, regions=[REGION])

    assert list(results) == ["stack_discovery"]
    [error] = results["stack_discovery"]["errors"]
    assert REGION in error and "Throttling" in error
    assert "No deleted IDP stacks" not in error


@pytest.mark.unit
def test_nothing_to_clean_in_a_limited_list_still_names_the_regions_not_checked(aws):
    """Every Region given was listed in full and nothing was found, so this is
    not an error; but the enabled Regions the list left out are reported, so
    the result does not read as a clean account."""
    seed_stack(REGION, LIVE)
    instance = OrphanedResourceCleanup(region=REGION)

    results = instance.run_cleanup(auto_approve=True, regions=[REGION])

    assert list(results) == ["stack_discovery"]
    assert list(results["stack_discovery"]) == ["warnings"]
    assert OTHER_REGION in results["stack_discovery"]["warnings"][0]


@pytest.mark.unit
def test_nothing_to_clean_with_every_enabled_region_listed_is_empty(aws):
    seed_stack(REGION, LIVE)
    instance = OrphanedResourceCleanup(region=REGION)

    assert instance.run_cleanup(auto_approve=True) == {}


@pytest.mark.unit
def test_a_complete_listing_adds_no_discovery_error(aws):
    """Every Region given was listed in full, so discovery reports no error; the
    enabled Regions the list left out are a warning, named one by one."""
    seed_stack(REGION, DEAD, deleted=True)
    instance = OrphanedResourceCleanup(region=REGION)

    results = instance.run_cleanup(dry_run=True, regions=[REGION])

    assert list(results["stack_discovery"]) == ["warnings"]
    [warning] = results["stack_discovery"]["warnings"]
    assert warning.startswith("Not checked:")
    assert OTHER_REGION in warning and f"{REGION}," not in warning


# ---------------------------------------------------------------------------
# The remaining sweeps
# ---------------------------------------------------------------------------


class FakeResponseHeadersPolicies:
    """moto has no response headers policy API, so the sweep gets this."""

    def __init__(self, names: List[str]):
        self.exceptions = boto3.client("cloudfront", region_name=REGION).exceptions
        self.names = names
        self.deleted: List[str] = []

    def list_response_headers_policies(self):
        return {
            "ResponseHeadersPolicyList": {
                "Items": [
                    {
                        "Type": "custom",
                        "ResponseHeadersPolicy": {
                            "Id": f"POLICY{index}",
                            "ResponseHeadersPolicyConfig": {"Name": name},
                        },
                    }
                    for index, name in enumerate(self.names)
                ]
            }
        }

    def get_response_headers_policy(self, Id: str):  # noqa: N803
        return {"ETag": f"ETAG-{Id}"}

    def delete_response_headers_policy(self, Id: str, IfMatch: str):  # noqa: N803
        self.deleted.append(Id)


@pytest.mark.unit
def test_the_live_stacks_headers_policy_is_kept(partial):
    name = f"{LIVE}-security-headers-policy"
    fake = FakeResponseHeadersPolicies([name])
    partial["instance"].cloudfront = fake

    results = partial["instance"].cleanup_cloudfront_policies(auto_approve=True)

    assert fake.deleted == []
    assert results["deleted"] == []
    assert refused(results, name)


@pytest.fixture
def recorded_in_a_failed_region(aws, monkeypatch) -> OrphanedResourceCleanup:
    """``IDP-dead`` is deleted in the cleanup's Region, listed in full, and also
    recorded from another Region whose listing was cut short."""
    seed_stack(REGION, DEAD, deleted=True)
    seed_stack(OTHER_REGION, DEAD, deleted=True)
    instance = OrphanedResourceCleanup(region=REGION)
    fail_listing_after_first_page(instance, monkeypatch, OTHER_REGION, lambda s: True)
    instance.discover_idp_stacks(regions=[REGION, OTHER_REGION])
    assert instance.get_stack_state(DEAD)[0] == "DELETED"
    return instance


@pytest.mark.unit
def test_a_log_group_is_refused_when_its_stack_was_recorded_in_a_failed_region(
    recorded_in_a_failed_region,
):
    logs = boto3.client("logs", region_name=REGION)
    group = f"/{DEAD}/lambda/ImageBootstrapFunction"
    logs.create_log_group(logGroupName=group)

    results = recorded_in_a_failed_region.cleanup_log_groups(auto_approve=True)

    assert group in {g["logGroupName"] for g in logs.describe_log_groups()["logGroups"]}
    assert results["deleted"] == []
    assert refused(results, group)


@pytest.mark.unit
def test_a_logs_resource_policy_entry_is_refused_when_its_stack_was_recorded_in_a_failed_region(
    recorded_in_a_failed_region,
):
    """The entry is attributed to the deleted stack, which was also recorded in
    a Region whose listing was cut short, so it is refused, reported, and the
    policy is left unchanged."""
    logs = boto3.client("logs", region_name=REGION)
    document = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "dead",
                "Effect": "Allow",
                "Principal": {"Service": "delivery.logs.amazonaws.com"},
                "Action": ["logs:CreateLogStream", "logs:PutLogEvents"],
                "Resource": (
                    "arn:aws:logs:us-east-1:123456789012:log-group:"
                    f"/aws/vendedlogs/states/{DEAD}-workflows:*"
                ),
            }
        ],
    }
    logs.put_resource_policy(
        policyName="AWSLogDeliveryWrite20150319", policyDocument=json.dumps(document)
    )

    results = recorded_in_a_failed_region.cleanup_logs_resource_policies(
        auto_approve=True
    )

    [stored] = logs.describe_resource_policies()["resourcePolicies"]
    assert json.loads(stored["policyDocument"]) == document
    assert results["updated"] == []
    [error] = results["errors"]
    assert error.startswith("Not removed the AWSLogDeliveryWrite20150319 entry")
    assert "could not all be listed" in error


# ---------------------------------------------------------------------------
# A live stack whose name differs only in case, in a Region the run did not name
# ---------------------------------------------------------------------------

UNNAMED_REGION = "us-east-2"


@pytest.fixture
def case_variant_elsewhere(aws) -> Dict[str, str]:
    """``IDP-dup`` deleted in the cleanup's Region; ``IDP-DUP`` live in a Region
    outside any fixed list. ``DescribeStacks`` by the deleted stack's exact name
    does not find ``IDP-DUP``; only a listing compared without regard to case
    does."""
    seed_stack(REGION, DELETED, deleted=True)
    seed_stack(UNNAMED_REGION, LIVE)
    return seed_resources(LIVE)


@pytest.mark.unit
def test_by_default_a_case_variant_live_stack_in_any_enabled_region_keeps_its_globals(
    case_variant_elsewhere,
):
    """With no Region list every enabled Region is listed, so ``IDP-DUP`` is
    found and protects its bucket, IAM policy and distribution."""
    instance = OrphanedResourceCleanup(region=REGION)

    results = instance.run_cleanup(auto_approve=True)

    assert case_variant_elsewhere["bucket"] in buckets()
    assert case_variant_elsewhere["policy"] in policies()
    assert distribution_enabled(case_variant_elsewhere["distribution"])
    assert "stack_discovery" not in results


@pytest.mark.unit
def test_a_global_resource_is_refused_while_an_enabled_region_is_unlisted(
    case_variant_elsewhere,
):
    """Without a caller's Region list, a global resource is deleted only when
    every enabled Region was listed in full. Here discovery is narrowed to one
    Region, as a caller-chosen list would, and then treated as a default run;
    the refusal names the Regions it did not list."""
    instance = OrphanedResourceCleanup(region=REGION)
    instance.discover_idp_stacks(regions=[REGION])
    instance._regions_limited = False  # as if no list had been given

    results = instance.cleanup_s3_buckets(auto_approve=True)
    policy_results = instance.cleanup_iam_policies(auto_approve=True)

    assert case_variant_elsewhere["bucket"] in buckets()
    assert case_variant_elsewhere["policy"] in policies()
    [error] = results["errors"]
    assert error.startswith(f"Not deleted {case_variant_elsewhere['bucket']}")
    assert UNNAMED_REGION in error and "letter case" in error
    assert policy_results["errors"][0].startswith(
        f"Not deleted {case_variant_elsewhere['policy']}"
    )


@pytest.mark.unit
def test_a_limited_region_list_says_the_other_regions_were_not_checked(
    case_variant_elsewhere,
):
    """A Region list is the caller's choice: global resources are not refused,
    but the run says plainly which enabled Regions it did not check and that a
    case-variant live stack there does not protect its global resources."""
    instance = OrphanedResourceCleanup(region=REGION)

    results = instance.run_cleanup(dry_run=True, regions=[REGION])

    [warning] = results["stack_discovery"]["warnings"]
    assert warning.startswith("Not checked:")
    assert UNNAMED_REGION in warning and "--check-stack-regions" in warning
    assert "letter case" in warning
    assert "errors" not in results["stack_discovery"]


@pytest.mark.unit
def test_a_case_variant_live_stack_in_a_named_region_keeps_its_globals(
    case_variant_elsewhere,
):
    """Every scanned Region protects without regard to case."""
    instance = OrphanedResourceCleanup(region=REGION)

    instance.run_cleanup(auto_approve=True, regions=[REGION, UNNAMED_REGION])

    assert case_variant_elsewhere["bucket"] in buckets()
    assert case_variant_elsewhere["policy"] in policies()
    assert distribution_enabled(case_variant_elsewhere["distribution"])
