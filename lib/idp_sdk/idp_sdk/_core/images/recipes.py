# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The image recipes: generated, ``COPY``-only Dockerfiles.

No recipe has a ``RUN`` instruction, so building one for ``linux/arm64`` on an
x86_64 host executes nothing and needs no emulation: BuildKit only stacks layers.
Each layer comes from its own named build context (``--build-context``), so the
build never assembles a combined context directory:

``base``
    The pinned AWS Lambda base image (``BASE_IMAGE``).
``fp-<n>``
    One first-party package each (``idp_common`` today), installed ``--no-deps``,
    so the layer is byte-identical in every image that uses the package.
``deps``
    The image's third-party dependencies, from its lock.
``code``
    The function's own files.

Recipes, named by ``Metadata.IdpImage.recipe`` in the templates:

``python``
    The default. ``CMD`` is the functions' shared ``ImageConfig.Command`` when they
    agree on one, else ``index.handler``; a template's ``ImageConfig`` overrides it
    per function either way. ``GIT_PYTHON_REFRESH=quiet`` keeps a direct
    ``import git`` from raising in an image without a ``git`` binary (MLflow logs
    runs without it either way).
``python-lwa``
    Python plus the Lambda Web Adapter extension, copied from the adapter image's
    arm64 variant to ``/opt/extensions/``. The adapter owns the Runtime API, so the
    image's ``ENTRYPOINT`` is the function's ``run.sh``, which only starts the web
    server on port 8080; ``AWS_LWA_INVOKE_MODE=response_stream`` streams responses.
``python-terraform``
    Not a Lambda function: the image of the ECS Fargate task that runs Terraform
    for an extension on a Terraform host. Python's layers on the same Lambda
    Python base (for its interpreter and the AWS SDK), plus a ``terraform`` named
    context copied to ``/opt/idp-terraform/`` (``terraform_tools.py``: the pinned
    Terraform binary, a packed provider mirror and a ``terraformrc`` that installs
    providers from that mirror only). ``ENTRYPOINT`` is ``/var/task/runner.py``
    under the base's interpreter, with an empty ``CMD``, so the base image's Lambda
    entrypoint and handler are never used.
``java``
    The Lambda java21 base plus the module's shaded jar in ``/var/task/lib/``; the
    functions must agree on ``ImageConfig.Command`` (the handler), which becomes
    ``CMD``.
``dockerfile``
    Not generated here: a Dockerfile of the image's own, with ``RUN`` steps, named
    by an ``image.json`` in the source directory (``dockerfile_build.py``). It is
    the one recipe that executes arm64 code at build time, so it needs an arm64
    host or QEMU. Used by the two feature images that install system packages or
    convert a model (the decision-model decider and the Test Set Generator's
    AgentCore Runtime container).
"""

from __future__ import annotations

import json
from dataclasses import dataclass

#: Bumped when a recipe's generated Dockerfile changes, so every cache key moves.
RECIPE_VERSION = 1

RECIPES = ("python", "python-lwa", "python-terraform", "java", "dockerfile")
PYTHON_RECIPES = ("python", "python-lwa", "python-terraform")
#: Recipes whose image is described by a Dockerfile of its own, not generated here.
DOCKERFILE_RECIPES = ("dockerfile",)
DEFAULT_PYTHON_COMMAND = ("index.handler",)
LWA_ENTRYPOINT = "/var/task/run.sh"
#: The python-terraform recipe: its named context, where the image holds it, the
#: program the task runs, and the environment that points Terraform at the bundle.
TERRAFORM_CONTEXT = "terraform"
TERRAFORM_ROOT = "/opt/idp-terraform"
TERRAFORM_RUNNER = "runner.py"
TERRAFORM_ENTRYPOINT = ("/var/lang/bin/python3", f"/var/task/{TERRAFORM_RUNNER}")
TERRAFORM_ENVIRONMENT = (
    ("TF_CLI_CONFIG_FILE", f"{TERRAFORM_ROOT}/terraformrc"),
    ("IDP_TERRAFORM_BIN", f"{TERRAFORM_ROOT}/bin/terraform"),
    ("TF_IN_AUTOMATION", "1"),
    ("CHECKPOINT_DISABLE", "1"),
)


class RecipeError(ValueError):
    """A recipe cannot be built from what the templates say."""


@dataclass(frozen=True)
class Layers:
    """Which named contexts an image copies, in layer order."""

    first_party: int  # number of fp-<n> contexts
    deps: bool
    code: bool
    #: ``Metadata.IdpImage.addFiles``: one more context, ``added``, copied to ``/``
    #: last. Absent, the Dockerfile is what it was, so no other image moves.
    added: bool = False


def _cmd(values: tuple[str, ...]) -> str:
    return json.dumps(list(values))


def dockerfile(
    recipe: str,
    layers: Layers,
    command: tuple[str, ...] | None,
    labels: dict[str, str] | None = None,
) -> str:
    """The Dockerfile text for one image. Deterministic: it is part of the cache key."""
    if recipe not in RECIPES:
        raise RecipeError(f"unknown recipe {recipe!r}; known: {', '.join(RECIPES)}")
    if recipe in DOCKERFILE_RECIPES:
        raise RecipeError(
            f"the {recipe} recipe builds the image's own Dockerfile; none is generated"
        )
    lines = ["ARG BASE_IMAGE"]
    if recipe == "python-lwa":
        lines += ["ARG LAMBDA_ADAPTER_IMAGE", "FROM ${LAMBDA_ADAPTER_IMAGE} AS adapter"]
    lines.append("FROM ${BASE_IMAGE}")
    if labels:
        lines.append(
            "LABEL "
            + " ".join(f"{k}={json.dumps(v)}" for k, v in sorted(labels.items()))
        )
    if recipe == "python-lwa":
        lines.append(
            "COPY --from=adapter /lambda-adapter /opt/extensions/lambda-adapter"
        )
    for index in range(layers.first_party):
        lines.append(f"COPY --from=fp-{index} . /var/task/")
    if layers.deps:
        lines.append("COPY --from=deps . /var/task/")
    if layers.code:
        lines.append("COPY --from=code . /var/task/")
    if layers.added:
        lines.append("COPY --from=added . /")
    if recipe == "python-terraform":
        lines.append(f"COPY --from={TERRAFORM_CONTEXT} . {TERRAFORM_ROOT}/")
    if recipe in PYTHON_RECIPES:
        lines.append("ENV PYTHONDONTWRITEBYTECODE=1 GIT_PYTHON_REFRESH=quiet")
    if recipe == "python-terraform":
        lines.append(
            "ENV "
            + " ".join(f"{name}={value}" for name, value in TERRAFORM_ENVIRONMENT)
        )
        lines.append(f"ENTRYPOINT {_cmd(TERRAFORM_ENTRYPOINT)}")
        lines.append("CMD []")
    elif recipe == "python-lwa":
        lines.append("ENV AWS_LWA_INVOKE_MODE=response_stream PORT=8080")
        lines.append(f'ENTRYPOINT ["{LWA_ENTRYPOINT}"]')
    elif recipe == "java":
        if not command:
            raise RecipeError(
                "a java image needs its functions to agree on ImageConfig.Command "
                "(the handler class and method)"
            )
        lines.append(f"CMD {_cmd(command)}")
    else:
        lines.append(f"CMD {_cmd(command or DEFAULT_PYTHON_COMMAND)}")
    return "\n".join(lines) + "\n"
