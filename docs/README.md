---
title: "GenAIIDP Documentation"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# GenAIIDP Documentation

This is the index of the GenAI Intelligent Document Processing documentation, in the
same groups and order as the [documentation site][site]. Start with **Get Started**,
use **Guides** for a task, **Concepts** to understand how the solution works, and
**Reference** to look something up.

[site]: https://aws-solutions-library-samples.github.io/accelerated-intelligent-document-processing-on-aws/

<!-- Generated from docs-site/astro.config.mjs by `make docs-index`. Do not edit by hand. -->

## Overview

- [Welcome](https://aws-solutions-library-samples.github.io/accelerated-intelligent-document-processing-on-aws/)
- [IDP in Action](./idp-in-action.md) - An illustrated tour of the main features, with an overview video and feature walkthroughs
- [Demo Videos](./demo-videos.md) - Comprehensive collection of feature demonstration videos
- [Blogs, Customer Stories & Research](./references.md) - AWS blog deep-dives into the accelerator, independent analyst reports, customer references with real-world metrics, and peer-reviewed research papers
- [Hands-on Workshops](./workshops.md) - The GenAI IDP Workshop on AWS Workshop Studio and the self-guided Amazon Quick integration workshop
- [Solution Profile](./solution-profile.md) - The versioned, machine-readable description of the accelerator attached to each release: what it does, where it stops, how to extend it and how to judge fit
- [Fit Check](./fit-check.md) - Run sample documents through a deployed stack with `idp-cli fit-check` and get a structured report of classes, field confidence, observed limitations, latency and estimated cost

## Get Started

- [Get Started](./get-started.md) - From an empty account to processing your own documents in production, step by step
- [Deployment](./deployment.md) - Build, publish, deploy, and test instructions
- [Configuration Assistant (Quick Start)](./quick-start.md) - Cold-start configuration authoring for new deployments (chat widget + `idp-cli bootstrap`)
- [Measure, Tune, Re-measure](./measure-tune-remeasure.md) - Scoring a configuration on your own documents, changing one setting, and telling a real difference from run-to-run variation

## Guides

- **Deployment Options**
  - [AI-Guided Deployment Walkthrough](./idp-deployment-ai-guide.md) - A system prompt to paste into an AI assistant that walks you through choosing deployment parameters one question at a time
  - [Headless Deployment](./headless-deployment.md) - Backend-only deployment (no Web UI, no UI REST API, no Cognito, no WAF) — for API-only / pipeline integrations in Commercial regions or GovCloud
  - [Terraform Deployment (Experimental)](./terraform.md) - Experimental: deploy the generated Terraform module with Terraform or OpenTofu, or with `idp-cli deploy --terraform`
  - [Migrating from genai-idp-terraform](./terraform-migration.md) - Move a deployment of the separate `awslabs/genai-idp-terraform` repository onto the built-in module in place, keeping its data and users
  - [API Gateway Hosting](./apigateway-hosting.md) - Serve the full Web UI from the existing API Gateway REST API (S3 proxy), within a VPC when combined with `ApiGatewayVisibility=PRIVATE` (alternative to CloudFront)
  - [Private Network Deployment](./deployment-private-network.md) - Runbook for a fully private or air-gapped deployment
  - [VPC-Secured Mode](./vpc-secured-mode.md) - Running the solution in a VPC-secured environment for network isolation
  - [Cross-Account Bedrock](./cross-account-bedrock.md) - Route all Bedrock invocations through a centralized hub account via STS AssumeRole
  - **GovCloud**
    - [Deployment](./govcloud-deployment.md) - Deploy to GovCloud with the full Web UI (`--govcloud`) or headless (`--headless`)
    - [Architecture](./govcloud-architecture.md) - Services removed vs. retained, limitations, and workarounds
    - [Operations](./govcloud-operations.md) - Monitoring, troubleshooting, and best practices
    - [Batch API](./govcloud-batch-api.md) - API reference, authentication, and bastion tunnel setup
- **Configure Document Types**
  - [Configuration Profiles](./configuration-profiles.md) - Managing multiple named configurations and their revision history
  - [Configuration Versions (renamed)](./configuration-versions.md) - Moved to Configuration Profiles
  - [Configuration Best Practices](./idp-configuration-best-practices.md) - Guidelines for effective configuration design
  - [Discovery](./discovery.md) - Pattern-neutral discovery process and BDA blueprint automation
  - [Policy Discovery](./policy-discovery.md) - Extract business rules from policy documents into a configuration profile for rule validation
  - [Few-Shot Examples](./few-shot-examples.md) - Implementing few-shot examples for improved accuracy
  - [Schema Enforcement](./schema-enforcement.md) - Make the extraction reply match the document schema: Bedrock structured outputs or a forced tool call
  - [Rule Validation](./rule-validation.md) - Business rule validation and compliance checking
  - [Z3 Rule Validation Engine](./rule-validation-z3.md) - Deterministic, formal rule validation with the Z3 theorem prover, routed per rule alongside the LLM engine
  - [Missing Page Handling](./missing-page-handling.md) - Telling a legitimately omitted page apart from an empty field on sparsely populated forms
  - [OCR Image Sizing Guide](./ocr-image-sizing-guide.md) - Optimizing image sizes for OCR processing
  - [Languages](./languages.md) - Multi-language support
- **Improve Accuracy**
  - [Evaluation Framework](./evaluation.md) - Accuracy assessment system powered by Stickler
  - [Enhanced Reporting](./evaluation-enhanced-reporting.md) - Advanced evaluation reports with field-level comparisons
  - [Test Studio](./test-studio.md) - Interactive testing with curated datasets
  - [Creating Custom Test Sets](./creating-custom-test-sets.md) - End-to-end workflow for building a test set with ground truth from scratch
  - [MLflow Experiment Tracking](./mlflow-integration.md) - Optional logging of test-run metrics and configuration to Amazon SageMaker with MLflow
  - [Decision Models](./decision-models.md) - Classify sections with a decision model that returns a probability for every class
  - [Nova Fine-Tuning](./nova-finetuning.md) - Fine-tuning Amazon Nova models for IDP tasks
  - [Custom Model Fine-Tuning](./custom-model-finetuning.md) - Fine-tuning Nova models for document classification with the accelerator
- **Human Review**
  - [Human-in-the-Loop Review](./human-review.md) - Human review workflows with built-in review system
  - [Review Queues](./review-queues.md) - System-wide review queues: creating queues, assigning work to Annotators, review outcomes, the review status contract
  - [Review Routing](./review-routing.md) - Routing rules that decide whether a processed document is reviewed and in which review queue; testing a table; DMN XML export and import
- **Web UI and Agents**
  - [Web UI](./web-ui.md) - Web interface features and usage
  - [Agent Analysis](./agent-analysis.md) - Natural language analytics and data visualization feature
  - [Agent Companion Chat](./agent-companion-chat.md) - Conversational agent for document analysis
  - [Code Intelligence](./code-intelligence.md) - Chat bot for asking questions about the IDP code base and features
  - [Knowledge Base](./knowledge-base.md) - Document knowledge base query feature
  - [Section Search](./section-search.md) - Find sections by what their pages look like, from an embedding of every classified section kept in an Amazon S3 Vectors index
  - [Error Analyzer](./error-analyzer.md) - AI-powered error diagnosis
  - [Version Update Indicator](./version-update-indicator.md) - How the Web UI surfaces an "Update available" badge when a newer published template is available on the public artifacts bucket.
- **Integrate**
  - [Post-Processing Lambda Hook](./post-processing-lambda-hook.md) - Custom downstream processing integration
  - [Document Status Events](./document-status-events.md) - The EventBridge event published after a document's final status is written
  - [Lambda Hook Inference](./lambda-hook-inference.md) - Custom LLM integration via Lambda hooks
  - [Document Attributes](./document-attributes.md) - Attach caller-supplied key-value attributes (account id, claim number) at upload and get them back with the results
  - [Document Versions](./document-versions.md) - Each processing run of a document is kept as a version, so reprocessing or re-uploading does not lose prior results
  - [MCP Server](./mcp-server.md) - Model Context Protocol integration for external applications
  - [MCP Connector](./mcp-connector.md) - Local tool that connects IDE-based AI coding assistants to the solution's MCP server
  - [Custom MCP Agent](./custom-MCP-agent.md) - Integrating external MCP servers for custom tools and capabilities
- **Operate**
  - [Monitoring](./monitoring.md) - Monitoring and logging capabilities
  - [Troubleshooting](./troubleshooting.md) - Troubleshooting and performance guides
  - [Capacity Planning](./capacity-planning.md) - Performance optimization and resource scaling guidance
  - [Cost Calculator](./cost-calculator.md) - Framework for estimating solution costs
  - [Circuit Breaker](./circuit-breaker.md) - Automatic protection from cascading failures during Bedrock outages
  - [Reporting Database](./reporting-database.md) - Analytics database for evaluation metrics and metering data
  - [Reporting SQL Layer](./reporting-sql-layer.md) - Athena rollup tables over the raw metering data for cost and volume questions across wide time ranges
  - [AWS Context](./aws-context.md) - Connecting the reporting database to AWS Context, for principals entitled to the whole database
  - [Data Mart Migration Runbook](./data-mart-migration-runbook.md) - Operating the state machine that repopulates the per-document rollup tables
- **Secure**
  - [Role-Based Access Control (RBAC)](./rbac.md) - Server-side role enforcement at the API layer, UI controls, and configuration-profile scoping
  - [External Identity Provider](./external-idp.md) - Federating sign-in from a SAML or OIDC identity provider through Amazon Cognito
  - [Multi-Tenant Isolation](./multi-tenancy.md) - Tenant declarations, strict isolation mode, and hardening a shared deployment in your own AWS environment
  - [Customer Managed KMS Key](./customer-managed-kms-key.md) - Encrypting a new deployment's data with a KMS key you supply, and the key policy it needs
  - [Malware Scanning](./malware-scanning.md) - Scanning incoming documents before they are processed
  - [Threat Model](./threat-model.md) - STRIDE threat model: trust boundaries, controls in place, residual risks and open items, and the currency gate that keeps it from going stale
  - [Well-Architected Review](./well-architected.md) - What the solution implements per pillar, plus a checklist template you fill in for your own deployment
- **Upgrade**
  - [v0.6.18 → v0.7.0 Migration](./migration-v0618-to-v070.md) - Every function a container image built at publish: the upgrade order with extensions, the pre-flight refusals and their remedies, publishing from source, the deployment service role, and Terraform
  - [v0.6.17 → v0.6.18 Migration](./migration-v0617-to-v0618.md) - The narrowed upload, discovery, revision label, Test Studio, PII Anonymizer and Jobs API behaviour, and what to do about each
  - [v0.6.16 → v0.6.17 Migration](./migration-v0616-to-v0617.md) - The renamed review operations, fields and actions, and the conditional action items of the release
  - [v0.6.15 → v0.6.16 Migration](./migration-v0615-to-v0616.md) - Review routing and run plans (workflow state names, hooks, the review status object, API and SDK changes, rollback), and the other behaviour changes an upgrade brings
  - [v0.6.12 → v0.6.13 Migration](./migration-v0612-to-v0613.md) - Classification settings nested by model call (config format 0.9)
  - [v0.5 → v0.6 Migration](./migration-v05-to-v06.md) - The standalone `assessment:` block folded into `extraction.confidence`, `extraction.geometry` and `hitl`
  - [v0.4 → v0.5 Migration](./migration-v04-to-v05.md) - Upgrading from v0.4.x to v0.5.x (Unified Pattern)
  - [Granular Assessment Retirement](./migration-granular-retirement.md) - What the retirement of granular assessment means for your configuration
  - [UI ⇄ Backend Transport (AppSync → REST)](./migration-appsync-to-rest.md) - How the REST transport reproduces what the UI previously got from AWS AppSync
  - [JSON Schema Migration](./json-schema-migration.md) - JSON Schema format guide and legacy migration details

## Concepts

- [Architecture](./architecture.md) - Detailed component architecture and data flow
- **Processing Modes**
  - [Pipeline Mode](./pattern-2.md) - Textract + Bedrock classification and extraction
  - [Blueprint Mode: Bedrock Data Automation](./pattern-1.md) - Bedrock Data Automation (BDA), the default Blueprint mode service: concepts and behavior
  - [Blueprint Mode: Amazon Textract Insights](./textract-insights.md) - the other Blueprint mode service, chosen with `blueprint_service: textract-insights`
- [Classification](./classification.md) - Customizing document classification
- [Extraction & Confidence](./extraction-and-confidence.md) - Extraction configuration, per-field confidence scoring, and bounding-box geometry (consolidates the former Extraction, Assessment, and Assessment Bounding Boxes guides)
- [Extraction (moved)](./extraction.md) - Moved to Extraction & Confidence
- [Assessment (moved)](./assessment.md) - Moved to Extraction & Confidence
- [Assessment Bounding Boxes (moved)](./assessment-bounding-boxes.md) - Moved to Extraction & Confidence
- [Workflows Design](./workflows-design.md) - The design decisions behind workflows, which run a business process as a case over document processing, DMN decisions and human judgment
- **IDP Fundamentals**
  - [How Document Processing Works](./idp-fundamentals/index.md) - The five problem sets that take a stack of documents to a database, and how to measure them
  - [Digitization (OCR)](./idp-fundamentals/digitization.md)
  - [Splitting and Section Classification](./idp-fundamentals/splitting-and-classification.md)
  - [Key Information Extraction](./idp-fundamentals/extraction.md)
  - [Confidence Assessment](./idp-fundamentals/confidence-assessment.md)
  - [Rule Validation](./idp-fundamentals/rule-validation.md)
  - [Benchmark Datasets](./idp-fundamentals/benchmark-datasets.md) - The datasets behind the measured results, and what each one measures
- **Benchmarks by Problem Set**
  - [How We Benchmark Configurations](./benchmark-guidance/index.md) - How each configuration choice is measured, and what we recommend
  - [Digitization (OCR)](./benchmark-guidance/digitization.md)
  - [Splitting and Section Classification](./benchmark-guidance/splitting-and-classification.md)
  - [Key Information Extraction](./benchmark-guidance/extraction.md)
  - [Confidence Assessment](./benchmark-guidance/confidence-assessment.md)
  - [Token Use and Cost](./benchmark-guidance/token-use.md)
  - [Marginal Cost of Error](./benchmark-guidance/marginal-cost-of-error.md) - Whether a more accurate configuration is worth its extra cost
  - [Benchmark Datasets](./benchmark-guidance/datasets.md) - The datasets these benchmarks run on, as Test Studio test sets
  - [Configuration Guidance](./benchmarking/config-guidance.md) - Measured guidance for choosing configuration options, from the benchmark suite
  - [Extraction Scaling Guide](./extraction-scaling-guide.md) - Simple vs advanced (agentic) mode limits by document/list size; where each hits limits and how to choose

## Reference

- [Configuration](./configuration.md) - Configuration and customization options
- [IDP CLI](./idp-cli.md) - Command line interface for batch processing and evaluation workflows
- [IDP SDK](./idp-sdk.md) - Python SDK for programmatic access
- [idp_common API Reference](./idpcommon-api-reference.md) - The core shared Python library: its services per pipeline step, the `Document` model and utilities
- [Workflow API](./workflows-api.md) - The Workflow API contract: every operation, its request and response, who may call it, and how it is reached
- [AWS Services & IAM Roles](./aws-services-and-roles.md) - AWS services used and IAM role requirements
- **Models and Regions**
  - [Service Tiers](./service-tiers.md) - Configurable service tier options
  - [OpenAI Models](./openai-models.md) - GPT-6 Astra via the Converse API (CRIS-only `us.`/`global.` IDs, agentic extraction, all regions) and GPT-5.4 / GPT-5.5 / GPT-5.6 (Sol/Terra/Luna) via the bedrock-mantle Responses API: the two-path split, support matrices, limitations, regions, caching, long-context pricing
  - [xAI Grok Models](./grok-models.md) - Grok 4.6 via the Converse API (CRIS-only `us.`/`global.` IDs): support matrix, agentic extraction, reasoning effort, tier and caching caveats
  - [EU Region Model Support](./eu-region-model-support.md) - Model availability in EU regions
  - [Canada (Central) Model Support](./canada-region-model-support.md) - Model availability and default model changes in ca-central-1

## Extensions

- [Feature Platform](./feature-platform.md) - The framework for installable extensions (preview): catalog, installation and runtime behavior
- [Feature Platform Developer Guide](./feature-platform-developer-guide.md) - How to build an extension and add it to the catalog
- [After Subscribing on AWS Marketplace](./marketplace-subscription-next-steps.md) - What to do next in your own AWS account after a Marketplace subscription
- **Available Extensions**
  - [Auto Optimizer (Beta)](./extensions/auto-optimizer.md) - Agentic optimization of a document processing configuration
  - [Decision Model: Strands Decider](./extensions/decision-model-decider.md) - Builds and deploys a decision model for section classification and extraction confidence
  - [IDP Monitor](./extensions/idp-monitor.md) - AI-assisted operations dashboard over the reporting data
  - [PII Anonymization](./extensions/pii-anonymizer.md) - Experimental PII redaction as a preprocessing hook
  - [Test Set - ConfBench](./extensions/confbench-testset.md) - Deploys the ConfBench benchmark into Test Studio on demand
  - [Test Set Generator](./extensions/idp-data-generator.md) - Generates labeled synthetic document test sets
  - [Sample: Document Status (feature add-on)](./extensions/sample-document-status.md) - The minimal feature add-on sample
  - [Sample: Health Insurance Review](./extensions/sample-health-insurance-review.md) - The use-case extension sample

## Contributing

- **Development Setup**
  - [Setup: Linux](./setup-development-env-linux.md) - Development environment setup for Linux
  - [Setup: macOS](./setup-development-env-macos.md) - Development environment setup for macOS
  - [Setup: WSL](./setup-development-env-WSL.md) - Development environment setup for Windows Subsystem for Linux
  - [Setup: Windows](./setup-development-env-windows.md) - Native Windows development environment setup
  - [Using Notebooks](./using-notebooks-with-idp-common.md) - Guide for using Jupyter notebooks with the IDP Common Library
- [Testing](./testing.md) - Every test layer and tier in this repo, what it proves, and whether CI runs it
- **Emulator Tests**
  - [Overview](./emulator-tests/index.md) - End-to-end tests that run this repository's templates and Lambda handlers on AWS's emulator in Docker, with no AWS account
  - [Run Your First Test](./emulator-tests/tutorial-run-your-first-test.md) - A guided first run: process a document on the emulator, break the code, see the test fail, and read why
  - [Add a Test](./emulator-tests/add-a-test.md) - Decide whether a change needs an emulator test, choose its folder, write it, and prove that it can fail
  - [Diagnose a Failure](./emulator-tests/diagnose-a-failure.md) - Find where an emulator test failed, and decide whether the product, the test or the emulator is wrong
  - [Reference](./emulator-tests/reference.md) - The commands, options, scenario files, fixtures and output files of the emulator tests
  - [How They Work](./emulator-tests/how-it-works.md) - What is real, what is replaced and why, when the accelerator runs on AWS's emulator
- [Installing First-Party Packages](./dependency-confusion.md) - Why the packages in `lib/` must be installed from a local checkout, never by bare name
- [Dependency Mirroring](./dependency-mirroring.md) - Listing every Python and Node.js dependency for mirroring into an artifact repository
- [Release Runbook](./release-runbook.md) - How a release is built and published to S3, for publishing releases to buckets in your own account: preconditions, ordered steps, failure and recovery, post-release verification
- **Release Quality**
  - [Benchmarking Guide](./benchmarking/index.md) - The repeatable benchmark harness across document sizes and configuration options, and how to read its results
  - [Release Audit Trail](./benchmarking/releases/README.md) - One benchmark comparison per release against the previous published release
  - [Release Validation](./release-validation/README.md) - One record per release of the tests that need a real deployed stack
  - [Benchmark Studies](./benchmarking/studies/README.md) - Single-question measurements made during development (confidence calibration, prompt caching and others)

## Adding a page

Add the page to exactly one group of the `sidebar` in `docs-site/astro.config.mjs`,
give it a one-line `description:` in its frontmatter, and run `make docs-index` to
regenerate this file. `scripts/tests/test_docs_index.py` fails if a published page is in
no group or in two, or if this file is out of date.
