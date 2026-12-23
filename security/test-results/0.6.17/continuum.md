# AWS Continuum Penetration Test

An AWS Continuum (`aws securityagent`) penetration test of a throwaway deployment of this release, probing the web UI and REST API as signed-in Admin, Author and Viewer users. This record carries counts, a coarse category and a disposition for each finding. Titles, descriptions, endpoints, operation names, parameters, payloads and reproduction detail are not published.

## Run

| Field | Value |
|-------|-------|
| Run date (UTC) | 2026-12-11 |
| Job status | COMPLETED |
| Task hours used | 19.9 |
| Task-hour cap (`MAX_TASK_HOURS`) | 20 |
| Ended by the cap | Yes |

## Findings

42 reported, 22 marked false positive. The counts below cover the 20 that are not.

| Risk level | Count |
|------------|-------|
| Critical | 0 |
| High | 2 |
| Medium | 15 |
| Low | 1 |
| Informational | 2 |
| Unknown | 0 |

| Validation status | Count |
|-------------------|-------|
| Confirmed | 17 |
| Not validated | 3 |
| Validating | 0 |
| Not reproduced | 0 |
| Validation failed | 0 |

## Dispositions

Maintainers fix confirmed findings directly. Each line gives the coarse category of one finding and what became of it.

### Confirmed

1. authorization — accepted: Object reads are scoped by the document's profile for every group; review objects share that document's scope.
2. authorization — fixed in #2507
3. authorization — fixed in #2507
4. authorization — fixed in #2514
5. authorization — fixed in #2514
6. business logic — fixed in #2509
7. business logic — fixed in #2511
8. business logic — fixed in #2512
9. data modification — fixed in #2513
10. information disclosure — fixed in #2524
11. information disclosure — fixed in #2524
12. other — accepted: The default cloudfront.net certificate fixes the TLS policy; a stricter one needs a custom domain certificate.
13. other — fixed in #2508
14. other — fixed in #2511
15. other — fixed in #2512
16. other — fixed in #2512
17. other — fixed in #2512

### Not validated

1. authorization — fixed in #2509
2. other — accepted: Signed-in users may start agent jobs; request-rate limits are a deployer choice through WAF, as documented.
3. other — fixed in #2511
