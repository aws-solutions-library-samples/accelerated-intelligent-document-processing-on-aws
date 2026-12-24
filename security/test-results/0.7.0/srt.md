# SRT — SAST & Dependency Scan

Static analysis (Bandit, Semgrep, Checkov), dependency inventory (Syft), and the security-matrix review, aggregated by the [Sample Security Review Tool](https://github.com/aws-samples/sample-security-review-tool). The gate is HIGH findings that are **open or reopened** (i.e. not suppressed or resolved) and not scoped out of it by the rule in `scripts/srt/ci_paths.py`; lower tiers are reported as counts (they are dominated by tracked third-party/vendored code).

## Summary

- **Gate (open/reopened HIGH findings):** PASS ✅
- **CI-visible findings:** 88053
- **Scoped out of the gate:** 199 identifier-name finding(s) (Bandit B105/B106) in test code no deployment artifact is built from — listed below, reported at Bandit's own severity
- **Source:** live scan results (`.srt/issues.json`)

## Analyzers executed

Each analyzer SRT ran, what it covers, and its contribution to the CI-visible findings.

| Analyzer | Coverage | Findings | HIGH |
|----------|----------|---------:|-----:|
| Bandit | Python SAST | 87523 | 201 |
| Checkov | IaC / CloudFormation misconfig | 183 | 1 |
| Semgrep | multi-language SAST | 239 | 1 |
| security-matrix | AWS security-control review (SRT rules) | 108 | 99 |

## Findings by priority × status

| Priority | Open | resolved | suppressed | Total |
|----------|------:|------:|------:|------:|
| HIGH | 199 | 6 | 97 | 302 |
| MEDIUM | 350 | 0 | 0 | 350 |
| LOW | 87389 | 0 | 0 | 87389 |
| INFO | 12 | 0 | 0 | 12 |

## HIGH findings by check (disposition)

Every HIGH check-ID flagged, with how many are in each status. A green gate means every one of them is either resolved, suppressed, or an identifier-name finding scoped out of the gate (see the section below and the Summary count above).

| Source | Check | Open | resolved | suppressed |
|--------|-------|--:|--:|--:|
| Bandit | `B105` | 142 | 0 | 0 |
| Bandit | `B106` | 57 | 0 | 0 |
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
| security-matrix | `DDB-002` | 0 | 0 | 30 |
| security-matrix | `EC2-002` | 0 | 0 | 3 |
| security-matrix | `ECS-002` | 0 | 0 | 1 |
| security-matrix | `ECS-005` | 0 | 0 | 2 |
| security-matrix | `ECS-006` | 0 | 0 | 1 |
| security-matrix | `IAM-009` | 0 | 0 | 1 |
| security-matrix | `KMS-007` | 0 | 0 | 6 |
| security-matrix | `LAMBDA-002` | 0 | 0 | 2 |
| security-matrix | `LAMBDA-004` | 0 | 0 | 6 |
| security-matrix | `LAMBDA-005` | 0 | 1 | 0 |
| security-matrix | `LAMBDA-011` | 0 | 0 | 10 |
| security-matrix | `LAMBDA-012` | 0 | 1 | 7 |
| security-matrix | `LAMBDA-015` | 0 | 0 | 3 |
| security-matrix | `S3-001` | 0 | 0 | 4 |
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
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/bda/test_bda_blueprint_creator.py` | 535 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/bedrock/test_retry_ladder_bounds.py` | 98 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/classification/test_packet_granularity.py` | 2573 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/classification/test_packet_granularity.py` | 2611 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/config/test_hook_only_raw_writers.py` | 100 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/discovery/test_discovery_save_lease.py` | 56 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/discovery/test_rules_discovery_policy_group.py` | 79 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/evaluation/test_model_call_errors_with_lambda_hook.py` | 267 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/evaluation/test_semantic_embedding_cache.py` | 94 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/extraction/test_agentic_throttle_is_retried_once.py` | 66 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/lambdas/test_abort_test_run_stops_documents.py` | 78 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/lambdas/test_agentcore_mcp_handler_scope.py` | 164 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/lambdas/test_notifications_resolver.py` | 39 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/lambdas/test_processresults_reprocess_keeps_finished_review.py` | 199 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/lambdas/test_reprocess_keeps_every_section.py` | 198 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/lambdas/test_reviewer_list_released_review.py` | 326 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/lambdas/test_test_run_send_to_review_keeps_finished_review.py` | 208 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/ocr/test_textract_insights_ocr.py` | 245 |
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
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/test_testset_deployers.py` | 109 |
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
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/workflows/test_documents.py` | 64 |
| Bandit | `B105` | `lib/idp_common_pkg/tests/unit/workflows/test_principal_from_id_token.py` | 48 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/workflows/test_principal_from_id_token.py` | 85 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/workflows/test_tasks.py` | 551 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/workflows/test_tasks.py` | 552 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/workflows/test_tasks.py` | 817 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/workflows/test_tasks.py` | 1041 |
| Bandit | `B106` | `lib/idp_common_pkg/tests/unit/workflows/test_tasks.py` | 1178 |
| Bandit | `B105` | `lib/idp_feature_sdk/tests/aws_hermetic.py` | 79 |
| Bandit | `B105` | `lib/idp_feature_sdk/tests/test_deploy_template_parameters.py` | 43 |
| Bandit | `B105` | `lib/idp_feature_sdk/tests/test_deploy_template_parameters.py` | 330 |
| Bandit | `B105` | `lib/idp_feature_sdk/tests/test_deploy_template_parameters.py` | 331 |
| Bandit | `B106` | `lib/idp_sdk/tests/unit/test_batch_delete_selector_failure.py` | 52 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_document_history.py` | 138 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_mcp_operation.py` | 26 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_mcp_operation.py` | 124 |
| Bandit | `B106` | `lib/idp_sdk/tests/unit/test_remote_arm64_builder.py` | 47 |
| Bandit | `B106` | `lib/idp_sdk/tests/unit/test_review_queue_operations.py` | 117 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_review_queue_operations.py` | 120 |
| Bandit | `B106` | `lib/idp_sdk/tests/unit/test_review_queue_operations.py` | 163 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_tenancy_operations.py` | 715 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_tenancy_operations.py` | 1032 |
| Bandit | `B106` | `lib/idp_sdk/tests/unit/test_terraform_deploy.py` | 3865 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_terraform_kept_parameters.py` | 330 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_terraform_migrate.py` | 1602 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_terraform_migrate.py` | 1648 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_terraform_migrate.py` | 1650 |
| Bandit | `B106` | `lib/idp_sdk/tests/unit/test_terraform_stack.py` | 233 |
| Bandit | `B105` | `lib/idp_sdk/tests/unit/test_ui_api.py` | 137 |
| Bandit | `B105` | `scripts/sdlc/tests/test_api_security_cases.py` | 2138 |
| Bandit | `B105` | `scripts/sdlc/tests/test_api_security_cases.py` | 2292 |
| Bandit | `B105` | `scripts/sdlc/tests/test_continuum_pentest.py` | 34 |
| Bandit | `B105` | `scripts/sdlc/tests/test_continuum_pentest_run.py` | 276 |
| Bandit | `B106` | `scripts/sdlc/tests/test_crawler_teardown.py` | 55 |
| Bandit | `B105` | `scripts/sdlc/tests/test_deployer_policy_host_values_read.py` | 168 |
| Bandit | `B105` | `scripts/sdlc/tests/test_edge_sweep.py` | 407 |
| Bandit | `B105` | `scripts/sdlc/tests/test_edge_sweep.py` | 436 |
| Bandit | `B105` | `scripts/sdlc/tests/test_failure_agent.py` | 41 |
| Bandit | `B105` | `scripts/sdlc/tests/test_failure_agent.py` | 42 |
| Bandit | `B105` | `scripts/sdlc/tests/test_failure_agent.py` | 304 |
| Bandit | `B105` | `scripts/sdlc/tests/test_failure_agent.py` | 307 |
| Bandit | `B105` | `scripts/sdlc/tests/test_failure_agent.py` | 309 |
| Bandit | `B105` | `scripts/sdlc/tests/test_failure_agent.py` | 456 |
| Bandit | `B105` | `scripts/sdlc/tests/test_inbox_live_check.py` | 198 |
| Bandit | `B105` | `scripts/sdlc/tests/test_inbox_live_check.py` | 199 |
| Bandit | `B105` | `scripts/sdlc/tests/test_jobs_api_probe.py` | 503 |
| Bandit | `B105` | `scripts/sdlc/tests/test_nightly_notification.py` | 396 |
| Bandit | `B105` | `scripts/sdlc/tests/test_sandbox_network_probe.py` | 434 |
| Bandit | `B106` | `scripts/sdlc/tests/test_stack_delete_order.py` | 53 |
| Bandit | `B105` | `scripts/sdlc/tests/test_terraform_migration_test.py` | 94 |
| Bandit | `B105` | `scripts/sdlc/tests/test_terraform_migration_test.py` | 550 |
| Bandit | `B105` | `scripts/sdlc/tests/test_terraform_migration_test.py` | 1254 |
| Bandit | `B105` | `scripts/sdlc/tests/test_terraform_no_cloudformation_test.py` | 123 |
| Bandit | `B105` | `scripts/sdlc/tests/test_terraform_no_cloudformation_test.py` | 124 |
| Bandit | `B105` | `scripts/sdlc/tests/test_terraform_no_cloudformation_test.py` | 125 |
| Bandit | `B105` | `scripts/sdlc/tests/test_terraform_no_cloudformation_test.py` | 129 |
| Bandit | `B105` | `scripts/sdlc/tests/test_terraform_no_cloudformation_test.py` | 130 |
| Bandit | `B105` | `scripts/sdlc/tests/test_terraform_no_cloudformation_test.py` | 133 |
| Bandit | `B105` | `scripts/sdlc/tests/test_terraform_no_cloudformation_test.py` | 174 |
| Bandit | `B105` | `scripts/sdlc/tests/test_terraform_no_cloudformation_test.py` | 177 |
| Bandit | `B105` | `scripts/sdlc/tests/test_terraform_parity_run.py` | 41 |
| Bandit | `B105` | `scripts/sdlc/tests/test_ux_nightly_update.py` | 46 |
| Bandit | `B105` | `scripts/security/tests/test_dep_steward.py` | 1128 |
| Bandit | `B105` | `scripts/security/tests/test_dep_steward.py` | 1189 |
| Bandit | `B105` | `scripts/tests/gate_premises.py` | 722 |
| Bandit | `B105` | `scripts/tests/test_ai_mr_review.py` | 3607 |
| Bandit | `B105` | `scripts/tests/test_ai_mr_review.py` | 3823 |
| Bandit | `B105` | `scripts/tests/test_ai_mr_review.py` | 4381 |
| Bandit | `B105` | `scripts/tests/test_ai_ux_test_stories.py` | 3216 |
| Bandit | `B105` | `scripts/tests/test_ai_ux_translation_review.py` | 46 |
| Bandit | `B105` | `scripts/tests/test_ai_ux_translation_review.py` | 71 |
| Bandit | `B105` | `scripts/tests/test_ai_ux_translation_review.py` | 169 |
| Bandit | `B105` | `scripts/tests/test_ai_ux_translation_review.py` | 170 |
| Bandit | `B105` | `scripts/tests/test_document_history_wiring.py` | 66 |
| Bandit | `B105` | `scripts/tests/test_iam_privilege_escalation.py` | 1944 |
| Bandit | `B105` | `scripts/tests/test_review_routing_live_check.py` | 3391 |
| Bandit | `B105` | `scripts/tests/test_review_routing_live_check.py` | 3392 |
| Bandit | `B106` | `scripts/tests/test_rollup_feature_stack_discovery.py` | 148 |
| Bandit | `B105` | `scripts/tests/test_scope_lookup_fail_closed.py` | 1738 |
| Bandit | `B105` | `scripts/tests/test_test_pool.py` | 326 |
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
| Bandit | `B105` | `scripts/tests/test_vpc_endpoint_inventory.py` | 107 |
| Bandit | `B105` | `scripts/tests/ui_page_operations.py` | 862 |
| Bandit | `B105` | `scripts/tests/ui_page_operations.py` | 866 |
| Bandit | `B105` | `scripts/tests/ui_page_operations.py` | 871 |
| Bandit | `B105` | `scripts/tests/ui_page_operations.py` | 878 |
| Bandit | `B105` | `terraform/translator/tests/test_offline_templates.py` | 981 |

## Suppressed HIGH findings (accepted risk / scanner limitation)

Each carries a recorded justification; the authoritative register is `scripts/srt/issues.json`.

| Source | Check | Path | Justification |
|--------|-------|------|---------------|
| security-matrix | `KMS-007` | `notebooks/examples/demo-lambda/template.yml` | Accepted: KMS key event monitoring (CloudTrail/EventBridge/alarms) is account-level infrastructure owned by the deploying customer, out of scope for the solution template. |
| security-matrix | `DDB-002` | `patterns/unified/template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. |
| security-matrix | `EC2-002` | `scripts/sdlc/cfn/sdlc-iam-role.yml` | Accepted: BuilderRole is SDLC pipeline scaffolding for dev accounts and intentionally broad to build/publish all solution artifacts. |
| security-matrix | `S3-001` | `scripts/sdlc/cfn/s3-sourcecode.yml` | Accepted: SDLC bootstrap scaffolding deployed in dev accounts; access logging omitted for short-lived pipeline source bucket. |
| security-matrix | `S3-008` | `scripts/sdlc/cfn/s3-sourcecode.yml` | Accepted: SDLC pipeline scaffolding bucket in solution-builder dev accounts; retention of pipeline source/artifact objects is the pipeline owner's decision, and a lifecycle policy here is cost optimization rather than a security control. |
| security-matrix | `S3-001` | `scripts/sdlc/cfn/remote-gate-runner.yml` | Accepted: developer-tooling staging bucket for the remote gate runner, deployed by hand in a development account and not part of the product. It holds uploaded copies of this public repository's working tree and the resulting test reports, every object expires after 3 days, public access is blocked and non-TLS access is denied, and only the stack's CodeBuild role and the developers' own account credentials can reach it; an access log bucket would outlive every object it records. |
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
| security-matrix | `LAMBDA-004` | `nested/bedrockkb/template.yaml` | Accepted: StartIngestionJobFunction is the handler of two CloudFormation custom resources in this stack and of nothing else (the web data source's schedule calls the Bedrock StartIngestionJob API directly, not this function), so it runs only during stack operations. This stack has no tracing switch: it declares no EnableXRayTracing parameter, the root stack passes it none, and none of its functions declares a tracing mode, so none of them is traced. Tracing this one function would need unconditional Active tracing, the only form LAMBDA-004 accepts, which no deployer could turn off. |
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
| security-matrix | `DDB-002` | `feature-platform/pii-anonymizer/template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. This table is the token vault and does hold real values (each token's spellings), so it is encrypted with the main stack's customer-managed key, read and written only by the tokenizer's role, expired by TTL after TokenizeRetentionDays. |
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
| security-matrix | `LAMBDA-015` | `feature-platform/decision-model-decider/template.yaml` | Scanner limitation: the ImageUri is !Sub of this stack's own ECRRepository (KMS-encrypted with the host's customer-managed key, ScanOnPush true, immutable tags, a repository policy limited to this account's functions), pinned by the digest of the image the publish built. The scanner cannot resolve the intrinsic to see that it is Amazon ECR. |
| security-matrix | `LAMBDA-015` | `nested/workflows/template.yaml` | Scanner limitation: the ImageUri is !Sub of the workflows stack's ImageRepositoryUri parameter with a digest, DmnEngineFunction's image pinned by sha256. The root stack passes it its own ImageRepository (Amazon ECR, KMS-encrypted with the stack's key, IMMUTABLE tags, scan on push from EnableECRImageScanning, a repository policy limited to this account's Lambda functions) or the customer ECR repository given as ExternalImageRepositoryUri, which the root's image bootstrap verifies holds every digest. The parameter's AllowedPattern admits only an ECR repository URI. The scanner cannot resolve the parameter to see that it is Amazon ECR. |
| security-matrix | `LAMBDA-015` | `nested/bedrockkb/template.yaml` | Scanner limitation: the ImageUri is !Sub of the knowledge-base stack's ImageRepositoryUri parameter with a digest, StartIngestionJobFunction's image pinned by sha256. The root stack passes it its own ImageRepository (Amazon ECR, KMS-encrypted with the stack's key, IMMUTABLE tags, scan on push from EnableECRImageScanning, a repository policy limited to this account's Lambda functions) or the customer ECR repository given as ExternalImageRepositoryUri, which the root's image bootstrap verifies holds every digest. The parameter's AllowedPattern admits only an ECR repository URI. The scanner cannot resolve the parameter to see that it is Amazon ECR. |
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
| security-matrix | `LAMBDA-004` | `template.yaml` | Accepted (scanner limitation, measured): ImageBootstrapFunction is the CloudFormation custom-resource handler of ImageBootstrapPreflight, ImageBootstrap and <REQUEST_ID> only (plus its own asynchronous continuation invocations of a long copy); it runs during stack operations and serves no request path. LAMBDA-004 evaluates only AWS::Lambda::Function resources (so the template's AWS::Serverless::Function resources, with `Tracing: !If [EnableXRayTracingCondition, Active, PassThrough]`, are never checked by it) and reports every TracingConfig whose Mode is not the literal string 'Active'. Measured on 2026-12-18 with SRT v1.1.0 in the CI image python:3.13-bookworm on a clean clone: giving this function `TracingConfig: {Mode: !If [EnableXRayTracingCondition, Active, PassThrough]}`, with AWSXrayWriteOnlyAccess attached to ImageBootstrapRole under the same condition, still produced this finding, with only its fix text changed to "Set TracingConfig.Mode to 'Active'". DmnEngineFunction in nested/workflows/template.yaml carries that conditional form and is reported the same way. The only form that passes is unconditional Active tracing with an unconditional X-Ray grant, which would override a deployer's EnableXRayTracing=false for this one function, so the function declares no TracingConfig. |
| security-matrix | `LAMBDA-011` | `template.yaml` | Accepted: ImageBootstrapFunction runs only as the handler of the ImageBootstrapPreflight, ImageBootstrap and <REQUEST_ID> custom resources, during a stack create, update or delete, plus its own asynchronous continuation invocations of a long copy. There is no steady-state traffic for an Errors, Throttles or Duration alarm to watch between stack operations. How a failure surfaces depends on how it happens. An error the handler catches is answered FAILED, which fails the stack operation and names the reason in its events, except in two cases where it answers SUCCESS on purpose: a Delete always succeeds, and during any UPDATE_ROLLBACK* stack status a copy or verify error is logged and answered with SUCCESS so that the rollback completes (the previous generation's images are kept). A Lambda timeout, or a continuation invocation that is throttled or lost, sends no response at all, so it surfaces only as the custom resource's generic timeout once CloudFormation stops waiting (ServiceTimeout 3600 s on ImageBootstrap, CloudFormation's default on the other two), with the cause in the function's log group. |
| security-matrix | `LAMBDA-011` | `feature-platform/confbench-testset/template.yaml` | Accepted: this extension stack's ImageBootstrapFunction runs only as the handler of its ImageBootstrap custom resource, during a stack create, update or delete, plus its own asynchronous continuation invocations of a long copy, so there is no steady-state traffic for an alarm to watch. An error it catches is answered FAILED and names the reason in the stack's events (a Delete always succeeds, and a copy error during an UPDATE_ROLLBACK* status is answered SUCCESS so the rollback completes); a timeout surfaces as the custom resource's ServiceTimeout (3600 s), with the cause in the function's log group. |
| security-matrix | `LAMBDA-004` | `feature-platform/decision-model-decider/template.yaml` | Accepted (scanner limitation, measured): the decider extension's ImageBootstrapFunction is the CloudFormation custom-resource handler of its ImageBootstrap only (plus its own continuation invocations of a long copy) and serves no request path. The template's tracing is a parameter, EnableXRayTracing, which every other function follows through Globals; LAMBDA-004 reports every TracingConfig whose Mode is not the literal 'Active' (measured for the main stack's bootstrap on 2026-12-18), so a conditional TracingConfig would not clear it and an unconditional one would override a deployer's EnableXRayTracing=false. The other extensions trace every function unconditionally, and their bootstraps set TracingConfig Active instead of carrying this disposition. |
| security-matrix | `LAMBDA-011` | `feature-platform/decision-model-decider/template.yaml` | Accepted: this extension stack's ImageBootstrapFunction runs only as the handler of its ImageBootstrap custom resource, during a stack create, update or delete, plus its own asynchronous continuation invocations of a long copy, so there is no steady-state traffic for an alarm to watch. An error it catches is answered FAILED and names the reason in the stack's events (a Delete always succeeds, and a copy error during an UPDATE_ROLLBACK* status is answered SUCCESS so the rollback completes); a timeout surfaces as the custom resource's ServiceTimeout (3600 s), with the cause in the function's log group. |
| security-matrix | `LAMBDA-011` | `feature-platform/feature-template/template.yaml` | Accepted: this extension stack's ImageBootstrapFunction runs only as the handler of its ImageBootstrap custom resource, during a stack create, update or delete, plus its own asynchronous continuation invocations of a long copy, so there is no steady-state traffic for an alarm to watch. An error it catches is answered FAILED and names the reason in the stack's events (a Delete always succeeds, and a copy error during an UPDATE_ROLLBACK* status is answered SUCCESS so the rollback completes); a timeout surfaces as the custom resource's ServiceTimeout (3600 s), with the cause in the function's log group. |
| security-matrix | `LAMBDA-011` | `feature-platform/idp-data-generator/template.yaml` | Accepted: this extension stack's ImageBootstrapFunction runs only as the handler of its ImageBootstrap custom resource, during a stack create, update or delete, plus its own asynchronous continuation invocations of a long copy, so there is no steady-state traffic for an alarm to watch. An error it catches is answered FAILED and names the reason in the stack's events (a Delete always succeeds, and a copy error during an UPDATE_ROLLBACK* status is answered SUCCESS so the rollback completes); a timeout surfaces as the custom resource's ServiceTimeout (3600 s), with the cause in the function's log group. |
| security-matrix | `LAMBDA-011` | `feature-platform/pii-anonymizer/template.yaml` | Accepted: this extension stack's ImageBootstrapFunction runs only as the handler of its ImageBootstrap custom resource, during a stack create, update or delete, plus its own asynchronous continuation invocations of a long copy, so there is no steady-state traffic for an alarm to watch. An error it catches is answered FAILED and names the reason in the stack's events (a Delete always succeeds, and a copy error during an UPDATE_ROLLBACK* status is answered SUCCESS so the rollback completes); a timeout surfaces as the custom resource's ServiceTimeout (3600 s), with the cause in the function's log group. |
| security-matrix | `LAMBDA-011` | `feature-platform/sample-feature/template.yaml` | Accepted: this extension stack's ImageBootstrapFunction runs only as the handler of its ImageBootstrap custom resource, during a stack create, update or delete, plus its own asynchronous continuation invocations of a long copy, so there is no steady-state traffic for an alarm to watch. An error it catches is answered FAILED and names the reason in the stack's events (a Delete always succeeds, and a copy error during an UPDATE_ROLLBACK* status is answered SUCCESS so the rollback completes); a timeout surfaces as the custom resource's ServiceTimeout (3600 s), with the cause in the function's log group. |
| security-matrix | `LAMBDA-011` | `feature-platform/sample-health-insurance-review/template.yaml` | Accepted: this extension stack's ImageBootstrapFunction runs only as the handler of its ImageBootstrap custom resource, during a stack create, update or delete, plus its own asynchronous continuation invocations of a long copy, so there is no steady-state traffic for an alarm to watch. An error it catches is answered FAILED and names the reason in the stack's events (a Delete always succeeds, and a copy error during an UPDATE_ROLLBACK* status is answered SUCCESS so the rollback completes); a timeout surfaces as the custom resource's ServiceTimeout (3600 s), with the cause in the function's log group. |
| security-matrix | `LAMBDA-012` | `template.yaml` | Accepted (scanner false positive, measured): ImageBootstrapRole in template.yaml is the role of ImageBootstrapFunction alone. LAMBDA-012 matches execution roles by logical id across every template it scans, and each extension template declares a role of the same logical id, ImageBootstrapRole, for its own bootstrap in its own stack. Measured on 2026-12-19 with SRT in the CI image python:3.13-bookworm on a clean clone: the finding appeared on this function only when the extension templates gained their bootstrap. |
| security-matrix | `LAMBDA-012` | `feature-platform/confbench-testset/template.yaml` | Accepted (scanner false positive, measured): ImageBootstrapRole in feature-platform/confbench-testset/template.yaml is the execution role of that template's ImageBootstrapFunction alone, in that extension's own stack. Every extension template declares a role of that logical id, with the same statements, for its own bootstrap, and LAMBDA-012 compares roles across every template it scans: its finding reads 'sharing role GetAtt:ImageBootstrapRole with .', naming no other function. Measured on 2026-12-19 with SRT in the CI image python:3.13-bookworm on clean clones: the finding appears on extension bootstraps, and on none before the extension templates gained a bootstrap. Which ones it flags varies between runs on identical templates and the same SRT release (v1.1.0): of four runs on 2026-12-19, two flagged confbench-testset's bootstrap and two did not. Without this entry, the runs that flag it fail the scan with an open HIGH finding. The decision-model-decider bootstrap has the same role shape and was flagged in none of the three runs that recorded it, so it carries no entry; a run that flags it fails the scan with an open HIGH LAMBDA-012 from this same scanner variation, not from a change to that template. |
| security-matrix | `LAMBDA-012` | `feature-platform/feature-template/template.yaml` | Accepted (scanner false positive, measured): ImageBootstrapRole in feature-platform/feature-template/template.yaml is the execution role of that template's ImageBootstrapFunction alone, in that extension's own stack. Every extension template declares a role of that logical id, with the same statements, for its own bootstrap, and LAMBDA-012 compares roles across every template it scans. Measured on 2026-12-19 with SRT in the CI image python:3.13-bookworm on clean clones: the finding appears on extension bootstraps, and on none before the extension templates gained a bootstrap. Which ones it flags varies between runs on identical templates and the same SRT release (v1.1.0): of four runs on 2026-12-19, two flagged confbench-testset's bootstrap and two did not. |
| security-matrix | `LAMBDA-012` | `feature-platform/idp-data-generator/template.yaml` | Accepted (scanner false positive, measured): ImageBootstrapRole in feature-platform/idp-data-generator/template.yaml is the execution role of that template's ImageBootstrapFunction alone, in that extension's own stack. Every extension template declares a role of that logical id, with the same statements, for its own bootstrap, and LAMBDA-012 compares roles across every template it scans. Measured on 2026-12-19 with SRT in the CI image python:3.13-bookworm on clean clones: the finding appears on extension bootstraps, and on none before the extension templates gained a bootstrap. Which ones it flags varies between runs on identical templates and the same SRT release (v1.1.0): of four runs on 2026-12-19, two flagged confbench-testset's bootstrap and two did not. |
| security-matrix | `LAMBDA-012` | `feature-platform/pii-anonymizer/template.yaml` | Accepted (scanner false positive, measured): ImageBootstrapRole in feature-platform/pii-anonymizer/template.yaml is the execution role of that template's ImageBootstrapFunction alone, in that extension's own stack. Every extension template declares a role of that logical id, with the same statements, for its own bootstrap, and LAMBDA-012 compares roles across every template it scans. Measured on 2026-12-19 with SRT in the CI image python:3.13-bookworm on clean clones: the finding appears on extension bootstraps, and on none before the extension templates gained a bootstrap. Which ones it flags varies between runs on identical templates and the same SRT release (v1.1.0): of four runs on 2026-12-19, two flagged confbench-testset's bootstrap and two did not. |
| security-matrix | `LAMBDA-012` | `feature-platform/sample-feature/template.yaml` | Accepted (scanner false positive, measured): ImageBootstrapRole in feature-platform/sample-feature/template.yaml is the execution role of that template's ImageBootstrapFunction alone, in that extension's own stack. Every extension template declares a role of that logical id, with the same statements, for its own bootstrap, and LAMBDA-012 compares roles across every template it scans. Measured on 2026-12-19 with SRT in the CI image python:3.13-bookworm on clean clones: the finding appears on extension bootstraps, and on none before the extension templates gained a bootstrap. Which ones it flags varies between runs on identical templates and the same SRT release (v1.1.0): of four runs on 2026-12-19, two flagged confbench-testset's bootstrap and two did not. |
| security-matrix | `LAMBDA-012` | `feature-platform/sample-health-insurance-review/template.yaml` | Accepted (scanner false positive, measured): ImageBootstrapRole in feature-platform/sample-health-insurance-review/template.yaml is the execution role of that template's ImageBootstrapFunction alone, in that extension's own stack. Every extension template declares a role of that logical id, with the same statements, for its own bootstrap, and LAMBDA-012 compares roles across every template it scans. Measured on 2026-12-19 with SRT in the CI image python:3.13-bookworm on clean clones: the finding appears on extension bootstraps, and on none before the extension templates gained a bootstrap. Which ones it flags varies between runs on identical templates and the same SRT release (v1.1.0): of four runs on 2026-12-19, two flagged confbench-testset's bootstrap and two did not. |
| security-matrix | `DDB-002` | `feature-platform/main-stack-extensions/template.yaml` | Accepted: CloudTrail DynamoDB data-plane logging is an account-level control (trail + log bucket) owned by the deploying customer; the solution template cannot assume or create account-wide trails. The table holds run status rows of the extension Terraform runner, no document data. |
| security-matrix | `ECS-005` | `feature-platform/main-stack-extensions/template.yaml` | Accepted: the one '*' is ecr:GetAuthorizationToken, which supports no resource-level permission; the image pull actions are scoped to the host's image repository and the log writes to the runner's log group. |
| security-matrix | `ECS-005` | `feature-platform/main-stack-extensions/template.yaml` | Accepted: the '*' statements are the actions that support no resource-level permission (ec2 Describe*, logs:DescribeLogGroups, the log-delivery actions, states:ListStateMachines) and two explicit Denies (iam:DeleteRolePermissionsBoundary, sts:AssumeRole*). Every write is scoped to <MainStackName>-feature-* names and to resources tagged idp:extension-runner=<MainStackName> (docs/feature-platform.md, Extensions on a Terraform host). |
| security-matrix | `ECS-006` | `feature-platform/main-stack-extensions/template.yaml` | Accepted: as ECS-005 for this role; the wildcard statements are read-only describe/list actions without resource-level support, and Denies. |
| security-matrix | `ECS-002` | `feature-platform/main-stack-extensions/template.yaml` | Accepted: the container environment holds resource names (buckets, table, host name), a KMS key ARN and a permissions-boundary ARN, none of them a secret; the task reads no credential from its environment. |
| security-matrix | `S3-001` | `feature-platform/main-stack-extensions/template.yaml` | Accepted: the bucket logs to the host's logging bucket (LoggingConfiguration DestinationBucketName !Ref LoggingBucketName, under HasLoggingBucket); the parent template always passes its LoggingBucket, and the check does not read the condition. TLS-only policy, versioning, KMS with the host key and public access blocks are set. |
| security-matrix | `DDB-002` | `scripts/test_pool/lease_table.yml` | Accepted: developer tooling, not part of the solution. LeaseTable holds only pool-account leases (account id, holder, purpose, expiry) in the developer's own dev account; CloudTrail data-plane logging is an account-level trail that account's owner decides on, and this template must not create an account-wide trail. |
