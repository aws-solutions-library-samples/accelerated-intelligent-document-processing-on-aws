# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""An extension as a Terraform module: the translation behind ``--terraform``.

``publish --terraform`` translates the extension's template with the accelerator's
translator (``terraform/translator``, ``python -m idp_tf.cli --extension``): first
the source template, offline, so an extension the translator cannot express is
refused before anything is built or uploaded, then the baked, packaged template
that is published. The result is the template with ``HostValueSource`` fixed to
``ssm``: every host value an ``aws_ssm_parameter`` data source over
``/idp/<host>/<Name>``, the custom resources (the image bootstrap and
``RegisterFeature``) run through the custom-resource bridge as the host module's
do, and no label stack.

Uploading, deploying and destroying the module are the SDK's
(``IDPClient.terraform.publish_extension_module``, ``deploy_extension`` and
``destroy_extension``, in ``idp_sdk/_core/extension_terraform.py``).
"""

from __future__ import annotations

import os
import shutil
import subprocess  # nosec B404 - runs the translator with a fixed argv
import sys
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

#: The translator, relative to an accelerator checkout's root.
TRANSLATOR_DIR = Path("terraform") / "translator"
#: The environment variable naming the accelerator checkout (shared with the
#: image build's ``--platform-checkout``).
PLATFORM_CHECKOUT_ENV = "IDP_PLATFORM_CHECKOUT"
#: The module manifest the translator writes at the module's root.
MANIFEST_NAME = "idp-terraform.json"
#: The default directory, under the working directory, of each extension's root
#: configuration.
DEFAULT_DIRECTORY = "idp-feature-terraform"


class ExtensionTerraformError(RuntimeError):
    """The extension cannot be translated (the message says why)."""


# ----------------------------------------------------------------- translator
def find_checkout(project_dir: Path, platform_checkout: Optional[str] = None) -> Path:
    """The accelerator checkout whose translator publishes the module.

    ``platform_checkout`` (``--platform-checkout``), then ``IDP_PLATFORM_CHECKOUT``,
    then the nearest directory at or above ``project_dir`` that holds the
    translator. A named directory without one is refused rather than replaced
    by the search's answer.
    """
    named = platform_checkout or os.environ.get(PLATFORM_CHECKOUT_ENV)
    if named:
        root = Path(named).resolve()
        if not (root / TRANSLATOR_DIR / "idp_tf" / "cli.py").is_file():
            raise ExtensionTerraformError(
                f"{root} has no {TRANSLATOR_DIR}; name an accelerator checkout"
            )
        return root
    for candidate in [project_dir.resolve(), *project_dir.resolve().parents]:
        if (candidate / TRANSLATOR_DIR / "idp_tf" / "cli.py").is_file():
            return candidate
    raise ExtensionTerraformError(
        f"no accelerator checkout at or above {project_dir}, so there is no "
        f"translator to build the Terraform module with; name one with "
        f"--platform-checkout or {PLATFORM_CHECKOUT_ENV}"
    )


def translator_command(
    checkout: Path, template: Path, out: Path, offline: bool = False
) -> Tuple[List[str], Dict[str, str]]:
    translator = checkout / TRANSLATOR_DIR
    env = dict(os.environ)
    env["PYTHONPATH"] = os.pathsep.join(
        p for p in (str(translator), env.get("PYTHONPATH", "")) if p
    )
    cmd = [
        sys.executable,
        "-m",
        "idp_tf.cli",
        str(template),
        "--extension",
        "--out",
        str(out),
    ]
    if offline:
        cmd.append("--offline")
    return cmd, env


def translate(
    checkout: Path,
    template: Path,
    out: Path,
    *,
    offline: bool = False,
    log: Optional[Callable[[str], None]] = None,
) -> Path:
    """Translate ``template`` into the module directory ``out``.

    ``offline`` translates a source template (local code paths), which is how
    ``publish --terraform`` refuses an untranslatable extension before it builds
    or uploads anything; the module that is published is translated from the
    baked, packaged template. Any failure raises with the translator's own
    message, which names the resource and what it does not support.
    """
    if out.exists():
        shutil.rmtree(out)
    cmd, env = translator_command(checkout, template, out, offline)
    proc = subprocess.run(  # nosec B603 - fixed argv, no shell
        cmd, env=env, capture_output=True, text=True, check=False
    )
    if log:
        for line in (proc.stdout or "").splitlines():
            if line.startswith("warning: "):
                log(line)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        lines = [
            line for line in detail.splitlines() if "unpublished metrics" not in line
        ]
        raise ExtensionTerraformError(
            "this extension cannot be published as a Terraform module: "
            + "\n".join(lines[-20:])
        )
    if not (out / MANIFEST_NAME).is_file():
        raise ExtensionTerraformError(f"the translator wrote no {MANIFEST_NAME}")
    return out
