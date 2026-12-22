"""``publish --terraform`` and the translator wrapper (``idp_feature_sdk.terraform``).

The publish is driven end to end against moto S3, with SAM packaging and the
translator replaced: what is tested is the order (an untranslatable template is
refused before anything is built or uploaded), what is translated (the baked
template that is published, after an offline translation of the source one), and
where the module lands.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import boto3
import pytest

from idp_feature_sdk import FeaturePublisher
from idp_feature_sdk import terraform as ext_tf

_BASE = "extensions/demo-feature"


def _keys(bucket: str) -> set[str]:
    s3 = boto3.client("s3", region_name="us-east-1")
    return {o["Key"] for o in s3.list_objects_v2(Bucket=bucket).get("Contents", [])}


@pytest.fixture
def translations(monkeypatch, tmp_path):
    """Replace the translator: record each call and write a module manifest."""
    calls: list[dict] = []
    monkeypatch.setattr(ext_tf, "find_checkout", lambda project, named=None: tmp_path)

    def translate(checkout, template, out, *, offline=False, log=None):
        calls.append(
            {
                "template": Path(template),
                "offline": offline,
                "text": Path(template).read_text(),
            }
        )
        out.mkdir(parents=True, exist_ok=True)
        (out / "idp-terraform.json").write_text(json.dumps({"extension": True}))
        if log:
            log("warning: a translator warning")
        return out

    monkeypatch.setattr(ext_tf, "translate", translate)
    monkeypatch.setattr(
        FeaturePublisher, "_sam_build_and_package", lambda self, **_: None
    )
    return calls


def test_publish_with_terraform_uploads_the_module_beside_the_template(
    demo_feature_project: Path, feature_bucket: str, translations
) -> None:
    result = FeaturePublisher(demo_feature_project).publish(
        feature_bucket=feature_bucket, region="us-east-1", terraform=True
    )
    keys = _keys(feature_bucket)
    zip_key = f"{_BASE}/1.2.3/terraform/demo-feature-terraform-1.2.3.zip"
    assert zip_key in keys and f"{zip_key}.sha256" in keys
    assert f"{_BASE}/terraform/latest.json" in keys
    assert result.terraform["zipKey"] == zip_key
    assert result.terraform["moduleUrl"].endswith(zip_key)
    # First the source template offline, then the baked one that is published.
    assert [c["offline"] for c in translations] == [True, False]
    assert translations[0]["template"].name == "template.yaml"
    assert "<FEATURE_VERSION_TOKEN>" not in translations[1]["text"]
    pointer = json.loads(
        boto3.client("s3", region_name="us-east-1")
        .get_object(Bucket=feature_bucket, Key=f"{_BASE}/terraform/latest.json")["Body"]
        .read()
    )
    assert (
        pointer["version"] == "1.2.3"
        and pointer["sha256"] == result.terraform["sha256"]
    )


def test_publish_without_terraform_writes_no_module(
    demo_feature_project: Path, feature_bucket: str, translations
) -> None:
    result = FeaturePublisher(demo_feature_project).publish(
        feature_bucket=feature_bucket, region="us-east-1"
    )
    assert result.terraform is None and translations == []
    assert not any("/terraform/" in k for k in _keys(feature_bucket))


def test_an_untranslatable_template_is_refused_before_anything_is_uploaded(
    demo_feature_project: Path, feature_bucket: str, monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(ext_tf, "find_checkout", lambda project, named=None: tmp_path)

    def refuse(*args, **kwargs):
        raise ext_tf.ExtensionTerraformError("Strays: AWS::Logs::MetricFilter")

    monkeypatch.setattr(ext_tf, "translate", refuse)
    built = []
    monkeypatch.setattr(FeaturePublisher, "build", lambda self, m=None: built.append(1))
    with pytest.raises(RuntimeError, match="AWS::Logs::MetricFilter"):
        FeaturePublisher(demo_feature_project).publish(
            feature_bucket=feature_bucket, region="us-east-1", terraform=True
        )
    assert built == [] and _keys(feature_bucket) == set()


def test_a_baked_template_the_translator_refuses_is_not_published(
    demo_feature_project: Path, feature_bucket: str, monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(ext_tf, "find_checkout", lambda project, named=None: tmp_path)
    monkeypatch.setattr(
        FeaturePublisher, "_sam_build_and_package", lambda self, **_: None
    )

    def second_refuses(checkout, template, out, *, offline=False, log=None):
        if not offline:
            raise ext_tf.ExtensionTerraformError("refused")
        out.mkdir(parents=True, exist_ok=True)
        return out

    monkeypatch.setattr(ext_tf, "translate", second_refuses)
    with pytest.raises(RuntimeError, match="refused"):
        FeaturePublisher(demo_feature_project).publish(
            feature_bucket=feature_bucket, region="us-east-1", terraform=True
        )
    assert f"{_BASE}/template.yaml" not in _keys(feature_bucket)


def test_no_checkout_is_refused_as_a_publish_error(
    demo_feature_project: Path, feature_bucket: str, monkeypatch
) -> None:
    def none(project, named=None):
        raise ext_tf.ExtensionTerraformError("no accelerator checkout")

    monkeypatch.setattr(ext_tf, "find_checkout", none)
    with pytest.raises(RuntimeError, match="no accelerator checkout"):
        FeaturePublisher(demo_feature_project).publish(
            feature_bucket=feature_bucket, region="us-east-1", terraform=True
        )


# ------------------------------------------------------------- the wrapper
def _checkout(root: Path) -> Path:
    cli = root / "terraform" / "translator" / "idp_tf" / "cli.py"
    cli.parent.mkdir(parents=True)
    cli.write_text("")
    return root


def test_the_checkout_is_named_or_found_above_the_project(tmp_path, monkeypatch):
    monkeypatch.delenv(ext_tf.PLATFORM_CHECKOUT_ENV, raising=False)
    root = _checkout(tmp_path / "checkout")
    project = root / "feature-platform" / "x"
    project.mkdir(parents=True)
    assert ext_tf.find_checkout(project) == root.resolve()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    assert ext_tf.find_checkout(elsewhere, str(root)) == root.resolve()
    monkeypatch.setenv(ext_tf.PLATFORM_CHECKOUT_ENV, str(root))
    assert ext_tf.find_checkout(elsewhere) == root.resolve()


def test_a_named_directory_without_a_translator_is_refused(tmp_path, monkeypatch):
    monkeypatch.delenv(ext_tf.PLATFORM_CHECKOUT_ENV, raising=False)
    with pytest.raises(ext_tf.ExtensionTerraformError, match="has no terraform"):
        ext_tf.find_checkout(tmp_path, str(tmp_path))
    with pytest.raises(ext_tf.ExtensionTerraformError, match="no accelerator checkout"):
        ext_tf.find_checkout(tmp_path)


def test_the_translator_runs_in_extension_mode(tmp_path, monkeypatch):
    seen = {}

    def run(cmd, env, **kwargs):
        seen["cmd"], seen["env"] = cmd, env
        out = Path(cmd[cmd.index("--out") + 1])
        out.mkdir(parents=True)
        (out / "idp-terraform.json").write_text("{}")
        return subprocess.CompletedProcess(cmd, 0, "warning: w\nwrote m\n", "")

    monkeypatch.setattr(ext_tf.subprocess, "run", run)
    logged: list[str] = []
    out = ext_tf.translate(
        tmp_path, tmp_path / "t.yaml", tmp_path / "m", offline=True, log=logged.append
    )
    assert out == tmp_path / "m"
    assert seen["cmd"][1:4] == ["-m", "idp_tf.cli", str(tmp_path / "t.yaml")]
    assert "--extension" in seen["cmd"] and "--offline" in seen["cmd"]
    assert seen["env"]["PYTHONPATH"].startswith(
        str(tmp_path / "terraform" / "translator")
    )
    assert logged == ["warning: w"]


def test_a_translator_failure_carries_its_message(tmp_path, monkeypatch):
    monkeypatch.setattr(
        ext_tf.subprocess,
        "run",
        lambda cmd, env, **kw: subprocess.CompletedProcess(
            cmd,
            1,
            "",
            "There are unpublished metrics.\ntranslation failed: Strays: no mapping",
        ),
    )
    with pytest.raises(ext_tf.ExtensionTerraformError) as exc:
        ext_tf.translate(tmp_path, tmp_path / "t.yaml", tmp_path / "m")
    assert "Strays: no mapping" in str(exc.value)
    assert "unpublished metrics" not in str(exc.value)


def test_a_translator_that_writes_no_manifest_is_a_failure(tmp_path, monkeypatch):
    def run(cmd, env, **kwargs):
        Path(cmd[cmd.index("--out") + 1]).mkdir(parents=True)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(ext_tf.subprocess, "run", run)
    (tmp_path / "m").mkdir()  # an earlier run's output is replaced
    with pytest.raises(ext_tf.ExtensionTerraformError, match="no idp-terraform.json"):
        ext_tf.translate(tmp_path, tmp_path / "t.yaml", tmp_path / "m")
