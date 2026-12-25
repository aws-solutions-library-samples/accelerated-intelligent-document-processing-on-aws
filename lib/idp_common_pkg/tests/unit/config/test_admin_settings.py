# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""Which configuration settings are Admin-only, and how a change to one is found."""

from typing import Any, Dict

import pytest
from pydantic import BaseModel

from idp_common.bedrock.client import validate_lambda_hook_arn
from idp_common.config.admin_settings import (
    ADMIN_ONLY_SECTIONS,
    admin_only_field_paths,
    admin_only_setting_changes,
    admin_only_settings,
    mark_admin_only_schema,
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


def _structural(path: str) -> str:
    """A configuration path with its list indices dropped."""
    import re

    return re.sub(r"\[\d+\]", "", path)


class TestDeclaredPaths:
    def test_every_setting_a_configuration_holds_is_a_declared_path(self):
        """The paths the editor is marked from are the paths the guard compares."""
        config = IDPConfig(
            ocr={"postHook": [{"featureId": "f", "arn": HOOK}]},
            summarization={"model_lambda_hook_arn": HOOK},
        )
        held = {_structural(path) for path in admin_only_settings(config)}
        assert held <= admin_only_field_paths()

    @pytest.mark.parametrize(
        "path",
        [
            path
            for path in _declared_invoked_target_paths(IDPConfig)
            if path.split(".")[0] not in ADMIN_ONLY_SECTIONS
        ],
    )
    def test_every_declared_function_field_is_a_declared_path(self, path):
        assert path in admin_only_field_paths()

    @pytest.mark.parametrize("section", ADMIN_ONLY_SECTIONS)
    def test_every_section_is_a_declared_path(self, section):
        assert section in admin_only_field_paths()

    def test_nothing_inside_a_section_or_a_function_field_is_listed(self):
        paths = admin_only_field_paths()
        for path in paths:
            assert not any(path.startswith(f"{other}.") for other in paths), path


def _schema():
    return {
        "type": "object",
        "properties": {
            "hitl": {
                "type": "object",
                "properties": {"enabled": {"type": "boolean"}},
            },
            "ocr": {
                "type": "object",
                "properties": {
                    "postHook": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {"arn": {"type": "string"}},
                        },
                    },
                    "backend": {"type": "string"},
                },
            },
            "summarization": {
                "type": "object",
                "properties": {
                    "model_params": {
                        "type": "object",
                        "ghostGroup": True,
                        "properties": {
                            "model": {"type": "string"},
                            "model_lambda_hook_arn": {"type": "string"},
                        },
                    }
                },
            },
            "notes": {"type": "string", "adminOnly": True},
        },
    }


class TestEditorSchemaMarks:
    def test_sections_and_function_fields_are_marked(self):
        marked = mark_admin_only_schema(_schema())["properties"]

        assert marked["hitl"]["adminOnly"] is True
        assert marked["ocr"]["properties"]["postHook"]["adminOnly"] is True
        ghost = marked["summarization"]["properties"]["model_params"]
        assert ghost["properties"]["model_lambda_hook_arn"]["adminOnly"] is True

    def test_other_settings_are_not_marked(self):
        marked = mark_admin_only_schema(_schema())["properties"]

        assert "adminOnly" not in marked["ocr"]
        assert "adminOnly" not in marked["ocr"]["properties"]["backend"]
        assert "adminOnly" not in marked["hitl"]["properties"]["enabled"]
        ghost = marked["summarization"]["properties"]["model_params"]
        assert "adminOnly" not in ghost
        assert "adminOnly" not in ghost["properties"]["model"]

    def test_a_mark_the_stored_schema_carries_is_replaced(self):
        marked = mark_admin_only_schema(_schema())["properties"]

        assert "adminOnly" not in marked["notes"]

    def test_the_stored_schema_is_not_changed(self):
        schema = _schema()

        mark_admin_only_schema(schema)

        assert schema == _schema()
