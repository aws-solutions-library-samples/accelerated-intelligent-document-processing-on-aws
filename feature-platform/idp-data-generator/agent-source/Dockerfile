# AgentCore Runtime container for the SEED document generator (extension build).
#
# Built at publish time by the dockerfile recipe from ./image.json: the build
# context is this directory (agent-source/), and the accelerator's
# lib/idp_common_pkg arrives as the named build context `idp_common_pkg`. Both are
# the files git tracks there, so nothing ignored reaches the image.
#
# AgentCore Runtime requires a linux/arm64 image serving the HTTP service
# contract on port 8080. A full Debian base is used (not the Lambda base)
# because WeasyPrint's native stack (Pango, HarfBuzz, fontconfig, fonts) and
# OpenCV install cleanly there. The image is built in two stages from the same
# base: a builder stage that has the compilers and installs every Python
# package, and the runtime stage that is published, which has no compiler,
# linker or make and copies only the installed packages. The build passes
# BASE_IMAGE pinned by digest from image.json (the ECR Public mirror of the
# Docker Official Image, to avoid Docker Hub rate limits). The RUN steps below
# execute arm64 code, so the publish needs an arm64 host or QEMU.
ARG BASE_IMAGE=public.ecr.aws/docker/library/python:3.12-slim-bookworm

# Builder stage: the compiler toolchain is here only, so that a wheel with no
# prebuilt arm64 build can still be compiled. Everything is installed into
# /usr/local, which the runtime stage copies whole; the toolchain is never in
# the published image.
FROM ${BASE_IMAGE} AS builder

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential \
        libffi-dev \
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
#
# svglib, which xhtml2pdf requires, is pinned because it is LGPL-3.0 and each
# release publishes the source of the exact version the image holds
# (third-party-sources.json); unpinned, a new svglib release changes the image
# under the pinned source and the publish refuses it. Move this pin together
# with its entry in third-party-sources.json.
RUN pip install "seed-data[augment]==0.0.7" "xhtml2pdf==0.2.28" \
        "strands-agents-tools==0.8.12" "strands-agents==1.71.0" "svglib==2.6.0"

# Extra runtime deps not in seed-data (AgentCore HTTP server + SigV4 helpers)
# plus idp_common[synthesis] for the synthesis adapter glue.
# idp_common_pkg is the named build context of the same name (lib/idp_common_pkg);
# requirements.txt references it as ./idp_common_pkg[synthesis], under /app.
COPY --from=idp_common_pkg . /app/idp_common_pkg
COPY requirements.txt /tmp/runtime-requirements.txt
RUN cd /app && pip install -r /tmp/runtime-requirements.txt

# Runtime stage: the same base, with only the OS libraries the installed packages
# load, and the builder's /usr/local (Python, every installed package and their
# console scripts). The list was taken from the built packages, not guessed:
# ldd of every ELF file under site-packages, and the libraries weasyprint opens
# with ffi.dlopen (weasyprint/text/ffi.py), which ldd cannot see. The versions
# named below are the ones the build resolved; it does not pin them, so
# re-derive the list from the built packages whenever the image is rebuilt
# for a release.
#   - weasyprint 70.0: libgobject-2.0 (libglib2.0-0), libpango-1.0, libharfbuzz,
#     libfontconfig and libpangoft2-1.0. It no longer uses cairo or GDK-Pixbuf,
#     and nothing else installed loads them.
#   - opencv-python (augraphy requires the non-headless wheel, and cv2 is
#     imported at module load): libGL (libgl1), libgthread-2.0 (libglib2.0-0),
#     libX11 and libXext.
#   - numba: libgomp1. numpy, scipy, Pillow, llvmlite and others: libstdc++6.
#   - fonts-dejavu-core and fonts-liberation are the fonts fontconfig finds for
#     WeasyPrint and xhtml2pdf rendering.
FROM ${BASE_IMAGE}

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1

RUN apt-get update && apt-get install -y --no-install-recommends \
        libglib2.0-0 \
        libpango-1.0-0 \
        libpangoft2-1.0-0 \
        libharfbuzz0b \
        libfontconfig1 \
        libgl1 \
        libx11-6 \
        libxext6 \
        libgomp1 \
        libstdc++6 \
        fonts-dejavu-core \
        fonts-liberation \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /usr/local /usr/local

# A missing OS library fails only when the package that loads it is imported, so
# import those packages and render a page with each PDF backend here, in the
# stage that is published: an incomplete list fails the publish rather than the
# first generation job. Fontconfig's per-user cache from the render is removed.
RUN cd /tmp && python -c "import io, cv2, augraphy, numba, weasyprint; \
import seed_data.stages.document, idp_common.synthesis.engine; \
from xhtml2pdf import pisa; \
assert weasyprint.HTML(string='<p>x</p>').write_pdf().startswith(b'%PDF-'); \
assert not pisa.CreatePDF('<p>x</p>', dest=io.BytesIO()).err" \
    && rm -rf /root/.cache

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

# The font augraphy's Scribbles draws text with, so it never downloads one.
# Scribbles looks for fonts/*.ttf under the working directory (/home/appuser) and
# otherwise fetches a font archive from Font Squirrel at run time; the synthesis
# adapter (idp_common.synthesis.engine._scribbles_without_downloads) also points
# every Scribbles the model asks for at this directory, IDP_SYNTHESIS_FONT_DIR,
# so a font URL the model supplies is never fetched. Indie Flower (SIL Open Font
# License 1.1) is fonts/IndieFlower-Regular.ttf and fonts/OFL.txt in this build
# context, copied unmodified from ofl/indieflower/ of github.com/google/fonts at
# commit 0b58fb370093f9a9f4ff785d94405710b79de67c; their SHA-256 values are pinned
# by scripts/tests/test_data_generator_image.py. The font stays root-owned and
# world-readable, like /app: Scribbles only reads it, and the runtime user cannot
# replace it.
COPY fonts/IndieFlower-Regular.ttf /home/appuser/fonts/IndieFlower-Regular.ttf
COPY fonts/OFL.txt /usr/share/doc/idp/indie-flower/OFL.txt
ENV IDP_SYNTHESIS_FONT_DIR=/home/appuser/fonts
USER appuser
WORKDIR /home/appuser

EXPOSE 8080

CMD ["python", "/app/handler.py"]
