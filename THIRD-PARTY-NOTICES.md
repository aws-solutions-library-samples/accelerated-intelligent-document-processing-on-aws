# Third-party notices

The source code in this repository is the project's own and is licensed under the
MIT No Attribution licence ([LICENSE](LICENSE)). [NOTICE](NOTICE) is a usage
disclaimer, not a list of third-party software.

A published release also redistributes third-party software: every container image
the stack's Lambda functions and extensions run (operating system packages,
language runtimes, Python and Java libraries, and a few binaries), and the compiled
web UI bundle (npm packages). The attribution for that software is generated from
the built artifacts themselves, by the web UI build and by the publisher, so it is
not kept in this repository and this file does not list any package. A list
maintained by hand would drift from what a release actually contains.

## Where each release's attribution is

Each file is `THIRD-PARTY-LICENSES.txt`, in the attribution format Live Meeting
Assistant uses: a header line naming what the file covers, then one entry per
component, separated by a line of 16 dashes (`----------------`). Each entry is
`** <name>; version <version> -- <address>`, then each copyright statement of the
component's licence and notice files (or `No copyright statement was found for this
project.`), then `License: <licence>`, any note (the licence the project uses for a
component that offers a choice, for example), and then the full text of each of the
component's licence and notice files.

| Where | What it covers |
|---|---|
| `/usr/share/doc/idp/THIRD-PARTY-LICENSES.txt` in every published container image | The third-party software in that image. Its header is `The GenAI IDP Accelerator container image <key> includes the following third-party software/licensing:`. |
| `THIRD-PARTY-LICENSES.txt` beside `index.html` in the web UI bundle, which a deployed web UI serves | Every npm package compiled into the bundle, from the bundle's own module graph. Its header is `The GenAI IDP Accelerator web UI includes the following third-party software/licensing:`. |
| `<prefix>/<version>/THIRD-PARTY-LICENSES.txt` beside the release's images | Every image and the web UI together, with `third-party-inventory.json`, the same inventory in machine-readable form, including each operating system package. |
| `<extension base>/<version>/THIRD-PARTY-LICENSES.txt` beside an extension's `ui-bundle.js` | The npm packages compiled into the extension's UI bundle. Its header is `The <extension> extension web UI includes the following third-party software/licensing:`. Each of the extension's images carries its own file, as above. |

The project's public releases from 0.7.0 on carry the release files. Their prefix is
`artifacts/genai-idp`, in the buckets the CHANGELOG's `## Templates` list names for
each release. A release from 0.7.1 on gets its files when it is published; the 0.7.0
release's files were added after its release by `idp-cli backfill-compliance`. For
example, once 0.7.1 is published its release file in us-east-1 is
`https://s3.us-east-1.amazonaws.com/aws-ml-blog-us-east-1/artifacts/genai-idp/0.7.1/THIRD-PARTY-LICENSES.txt`.

Operating system packages are described by distribution. When an image's packages
are all unmodified distribution packages, the entry for that distribution (Amazon
Linux or Debian) says so and names the distribution's source package for each
installed version, instead of listing each package; the JSON inventory still lists
every package. The conditions are checked for every image each time: each package
carries a vendor signature (Amazon Linux) or comes from an apt configuration that
accepts only the Debian archive (Debian), no file differs from its package or has been removed, each
package's licence and copyright files are in the image, and the package manager is
in the image. As the package managers' own verification does, the check leaves out configuration files (and, for rpm, ghost files and files whose verify flags omit the digest); it does not compare files under `/var/task`, `/var/lang`, `/var/runtime`, `/opt`, `/usr/local` and `/tmp`, which hold the image's own code and language runtimes, nor, for Debian, files under the documentation, manual, info, locale, groff, lintian and linda directories of `/usr/share` that a slim Debian image tells dpkg not to unpack. Every digest algorithm rpm records is compared; an image whose database uses one the check cannot compare, or none of whose files could be compared, fails. Each image's entry says how many files were compared. An image that fails has its packages listed one by one.

