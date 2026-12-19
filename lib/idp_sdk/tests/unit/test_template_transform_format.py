# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""The transform-format guard, and the removal sets it lets the transforms trust.

``idp-cli deploy --headless`` and ``--govcloud`` without ``--from-code`` download
the latest published main template and transform it with the installed
``idp_sdk``. The transforms remove resources by logical id, so a transformer
from one release applied to another release's template removes the wrong set
and reports success. The main template therefore declares
``Metadata.IdpTransformFormat``, and each transform's file entry point refuses
any other value, or none, before it writes anything.

Because the transforms read one format only, every name in their removal sets
must be one the main template declares: a name it does not declare can never
match, and keeping it hides a renamed resource that would then survive the
transform. There is no allowance for an undeclared name here; one that has to
stay would need its reason written beside it and this test changed to accept it.
"""

from pathlib import Path
from typing import Any, Dict

import pytest
import yaml

from idp_sdk._core import template_transform as tt

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[4]
TRANSFORMERS = {
    "--headless": tt.HeadlessTemplateTransformer,
    "--govcloud": tt.GovCloudTemplateTransformer,
}


def _source_template() -> Dict[str, Any]:
    cfn_yaml = pytest.importorskip("cfnlint.decode.cfn_yaml")
    loaded = cfn_yaml.load(str(REPO / "template.yaml"))
    template = loaded[0] if isinstance(loaded, tuple) else loaded
    assert isinstance(template, dict) and "Resources" in template
    return template


def _with_format(stamped: Path, tmp_path: Path, value: Any) -> Path:
    """The stamped main template with its declared format replaced (or removed
    when ``value`` is ``None``), under a release number in its description."""
    template = yaml.safe_load(stamped.read_text(encoding="utf-8"))
    template["Description"] = "AWS GenAI IDP Accelerator (v9.9.9)"
    if value is None:
        del template["Metadata"][tt.TRANSFORM_FORMAT_KEY]
    else:
        template["Metadata"][tt.TRANSFORM_FORMAT_KEY] = value
    path = tmp_path / "idp-main.yaml"
    path.write_text(yaml.safe_dump(template), encoding="utf-8")
    return path


def _run(variant: str, src: Path, out: Path) -> bool:
    return TRANSFORMERS[variant]().transform(str(src), str(out))


def test_the_main_template_declares_the_format_the_transforms_read():
    """The two halves of the guard are one number; a release that bumps one
    without the other either refuses its own template or guards nothing."""
    metadata = _source_template()["Metadata"]
    assert metadata.get(tt.TRANSFORM_FORMAT_KEY) == tt.SUPPORTED_TRANSFORM_FORMAT


@pytest.mark.parametrize("variant", sorted(TRANSFORMERS))
def test_the_supported_format_transforms(variant, stamped_main_template, tmp_path):
    out = tmp_path / "out.yaml"
    assert _run(variant, stamped_main_template, out) is True
    assert out.is_file()


@pytest.mark.parametrize("variant", sorted(TRANSFORMERS))
def test_a_newer_format_is_refused_with_the_upgrade_named(
    variant, stamped_main_template, tmp_path
):
    """What an idp-cli older than the template meets: refused before any output
    is written, with the template's release and the upgrade in the message."""
    src = _with_format(
        stamped_main_template, tmp_path, tt.SUPPORTED_TRANSFORM_FORMAT + 1
    )
    out = tmp_path / "out.yaml"
    with pytest.raises(tt.TemplateFormatError) as raised:
        _run(variant, src, out)
    message = str(raised.value)
    assert "release 9.9.9" in message
    assert f"format {tt.SUPPORTED_TRANSFORM_FORMAT + 1}" in message
    assert "Upgrade idp-cli" in message
    assert variant in message
    assert not out.exists()


