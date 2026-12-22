# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""`idp-cli upgrade reapply-extensions` and `idp-feature-cli deploy` agree on
what an update does with the parameters it does not set.

Re-applying an extension (`host_value_drift._parameters_for`) submits the
template the stack already runs with every parameter at its previous value, so
the values an operator gave with `idp-feature-cli deploy --parameters` survive a
host update. `deploy` (`idp_feature_sdk.stack_parameters.stack_parameters`) keeps
every parameter it is not given too, but lets one still at an old default follow
a changed default. With the template unchanged that exception cannot apply, and
the two must submit the same thing for every parameter `deploy` does not manage;
this test holds that, with both functions as shipped.
"""

from __future__ import annotations

import pytest

from idp_feature_sdk import stack_parameters as sp
from idp_sdk._core import host_value_drift as hvd

pytestmark = pytest.mark.unit

#: The template's parameters: name -> (default, NoEcho).
_TEMPLATE = {
    "MainStackName": (None, False),
    "FeatureBucket": (None, False),
    "HostValueSource": ("exports", False),
    "FeatureId": ("demo-feature", False),
    "LogLevel": ("INFO", False),
    "CoreWorkflowsIamApiUrl": ("", False),
    "CoreWorkflowsIamApiId": ("", False),
    "ApiToken": ("", True),
}

#: The stack's values: two set with --parameters, one option kept, the rest at
#: their defaults, the NoEcho one as DescribeStacks reports it.
_CURRENT = {
    "MainStackName": "idp-main",
    "FeatureBucket": "bkt",
    "HostValueSource": "ssm",
    "FeatureId": "demo-feature",
    "LogLevel": "DEBUG",
    "CoreWorkflowsIamApiUrl": "https://api.example.com",
    "CoreWorkflowsIamApiId": "abc123",
    "ApiToken": "****",
}

_MANAGED = ("MainStackName", "FeatureBucket", "HostValueSource")


class _Cfn:
    def validate_template(self, **_kwargs):
        return {
            "Parameters": [
                {"ParameterKey": k, "NoEcho": e, "DefaultValue": d}
                for k, (d, e) in _TEMPLATE.items()
            ]
        }

    def describe_stacks(self, StackName):  # noqa: N803 - boto3 casing
        return {
            "Stacks": [
                {
                    "Parameters": [
                        {"ParameterKey": k, "ParameterValue": v}
                        for k, v in _CURRENT.items()
                    ]
                }
            ]
        }


def _by_key(parameters):
    return {p["ParameterKey"]: p for p in parameters}


def test_with_the_template_unchanged_both_keep_every_unmanaged_parameter():
    extension = hvd.Extension(
        feature_id="demo-feature",
        stack_name="idp-main-feature-demo-feature",
        stack_id="arn:aws:cloudformation:us-east-1:123456789012:stack/x/1",
        region="us-east-1",
    )
    reapplied = _by_key(
        hvd._parameters_for(_Cfn(), extension, None, {"TemplateURL": "u"})
    )
    declared = sp.validated_parameters(_Cfn().validate_template())
    deployed = _by_key(
        sp.stack_parameters(
            {k: _CURRENT[k] for k in _MANAGED},
            declared=declared,
            current=_CURRENT,
            previous_defaults={k: d for k, (d, _) in _TEMPLATE.items()},
        )
    )
    unmanaged = sorted(set(_TEMPLATE) - set(_MANAGED))
    assert {k: reapplied[k] for k in unmanaged} == {k: deployed[k] for k in unmanaged}
    assert all(
        deployed[k] == {"ParameterKey": k, "UsePreviousValue": True} for k in unmanaged
    )
