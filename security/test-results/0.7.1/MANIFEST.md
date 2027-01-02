# Security Test Snapshot — 0.7.1

Auditable, public-safe summary of this release's security tests. Environment-specific identifiers (account IDs, pool IDs, API hostnames, request IDs, local paths) are redacted; raw reports live in gitignored `scratch/`/`.srt/` and are not published.

## Provenance

| Field | Value |
|-------|-------|
| Release version | `0.7.1` |
| Git SHA | `7d75d18923` |
| Snapshot date | 2026-12-31 |
| Curated by | `scripts/security/curate_results.py` |

## Results

| Test | Gate | Detail |
|------|------|--------|
| [SRT — SAST & deps](./srt.md) | PASS ✅ | 0 open/reopened HIGH of 95329 tracked, 209 scoped out |
| [RBAC — static](./rbac-static.md) | PASS ✅ | 0 fail, 1 known-gap warn |
| [RBAC — dynamic](./rbac-dynamic.md) | PASS ✅ | 1500 checks, 0 hard fail, 0 not run |
| [ZAP DAST](./zap-dast.md) | PASS ✅ | High=0 |
| [AWS Continuum pentest](./continuum.md) | recorded | 4 confirmed, 3 fixed, 1 accepted of 4 not false positive |

See [`security/README.md`](../../README.md) for what each test covers and how to run it.
