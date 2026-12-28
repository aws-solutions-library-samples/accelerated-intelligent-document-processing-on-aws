# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The translation leaves out the upgrade neutraliser, which exists for CloudFormation.

The neutraliser stops the Deletes a CloudFormation update sends a renamed custom
resource's old handler; Terraform sends none, and its ``removed`` blocks forget such a
resource instead. So the three resources are not in the module.
"""

from __future__ import annotations

from pathlib import Path

from idp_tf.expand import CLOUDFORMATION_UPDATE_RESOURCES, load_template

REPO = Path(__file__).resolve().parents[3]


def test_the_root_template_declares_them():
    """Non-vacuity: the list names what template.yaml declares."""
    text = (REPO / "template.yaml").read_text(encoding="utf-8")
    for logical_id in CLOUDFORMATION_UPDATE_RESOURCES:
        assert f"\n  {logical_id}:\n" in text, logical_id


def test_the_loaded_template_has_none_of_them():
    resources = load_template(REPO / "template.yaml")["Resources"]
    assert not set(CLOUDFORMATION_UPDATE_RESOURCES) & set(resources)
    assert "ImageBootstrap" in resources


def test_a_template_without_them_loads_unchanged(tmp_path):
    path = tmp_path / "t.yaml"
    path.write_text("Resources:\n  Q:\n    Type: AWS::SQS::Queue\n", encoding="utf-8")
    assert load_template(path) == {"Resources": {"Q": {"Type": "AWS::SQS::Queue"}}}
