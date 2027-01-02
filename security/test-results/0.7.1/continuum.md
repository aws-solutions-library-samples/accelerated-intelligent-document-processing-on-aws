# AWS Continuum Penetration Test

An AWS Continuum (`aws securityagent`) penetration test of a throwaway deployment of this release, probing the web UI and REST API as signed-in Admin, Author and Viewer users. This record carries counts, a coarse category and a disposition for each finding. Titles, descriptions, endpoints, operation names, parameters, payloads and reproduction detail are not published.

## Run

| Field | Value |
|-------|-------|
| Run date (UTC) | 2026-12-31 |
| Job status | COMPLETED |
| Task hours used | Not recorded in the export |
| Task-hour cap (`MAX_TASK_HOURS`) | 20 |
| Ended by the cap | Not indicated by the export |

## Findings

20 reported, 16 marked false positive. The counts below cover the 4 that are not.

| Risk level | Count |
|------------|-------|
| Critical | 0 |
| High | 0 |
| Medium | 2 |
| Low | 1 |
| Informational | 1 |
| Unknown | 0 |

| Validation status | Count |
|-------------------|-------|
| Confirmed | 4 |
| Not validated | 0 |
| Validating | 0 |
| Not reproduced | 0 |
| Validation failed | 0 |

## Dispositions

Maintainers fix confirmed findings directly. Each line gives the coarse category of one finding and what became of it.

### Confirmed

1. information disclosure — fixed in #3264
2. input validation — fixed in #3266
3. other — accepted: Default CloudFront certificate cipher policy on the test harness's proxy distribution; accepted at 0.7.0
4. other — fixed in #3265

### Not validated

None.
