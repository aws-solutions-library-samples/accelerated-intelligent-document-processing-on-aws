# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The image build's inventory adapter and its command line (``python -m``)."""

import json
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest
from test_images_engine import LOCK, source, tools  # noqa: F401 - fixtures

from idp_sdk._core.images import BuildError, specs_from_inventory
from idp_sdk._core.images import __main__ as cli

REPO_ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture
def checkout(tmp_path):
    """A checkout holding the real inventory script and a template with two images."""
    root = tmp_path / "checkout"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(REPO_ROOT / "scripts" / "image_inventory.py", root / "scripts")
    core = root / "lib" / "idp_sdk" / "idp_sdk" / "_core"
    core.mkdir(parents=True)
    shutil.copy(
        REPO_ROOT / "lib" / "idp_sdk" / "idp_sdk" / "_core" / "cfn_yaml.py", core
    )
    for name in ("a", "b"):
        (root / "src" / name).mkdir(parents=True)
    (root / "template.yaml").write_text(
        textwrap.dedent(
            """\
            Resources:
              FnA:
                Type: AWS::Serverless::Function
                Metadata:
                  IdpImage: {source: src/a, recipe: python}
                Properties:
                  PackageType: Image
                  ImageUri: !Sub "${ImageRepositoryUri}@<IMAGE_DIGEST:fn-a>"
                  ImageConfig:
                    Command: ["other.handler"]
              FnA2:
                Type: AWS::Serverless::Function
                Metadata:
                  IdpImage: {source: src/a, recipe: python}
                Properties:
                  PackageType: Image
                  ImageUri: !Sub "${ImageRepositoryUri}@<IMAGE_DIGEST:fn-a>"
                  ImageConfig:
                    Command: ["other.handler"]
              FnB:
                Type: AWS::Serverless::Function
                Metadata:
                  IdpImage: {source: src/b, recipe: python}
                Properties:
                  PackageType: Image
                  ImageUri: !Sub "${ImageRepositoryUri}@<IMAGE_DIGEST:fn-b>"
                  ImageConfig:
                    Command: ["one.handler"]
              FnB2:
                Type: AWS::Serverless::Function
                Metadata:
                  IdpImage: {source: src/b, recipe: python}
                Properties:
                  PackageType: Image
                  ImageUri: !Sub "${ImageRepositoryUri}@<IMAGE_DIGEST:fn-b>"
                  ImageConfig:
                    Command: ["two.handler"]
              Zip:
                Type: AWS::Serverless::Function
                Properties:
                  CodeUri: src/a
            """
        )
    )
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    return root


def test_a_source_archive_without_git_reads_the_same_templates(checkout):
    with_git = specs_from_inventory(checkout)
    shutil.rmtree(checkout / ".git")
    assert specs_from_inventory(checkout) == with_git


def test_a_tree_an_enclosing_repository_ignores_reads_its_feature_templates(tmp_path):
    outer = tmp_path / "outer"
    outer.mkdir()
    subprocess.run(["git", "init", "-q", str(outer)], check=True)
    (outer / ".gitignore").write_text("export/\n")
    tree = outer / "export"
    shutil.copytree(
        REPO_ROOT / "scripts", tree / "scripts", ignore=shutil.ignore_patterns("tests")
    )
    core = tree / "lib" / "idp_sdk" / "idp_sdk" / "_core"
    core.mkdir(parents=True)
    shutil.copy(
        REPO_ROOT / "lib" / "idp_sdk" / "idp_sdk" / "_core" / "cfn_yaml.py", core
    )
    (tree / "template.yaml").write_text("Resources: {}\n")
    feature = tree / "feature-platform" / "thing"
    (feature / "src").mkdir(parents=True)
    (feature / "template.yaml").write_text(
        "Resources:\n  ImageRepository:\n    Type: AWS::ECR::Repository\n"
        "  Fn:\n    Type: AWS::Serverless::Function\n    Metadata:\n"
        "      IdpImage: {source: feature-platform/thing/src, recipe: python}\n"
        "    Properties:\n      PackageType: Image\n"
        '      ImageUri: !Sub "${ImageRepository.RepositoryUri}@<IMAGE_DIGEST:fn>"\n'
    )
    assert [s.key for s in specs_from_inventory(tree)] == ["thing/fn"]


