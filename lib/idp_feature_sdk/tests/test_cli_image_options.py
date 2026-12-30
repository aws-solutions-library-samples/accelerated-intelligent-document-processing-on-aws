"""The image build's flags on `idp-feature-cli publish`, `deploy`, `publish-pack` and `deploy-pack`.

They are `idp-cli publish`'s flags (`--remote-arm64-builder` and the mirror flags),
declared again in `cli.py` so that the commands which build no image load without
`idp_sdk`. `scripts/tests/test_feature_cli_image_flags.py` holds the two lists
equal; these tests check the flags reach the publisher as the `image_request` it
takes.
"""

from __future__ import annotations

from pathlib import Path

import boto3
import pytest
from click.testing import CliRunner
from moto import mock_aws

from idp_feature_sdk import cli as cli_mod
from idp_feature_sdk.cli import main

pytestmark = pytest.mark.unit

_FLAGS = [
    "--remote-arm64-builder",
    "never",
    "--npm-registry",
    "https://npm.example.com/",
    "--registry-mirror",
    "public.ecr.aws=mirror.example.com/ecr",
    "--registry-mirror",
    "docker.io=mirror.example.com/hub",
    "--python-extra-index-url",
    "https://pypi.example.com/simple",
    "--platform-checkout",
    "/checkouts/idp",
    "--extension-root",
    "/repos/ext",
]
_EXPECTED = {
    "mirror_flags": {
        "npm_registry": "https://npm.example.com/",
        "registry_mirrors": [
            "public.ecr.aws=mirror.example.com/ecr",
            "docker.io=mirror.example.com/hub",
        ],
        "python_extra_index_url": ["https://pypi.example.com/simple"],
    },
    "remote_arm64_builder": "never",
    "third_party_sources": True,
    "platform_checkout": "/checkouts/idp",
    "extension_root": "/repos/ext",
}


class _Stop(RuntimeError):
    pass


def _capture(monkeypatch, target, attribute="publish"):
    captured = []

    def fake(self, **kwargs):
        captured.append(kwargs.get("image_request"))
        raise _Stop("stop")

    monkeypatch.setattr(target, attribute, fake)
    return captured


@pytest.fixture
def aws_env(monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")


def test_publish_passes_the_flags_on(demo_feature_project: Path, monkeypatch):
    captured = _capture(monkeypatch, cli_mod.FeaturePublisher)
    result = CliRunner().invoke(
        main,
        [
            "publish",
            str(demo_feature_project),
            "--bucket-basename",
            "b",
            "--region",
            "us-east-1",
            *_FLAGS,
        ],
    )
    assert result.exit_code == 1  # the stub stops the publish
    assert captured == [_EXPECTED]


def test_deploy_from_code_passes_the_flags_on(
    demo_feature_project: Path, monkeypatch, aws_env
):
    captured = _capture(monkeypatch, cli_mod.FeaturePublisher)
    with mock_aws():
        boto3.client("cloudformation", region_name="us-east-1").create_stack(
            StackName="idp-main",
            TemplateBody='{"Resources":{"T":{"Type":"AWS::SNS::Topic"}}}',
        )
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="b-us-east-1")
        result = CliRunner().invoke(
            main,
            [
                "deploy",
                "--from-code",
                str(demo_feature_project),
                "--host-stack-name",
                "idp-main",
                "--region",
                "us-east-1",
                "--bucket-basename",
                "b",
                *_FLAGS,
            ],
        )
    assert result.exit_code == 1, result.output
    assert captured == [_EXPECTED]


def test_publish_pack_passes_the_flags_on(demo_feature_project: Path, monkeypatch):
    from idp_feature_sdk.pack import PackPublisher

    captured = _capture(monkeypatch, PackPublisher)
    result = CliRunner().invoke(
        main,
        [
            "publish-pack",
            str(demo_feature_project),
            "--bucket-basename",
            "b",
            "--host-template-url",
            "https://example.com/host.yaml",
            "--region",
            "us-east-1",
            *_FLAGS,
        ],
    )
    assert isinstance(result.exception, _Stop) or result.exit_code != 0
    assert captured == [_EXPECTED]


def test_the_pack_publisher_hands_the_flags_to_the_feature_publisher(
    demo_feature_project: Path, monkeypatch
):
    from test_pack import _make_pack

    from idp_feature_sdk.pack import PackPublisher

    _make_pack(demo_feature_project)
    captured = _capture(monkeypatch, cli_mod.FeaturePublisher)
    with pytest.raises(_Stop):
        PackPublisher(demo_feature_project).publish(
            artifacts_bucket="b",
            artifacts_prefix="",
            host_template_url="https://example.com/host.yaml",
            region="us-east-1",
            image_request=_EXPECTED,
        )
    assert captured == [_EXPECTED]


def test_no_flag_means_every_setting_defaults_from_the_environment(
    demo_feature_project: Path, monkeypatch
):
    captured = _capture(monkeypatch, cli_mod.FeaturePublisher)
    CliRunner().invoke(
        main,
        ["publish", str(demo_feature_project), "--bucket-basename", "b"],
    )
    assert captured == [
        {
            "mirror_flags": {},
            "remote_arm64_builder": None,
            "third_party_sources": True,
            "platform_checkout": None,
            "extension_root": None,
        }
    ]


def test_an_unknown_remote_builder_mode_is_refused(demo_feature_project: Path):
    result = CliRunner().invoke(
        main,
        [
            "publish",
            str(demo_feature_project),
            "--remote-arm64-builder",
            "sometimes",
        ],
    )
    assert result.exit_code == 2
    assert "sometimes" in result.output
