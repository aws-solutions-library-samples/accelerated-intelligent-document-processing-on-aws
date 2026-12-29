# Third-party notices

The source code in this repository is the project's own and is licensed under the
MIT No Attribution licence ([LICENSE](LICENSE)). [NOTICE](NOTICE) is a usage
disclaimer, not a list of third-party software.

A published release also redistributes third-party software: every container image
the stack's Lambda functions and extensions run (operating system packages,
language runtimes, Python and Java libraries, and a few binaries), and the compiled
web UI bundle (npm packages). The notice for that software is generated for each
release, by the publisher, from the built artifacts themselves, so it is not kept
in this repository and this file does not list any package. A list maintained by
hand would drift from what a release actually contains.

## Where each release's notice is published

The publisher uploads two files under the release's versioned prefix in its
artifacts bucket, beside the image layout (`<prefix>/<version>/images/`), and a
public release makes them anonymously readable with everything else under that
prefix:

| File | What it holds |
|---|---|
| `<prefix>/<version>/THIRD-PARTY-NOTICES.txt` | Every third-party component the release redistributes: its version, its licence as the component declares it, the images (or the web UI bundle) that contain it, and the full text of every distinct licence, copyright and notice file the components carry. It also states the licence the project elects for a component that offers a choice, and, for each component whose licence asks for its source, the archive of that source in the release's source bundle. |
| `<prefix>/<version>/third-party-inventory.json` | The same inventory, machine-readable, including each operating system package. |

For the project's public releases, from 0.7.1 on, the prefix is `artifacts/genai-idp`,
in the buckets the CHANGELOG's `## Templates` list names for each release. For
example, once 0.7.1 is published its notice in us-east-1 is
`https://s3.us-east-1.amazonaws.com/aws-ml-blog-us-east-1/artifacts/genai-idp/0.7.1/THIRD-PARTY-NOTICES.txt`.

The web UI bundle carries the same notice at `/third-party-notices.txt`: a deployed
web UI serves it beside `index.html`.

For the components whose licences ask for their source, the notice names the
archive in the release's source bundle, read from `<prefix>/<version>/source/index.json`,
which lists each archive with its SHA-256 and the upstream it came from. The notice
only reads that index; a release that publishes none has every such component listed
as a blocker, and the notice says that no index was found.

Amazon Linux packages are described by distribution. When an image's packages are
all unmodified, vendor-signed Amazon Linux packages, with the package manager and
each package's licence and copyright files kept in the image, the notice refers to
Amazon Linux for them (their source is its source rpms) instead of listing each one;
the JSON inventory still lists every package. The publisher checks those conditions
for every image each time it generates the notice. Every other operating system
package, Debian's included, is listed in full with its source in the bundle.

Beyond package metadata, the notice lists the Go modules a Go program was built
from, the libraries a wheel bundles (with the licence of the section of the wheel's
licence file that names each one), every library or executable no package accounts
for, and every data file outside a package.

A component whose licence is not declared or not recognised, that carries no
licence text, or whose source the bundle does not hold, is listed as a blocker in
the notice's own section; nothing is left out because something about it could not
be read. The publish prints every blocker, and fails on one when
`IDP_THIRD_PARTY_NOTICE_STRICT=1` is set.

An extension published with `idp-feature-cli publish` gets the same notice for
its own images and UI, at `<extension base>/<version>/THIRD-PARTY-NOTICES.txt`.

## Regenerating it

The publisher (`python3 publish.py`, or `idp-cli publish`) generates and uploads
both files on every run unless `IDP_THIRD_PARTY_NOTICE=off` is set (or
`python3 publish.py` is given `--third-party-notice off`); the code is `lib/idp_sdk/idp_sdk/_core/third_party/`, and
[Deployment](docs/deployment.md#third-party-notices) describes the step. To produce
them locally from a checkout that has built its images, run this from the
repository root:

```bash
# Record the web UI build's module graph (the bundle's npm packages).
(cd src/ui && IDP_UI_MODULE_GRAPH="$PWD/../../.aws-sam/ui-module-graph.json" npm run build:checked)

python3 -m idp_sdk._core.third_party --version "$(cat VERSION)" --out .aws-sam/third-party \
    --layout .aws-sam/images/oci \
    --ui-dir src/ui --ui-graph .aws-sam/ui-module-graph.json \
    --source-index <the release's source/index.json>
```

`--layout` is the OCI image layout the publish builds, and the images, the UI or
the source index can each be left out. The files are written to `--out`. A publish
keeps the files it uploaded under `.aws-sam/third-party/`.
