# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The source code a publish ships with its release, for the third-party components
of its container images that no distribution package manager installed and whose
licence asks for their source.

The components, their exact versions, where each one's source comes from and its
SHA-256 are listed in the checked-in spec ``third-party-sources.json`` at the
repository root (``idp_sdk/_core/images/sources_spec.py``, which the image build reads too). The image build adds ``/usr/share/doc/idp/SOURCES.txt``
and the licence files the base image lacks to every image of a group
(``sources_spec.image_files``). A publish then

* reads every image it built for the components the spec's detectors name, and
  fails unless the spec lists each one at the version found for the image's group,
  and unless each image carries its licence files and ``SOURCES.txt``
  (:mod:`.detect`);
* downloads each listed source the images hold, checks it against the pinned
  SHA-256, and uploads it to ``<prefix>/<version>/sources/<package>-<version>.<ext>``
  with ``sources/SOURCES-MANIFEST.json`` (:mod:`.collect`), never replacing a file
  already there.

``python -m idp_sdk._core.sources check`` runs the offline checks, and ``pin``
records a new version.
"""

from ..images.sources_spec import (  # noqa: F401
    SPEC_FILE,
    SourcesError,
    load_spec,
    render_notice,
)
from . import release  # noqa: E402,F401
