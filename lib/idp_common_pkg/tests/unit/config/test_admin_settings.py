# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Which configuration settings are Admin-only, and how a change to one is found."""

from typing import Any, Dict

import pytest
from pydantic import BaseModel

from idp_common.bedrock.client import validate_lambda_hook_arn
from idp_common.config.admin_settings import (
    ADMIN_ONLY_SECTIONS,
    admin_only_setting_changes,
    admin_only_settings,
    names_an_invoked_target,
)
from idp_common.config.models import IDPConfig

pytestmark = pytest.mark.unit

HOOK = "arn:aws:lambda:us-east-1:123456789012:function:GENAIIDP-hook"


def _declared_invoked_target_paths(model, path=""):
    """Every declared field path whose name names an invoked target.

    Walks the model classes rather than an instance, so a field that is unset by
    default is found too. Independent of the module's own walk on purpose.
    """
    import typing

    found = []
    for name, field in model.model_fields.items():
        child = f"{path}.{name}" if path else name
        if names_an_invoked_target(name):
            found.append(child)
            continue
        annotation = field.annotation
        if typing.get_origin(annotation) is typing.Union:
            # Optional[Model]: the model it holds when set.
            members = [a for a in typing.get_args(annotation) if a is not type(None)]
            annotation = members[0] if len(members) == 1 else None
        if isinstance(annotation, type) and issubclass(annotation, BaseModel):
            found += _declared_invoked_target_paths(annotation, child)
    return found


class TestWhatIsAdminOnly:
    @pytest.mark.parametrize("section", ADMIN_ONLY_SECTIONS)
    def test_every_admin_only_section_names_a_configuration_field(self, section):
        """A renamed or mistyped section would compare as None on both sides."""
        assert section in IDPConfig.model_fields
        assert section in admin_only_settings(IDPConfig())

    @pytest.mark.parametrize(
        "path",
        [
            path
            for path in _declared_invoked_target_paths(IDPConfig)
            if path.split(".")[0] not in ADMIN_ONLY_SECTIONS
        ],
    )
    def test_every_declared_function_field_is_compared(self, path):
        """Derived from the model, so a new ``*_arn`` field cannot be missed.

        Covers fields reached through model and ``Optional[model]`` attributes,
        which is where every such field is declared today; one declared inside a
        list or dict of models is compared by the runtime walk but not enumerated
        here. Each declared field is set on an otherwise default configuration, and the
        change must be found under that field's path.
        """
        *parents, leaf = path.split(".")
        value: Any = [{"featureId": "f", "arn": HOOK}] if leaf == "postHook" else HOOK
        delta: Dict[str, Any] = {leaf: value}
        for name in reversed(parents):
            delta = {name: delta}
        assert path in admin_only_setting_changes(IDPConfig(), IDPConfig(**delta))

    @pytest.mark.parametrize(
        "name",
        ["arn", "endpoint", "model_lambda_hook_arn", "bda_project_arn", "postHook"],
    )
    def test_function_naming_fields(self, name):
        assert names_an_invoked_target(name)

    @pytest.mark.parametrize("name", ["model", "enabled", "arns", "endpoints_note"])
    def test_other_fields(self, name):
        assert not names_an_invoked_target(name)


class TestChanges:
    def test_no_change_reports_nothing(self):
        assert admin_only_setting_changes(IDPConfig(), IDPConfig()) == []

    def test_none_compares_as_the_defaults(self):
        assert admin_only_setting_changes(None, IDPConfig()) == []

    @pytest.mark.parametrize(
        "after,path",
        [
            ({"preprocessing": {"enabled": True, "arn": HOOK}}, "preprocessing"),
            ({"hitl": {"enabled": True}}, "hitl"),
            ({"model_routing": {"require_lambda_hook": True}}, "model_routing"),
            ({"malware_scanning": {"alert_on_block": False}}, "malware_scanning"),
            (
                {"summarization": {"model_lambda_hook_arn": HOOK}},
                "summarization.model_lambda_hook_arn",
            ),
            (
                {"ocr": {"postHook": [{"featureId": "f", "arn": HOOK}]}},
                "ocr.postHook",
            ),
        ],
    )
    def test_a_change_is_named_by_its_path(self, after, path):
        assert admin_only_setting_changes(IDPConfig(), IDPConfig(**after)) == [path]

    def test_other_settings_are_not_admin_only(self):
        after = IDPConfig(
            notes="edited",
            summarization={"enabled": False},
            evaluation={"enabled": True},
            classes=[
                {
                    "$id": "Doc",
                    "x-aws-idp-document-type": "Doc",
                    "type": "object",
                    "properties": {"arn": {"type": "string"}},
                }
            ],
        )
        assert admin_only_setting_changes(IDPConfig(), after) == []


class TestLambdaHookNames:
    @pytest.mark.parametrize(
        "target",
        [
            "arn:aws:lambda:us-east-1:123456789012:function:other",
            "arn:aws:lambda:us-east-1:123456789012:function:other:PROD",
            "other",
            "other:PROD",
        ],
    )
    def test_every_form_without_the_prefix_is_refused(self, target):
        with pytest.raises(ValueError, match="must start with 'GENAIIDP-'"):
            validate_lambda_hook_arn(target)

    @pytest.mark.parametrize(
        "target", [HOOK, f"{HOOK}:PROD", "GENAIIDP-hook", "GENAIIDP-hook:3"]
    )
    def test_every_form_with_the_prefix_is_accepted(self, target):
        assert validate_lambda_hook_arn(target) == target
