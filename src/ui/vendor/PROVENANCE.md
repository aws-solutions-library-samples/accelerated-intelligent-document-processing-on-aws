# Vendored npm tarballs

This directory holds npm packages the Web UI installs from a committed tarball
rather than from the npm registry, so that `npm ci` in `src/ui/` needs nothing but
the registry (or a mirror of it). Each one is declared in `src/ui/package.json` as a
`file:vendor/<name>.tgz` dependency.

## `xlsx-0.20.2.tgz`

| | |
|---|---|
| **Package** | `xlsx` 0.20.2 (SheetJS Community Edition) |
| **Source** | `https://cdn.sheetjs.com/xlsx-0.20.2/xlsx-0.20.2.tgz` |
| **License** | Apache-2.0, copyright SheetJS LLC (see `LICENSE`, the copy from inside the tarball). The package carries no `NOTICE` file |
| **SHA-512 (SRI)** | `sha512-+nKZ39+nvK7Qq6i0PvWWRA4j/EkfWOtkP/YhMtupm+lJIiHxUrgTr1CcKv1nBk1rHtkRRQ3O2+Ih/q/sA+FXZA==` |
| **SHA-256** | `14e0f4cf262c222f61a426864d192b71733a2af4a2b5c2c42d1e45317f246f7c` |

The file is the CDN tarball unchanged. Its SHA-512 is the `integrity` value
`src/ui/package-lock.json` recorded when the dependency was installed from that URL,
and `scripts/tests/test_vendored_npm_tarballs.py` asserts the two stay equal.

SheetJS publishes its maintained builds on its own CDN; the `xlsx` package on the
npm registry stops at an older, unmaintained release. That is why no registry mirror
can serve 0.20.2, and why the build is vendored here.

## Updating a vendored tarball

1. Download the new tarball into a new, empty directory outside the repository.
   Do not extract it or run anything from it.
2. Copy it here under its published file name and point the `file:` dependency in
   `src/ui/package.json` at it.
3. Run `npm install --package-lock-only` in `src/ui/`, then compare the `integrity`
   it records with the SHA-512 of the file you downloaded.
4. Delete the old tarball, update the table above and `LICENSE` if the licence
   changed, and run `scripts/tests/test_vendored_npm_tarballs.py`.

⚠️ npm does not check the lockfile's `integrity` for a `file:` tarball, so `npm ci`
installs a replaced tarball without complaint. The test is what catches a tarball
that no longer matches its lockfile entry.
