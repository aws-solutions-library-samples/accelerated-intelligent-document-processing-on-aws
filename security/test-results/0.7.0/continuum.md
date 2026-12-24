# AWS Continuum Penetration Test

An AWS Continuum (`aws securityagent`) penetration test of a throwaway deployment of this release, probing the web UI and REST API as signed-in Admin, Author and Viewer users. This record carries counts, a coarse category and a disposition for each finding. Titles, descriptions, endpoints, operation names, parameters, payloads and reproduction detail are not published.

## Run

| Field | Value |
|-------|-------|
| Run date (UTC) | 2026-12-23 |
| Job status | COMPLETED |
| Task hours used | Not recorded in the export |
| Task-hour cap (`MAX_TASK_HOURS`) | 20 |
| Ended by the cap | Not indicated by the export |

## Findings

38 reported, 24 marked false positive. The counts below cover the 14 that are not.

| Risk level | Count |
|------------|-------|
| Critical | 0 |
| High | 0 |
| Medium | 13 |
| Low | 0 |
| Informational | 1 |
| Unknown | 0 |

| Validation status | Count |
|-------------------|-------|
| Confirmed | 11 |
| Not validated | 3 |
| Validating | 0 |
| Not reproduced | 0 |
| Validation failed | 0 |

## Dispositions

Maintainers fix confirmed findings directly. Each line gives the coarse category of one finding and what became of it.

### Confirmed

1. authorization — fixed in #2966
2. authorization — fixed in #2966
3. availability — fixed in #2966
4. business logic — fixed in #2966
5. business logic — fixed in #2966
6. business logic — fixed in #2966
7. information disclosure — fixed in #2966
8. input validation — fixed in #2938
9. input validation — fixed in #2938
10. other — accepted: The default cloudfront.net certificate fixes the TLS policy; a stricter one needs a custom domain certificate.
11. other — fixed in #2966

### Not validated

1. availability — fixed in #2966
2. business logic — fixed in #2966
3. other — accepted: Fine-tuning job reads are open to every signed-in role, as the role model states.
