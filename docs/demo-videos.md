---
title: "Demo Videos"
description: "Comprehensive collection of feature demonstration videos"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Demo Videos

This page contains all demonstration videos for the GenAI Intelligent Document Processing (GenAIIDP) accelerator, organized by feature category.

For a guided tour of the main features, with the eight-minute overview video and the feature walkthroughs beside the screens they show, start with [IDP in Action](./idp-in-action.md).

## Table of Contents

- [Overview & Getting Started](#overview--getting-started)
- [IDP in Action walkthroughs](#idp-in-action-walkthroughs)
- [Korean](#korean)
- [External Presentations & Demos](#external-presentations--demos)
- [Web User Interface](#web-user-interface)
- [Command Line Interface (CLI)](#command-line-interface-cli)
- [AI Agents & Analytics](#ai-agents--analytics)
- [Access Control & Tenant Isolation](#access-control--tenant-isolation)
- [Configuration & Management](#configuration--management)
- [Evaluation & Testing](#evaluation--testing)
- [Rule Validation](#rule-validation)
- [Monitoring & Operations](#monitoring--operations)
- [Integration & Extensions](#integration--extensions)
- [Additional Resources](#additional-resources)
- [Recording a new demo](#recording-a-new-demo)
- [Feedback](#feedback)

---

## Overview & Getting Started

### The GenAI IDP Accelerator: from documents to decisions
The whole product through one lending packet, for new viewers. Quick Start turns a plain-language description into a supplier-invoice configuration, then the sample lending packet is split into six documents, classified and extracted, with a confidence score and a page location for every value. A low-confidence pay slip is checked in a review queue, two extraction models are compared on accuracy and cost in Test Studio, Agent Chat charts the processed documents and the Knowledge Base answers from them, and each document's itemized cost, the administration pages and the extensions catalog close the tour.

**Duration**: ~8 minutes

https://github.com/user-attachments/assets/beb7a697-2074-4932-b218-1daa7f2e8cbf

**Related Documentation**: [IDP in Action](./idp-in-action.md)

---

### Solution Overview
A scalable, serverless solution for automated document processing and information extraction using AWS services.

**Duration**: ~3 minutes


https://github.com/user-attachments/assets/fc2652b5-a9cc-42d7-9975-887c8320a2f5


**Related Documentation**: [README.md](../README.md)

---

### Quick Start
Go from a plain-language description of your document type to a working, active IDP configuration — entirely through conversation, with no manual schema editing. Solves the cold-start problem for fresh deployments.

https://github.com/user-attachments/assets/7096c812-08be-4716-ad37-7ae4f3797fa7

**Related Documentation**: [Quick Start Documentation](./quick-start.md)

---

## IDP in Action walkthroughs

Short narrated walkthroughs of the main features, recorded with the shipped sample documents. They also appear on the [IDP in Action](./idp-in-action.md) page.

### Set up a new document type
Discovery reads a shipped sample invoice and drafts a document class from the page, with its nested groups and line-item table, beside the class Quick Start created from a description. The profile's revision history then shows exactly what Discovery added, field by field.

**Duration**: ~2 minutes

https://github.com/user-attachments/assets/f8039708-4d6f-4e8d-9483-82d9cb5fa653

**Related Documentation**: [Discovery](./discovery.md), [Configuration Profiles](./configuration-profiles.md)

---

### Inside a processed document
Everything recorded about one lending packet: its sections and page classes, each extracted value with its confidence and its place on the page, the summary and processing report, every retained version, and Chat With the Document catching a pay slip and a W-2 that name different employees.

**Duration**: ~2.5 minutes

https://github.com/user-attachments/assets/05f24c6f-5f47-47a6-9795-12b4cbfa575f

**Related Documentation**: [Extraction & Confidence](./extraction-and-confidence.md), [Document Versions](./document-versions.md)

---

### Human review with review queues
An Admin adds an annotator to the Default review queue and assigns a document. The annotator sees only their tasks, works the item against the page, and hands back one that needs reprocessing with a different profile rather than new values, with the reason kept in the item's history.

**Duration**: ~2.5 minutes

https://github.com/user-attachments/assets/a0b24048-2369-4faf-a931-d9f697c62141

**Related Documentation**: [Review Queues](./review-queues.md)

---

### Measure accuracy with Test Studio
Test sets installed from public datasets, two runs of the same ten W-2 forms with Claude Sonnet 5 and Amazon Nova 2 Lite extraction, field-level accuracy that shows which boxes a model struggles with, and a side-by-side comparison of accuracy and cost per page.

**Duration**: ~2 minutes

https://github.com/user-attachments/assets/843aa4d7-030f-4856-aa7e-a52064b513d1

**Related Documentation**: [Test Studio](./test-studio.md)

---

### Ask your documents
Agent Chat writes and runs the SQL for a table of processed documents and refines it in conversation, the error analyzer reads a failed document's logs and traces and names the root cause, and the Knowledge Base answers from the documents, saying so when they do not contain the answer.

**Duration**: ~2.5 minutes

https://github.com/user-attachments/assets/f778a71d-7360-44d9-afe4-2dbe23171042

**Related Documentation**: [Agent Companion Chat](./agent-companion-chat.md), [Error Analyzer](./error-analyzer.md), [Knowledge Base](./knowledge-base.md)

---

### Operate it at scale
The pricing table behind every cost estimate, capacity planning from the tokens real documents used, checked against the account's live Bedrock service quotas, and prefix mappings and tenants that route documents to their own configuration.

**Duration**: ~2 minutes

https://github.com/user-attachments/assets/ccb92a67-c075-4163-8c56-d122b2184a69

**Related Documentation**: [Capacity Planning](./capacity-planning.md), [Multi-Tenant Isolation](./multi-tenancy.md)

---

## Korean

Narrated in Korean (Amazon Polly) with English subtitles, recorded in the Korean web UI with sample and made-up data. See [Interface language](./web-ui.md#interface-language) for switching the web UI to Korean.

### The GenAI IDP Accelerator in Korean: from documents to decisions
The whole product in Korean, for new viewers. Quick Start drafts a document class for Korean electronic tax invoices from a plain-language description, the sample lending packet is split into six documents, classified and extracted with a confidence score and a page location for every value, a pay slip below its confidence threshold is checked in a review queue, and the Knowledge Base answers a Korean question about English documents in Korean, citing its source. Each document's itemized cost closes the tour.

**Duration**: ~4 minutes

https://github.com/user-attachments/assets/7a7188e0-3dc8-45cc-98c8-e2dce6f83b42

**Related Documentation**: [Interface language](./web-ui.md#interface-language), [IDP in Action](./idp-in-action.md), [Language Support](./languages.md)

---

### Korean documents, end to end, in the Korean web UI
A Korean medical claim packet from start to finish. One PDF holding a medical bill receipt, a medical certificate and a prescription is split into three documents and classified, the receipt's fields are extracted with confidence scores and highlighted on the page, a routing rule written in Korean sends a large claim to a reviewer, the review is completed, and the Knowledge Base answers a Korean question about another claim with the document it drew from.

**Duration**: ~3 minutes

https://github.com/user-attachments/assets/f28ef058-49c7-4572-bbb3-8e75277b597d

**Related Documentation**: [Interface language](./web-ui.md#interface-language), [Review Queues](./review-queues.md), [Language Support](./languages.md)

---

### Korean documents in one minute
The same Korean medical claim packet in one minute: split, classified, extracted with a confidence score and a page location for every value, and routed to a reviewer with a review reason in Korean.

**Duration**: ~1 minute

https://github.com/user-attachments/assets/16b54abd-6c40-4556-be43-eaeb6681454c

**Related Documentation**: [Interface language](./web-ui.md#interface-language)

---

## External Presentations & Demos

This section features comprehensive presentations and live demonstrations from AWS events, conferences, and technical sessions.

### Healthcare Document Processing with GenAI IDP
A comprehensive technical session demonstrating how AWS's GenAI Intelligent Document Processing (GenAIIDP) solution revolutionizes healthcare document processing. The solution combines Amazon Textract and Bedrock to automatically process complex medical documents, transforming days-long manual processes into minutes.

**Key Topics Covered:**
- Automated classification and data extraction for medical documents
- Criteria validation while maintaining HIPAA compliance
- Live demonstrations and architecture deep-dives
- Implementation strategies for scalable document processing pipelines
- Integration patterns with existing healthcare systems
- Best practices for ROI optimization
- Eliminating document processing bottlenecks with regulatory compliance

**Duration**: ~1 hour

**Platform**: YouTube

[![Healthcare Document Processing Demo](https://img.youtube.com/vi/7CbJoeEFyZg/maxresdefault.jpg)](https://www.youtube.com/live/7CbJoeEFyZg?t=1174s)

[Watch on YouTube](https://www.youtube.com/live/7CbJoeEFyZg?t=1174s)

**Replicate This Demo**: You can now run this exact healthcare demo yourself using the pre-configured sample and config files included in the repository:
- **Sample Document**: [healthcare-multisection-package.pdf](../samples/healthcare-multisection-package.pdf)
- **Configuration**: [Healthcare multi-section config](../config_library/unified/healthcare-multisection-package/config.yaml)

These are the same files used in the video demonstration and can be deployed with the IDP CLI or web UI.

---

## Web User Interface

### Review queues, routing rules and HITL review
A lending workflow set up end to end. An Admin creates two Production review queues: **Fraud check**, with a three-question questionnaire and the extracted data hidden from the reviewer, and **Underwriting**, with reject and release reasons and an eligible Annotator. Routing rules on the configuration profile then decide where each document goes: a packet that contains a bank check goes to Fraud check, and a pay slip with gross pay under the minimum goes to Underwriting, each with a reason for the reviewer. The Annotator picks up both from the Inbox and Tasks, releases the underwriting item back to its queue with one of its reasons, and claims the fraud-check item to answer its questionnaire beside the document's pages.

**Duration**: ~6 minutes

https://github.com/user-attachments/assets/b92530a9-bbd4-409c-a478-6ad830d581bb

**Related Documentation**: [Review Queues](./review-queues.md), [Review Routing](./review-routing.md), [Human Review](./human-review.md)

---

### Chat with Document Feature
Interactive document Q&A using Nova Pro model to answer questions about specific documents.

**Duration**: ~2 minutes

https://github.com/user-attachments/assets/50607084-96d6-4833-85a6-3dc0e72b28ac

**Related Documentation**: [Web UI Documentation - Chat with Document](./web-ui.md#chat-with-document)

---

## Command Line Interface (CLI)

### IDP CLI Overview
Batch document processing with live progress monitoring, comprehensive status tracking, and evaluation framework.

**Duration**: ~4 minutes

https://github.com/user-attachments/assets/3d448a74-ba5b-4a4a-96ad-ec03ac0b4d7d

**Related Documentation**: [IDP CLI Documentation](./idp-cli.md)

---

### Rerun Inference Feature
Leverage existing OCR data to rapidly iterate on classification and extraction configurations without reprocessing.

**Duration**: ~3 minutes

https://github.com/user-attachments/assets/28deadbb-378b-42b7-a5e2-f929af9b0e41

**Related Documentation**: [IDP CLI - Rerun Inference](./idp-cli.md#reprocess--rerun-inference)

---

### Terraform Deployment and Migration (Experimental)
Every release now ships as a Terraform module beside its CloudFormation templates. This walkthrough deploys the accelerator from the published module in your own Terraform configuration and with `idp-cli deploy --terraform`, builds and deploys a local clone with `--from-code`, updates a deployment and shows the plan check that refuses to replace buckets, tables, user pools and keys, and plans an in-place migration of a `genai-idp-terraform` deployment with `idp-cli terraform migrate-from-genai-idp-terraform`. Terraform support is experimental: please report anything that does not work as a GitHub issue.

**Duration**: ~3.5 minutes

https://github.com/user-attachments/assets/e207110a-3301-4242-9f41-4edc8dd7ade9

**Related Documentation**: [Terraform Deployment](./terraform.md), [Migrating from genai-idp-terraform](./terraform-migration.md)

---

## AI Agents & Analytics

### Agent Companion Chat
Multi-turn conversational AI assistant with specialized agents for analytics, troubleshooting, and code assistance.

**Duration**: ~5 minutes

https://github.com/user-attachments/assets/c48b9e48-e0d4-457c-8c95-8cdb7a9d332b

**Related Documentation**: [Agent Companion Chat Documentation](./agent-companion-chat.md)

---

### Agent Analysis Feature (Original)
Natural language querying with automated SQL generation and interactive visualizations.

**Duration**: ~4 minutes

https://github.com/user-attachments/assets/e2dea2c5-5eb1-42f6-9af5-469afd2135a7

**Related Documentation**: [Agent Analysis Documentation](./agent-analysis.md)

---

### Error Analyzer (Troubleshooting Tool)
AI-powered troubleshooting using Amazon Bedrock to diagnose document processing failures automatically.

**Duration**: ~3 minutes

https://github.com/user-attachments/assets/78764207-0fcf-4523-ad12-f428581a685f

**Related Documentation**: [Error Analyzer Documentation](./error-analyzer.md)

---

## Access Control & Tenant Isolation

### RBAC Demo
Role-based access control for managing user permissions and access to document processing features, configurations, and review workflows.

https://github.com/user-attachments/assets/a1e9ce1a-1b2e-4e98-a387-d2e48d7e557d

**Related Documentation**: [RBAC Documentation](./rbac.md)

### Tenant Isolation in a Shared Deployment
One deployment can serve several tenants and keep each tenant's documents visible only to that tenant's users. This demo covers the `TenantIsolationMode`, `TenantGrantSource` and `RefreshTokenValidityHours` stack parameters, declares a tenant on the Prefix Mappings page, maps its folder and creates a user scoped to it. It then shows the safeguards: overlapping tenants, cross-tenant mappings and user scopes that span tenants are refused when saved, and strict mode refuses an upload outside every tenant before it is sent. It closes with the `idp-cli tenancy` commands (`put`, `list`, `audit`, `generate-policies`, `verify`) and the tenant's own view, where a user sees only their tenant's documents and is refused a direct link to another tenant's.

**Duration**: ~4.5 minutes

https://github.com/user-attachments/assets/27e12b5d-0595-4c24-a4f3-ab5eaff6d6f7



**Related Documentation**: [Multi-Tenant Isolation](./multi-tenancy.md)

### Tokenize PII, restore real values
Tokenize and restore is a PII Anonymization mode for deployments where original document content must not reach a generative model. This demo builds a tokenize profile with the Config Pairing wizard: detection with Amazon Comprehend and regular expressions, text-only page images, and custom patterns checked as you type. It then opens a document processed that way. The models received only a blank placeholder page, while reviewers see the page with each value replaced by its token and the rest of the statement readable. A reviewer in the PiiRevealer group turns on Show real values to see the real values and the original page, and each opening is audited. A correction made in that view is saved back as a token.

**Duration**: ~2 minutes

https://github.com/user-attachments/assets/5a960ce9-ec3d-4cdf-a452-ca84321c8618

**Related Documentation**: [PII Anonymization — Tokenize and restore mode](./extensions/pii-anonymizer.md#tokenize-and-restore-mode)

---

## Configuration & Management

### Discovery Module
Intelligent document analysis that automatically identifies structures and creates processing blueprints, including pattern-neutral discovery and pattern-specific implementations.

#### Multi-Document Collection Discovery
**Duration**: ~4 minutes

https://github.com/user-attachments/assets/9c3923fb-f4ff-43cd-a563-44c7c6132921

#### Single Document Discovery
**Duration**: ~4 minutes

https://github.com/user-attachments/assets/b0bc5df0-cd8f-472c-98c6-299ac3a9bd43

**Related Documentation**: [Discovery Module Documentation](./discovery.md)

---

### Amazon Textract Insights in the IDP Accelerator
Choosing Amazon Textract Insights as the Blueprint service of a configuration profile and syncing its blueprints, then a lending package it split, classified and extracted, with per-field confidence, locations on the page and per-page cost. Test Studio then runs the RealKIE-FCC-Verified test set three ways (Pipeline mode with Amazon Textract and a language model, and Blueprint mode on Amazon Bedrock Data Automation and on Textract Insights) and compares them on cost per page and accuracy, with the configuration comparison showing the settings that separate them. It closes on Textract Insights as the OCR backend of Pipeline mode.

**Duration**: ~4 minutes

https://github.com/user-attachments/assets/2e118262-aea6-40e3-81a3-3be6988700a1

**Related Documentation**: [Amazon Textract Insights](./textract-insights.md#turning-it-on), [Test Studio](./test-studio.md)

---

### BDA IDP Sync Feature
Bidirectional synchronization between BDA blueprints and IDP document classes with parallel processing.

**Duration**: ~4 minutes

https://github.com/user-attachments/assets/6016614d-e582-4956-8c39-c189a52f63c6

**Related Documentation**: [Blueprint Mode - BdaIDP Sync](./pattern-1.md#bdaidp-sync-feature)

---

### Configuration Versions
Manage multiple configuration snapshots for A/B testing, environment separation, and safe rollback.

**Duration**: ~3 minutes

https://github.com/user-attachments/assets/b1e0cf16-d2c4-4927-a9ec-767b8ac49c9d

**Related Documentation**: [Configuration Profiles Documentation](./configuration-profiles.md)

---

### JSON Schema Migration
Migration from legacy custom format to industry-standard JSON Schema with automatic backward compatibility.

**Duration**: ~3 minutes

https://github.com/user-attachments/assets/ee817858-8285-4087-9b25-2c7c5bea65df

**Related Documentation**: [JSON Schema Migration Guide](./json-schema-migration.md)

---

### Custom Model Fine-Tuning
Fine-tune Amazon Nova models for document classification using your own labeled Test Sets — validate data, generate training data, train via Bedrock, and deploy a custom model endpoint.

https://github.com/user-attachments/assets/e82c7be0-ee73-4ad7-8537-87ecf6a1a4c8

**Related Documentation**: [Custom Model Fine-Tuning Documentation](./custom-model-finetuning.md)

---

### Auto Optimizer
Fully autonomous AI agentic system that optimizes your document processing configuration — no manual prompt engineering required. Give it a labeled dataset (as few as 5 documents) and a cost-per-page budget, and it iteratively refines prompts, model selection, and pipeline configuration, then recommends the best configuration found within budget.

**Duration**: ~3.5 minutes

https://github.com/user-attachments/assets/981ae354-bb5d-4613-bf01-ac17675be25b

**Related Documentation**: [Auto Optimizer Documentation](./extensions/auto-optimizer.md)

---

### Excluding Static Pages (Instructions, Legal, Boilerplate)
Mark a document class with `x-aws-idp-exclude-from-processing: true` and the pipeline skips that class's sections through extraction, assessment, summarization, rule validation, and evaluation — zero LLM calls on boilerplate pages. Demo uses a DS-11 U.S. Passport Application (4 static instruction pages + 2 applicant-data pages).

https://github.com/user-attachments/assets/3c5106ee-ffaf-48d0-ac57-6de78a221474

**Related Documentation**: [Excluding Static Pages](./classification.md#excluding-static-pages-eg-instructions-legal-boilerplate)

---

## Evaluation & Testing

### Evaluation Framework
Stickler-based evaluation with field-level comparison, multiple evaluation methods, and comprehensive metrics.

**Duration**: ~4 minutes

https://github.com/user-attachments/assets/0ff17f3e-1eb5-4883-9d6f-3d4e4e84cbea

**Related Documentation**: [Evaluation Framework Documentation](./evaluation.md)

---

### Document Split Classification Metrics
Evaluation of page-level classification accuracy, document grouping, and page order preservation.

**Duration**: ~3 minutes

https://github.com/user-attachments/assets/289cc6a7-3d83-488b-a4b1-4b749858cd9e

**Related Documentation**: [Evaluation - Document Split Metrics](./evaluation.md#document-split-classification-metrics)

---

### Test Studio
Comprehensive interface for managing test sets, running benchmark tests, and analyzing results.

**Duration**: ~4 minutes

https://github.com/user-attachments/assets/9dfe2aac-f69e-4354-a44e-1fa2cf38fc6a

**Related Documentation**: [Test Studio Documentation](./test-studio.md)

---

### Test Studio - RealKIE-FCC-Verified Dataset
Using the pre-deployed RealKIE-FCC-Verified benchmark dataset with 75 invoice documents.

**Duration**: ~3 minutes

https://github.com/user-attachments/assets/d952fd37-1bd0-437f-8f67-5a634e9422e0

**Related Documentation**: [Test Studio - Pre-Deployed Test Sets](./test-studio.md#pre-deployed-test-sets)

---

### Confidence Calibration Metrics
Field-level confidence calibration metrics computed alongside accuracy in Test Studio results — AUROC (does confidence separate correct from incorrect?), ECE (how far off is confidence from actual accuracy?), Brier, and ECARB@30 (what percentage of errors you catch by reviewing the lowest-confidence 30% of data, and the gain vs. random sampling).

https://github.com/user-attachments/assets/1d17ea33-f098-4d9e-a461-1113b9dc3ce9

**Related Documentation**: [Test Studio - Confidence Calibration Metrics](./test-studio.md#confidence-calibration-metrics)

---

### Test Set - ConfBench (Confidence & OCR Robustness)
Installable Feature Platform extension that deploys the [amazon/ConfBench](https://huggingface.co/datasets/amazon/ConfBench) benchmark into Test Studio on demand — the 75 verified FCC invoices degraded with up to 21 Augraphy noise pipelines into 1,346 (document, noise variant) pairs with identical ground truth. Purpose-built for measuring confidence calibration, OCR robustness, and extraction quality as input quality degrades, with results directly comparable to the clean RealKIE-FCC-Verified baseline when both test sets run on one configuration profile: the stack-managed `realkie-fcc-verified` profile sets `classification.document_shape.sectionSplitting: disabled`, and the extension's preset does not set it.

https://github.com/user-attachments/assets/0b164e6d-c694-4127-8be9-45ec7fd41bee

**Related Documentation**: [Test Set - ConfBench Documentation](./extensions/confbench-testset.md)

---

### Creating Custom Test Sets with Ground Truth
End-to-end workflow for creating your own test set from scratch — configure for high accuracy, discover the schema, process and review documents, save ground truth, and compare model accuracy vs. cost.

https://github.com/user-attachments/assets/d5e0d590-ce8b-4e14-b2b7-8bde31e57ec2

**Related Documentation**: [Creating Custom Test Sets](./creating-custom-test-sets.md)

---

### Adding Documents to Existing Test Sets
Incrementally grow test sets over time by adding newly reviewed documents with ground truth — with time-based file selection, and prepopulated file patterns.

https://github.com/user-attachments/assets/bcd18e62-4795-44ea-9554-637062fd21d7

**Related Documentation**: [Creating Custom Test Sets - Incrementally Growing Your Test Set](./creating-custom-test-sets.md#incrementally-growing-your-test-set)

---

### Start a Test Set from Documents Alone
Ground truth is the expensive part of a test set, so a zip holding only an `input/` folder is accepted and creates an *unlabeled* set — a healthy state, with draft labels one action away. Baselines that do not match the uploaded documents are still refused, with a reason naming the missing files.

https://github.com/user-attachments/assets/dc5c9397-8648-4a71-9d58-f9c98b7d7e24

**Related Documentation**: [Creating Custom Test Sets](./creating-custom-test-sets.md)

---

## Rule Validation

### Rule Validation Demo
Automatically validate documents against business rules and compliance requirements using AI. Includes rule extraction from policy documents, configurable rule schemas, and detailed Pass/Fail reporting with supporting evidence.

https://github.com/user-attachments/assets/bac617ec-edb0-4719-827f-175571a4b9f5

**Related Documentation**: [Rule Validation Documentation](./rule-validation.md)

---

## Monitoring & Operations

### IDP Monitor
AI-powered operations dashboard for a production pipeline. Ask a plain-language question about failures, cost, throughput or latency and an analytics agent translates it into SQL against your reporting tables, answers in text, and assembles a live dashboard view from the widget library. The same questions can run on a schedule as Scheduled Agents, with results delivered as in-app notifications.

https://github.com/user-attachments/assets/052ce85e-ad02-4169-ba9f-0f8a7ebd0403

**Related Documentation**: [IDP Monitor Documentation](./extensions/idp-monitor.md)

---

### Capacity Planning
Real-time capacity analysis and AWS service quota recommendations — calculate processing capacity before scaling production workloads, identify pipeline bottlenecks, and derive the required Bedrock TPM/RPM quotas for your expected volume.

https://github.com/user-attachments/assets/6e668c2f-c6dc-490e-a4ce-10c533cd330e

**Related Documentation**: [Capacity Planning Documentation](./capacity-planning.md)

---

### Circuit Breaker
Protects the pipeline from cascading failures when Amazon Bedrock is degraded. When the Bedrock error rate crosses a configurable threshold the breaker opens and new workflows stop starting, so messages stay in SQS instead of burning Lambda concurrency on doomed executions. It probes recovery via a half-open state and resumes normal processing automatically.

https://github.com/user-attachments/assets/86aefe92-d86d-4e38-862d-5e8047a63c80

**Related Documentation**: [Circuit Breaker Documentation](./circuit-breaker.md)

---

## Integration & Extensions

### MCP Integration
Model Context Protocol integration enabling external applications like Amazon Quick Suite to access IDP data.


#### Demo with Quick Suite
**Duration**: ~3 minutes  

https://github.com/user-attachments/assets/529ce6ad-1062-4af5-97c1-86c3a47ac12c

#### Demo with Cline 
**Duration**: ~5 minutes  

https://github.com/user-attachments/assets/28d3a358-7aec-4c40-9081-ad4683d2a89f


**Related Documentation**: [MCP Server Documentation](./mcp-server.md)

---

### Custom MCP Agent Integration
Extend IDP with custom tools by connecting to your own MCP servers with OAuth authentication.

**Duration**: ~4 minutes

https://github.com/user-attachments/assets/630ec15d-6aef-4e57-aa01-40c8663a5510

**Related Documentation**: [Custom MCP Agent Documentation](./custom-MCP-agent.md)

---

### Document Knowledge Base Query
Natural language querying of processed document collections with AI-powered responses and citations.

**Duration**: ~3 minutes

https://github.com/user-attachments/assets/991b4112-0fc9-4e4d-98ab-ef4e3cbae04a

**Related Documentation**: [Knowledge Base Documentation](./knowledge-base.md)

---

## Additional Resources

For more information about the GenAI IDP Accelerator:

- **Main Documentation**: [README.md](../README.md)
- **Architecture Guide**: [Architecture Documentation](./architecture.md)
- **Deployment Guide**: [Deployment Documentation](./deployment.md)
- **Configuration Guide**: [Configuration Documentation](./configuration.md)

## Recording a new demo

The repository includes a recorder that turns a browser session against a deployed stack into a narrated, captioned mp4 with title, chapter and takeaway cards — see the [UX review and demo recorder](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/scripts/README.md#ux-review-and-demo-recorder-ux_recorderpy) in `scripts/README.md`. Videos on this page are attached as GitHub assets: drag the mp4 into a comment on a pull request or issue in this repository, then paste the resulting `https://github.com/user-attachments/assets/...` URL into the entry. Record against a disposable stack with the shipped sample documents; a recording shows whatever is on screen, unredacted. Upload only the mp4: the rest of its session directory, which logs clicks with text from the page, is never committed or uploaded.

## Feedback

If you have questions about any of these features or suggestions for new demo videos, please:
- Open an issue on [GitHub](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues)
- Contact AWS Professional Services for concierge support
