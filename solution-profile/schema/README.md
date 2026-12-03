# Solution Profile contract (vendored)

The files under [`v1/`](v1/) are **vendored copies** of version 1 of the Solution
Profile contract. The accelerator's profile in [`solution-profile/`](../) is written
against them. They are kept byte-for-byte as published and must not be edited here,
not even to reformat them. A change to the contract is made by its owners and then
copied in again whole.

## Provenance

| | |
|---|---|
| What | The Solution Profile contract, version 1: its README, JSON Schema and reference validator |
| Vendored | 2026-11-20; on 2026-12-02 the contract's additive v1 fields (`maturity`, `data_classes`, `aws_services`, delivery `kind`, `acceptance` and `decisions`, deployment `live_commands`, `offline_commands` and `aws_services` `if_blocked`, the `operational` metric type, `kind` and `applies_if` on upgrade notes, and the `evaluation` file) were copied in |
| Maintained | Outside this repository, by the contract's owners. Only they change it; this repository takes a new version by copying the files in again |
| Upstream | None published as of 2026-11-20: the files were supplied by the contract's owners, so the digests below pin that these copies are unchanged here, not that they match a public source. The schema's `$id` is a placeholder domain and does not resolve |
| Integrity | The sha256 of each file is pinned below and checked by `scripts/tests/test_solution_profile.py` |

## Files

| File | What it is |
|---|---|
| [`v1/README.md`](v1/README.md) | The contract: the files, their fields and the gap taxonomy |
| [`v1/solution-profile.schema.json`](v1/solution-profile.schema.json) | The exact rules, as JSON Schema 2020-12 |
| [`v1/validate_profile.py`](v1/validate_profile.py) | The reference validator |

Because they are vendored, the repository's Python lint and format gates do not read
`v1/validate_profile.py` (a scope entry in `ruff.toml`, registered in
`scripts/tests/gate_exemptions.json`). What keeps that exclusion honest is the
hash pin below: `scripts/tests/test_solution_profile.py` fails if any of the three
files differs from the digest recorded here, so the copy cannot drift into a locally
modified validator that nothing lints.

<!-- vendored-sha256:start -->
```text
d51df488f8cb77c04ce8aeb686190a6c205d325da69d66d8720038952b10a1d9  v1/README.md
999828a5840072fd97ae935bd3e8aa75f34f019b71dbf86eda6dbf082ba11ea6  v1/solution-profile.schema.json
f7624eef98403a8e3221a6a4508b5d5e1789f1d2b3364404d46f0f1edfd37406  v1/validate_profile.py
```
<!-- vendored-sha256:end -->

To update the copies after the contract changes, copy the three files over these,
run `sha256sum v1/README.md v1/solution-profile.schema.json v1/validate_profile.py`
from this directory, paste the result between the markers above, and run
`make solution-profile-check`.

The tarball published with each release does not contain this directory; it holds
the profile files, its skill and `build.json`. See
[docs/solution-profile.md](../../docs/solution-profile.md).