A release publishes the complete source of every third-party component that no
distribution's package manager installed and that is either a language runtime or
under a licence naming a copyleft family (GPL, LGPL, MPL, EPL and the like,
counted before any election, so a dual licence such as `MPL-2.0 OR Apache-2.0` is
included). Today these are: the runtimes, CPython and Amazon Corretto (the Java
runtime of the workflow decision engine); readline, gdbm and libxcrypt, the Amazon
Linux libraries AWS's Python runtime carries in `/var/lang/lib`; certifi (pip's
vendored copy and the package), pathspec and tqdm in the Lambda images;
javaparser-core, Saxon-HE and ECJ, shaded into the decision engine's jar;
dompurify and jszip in the web UI; and, in the Test Set Generator extension's
runtime image, its CPython, certifi, svglib, pyphen, and the FFmpeg and Qt libraries
the opencv-python wheel bundles, with opencv-python's own source. The set is derived from the built
images and the web UI's module graph by that rule. `third-party-sources.json` pins
the sources the images name in their `SOURCES.txt`, and a PyPI, npm, Maven or
CPython release that no pin covers, in an image on any base, has its source
derived from its upstream at the installed version and checked against what that
upstream publishes. The release's sources are in `<prefix>/<version>/sources/`, and
an extension's own (the Test Set Generator's) in
`<prefix>/extensions/<extension id>/<extension version>/sources/`, each with a
`SOURCES-MANIFEST.json`. The attribution files do not publish that source. Publishing
it, and describing it in each image's `/usr/share/doc/idp/SOURCES.txt`, is the job of
the image build and the publish's third-party sources step, which fails when an
image or the web UI holds a component in that class without its source; see
[Third-party sources](docs/deployment.md#third-party-sources). An entry in the attribution files says that a component's
source is published only when the image's `SOURCES.txt` names that component, so the
files never claim a source the image does not describe. An image without a
`SOURCES.txt` gets no such sentence. Every other operating system package's source
is its distribution's source package.

Some components reach an artifact with no licence text of their own: the packages
pip vendors inside AWS's Python runtime, the Go modules and the Go standard library
linked into AWS's `aws-lambda-rie`, Maven artifacts shaded into the decision
engine's jar, binaries in AWS's base images, the Lambda Web Adapter, and a few npm
packages published without a licence file. For each, the licence file of the
component's public repository at the version the artifact holds is checked in,
with the address it was taken from and its SHA-256: in
`lib/idp_sdk/idp_sdk/_core/third_party/upstream/` for the images and in
`src/ui/notices/upstream/` for the web UI, whose build reads it too. An entry applies
only to the name and version it names, so a new version is a blocker until its
licence is added.

Beyond package metadata, the files list the Go modules a Go program was built from,
the libraries a wheel bundles (with the licence of the section of the wheel's licence
file that names each one, except GCC's runtime libraries under the GCC Runtime Library
Exception, which are always GPL-3.0-or-later WITH GCC-exception-3.1 with GCC's own
texts), every library or executable no package accounts for, and every data file
outside a package.

## What the publish checks

A component whose licence is not declared or not recognised, or that carries no
licence text, is a **blocker**: it is still listed, and the publish prints it.
Strict mode (`IDP_THIRD_PARTY_NOTICE_STRICT=1`, and the default for a public
publish) makes a blocker fail the publish before the release's attribution file,
the web UI bundle, the templates and the version pointer are uploaded; the image
layout, the configuration library and the artifacts `sam package` uploads are
already in the bucket by then. Two things fail every publish, strict or not: an
AGPL component anywhere, and a JavaScript package manager (npm, npx, corepack, yarn
or pnpm) in a published image. The web UI build stops on a bundled package whose
licence is AGPL, not declared, or a choice the build does not settle
(`src/ui/scripts/third-party-notices.mjs`), and on a bundled package missing from
the file it writes.

## Regenerating it

The web UI build writes its file on every `npm run build` (the Vite plugin in
`src/ui/scripts/third-party-notices.mjs`), and an extension's UI build writes its own
with the same plugin. The publisher (`python3 publish.py`, or `idp-cli publish`)
writes each image's file and the release file on every run unless
`IDP_THIRD_PARTY_NOTICE=off` is set (or `python3 publish.py` is given
`--third-party-notice off`); the code is `lib/idp_sdk/idp_sdk/_core/third_party/`, and
[Deployment](docs/deployment.md#third-party-notices) describes the step. To produce
the release file locally from a checkout that has built its images, run this from
the repository root:

```bash
# Record the web UI build's module graph (the bundle's npm packages).
(cd src/ui && IDP_UI_MODULE_GRAPH="$PWD/../../.aws-sam/ui-module-graph.json" npm run build:checked)

python3 -m idp_sdk._core.third_party --version "$(cat VERSION)" --out .aws-sam/third-party \
    --layout .aws-sam/images/oci \
    --ui-dir src/ui --ui-graph .aws-sam/ui-module-graph.json
```

`--layout` is the OCI image layout the publish builds, and the images or the UI can
each be left out. The files are written to `--out`. A publish keeps the files it
uploaded under `.aws-sam/third-party/`.
