"""The permissions-boundary ARN the CI harness builds carries the caller's partition.

It was hardcoded `arn:aws:`, so in GovCloud (`arn:aws-us-gov:`) the IAM setup
step failed before any stack was created, for every GovCloud run.
"""

import codebuild_deployment as cbd
import pytest

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("arn", "partition"),
    [
        ("arn:aws-us-gov:sts::123456789012:assumed-role/Admin/me", "aws-us-gov"),
        ("arn:aws:sts::123456789012:assumed-role/Admin/me", "aws"),
        ("arn:aws-cn:sts::123456789012:assumed-role/Admin/me", "aws-cn"),
    ],
)
def test_partition_comes_from_the_caller_arn(arn, partition):
    assert cbd._arn_partition({"Account": "123456789012", "Arn": arn}) == partition


@pytest.mark.parametrize("identity", [{}, {"Arn": ""}, {"Arn": "not-an-arn"}])
def test_missing_or_malformed_arn_means_commercial(identity):
    assert cbd._arn_partition(identity) == "aws"


class _Iam:
    class exceptions:
        class NoSuchEntityException(Exception):
            pass

        class EntityAlreadyExistsException(Exception):
            pass

    def __init__(self):
        self.asked = []

    def get_policy(self, PolicyArn):
        self.asked.append(PolicyArn)
        return {}


def test_boundary_arn_is_built_in_the_given_partition():
    iam = _Iam()
    arn = cbd._ensure_boundary_policy(iam, "123456789012", "b", "aws-us-gov")
    assert arn == "arn:aws-us-gov:iam::123456789012:policy/b"
    assert iam.asked == [arn]