def test_specs_come_from_the_digest_form_images_of_the_checkout(checkout):
    specs = {s.key: s for s in specs_from_inventory(checkout)}

    assert set(specs) == {"fn-a", "fn-b"}
    assert specs["fn-a"].source == "src/a" and specs["fn-a"].recipe == "python"
    assert specs["fn-a"].users == ("template.yaml#FnA", "template.yaml#FnA2")
    assert specs["fn-a"].stacks == ("template.yaml",)
    # Users that agree on a command give it to the image; users that differ give none.
    assert specs["fn-a"].command == ("other.handler",)
    assert specs["fn-b"].command is None


def test_a_checkout_without_the_inventory_is_refused(tmp_path):
    with pytest.raises(BuildError, match="image_inventory.py does not exist"):
        specs_from_inventory(tmp_path)


def test_an_unreadable_template_is_refused_naming_the_inventory(checkout):
    text = (
        (checkout / "template.yaml")
        .read_text()
        .replace("source: src/b", "source: src/none")
    )
    (checkout / "template.yaml").write_text(text)
    with pytest.raises(BuildError, match="image inventory: .*does not exist"):
        specs_from_inventory(checkout)


def test_the_feature_scope_prefixes_the_key():
    from idp_sdk._core.images.inventory import image_key

    assert image_key("root", "k") == "k"
    assert image_key("feature-platform/thing/template.yaml", "k") == "thing/k"


def test_build_with_a_plan_and_check_bytecode(tools, source, tmp_path, capsys):  # noqa: F811
    plan = tmp_path / "plan.json"
    plan.write_text(
        json.dumps(
            {"images": [{"key": "fn-b", "recipe": "python", "source": "functions/b"}]}
        )
    )
    store = tmp_path / "oci"
    code = cli.main(
        [
            "build",
            "--source-dir",
            str(source),
            "--store",
            str(store),
            "--work",
            str(tmp_path / "work"),
            "--plan",
            str(plan),
            "--jobs",
            "2",
            "--python-index-url",
            "https://pypi.example.com/simple",
        ]
    )
    assert code == 0
    assert "1 images (1 built, 0 cached)" in capsys.readouterr().out
    assert json.loads((store / "images.json").read_text())["images"][0]["key"] == "fn-b"

    code = cli.main(["check-bytecode", "--store", str(store)])
    output = capsys.readouterr().out
    assert "Python images carry unchecked-hash bytecode" in output
    # The stand-in compiler is this interpreter, so the 3.12 magic decides the verdict.
    import sys

    assert code == (0 if sys.version_info[:2] == (3, 12) else 1)


def test_a_failed_build_exits_one_with_the_reason(tools, source, tmp_path, capsys):  # noqa: F811
    plan = tmp_path / "plan.json"
    plan.write_text(
        json.dumps(
            {"images": [{"key": "x", "recipe": "rust", "source": "functions/b"}]}
        )
    )
    code = cli.main(
        [
            "build",
            "--source-dir",
            str(source),
            "--store",
            str(tmp_path / "oci"),
            "--work",
            str(tmp_path / "work"),
            "--plan",
            str(plan),
        ]
    )
    assert code == 1
    assert "unknown recipe" in capsys.readouterr().err


def test_check_bytecode_on_a_layout_with_no_python_image_fails(tmp_path, capsys):
    (tmp_path / "images.json").write_text(
        json.dumps({"schemaVersion": 1, "images": []})
    )
    assert cli.main(["check-bytecode", "--store", str(tmp_path)]) == 1


def test_the_lock_fixture_is_the_committed_lock():
    assert LOCK.is_file()
