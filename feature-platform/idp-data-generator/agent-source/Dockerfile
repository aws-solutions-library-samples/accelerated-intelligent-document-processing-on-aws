# AgentCore Runtime container for the SEED document generator (extension build).
#
# Built at publish time by the dockerfile recipe from ./image.json: the build
# context is this directory (agent-source/), and the accelerator's
# lib/idp_common_pkg arrives as the named build context `idp_common_pkg`. Both are
# the files git tracks there, so nothing ignored reaches the image.
#
# AgentCore Runtime requires a linux/arm64 image serving the HTTP service
# contract on port 8080. A full Debian base is used (not the Lambda base)
# because WeasyPrint's native stack (Pango, cairo, GDK-Pixbuf, HarfBuzz,
# fontconfig, fonts) and OpenCV install cleanly there. The build passes
# BASE_IMAGE pinned by digest from image.json (the ECR Public mirror of the
# Docker Official Image, to avoid Docker Hub rate limits). The RUN steps below
# execute arm64 code, so the publish needs an arm64 host or QEMU.
ARG BASE_IMAGE=public.ecr.aws/docker/library/python:3.12-slim-bookworm
FROM ${BASE_IMAGE}

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

# WeasyPrint runtime libs + fonts; build-essential/libffi-dev for any wheels
# without prebuilt arm64 artifacts; libgl1/libglib2.0-0 for OpenCV (augraphy
# pulls in non-headless opencv-python, which imports cv2 at module load).
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        libpango-1.0-0 \
        libpangocairo-1.0-0 \
        libpangoft2-1.0-0 \
        libcairo2 \
        libgdk-pixbuf-2.0-0 \
        libffi-dev \
        libharfbuzz0b \
        libfribidi0 \
        libfontconfig1 \
        libgl1 \
        libglib2.0-0 \
        fonts-dejavu-core \
        fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

# SEED is now the published `seed-data` PyPI package (module `seed_data`) — no
# longer vendored as local source. Installing it pulls the generator plus its
# bundled schema library/packages and dependencies (strands, weasyprint,
# reportlab, xhtml2pdf, etc.). From 0.0.7 the image-augmentation libraries
# (augraphy, opencv) are only in SEED's `augment` extra, which the extension's
# optional scan/fax effects need, so the extra is named here.
#
# seed-data is pinned to one release, because the tools SEED gives its models
# can change between releases and README.md records the tool inventory for this
# version ("What the generator's model can do"). Re-read that inventory against
# the new release's source when moving the pin. xhtml2pdf is pinned because the
# synthesis adapter renders through its ResourceAccessPolicy, which 0.2.17 (the
# lowest version SEED accepts) does not have; without it the adapter falls back
# to SEED's renderer.
#
# strands-agents-tools is pinned because SEED's document generator imports its
# file_write, editor and shell tools at module load, and strands-agents-tools
# 0.9.0 made all three raise ImportError, so with it no job generates anything.
# 0.8.12 is the last release that still has them (they log a deprecation warning
# when called). strands-agents is pinned with it, to the release this pair was
# checked with in a built image, so a later strands-agents cannot change how these
# deprecated module tools load. Move the strands-agents-tools pin only together
# with seed-data, to a SEED release that no longer imports those tools; the
# strands-agents pin can move on its own once a built image shows the three
# tools still import and run.
RUN pip install "seed-data[augment]==0.0.7" "xhtml2pdf==0.2.28" \
        "strands-agents-tools==0.8.12" "strands-agents==1.71.0"

# Extra runtime deps not in seed-data (AgentCore HTTP server + SigV4 helpers)
# plus idp_common[synthesis] for the synthesis adapter glue.
# idp_common_pkg is the named build context of the same name (lib/idp_common_pkg);
# requirements.txt references it as ./idp_common_pkg[synthesis], under /app.
COPY --from=idp_common_pkg . /app/idp_common_pkg
COPY requirements.txt /tmp/runtime-requirements.txt
RUN cd /app && pip install -r /tmp/runtime-requirements.txt

# AgentCore runtime entrypoint (the /invocations + /ping HTTP server).
COPY runtime/*.py /app/

# /app stays owned by root, so the runtime user can read the code it runs but
# not write to it. The process starts in the user's home directory instead,
# because augraphy (scan/fax effects) creates an `augraphy_cache` directory in
# the current working directory on every call; job output goes under
# tempfile.mkdtemp(). PYTHONSAFEPATH keeps the script's directory off sys.path;
# handler.py imports no sibling module, so nothing needs it there.
ENV PYTHONSAFEPATH=1
RUN useradd --create-home --uid 10001 appuser
USER appuser
WORKDIR /home/appuser

EXPOSE 8080

CMD ["python", "/app/handler.py"]