@pytest.mark.parametrize(
    "value, wording",
    [
        (None, "declares no IdpTransformFormat"),
        (tt.SUPPORTED_TRANSFORM_FORMAT - 1, "older than the format"),
        ("1", "not a whole number"),
        (True, "not a whole number"),
    ],
)
@pytest.mark.parametrize("variant", sorted(TRANSFORMERS))
def test_an_absent_older_or_malformed_format_is_refused(
    variant, value, wording, stamped_main_template, tmp_path
):
    """A template from before the format existed is one whose resources these
    transformers do not name either, so it is refused rather than transformed."""
    src = _with_format(stamped_main_template, tmp_path, value)
    out = tmp_path / "out.yaml"
    with pytest.raises(tt.TemplateFormatError, match=wording):
        _run(variant, src, out)
    assert not out.exists()


def test_the_sdk_reports_the_refusal_as_the_error_the_cli_prints(
    stamped_main_template, tmp_path
):
    """``idp-cli deploy --headless`` prints ``TemplateTransformResult.error``;
    the guard's message must reach it rather than a generic validation failure."""
    from idp_sdk.operations.publish import PublishOperation

    src = _with_format(
        stamped_main_template, tmp_path, tt.SUPPORTED_TRANSFORM_FORMAT + 1
    )
    operation = PublishOperation.__new__(PublishOperation)
    headless = operation.transform_template_headless(str(src))
    govcloud = operation.transform_template_govcloud(str(src), lint_region=None)
    for result in (headless, govcloud):
        assert result.success is False
        assert result.error and "Upgrade idp-cli" in result.error


def _parameter_group_labels(template: Dict[str, Any]) -> set:
    interface = (template.get("Metadata") or {}).get(
        "AWS::CloudFormation::Interface"
    ) or {}
    return {
        str((group.get("Label") or {}).get("default"))
        for group in interface.get("ParameterGroups") or []
    }


def _removal_sets():
    """``(owner, set name, section, members)`` for every name-based removal set."""
    headless = tt.HeadlessTemplateTransformer()
    for name, members in sorted(vars(headless).items()):
        if name.endswith("_resources") and isinstance(members, set):
            yield "HeadlessTemplateTransformer", name, "Resources", members
    for name, section in (
        ("parameters_to_remove", "Parameters"),
        ("outputs_to_remove", "Outputs"),
        ("conditions_to_remove", "Conditions"),
        ("rules_to_remove", "Rules"),
        ("parameter_groups_to_remove", "ParameterGroups"),
    ):
        yield "HeadlessTemplateTransformer", name, section, getattr(headless, name)
    gov = tt.GovCloudTemplateTransformer
    for name, section in (
        ("CLOUDFRONT_RESOURCES", "Resources"),
        ("CLOUDFRONT_PARAMETERS", "Parameters"),
        ("CLOUDFRONT_CONDITIONS", "Conditions"),
        ("LWA_PARAMETERS", "Parameters"),
    ):
        yield "GovCloudTemplateTransformer", name, section, getattr(gov, name)


def test_the_removal_sets_cover_every_name_based_set():
    """A new removal set must be added to :func:`_removal_sets`, or the check
    below never reads it."""
    headless = tt.HeadlessTemplateTransformer()
    read = {(owner, name) for owner, name, _, _ in _removal_sets()}
    for name, members in vars(headless).items():
        if isinstance(members, set) and members:
            assert ("HeadlessTemplateTransformer", name) in read, name
    assert headless.all_resources_to_remove == set().union(
        *(
            m
            for o, n, s, m in _removal_sets()
            if o.startswith("Headless") and s == "Resources"
        )
    )


def test_every_removal_name_is_one_the_main_template_declares():
    template = _source_template()
    declared = {
        "Resources": set(template.get("Resources") or {}),
        "Parameters": set(template.get("Parameters") or {}),
        "Outputs": set(template.get("Outputs") or {}),
        "Conditions": set(template.get("Conditions") or {}),
        "Rules": set(template.get("Rules") or {}),
        "ParameterGroups": _parameter_group_labels(template),
    }
    stale = {
        f"{owner}.{name}": sorted(set(members) - declared[section])
        for owner, name, section, members in _removal_sets()
        if set(members) - declared[section]
    }
    assert stale == {}, (
        "These removal names match nothing in template.yaml; delete them, or "
        f"name the resource as the template now declares it: {stale}"
    )
