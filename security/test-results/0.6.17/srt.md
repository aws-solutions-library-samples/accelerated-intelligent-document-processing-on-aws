# SRT — SAST & Dependency Scan

Static analysis (Bandit, Semgrep, Checkov), dependency inventory (Syft), and the security-matrix review, aggregated by the [Sample Security Review Tool](https://github.com/aws-samples/sample-security-review-tool). The gate is HIGH findings that are **open or reopened** (i.e. not suppressed or resolved) and not scoped out of it by the rule in `scripts/srt/ci_paths.py`; lower tiers are reported as counts (they are dominated by tracked third-party/vendored code).

## Summary

- **Gate (open/reopened HIGH findings):** PASS ✅
- **CI-visible findings:** 77475
- **Scoped out of the gate:** 171 identifier-name finding(s) (Bandit B105/B106) in test code no deployment artifact is built from — listed below, reported at Bandit's own severity
- **Source:** live scan results (`.srt/issues.json`)

## Analyzers executed

Each analyzer SRT ran, what it covers, and its contribution to the CI-visible findings.

| Analyzer | Coverage | Findings | HIGH |
|----------|----------|---------:|-----:|
| Bandit | Python SAST | 76993 | 173 |
| Checkov | IaC / CloudFormation misconfig | 175 | 1 |
| Semgrep | multi-language SAST | 228 | 1 |
| security-matrix | AWS security-control review (SRT rules) | 79 | 70 |

## Findings by priority × status

| Priority | Open | resolved | suppressed | Total |
|----------|------:|------:|------:|------:|
| HIGH | 171 | 6 | 68 | 245 |
| MEDIUM | 287 | 0 | 0 | 287 |
| LOW | 76931 | 0 | 0 | 76931 |
| INFO | 12 | 0 | 0 | 12 |

## HIGH findings by check (disposition)

Every HIGH check-ID flagged, with how many are in each status. A green gate means every one of them is either resolved, suppressed, or an identifier-name finding scoped out of the gate (see the section below and the Summary count above).

| Source | Check | Open | resolved | suppressed |
|--------|-------|--:|--:|--:|
| Bandit | `B105` | 120 | 0 | 0 |
| Bandit | `B106` | 51 | 0 | 0 |
| Bandit | `B701` | 0 | 2 | 0 |
| Checkov | `CKV_AWS_192` | 0 | 1 | 0 |
| Semgrep | `package_managers.npm.npm-missing-minimum-release-age.npm-missing-minimum-release-age` | 0 | 1 | 0 |
| security-matrix | `API-GW-001` | 0 | 0 | 2 |
| security-matrix | `API-GW-002` | 0 | 0 | 3 |
| security-matrix | `API-GW-003` | 0 | 0 | 1 |
| security-matrix | `API-GW-004` | 0 | 0 | 4 |
| security-matrix | `API-GW-006` | 0 | 0 | 2 |
| security-matrix | `API-GW-007` | 0 | 0 | 3 |
| security-matrix | `CFR-002` | 0 | 0 | 1 |
| security-matrix | `CFR-003` | 0 | 0 | 1 |
| security-matrix | `DDB-002` | 0 | 0 | 26 |
| security-matrix | `EC2-002` | 0 | 0 | 3 |
| security-matrix | `IAM-009` | 0 | 0 | 1 |
| security-matrix | `KMS-007` | 0 | 0 | 6 |
| security-matrix | `LAMBDA-002` | 0 | 0 | 2 |
| security-matrix | `LAMBDA-004` | 0 | 0 | 4 |
| security-matrix | `LAMBDA-005` | 0 | 1 | 0 |
| security-matrix | `LAMBDA-011` | 0 | 0 | 2 |
| security-matrix | `LAMBDA-012` | 0 | 1 | 0 |
| security-matrix | `LAMBDA-015` | 0 | 0 | 1 |
| security-matrix | `S3-001` | 0 | 0 | 2 |
| security-matrix | `S3-005` | 0 | 0 | 1 |
| security-matrix | `S3-008` | 0 | 0 | 3 |

## ℹ️ Identifier-name findings in test code (non-blocking)

Bandit's B105/B106 match an identifier's **name** against a password wordlist, never its value, and SRT promotes both to HIGH regardless of what was matched. In test code that no deployment artifact is built from they are reported at Bandit's own severity instead of blocking; the same name shape still gates anywhere that ships. This is the scope decision `make srt-scan` applies, applied here so this snapshot and that gate give the same verdict.

| Source | Check | Path | Line |
|--------|-------|------|-----:|
| Bandit | `B105` | `lib/idp_cli_pkg/tests/test_attributes_cli.py` | 85 |
| Bandit | `B106` | `lib/idp_cli_pkg/tests/test_delete_documents_selector_failure.py` | 79 |
| Bandit | `B106` | `lib/idp_cli_pkg/tests/test_document_history_cli.py` | 52 |
| Bandit | `B106` | `lib/idp_cli_pkg/tests/test_document_history_cli.py` | 69 |
| Bandit | `B106` | `lib/idp_cli_pkg/tests/test_document_history_cli.py` | 83 |
| Bandit | `B106` | `lib/idp_cli_pkg/tests/test_document_history_cli.py` | 84 |
| Bandit | `B106` | `lib/idp_cli_pkg/tests/test_mcp_commands.py` | 25 |
| Bandit | `B105` | `lib/idp_cli_pkg/tests/test_parse_parameters.py` | 77 |
| Bandit | `B106` | `lib/idp_cli_pkg/tests/test_review_queues_commands.py` | 105 |
| Bandit | `B106` | `lib/idp_cli_pkg/tests/test_review_queues_commands.py` | 143 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/_transport_errors.py` | 77 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/_transport_errors.py` | 139 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/agents/error_analyzer/test_config_reaches_tools.py` | 55 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/bedrock/test_retry_ladder_bounds.py` | 98 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/discovery/test_discovery_save_lease.py` | 56 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/discovery/test_rules_discovery_policy_group.py` | 79 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/evaluation/test_semantic_embedding_cache.py` | 94 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/extraction/test_agentic_throttle_is_retried_once.py` | 66 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/lambdas/test_abort_test_run_stops_documents.py` | 78 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/lambdas/test_agentcore_mcp_handler_scope.py` | 164 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/lambdas/test_notifications_resolver.py` | 39 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/lambdas/test_processresults_reprocess_keeps_finished_review.py` | 199 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/lambdas/test_reprocess_keeps_every_section.py` | 198 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/lambdas/test_reviewer_list_released_review.py` | 326 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/lambdas/test_test_run_send_to_review_keeps_finished_review.py` | 208 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/reporting/bedrock_cache_dimension_digest.py` | 177 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/reporting/bedrock_govcloud_rate_digest.py` | 205 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/reporting/test_save_rule_validation_results.py` | 90 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/reporting/test_save_rule_validation_results.py` | 219 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/reporting/test_save_rule_validation_results.py` | 220 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/reporting/test_save_rule_validation_results.py` | 225 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/reporting/test_save_rule_validation_results.py` | 244 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/review_queues/test_document_resubmitter.py` | 99 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/review_queues/test_finalize_plan.py` | 288 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/review_queues/test_questionnaire_model.py` | 335 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/review_queues/test_questionnaire_service.py` | 708 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/review_queues/test_reasons_and_routing.py` | 659 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/review_queues/test_remove_and_delete_queue.py` | 271 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/review_queues/test_routing_inputs.py` | 173 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/rule_validation/test_rule_ids_and_verdicts.py` | 322 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/rule_validation/test_rule_ids_and_verdicts.py` | 342 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/rule_validation/test_rule_ids_and_verdicts.py` | 409 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/test_attribute_prompts.py` | 35 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/test_attribute_prompts.py` | 139 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/test_cognito_id_token.py` | 53 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/test_cognito_id_token.py` | 92 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/test_cognito_id_token.py` | 93 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/test_cognito_id_token.py` | 96 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/test_delete_documents_coverage.py` | 1808 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/test_http_api_dispatcher_id_token.py` | 59 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/test_http_api_dispatcher_id_token.py` | 123 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/test_mcp_access.py` | 253 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/test_mcp_access.py` | 270 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/test_mcp_access.py` | 273 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/test_mcp_access.py` | 274 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/test_mcp_access.py` | 342 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/test_mcp_access.py` | 437 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/test_mcp_credentials.py` | 137 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/test_mcp_credentials.py` | 829 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/test_mcp_credentials.py` | 850 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/test_mcp_credentials.py` | 859 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/test_mcp_credentials.py` | 865 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/test_mcp_credentials.py` | 873 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/test_mcp_credentials.py` | 887 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/test_suite_hygiene.py` | 478 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/test_suite_hygiene.py` | 479 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/test_testset_deployers.py` | 110 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/utils/test_async_retry_transport_failures.py` | 206 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/utils/test_retry_decorators_release_failed_attempts.py` | 113 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/workflows/test_actions_and_agents.py` | 63 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/workflows/test_correlation.py` | 66 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/workflows/test_correlation.py` | 238 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/workflows/test_correlation.py` | 486 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/workflows/test_correlation.py` | 487 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/workflows/test_correlation.py` | 543 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/workflows/test_correlation.py` | 544 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/workflows/test_correlation.py` | 618 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/workflows/test_correlation.py` | 619 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/workflows/test_correlation.py` | 620 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/workflows/test_documents.py` | 63 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/workflows/test_principal_from_id_token.py` | 48 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/workflows/test_principal_from_id_token.py` | 85 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/workflows/test_tasks.py` | 551 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/workflows/test_tasks.py` | 552 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/workflows/test_tasks.py` | 817 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/workflows/test_tasks.py` | 1041 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/workflows/test_tasks.py` | 1178 |
| Bandit | `B105` | `lib/idp_feature_sdk/tests/aws_hermetic.py` | 79 |
| Bandit | `B106` | `lib/idp_sdk/tests/unit/test_batch_delete_selector_failure.py` | 52 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_document_history.py` | 138 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_mcp_operation.py` | 26 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_mcp_operation.py` | 124 |
| Bandit | `B106` | `lib/idp_sdk/tests/unit/test_review_queue_operations.py` | 117 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_review_queue_operations.py` | 120 |
| Bandit | `B106` | `lib/idp_sdk/tests/unit/test_review_queue_operations.py` | 163 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_tenancy_operations.py` | 715 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_tenancy_operations.py` | 1032 |
| Bandit | `B106` | `lib/idp_sdk/tests/unit/test_terraform_deploy.py` | 2879 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_terraform_kept_parameters.py` | 330 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_terraform_migrate.py` | 1565 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_terraform_migrate.py` | 1611 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_terraform_migrate.py` | 1613 |
| Bandit | `B106` | `lib/idp_sdk/tests/unit/test_terraform_stack.py` | 233 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_ui_api.py` | 137 |
| Bandit | `B105` | `scripts/sdlc/tests/test_api_security_cases.py` | 2138 |
| Bandit | `B105` | `scripts/sdlc/tests/test_api_security_cases.py` | 2292 |
| Bandit | `B105` | `scripts/sdlc/tests/test_continuum_pentest.py` | 34 |
| Bandit | `B105` | `scripts/sdlc/tests/test_continuum_pentest_run.py` | 276 |
| Bandit | `B105` | `scripts/sdlc/tests/test_edge_sweep.py` | 405 |
| Bandit | `B105` | `scripts/sdlc/tests/test_edge_sweep.py` | 434 |
| Bandit | `B105` | `scripts/sdlc/tests/test_failure_agent.py` | 41 |
| Bandit | `B105` | `scripts/sdlc/tests/test_failure_agent.py` | 42 |
| Bandit | `B105` | `scripts/sdlc/tests/test_failure_agent.py` | 304 |
| Bandit | `B105` | `scripts/sdlc/tests/test_failure_agent.py` | 307 |
| Bandit | `B105` | `scripts/sdlc/tests/test_failure_agent.py` | 309 |
| Bandit | `B105` | `scripts/sdlc/tests/test_failure_agent.py` | 456 |
| Bandit | `B105` | `scripts/sdlc/tests/test_inbox_live_check.py` | 198 |
| Bandit | `B105` | `scripts/sdlc/tests/test_inbox_live_check.py` | 199 |
| Bandit | `B105` | `scripts/sdlc/tests/test_nightly_notification.py` | 396 |
| Bandit | `B105` | `scripts/sdlc/tests/test_sandbox_network_probe.py` | 434 |
| Bandit | `B105` | `scripts/sdlc/tests/test_terraform_migration_test.py` | 94 |
| Bandit | `B105` | `scripts/sdlc/tests/test_terraform_migration_test.py` | 550 |
| Bandit | `B105` | `scripts/sdlc/tests/test_terraform_migration_test.py` | 1251 |
| Bandit | `B105` | `scripts/sdlc/tests/test_terraform_parity_run.py` | 41 |
| Bandit | `B105` | `scripts/sdlc/tests/test_ux_nightly_update.py` | 46 |
| Bandit | `B105` | `scripts/security/tests/test_dep_steward.py` | 1128 |
| Bandit | `B105` | `scripts/security/tests/test_dep_steward.py` | 1189 |
| Bandit | `B105` | `scripts/tests/test_ai_mr_review.py` | 3527 |
| Bandit | `B105` | `scripts/tests/test_ai_mr_review.py` | 3743 |
| Bandit | `B105` | `scripts/tests/test_ai_mr_review.py` | 4301 |
| Bandit | `B105` | `scripts/tests/test_ai_ux_test_stories.py` | 3076 |
| Bandit | `B105` | `scripts/tests/test_ai_ux_translation_review.py` | 46 |
| Bandit | `B105` | `scripts/tests/test_ai_ux_translation_review.py` | 71 |
| Bandit | `B105` | `scripts/tests/test_ai_ux_translation_review.py` | 169 |
| Bandit | `B105` | `scripts/tests/test_ai_ux_translation_review.py` | 170 |
| Bandit | `B105` | `scripts/tests/test_document_history_wiring.py` | 65 |
| Bandit | `B105` | `scripts/tests/test_review_routing_live_check.py` | 3391 |
| Bandit | `B105` | `scripts/tests/test_review_routing_live_check.py` | 3392 |
| Bandit | `B106` | `scripts/tests/test_rollup_feature_stack_discovery.py` | 143 |
| Bandit | `B105` | `scripts/tests/test_ux_runner_artifacts.py` | 135 |
| Bandit | `B105` | `scripts/tests/test_ux_runner_artifacts.py` | 136 |
| Bandit | `B105` | `scripts/tests/test_ux_runner_artifacts.py` | 137 |
| Bandit | `B105` | `scripts/tests/test_ux_runner_artifacts.py` | 138 |
| Bandit | `B105` | `scripts/tests/test_ux_runner_docker.py` | 76 |
| Bandit | `B105` | `scripts/tests/test_ux_runner_docker.py` | 103 |
| Bandit | `B105` | `scripts/tests/test_ux_runner_docker.py` | 106 |
| Bandit | `B105` | `scripts/tests/test_ux_runner_docker.py` | 886 |
| Bandit | `B105` | `scripts/tests/test_ux_runner_docker.py` | 887 |
| Bandit | `B105` | `scripts/tests/test_ux_runner_recording.py` | 409 |
| Bandit | `B105` | `scripts/tests/test_ux_runner_recording.py` | 796 |
| Bandit | `B105` | `scripts/tests/test_ux_runner_recording.py` | 797 |
| Bandit | `B105` | `scripts/tests/test_ux_runner_recording.py` | 912 |
| Bandit | `B105` | `scripts/tests/test_ux_runner_session.py` | 554 |
| Bandit | `B105` | `scripts/tests/test_ux_runner_session.py` | 555 |
| Bandit | `B105` | `scripts/tests/test_ux_runner_ui_change.py` | 497 |
| Bandit | `B105` | `scripts/tests/test_ux_runner_ui_change.py` | 501 |
| Bandit | `B105` | `scripts/tests/test_ux_runner_ui_change.py` | 502 |
| Bandit | `B105` | `scripts/tests/test_ux_runner_ui_change.py` | 503 |
| Bandit | `B105` | `scripts/tests/test_ux_test_ci_jobs.py` | 101 |
| Bandit | `B105` | `scripts/tests/test_ux_test_ci_jobs.py` | 102 |
| Bandit | `B105` | `scripts/tests/test_ux_test_ci_jobs.py` | 104 |
| Bandit | `B105` | `scripts/tests/test_ux_test_ci_jobs.py` | 105 |
| Bandit | `B105` | `scripts/tests/test_ux_test_ci_jobs.py` | 111 |
| Bandit | `B105` | `scripts/tests/test_ux_test_ci_jobs.py` | 112 |
| Bandit | `B105` | `scripts/tests/test_ux_test_ci_jobs.py` | 113 |
| Bandit | `B105` | `scripts/tests/test_ux_test_stories_docker.py` | 96 |
| Bandit | `B105` | `scripts/tests/test_ux_test_stories_docker.py` | 99 |
| Bandit | `B105` | `scripts/tests/ui_page_operations.py` | 862 |
| Bandit | `B105` | `scripts/tests/ui_page_operations.py` | 866 |
| Bandit | `B105` | `scripts/tests/ui_page_operations.py` | 871 |
| Bandit | `B105` | `scripts/tests/ui_page_operations.py` | 878 |

## Suppressed HIGH findings (accepted risk / scanner limitation)

Each carries a recorded justification; the authoritative register is `scripts/srt/issues.json`.

| Source | Check | Path | Justification |
|--------|-------|------|---------------|
| security-matrix | `KMS-007` | `notebooks/examples/demo-lambda/template.yml` | Accepted: KMS key event monitoring (CloudTrail/EventBridge/alarms) is account-level infrastructure owned by the deploying customer, out of scope for the solution template. |
| security-matrix | `DDB-002` | `patterns/unified/template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. |
| security-matrix | `EC2-002` | `scripts/sdlc/cfn/sdlc-iam-role.yml` | Accepted: BuilderRole is SDLC pipeline scaffolding for dev accounts and intentionally broad to build/publish all solution artifacts. |
| security-matrix | `S3-001` | `scripts/sdlc/cfn/s3-sourcecode.yml` | Accepted: SDLC bootstrap scaffolding deployed in dev accounts; access logging omitted for short-lived pipeline source bucket. |
| security-matrix | `S3-008` | `scripts/sdlc/cfn/s3-sourcecode.yml` | Accepted: SDLC pipeline scaffolding bucket in solution-builder dev accounts; retention of pipeline source/artifact objects is the pipeline owner's decision, and a lifecycle policy here is cost optimization rather than a security control. |
| security-matrix | `KMS-007` | `scripts/sdlc/cfn/codepipeline-s3.yml` | Accepted: KMS key event monitoring (CloudTrail/EventBridge/alarms) is account-level infrastructure owned by the deploying customer, out of scope for the solution template. |
| security-matrix | `IAM-009` | `scripts/sdlc/cfn/codepipeline-s3.yml` | Accepted: CodeBuild role in SDLC dev-account scaffolding; a permissions boundary is the account owner's policy decision, the template cannot assume one exists. |
| security-matrix | `S3-001` | `scripts/sdlc/cfn/codepipeline-s3.yml` | Accepted: SDLC pipeline artifact bucket in dev accounts; access logging omitted for pipeline scaffolding. |
| security-matrix | `S3-008` | `scripts/sdlc/cfn/codepipeline-s3.yml` | Accepted: SDLC pipeline scaffolding bucket in solution-builder dev accounts; retention of pipeline source/artifact objects is the pipeline owner's decision, and a lifecycle policy here is cost optimization rather than a security control. |
| security-matrix | `KMS-007` | `template.yaml` | Accepted: KMS key event monitoring (CloudTrail/EventBridge/alarms) is account-level infrastructure owned by the deploying customer, out of scope for the solution template. |
| security-matrix | `S3-008` | `template.yaml` | Accepted: bucket retention is a customer data-governance decision (evaluation baselines, working documents); imposing a lifecycle policy in the template risks deleting customer data. |
| security-matrix | `S3-005` | `template.yaml` | False positive at scan time: WebUIBucket is fronted by CloudFront with an OriginAccessControl (sigv4, SigningBehavior always) plus a bucket policy conditioned on the distribution ARN when CloudFront hosting is enabled; the conditional resources cannot be evaluated statically. |
| security-matrix | `DDB-002` | `template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. |
| security-matrix | `DDB-002` | `template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. |
| security-matrix | `DDB-002` | `template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. |
| security-matrix | `DDB-002` | `template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. |
| security-matrix | `DDB-002` | `template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. |
| security-matrix | `DDB-002` | `template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. |
| security-matrix | `DDB-002` | `template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. |
| security-matrix | `DDB-002` | `template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. |
| security-matrix | `DDB-002` | `template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. |
| security-matrix | `DDB-002` | `template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. |
| security-matrix | `DDB-002` | `template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. |
| security-matrix | `LAMBDA-004` | `nested/bedrockkb/template.yaml` | Accepted: X-Ray tracing intentionally omitted on helper/custom-resource Lambdas; enabling tracing is a customer deployment choice for this sample solution. |
| security-matrix | `LAMBDA-011` | `nested/bedrockkb/template.yaml` | Accepted: CloudWatch alarms for helper/custom-resource Lambdas are intentionally omitted; failures surface via CloudFormation stack status. Alarm topology is a customer operations decision. |
| security-matrix | `KMS-007` | `template.yaml` | Accepted: KMS key event monitoring (CloudTrail/EventBridge/alarms) is account-level infrastructure owned by the deploying customer, out of scope for the solution template. |
| security-matrix | `EC2-002` | `template.yaml` | False positive: BastionRole (Condition ShouldDeployBastionHost, off by default) carries exactly the managed policy the finding's own fix recommends - AmazonSSMManagedInstanceCore - and nothing else; the instance profile attaches only that role. No excess privilege exists. |
| security-matrix | `EC2-002` | `template.yaml` | False positive: BastionRole (Condition ShouldDeployBastionHost, off by default) carries exactly the managed policy the finding's own fix recommends - AmazonSSMManagedInstanceCore - and nothing else; the instance profile attaches only that role. No excess privilege exists. |
| security-matrix | `DDB-002` | `feature-platform/main-stack-extensions/template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. |
| security-matrix | `DDB-002` | `feature-platform/sample-health-insurance-review/template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. |
| security-matrix | `DDB-002` | `template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. |
| security-matrix | `DDB-002` | `template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. ChatSessionOwnersTable maps a chat session id to the user who opened it and carries the same PITR and customer-managed KMS encryption as ChatSessionsTable. |
| security-matrix | `DDB-002` | `template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. McpCredentialsTable holds one row per MCP service credential an Admin created, exists only when the AgentCore Lambda is created, and carries the same PITR and customer-managed KMS encryption as the other tables in template.yaml. |
| security-matrix | `DDB-002` | `nested/api-resolvers/template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. |
| security-matrix | `API-GW-002` | `nested/api-resolvers/template.yaml` | Accepted: REST API in Lambda-proxy mode; the data-plane POST method is Cognito-authorized and the dispatcher Lambda validates each request body per-field, and the remaining method is the auth-less MOCK OPTIONS CORS preflight (static 200, no backend). API GW request validators add no value for opaque proxy payloads. |
| security-matrix | `API-GW-004` | `nested/api-resolvers/template.yaml` | Accepted: intentional public static-asset route (enabled only when ServeWebUI=true). This GET serves the React SPA shell (index.html) from S3 to the browser BEFORE the user authenticates in-app; auth happens later against the Cognito-authorized /op POST. A JWT cannot be attached to the browser's initial document fetch, so AuthorizationType NONE is required, and only non-sensitive static UI files are exposed. Defense-in-depth: the stage-level WAFv2 IP allowlist (IsWafEnabled) and the PRIVATE-endpoint VPC policy (UsePrivateApi) still gate this route. |
| security-matrix | `API-GW-004` | `nested/api-resolvers/template.yaml` | Accepted: intentional public static-asset route (enabled only when ServeWebUI=true). This GET /{proxy+} serves hashed SPA static assets (js/css/fonts/images) from S3 to the browser BEFORE the user authenticates in-app; auth happens later against the Cognito-authorized /op POST. A JWT cannot be attached to the browser's asset fetches, so AuthorizationType NONE is required, and only non-sensitive static UI files are exposed. Defense-in-depth: the stage-level WAFv2 IP allowlist (IsWafEnabled) and the PRIVATE-endpoint VPC policy (UsePrivateApi) still gate this route. |
| security-matrix | `API-GW-001` | `nested/api-resolvers/template.yaml` | Accepted (scanner limitation): the stage DOES configure AccessLogSetting with both a DestinationArn (HttpApiAccessLogGroup, KMS-encrypted, RetentionInDays=LogRetentionDays) and a JSON Format, but they are wrapped in Fn::If [EnableApiAccessLogs] (on at LogLevel INFO/DEBUG). SRT's security-matrix cannot resolve Fn::If, so it does not see the DestinationArn/Format inside the conditional branch. Access logging is correctly implemented; the conditionality is intentional to avoid log costs at higher LogLevels. |
| security-matrix | `API-GW-006` | `nested/api-resolvers/template.yaml` | Accepted (scanner limitation): the stage DOES set MethodSettings with LoggingLevel ERROR for ResourcePath '/*' HttpMethod '*', but wrapped in Fn::If [EnableApiAccessLogs]. SRT cannot resolve Fn::If and reads MethodSettings as a non-array, so it reports execution logging disabled. Execution logging is deliberately ERROR-only (INFO would echo full request/response payloads, incl. customer document data, into CloudWatch); JSON access logs cover request metadata. Logging is correctly implemented; the conditionality is intentional. |
| security-matrix | `DDB-002` | `feature-platform/idp-data-generator/template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. Consistent with all other DynamoDB tables in this solution. |
| security-matrix | `DDB-002` | `feature-platform/pii-anonymizer/template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. Same rationale as every other table in the solution (TrackingTable, InstalledFeaturesTable, ClaimsStatusTable, ...). The audit table stores metadata only (never PII). |
| security-matrix | `DDB-002` | `feature-platform/confbench-testset/template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. Same disposition as every other DynamoDB table in this solution. This table holds only ingest-job metadata (job id, tier, variant list, progress counters) for the ConfBench Test Set extension - no document content and no customer data. Encryption at rest (SSESpecification) and point-in-time recovery are both enabled, and rows expire via TTL. |
| security-matrix | `DDB-002` | `feature-platform/pii-anonymizer/template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. Same rationale as every other table in the solution (TrackingTable, InstalledFeaturesTable, ClaimsStatusTable, ...). The mapping table is SSE-encrypted, PITR-enabled, and reachable only via the RBAC-gated feature API. |
| security-matrix | `KMS-007` | `feature-platform/seller-entitlement-service/template.yaml` | Accepted: KMS key event monitoring (EventBridge rule + monitoring Lambda + alarms) is account-level infrastructure owned by the account operator, out of scope for this template. Same rationale as the other KMS-007 records in this baseline. This service is deployed by an extension SELLER into their own Marketplace seller account, so KMS-event monitoring is theirs to configure against their existing CloudTrail. The service's own security-relevant events are already recorded independently: the API access log records every caller account, the activation roster records every attempt, and a CloudWatch metric filter alarms on refusals. |
| security-matrix | `KMS-007` | `feature-platform/seller-entitlement-service/template.yaml` | Accepted: KMS key event monitoring (EventBridge rule + monitoring Lambda + alarms) is account-level infrastructure owned by the account operator, out of scope for this template. Same rationale as the other KMS-007 records in this baseline. This service is deployed by an extension SELLER into their own Marketplace seller account, so KMS-event monitoring is theirs to configure against their existing CloudTrail. The service's own security-relevant events are already recorded independently: the API access log records every caller account, the activation roster records every attempt, and a CloudWatch metric filter alarms on refusals. |
| security-matrix | `DDB-002` | `feature-platform/seller-entitlement-service/template.yaml` | Accepted: capturing DynamoDB data-plane events requires a CloudTrail trail with data-event selectors (and a log bucket), which is account-global infrastructure owned by the account operator, not something a single feature stack should create. Same rationale as the other DDB-002 records in this baseline. Compensating controls on this specific table are unusually strong: the activation Lambda's IAM grants dynamodb:UpdateItem ONLY (no GetItem, Query, Scan or Delete - asserted by tests/test_template_security.py), so the function can neither read nor destroy the roster; reads require the operator's own credentials; the table has SSE + point-in-time recovery and is Retain-on-delete; and every write is independently mirrored by the API Gateway access log and an EMF activation metric. |
| security-matrix | `LAMBDA-002` | `scripts/security/live_checks/oidc_provider/template.yaml` | Accepted (test fixture, not product infrastructure): scripts/security/live_checks/oidc_provider/ is a throwaway OIDC identity provider that only exists to verify the Cognito pre-token IdP group-mapping trigger (see .claude/skills/live-auth-checks/SKILL.md). It is deployed by a manual `make verify-idp-federation` run and deleted immediately after; it is not referenced by template.yaml or any nested stack, and never runs in a customer account. The flagged environment variables are the fixture's RSA private exponent and OIDC client secret. Both are generated per run by deploy.py (rsa_parameters / secrets.token_urlsafe), sign nothing but this fixture's own test tokens, and are destroyed with the stack. There is no real credential to protect. |
| security-matrix | `LAMBDA-004` | `scripts/security/live_checks/oidc_provider/template.yaml` | Accepted (test fixture, not product infrastructure): scripts/security/live_checks/oidc_provider/ is a throwaway OIDC identity provider that only exists to verify the Cognito pre-token IdP group-mapping trigger (see .claude/skills/live-auth-checks/SKILL.md). It is deployed by a manual `make verify-idp-federation` run and deleted immediately after; it is not referenced by template.yaml or any nested stack, and never runs in a customer account. X-Ray tracing on a fixture that lives for the duration of one manual verification run has no operational value; there is nothing to trace it for and nobody to read it. |
| security-matrix | `LAMBDA-011` | `scripts/security/live_checks/oidc_provider/template.yaml` | Accepted (test fixture, not product infrastructure): scripts/security/live_checks/oidc_provider/ is a throwaway OIDC identity provider that only exists to verify the Cognito pre-token IdP group-mapping trigger (see .claude/skills/live-auth-checks/SKILL.md). It is deployed by a manual `make verify-idp-federation` run and deleted immediately after; it is not referenced by template.yaml or any nested stack, and never runs in a customer account. CloudWatch alarms presuppose an on-call owner and a lifetime longer than one verification run. A failure here fails the verification script, which is the intended signal. |
| security-matrix | `API-GW-002` | `scripts/security/live_checks/oidc_provider/template.yaml` | Accepted (test fixture, not product infrastructure): scripts/security/live_checks/oidc_provider/ is a throwaway OIDC identity provider that only exists to verify the Cognito pre-token IdP group-mapping trigger (see .claude/skills/live-auth-checks/SKILL.md). It is deployed by a manual `make verify-idp-federation` run and deleted immediately after; it is not referenced by template.yaml or any nested stack, and never runs in a customer account. INHERENT to the protocol: an OIDC provider must accept the arbitrary query and form parameters that /authorize and /token carry (redirect_uri, state, scope, code, grant_type, client_id, client_secret...). Attaching a RequestValidator would reject valid OIDC requests and break the flow this fixture exists to exercise. |
| security-matrix | `API-GW-007` | `scripts/security/live_checks/oidc_provider/template.yaml` | Accepted (test fixture, not product infrastructure): scripts/security/live_checks/oidc_provider/ is a throwaway OIDC identity provider that only exists to verify the Cognito pre-token IdP group-mapping trigger (see .claude/skills/live-auth-checks/SKILL.md). It is deployed by a manual `make verify-idp-federation` run and deleted immediately after; it is not referenced by template.yaml or any nested stack, and never runs in a customer account. INHERENT to the protocol: the discovery document, JWKS, /authorize, /token and /userinfo endpoints must be reachable without AWS authentication for Cognito to federate to them at all. An OIDC provider that required AWS auth could not serve any relying party. |
| security-matrix | `API-GW-004` | `scripts/security/live_checks/oidc_provider/template.yaml` | Accepted (test fixture, not product infrastructure): scripts/security/live_checks/oidc_provider/ is a throwaway OIDC identity provider that only exists to verify the Cognito pre-token IdP group-mapping trigger (see .claude/skills/live-auth-checks/SKILL.md). It is deployed by a manual `make verify-idp-federation` run and deleted immediately after; it is not referenced by template.yaml or any nested stack, and never runs in a customer account. INHERENT to the protocol: AuthorizationType must be NONE so Cognito can reach the OIDC endpoints. Setting AWS_IAM or COGNITO_USER_POOLS here would make the provider unusable as an identity provider. |
| security-matrix | `API-GW-007` | `scripts/security/live_checks/oidc_provider/template.yaml` | Accepted (test fixture, not product infrastructure): scripts/security/live_checks/oidc_provider/ is a throwaway OIDC identity provider that only exists to verify the Cognito pre-token IdP group-mapping trigger (see .claude/skills/live-auth-checks/SKILL.md). It is deployed by a manual `make verify-idp-federation` run and deleted immediately after; it is not referenced by template.yaml or any nested stack, and never runs in a customer account. INHERENT to the protocol: this method serves the unauthenticated OIDC endpoints (discovery, JWKS, /authorize, /token, /userinfo) that a relying party must be able to call. |
| security-matrix | `API-GW-004` | `scripts/security/live_checks/oidc_provider/template.yaml` | Accepted (test fixture, not product infrastructure): scripts/security/live_checks/oidc_provider/ is a throwaway OIDC identity provider that only exists to verify the Cognito pre-token IdP group-mapping trigger (see .claude/skills/live-auth-checks/SKILL.md). It is deployed by a manual `make verify-idp-federation` run and deleted immediately after; it is not referenced by template.yaml or any nested stack, and never runs in a customer account. INHERENT to the protocol: same as ProxyMethod — AuthorizationType must be NONE for Cognito to reach the OIDC endpoints. |
| security-matrix | `API-GW-007` | `scripts/security/live_checks/oidc_provider/template.yaml` | Accepted (test fixture, not product infrastructure): scripts/security/live_checks/oidc_provider/ is a throwaway OIDC identity provider that only exists to verify the Cognito pre-token IdP group-mapping trigger (see .claude/skills/live-auth-checks/SKILL.md). It is deployed by a manual `make verify-idp-federation` run and deleted immediately after; it is not referenced by template.yaml or any nested stack, and never runs in a customer account. INHERENT to the protocol: same as ProxyMethod — the OIDC endpoints are unauthenticated by design. |
| security-matrix | `LAMBDA-002` | `feature-platform/decision-model-decider/template.yaml` | False positive on a variable name: DECIDER_MAX_REQUEST_TOKENS is the upstream decider's request-size limit (a token count, 24576), read by its handler to refuse a request too large to finish inside the function's timeout. It holds no secret; the function's environment holds only that limit, the image long side and the published-version string. |
| security-matrix | `LAMBDA-004` | `feature-platform/decision-model-decider/template.yaml` | Scanner limitation: DeciderFunction sets TracingConfig.Mode to !If [EnableXRayTracingCondition, Active, PassThrough], and EnableXRayTracing defaults to 'true', so tracing is Active unless the installer turns it off; its role attaches AWSXrayWriteOnlyAccess. scripts/tests/test_xray_tracing.py asserts the conditional form for every function in this template. |
| security-matrix | `LAMBDA-015` | `feature-platform/decision-model-decider/template.yaml` | Scanner limitation: the ImageUri is !Sub of this stack's own ECRRepository (KMS-encrypted with the host's customer-managed key, ScanOnPush true, a repository policy limited to this function), tagged by the image-build custom resource. The scanner cannot resolve the intrinsic to see that it is Amazon ECR. |
| security-matrix | `CFR-002` | `scripts/sdlc/cfn/continuum-proxy.yml` | Accepted: this distribution is a throwaway harness for `make stacktest-continuum`, created for one penetration-test run and deleted by that run's teardown. A Web ACL would filter the managed penetration-testing service's own traffic and defeat the test; the stack behind it is the thing under test. |
| security-matrix | `CFR-003` | `scripts/sdlc/cfn/continuum-proxy.yml` | Accepted: this distribution is a throwaway harness for `make stacktest-continuum`, deleted by that run's teardown. It carries no data of its own, and a retained log bucket would have to be emptied before the stack could be deleted. The penetration-testing service keeps its own record of the job. |
| security-matrix | `LAMBDA-004` | `nested/workflows/template.yaml` | Scanner limitation: DmnEngineFunction sets TracingConfig.Mode to !If [EnableXRayTracingCondition, Active, PassThrough], and EnableXRayTracing defaults to 'true' and is passed from the main stack's parameter, so tracing is Active unless the deployer turns it off; its role attaches AWSXrayWriteOnlyAccess. The check compares Mode with the literal 'Active' and cannot resolve Fn::If. Same disposition as DeciderFunction in feature-platform/decision-model-decider/template.yaml. |
| security-matrix | `DDB-002` | `nested/workflows/template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. Same disposition as every other DynamoDB table in this solution (TrackingTable, HITLTable, ConfigurationTable, ...). WorkflowsTable (workflow definitions and revisions) is encrypted with the stack's customer-managed key and has point-in-time recovery on, as those tables do. |
| security-matrix | `DDB-002` | `nested/workflows/template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. Same disposition as every other DynamoDB table in this solution (TrackingTable, HITLTable, ConfigurationTable, ...). CasesTable (cases, their steps and human tasks) is encrypted with the stack's customer-managed key and has point-in-time recovery on, as those tables do. |
| security-matrix | `DDB-002` | `nested/workflows/template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. Same disposition as every other DynamoDB table in this solution (TrackingTable, HITLTable, ConfigurationTable, ...). PoliciesTable (policy records and running totals) is encrypted with the stack's customer-managed key and has point-in-time recovery on, as those tables do. |
| security-matrix | `API-GW-002` | `nested/workflows/template.yaml` | Accepted: the API's one method, POST /op/{field}, is AWS_IAM-authorized and a Lambda proxy (AWS_PROXY) to the Workflow API function, which parses the body itself, answers BadRequest when it is not JSON or when arguments or input is not an object, and validates each operation's input before acting on it. An API Gateway request validator adds nothing for that opaque proxy payload. Same disposition as the host REST API's HttpApi in nested/api-resolvers/template.yaml. |
| security-matrix | `API-GW-001` | `nested/workflows/template.yaml` | Accepted (scanner limitation): the stage DOES configure AccessLogSetting with a DestinationArn (WorkflowsIamApiAccessLogGroup, KMS-encrypted, RetentionInDays=LogRetentionDays) and a JSON Format (caller ARN, operation, status, latency; never a body), wrapped in Fn::If [EnableApiAccessLogs] (on at LogLevel INFO/DEBUG), because a REST API stage refuses an access log setting until the Region's API Gateway CloudWatch role is set, which the API resolver stack does under the same condition. SRT's security-matrix cannot resolve Fn::If. Same disposition as the host REST API's HttpApiStage in nested/api-resolvers/template.yaml. |
| security-matrix | `API-GW-003` | `nested/workflows/template.yaml` | Accepted: this is the service-to-service route of the Workflow API, not a public endpoint. Its only method is AWS_IAM-authorized and the REST API's resource policy allows execute-api:Invoke only to principals of this account, so API Gateway rejects an unsigned request, or one signed by another account, before the function runs; the function then admits only roles registered with a service role. The stage is throttled (25 requests/s, burst 50). The host's WAF is an IPv4 allowlist for browser users (WAFAllowedIPv4Ranges) and would refuse the AWS-hosted services that call this API, so it is not attached here. |
| security-matrix | `API-GW-006` | `nested/workflows/template.yaml` | Accepted (scanner limitation): the stage's MethodSettings for ResourcePath '/*' HttpMethod '*' set LoggingLevel to !If [EnableApiAccessLogs, ERROR, OFF] with DataTraceEnabled false, writing to WorkflowsIamApiExecutionLogGroup (KMS-encrypted, with retention). It is conditional because execution logging needs the Region's API Gateway CloudWatch role, set by the API resolver stack under the same condition, and ERROR-only because INFO would echo request and response payloads. SRT cannot resolve Fn::If. Same disposition as the host REST API's HttpApiStage in nested/api-resolvers/template.yaml. |
