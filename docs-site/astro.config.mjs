import { defineConfig } from "astro/config";
import starlight from "@astrojs/starlight";
import mermaid from "astro-mermaid";
import remarkGithubVideo from "./plugins/remark-github-video.mjs";
import remarkRewriteDocsLinks from "./plugins/remark-rewrite-docs-links.mjs";
import remarkInlineBenchmarkPlots from "./plugins/remark-inline-benchmark-plots.mjs";

export default defineConfig({
  site: "https://aws-solutions-library-samples.github.io",
  base: "/accelerated-intelligent-document-processing-on-aws",
  markdown: {
    remarkPlugins: [remarkGithubVideo, remarkRewriteDocsLinks, remarkInlineBenchmarkPlots],
  },
  integrations: [
    // Renders ```mermaid fences. Must be registered before starlight, which
    // otherwise processes the fence as a plain code block first.
    mermaid({ theme: "neutral", autoTheme: true }),
    starlight({
      title: "GenAI IDP",
      description:
        "GenAI Intelligent Document Processing — scalable, serverless AWS solution for automated document processing",
      logo: {
        dark: "./src/assets/logo-dark.svg",
        light: "./src/assets/logo-light.svg",
        replacesTitle: false,
      },
      social: [
        {
          icon: "github",
          label: "GitHub",
          href: "https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws",
        },
      ],
      customCss: ["./src/styles/custom.css"],
      sidebar: [
        {
          label: "Overview",
          items: [
            { label: "Welcome", slug: "index" },
            { label: "IDP in Action", slug: "idp-in-action" },
            {
              label: "Blogs, Customer Stories & Research",
              slug: "references",
            },
            { label: "Hands-on Workshops", slug: "workshops" },
            { label: "Solution Profile", slug: "solution-profile" },
            { label: "Fit Check", slug: "fit-check" },
          ],
        },
        {
          label: "Get Started",
          items: [{ label: "Get Started", slug: "get-started" }],
        },
        {
          // Vendor-neutral theory of document processing: the five problem sets every
          // IDP system solves, plus the datasets used to measure them. Pages link into
          // the accelerator but are not about it.
          label: "IDP Fundamentals",
          items: [
            { label: "How Document Processing Works", slug: "idp-fundamentals" },
            { label: "Digitization (OCR)", slug: "idp-fundamentals/digitization" },
            {
              label: "Splitting and Section Classification",
              slug: "idp-fundamentals/splitting-and-classification",
            },
            { label: "Key Information Extraction", slug: "idp-fundamentals/extraction" },
            { label: "Confidence Assessment", slug: "idp-fundamentals/confidence-assessment" },
            { label: "Rule Validation", slug: "idp-fundamentals/rule-validation" },
            { label: "Benchmark Datasets", slug: "idp-fundamentals/benchmark-datasets" },
          ],
        },
        {
          // Measured configuration guidance, one page per problem set. Each page
          // answers customer questions with an ablation table that the benchmark
          // scripts fill in. Will replace benchmarking/studies.
          label: "Benchmarks by Problem Set",
          items: [
            { label: "How We Benchmark Configurations", slug: "benchmark-guidance" },
            { label: "Digitization (OCR)", slug: "benchmark-guidance/digitization" },
            {
              label: "Splitting and Section Classification",
              slug: "benchmark-guidance/splitting-and-classification",
            },
            { label: "Key Information Extraction", slug: "benchmark-guidance/extraction" },
            { label: "Confidence Assessment", slug: "benchmark-guidance/confidence-assessment" },
            { label: "Token Use and Cost", slug: "benchmark-guidance/token-use" },
            { label: "Marginal Cost of Error", slug: "benchmark-guidance/marginal-cost-of-error" },
            { label: "Benchmark Datasets", slug: "benchmark-guidance/datasets" },
          ],
        },
        {
          label: "Core",
          items: [
            { label: "Architecture", slug: "architecture" },
            { label: "Quick Start", slug: "quick-start" },
            { label: "Deployment", slug: "deployment" },
            { label: "AI-Guided Deployment Walkthrough", slug: "idp-deployment-ai-guide" },
            { label: "Terraform Deployment (Experimental)", slug: "terraform" },
            { label: "Migrating from genai-idp-terraform", slug: "terraform-migration" },
            { label: "Headless Deployment", slug: "headless-deployment" },
            { label: "API Gateway Hosting", slug: "apigateway-hosting" },
            { label: "Private Network Deployment", slug: "deployment-private-network" },
            { label: "VPC-Secured Mode", slug: "vpc-secured-mode" },
            { label: "Configuration", slug: "configuration" },
            {
              label: "Configuration Profiles",
              slug: "configuration-profiles",
            },
            // Redirect stub for the page's old name, kept so existing links and
            // bookmarks do not 404. Listed next to its replacement, and labelled
            // so the nav does not read as two competing pages. sync-sidebar.mjs
            // adds any unlisted doc automatically, so leaving it out entirely
            // just means it lands in "New & Uncategorized" on the next run.
            { label: "Multi-Tenant Isolation", slug: "multi-tenancy" },
            {
              label: "Configuration Versions (renamed)",
              slug: "configuration-versions",
            },
            {
              label: "Configuration Best Practices",
              slug: "idp-configuration-best-practices",
            },
            {
              label: "JSON Schema Migration",
              slug: "json-schema-migration",
            },
            { label: "Web UI", slug: "web-ui" },
            {
              label: "UI ⇄ Backend Transport (AppSync → REST)",
              slug: "migration-appsync-to-rest",
            },
            { label: "IDP CLI", slug: "idp-cli" },
            { label: "IDP SDK", slug: "idp-sdk" },
            { label: "idp_common API Reference", slug: "idpcommon-api-reference" },
            { label: "Demo Videos", slug: "demo-videos" },
            { label: "Troubleshooting", slug: "troubleshooting" },
            { label: "Error Analyzer", slug: "error-analyzer" },
          ],
        },
        {
          label: "Processing Modes",
          items: [
            { label: "BDA Mode Reference", slug: "pattern-1" },
            { label: "Amazon Textract Insights", slug: "textract-insights" },
            { label: "Pipeline Mode Reference", slug: "pattern-2" },
            { label: "Discovery", slug: "discovery" },
            { label: "Policy Discovery", slug: "policy-discovery" },
          ],
        },
        {
          label: "Document Processing Features",
          items: [
            { label: "Classification", slug: "classification" },
            {
              label: "Extraction & Confidence",
              slug: "extraction-and-confidence",
            },
            { label: "Schema Enforcement", slug: "schema-enforcement" },
            // Legacy guides consolidated into Extraction & Confidence (kept as
            // redirect stubs so old deep links still resolve).
            { label: "Extraction (moved)", slug: "extraction" },
            { label: "Assessment (moved)", slug: "assessment" },
            {
              label: "Assessment Bounding Boxes (moved)",
              slug: "assessment-bounding-boxes",
            },
            { label: "Few-Shot Examples", slug: "few-shot-examples" },
            { label: "Human-in-the-Loop Review", slug: "human-review" },
            { label: "Review Queues", slug: "review-queues" },
            { label: "Review Routing", slug: "review-routing" },
            { label: "Rule Validation", slug: "rule-validation" },
            { label: "Z3 Rule Validation Engine", slug: "rule-validation-z3" },
            { label: "Missing Page Handling", slug: "missing-page-handling" },
            {
              label: "OCR Image Sizing Guide",
              slug: "ocr-image-sizing-guide",
            },
            { label: "Languages", slug: "languages" },
          ],
        },
        {
          label: "Evaluation & Testing",
          items: [
            // Every test method in the repo, and whether CI runs it.
            { label: "Testing", slug: "testing" },
            { label: "Evaluation Framework", slug: "evaluation" },
            {
              label: "Enhanced Reporting",
              slug: "evaluation-enhanced-reporting",
            },
            { label: "Test Studio", slug: "test-studio" },
            { label: "Creating Custom Test Sets", slug: "creating-custom-test-sets" },
            { label: "MLflow Experiment Tracking", slug: "mlflow-integration" },
          ],
        },
        {
          label: "Benchmarks & Performance",
          // Configuration guidance only. The benchmark harness internals, the
          // one-off studies and the per-release records are maintainer material
          // and live in "Release Quality" below.
          items: [
            { label: "Configuration Guidance", slug: "benchmarking/config-guidance" },
            { label: "Extraction Scaling Guide", slug: "extraction-scaling-guide" },
          ],
        },
        {
          label: "AI Agents & Analytics",
          items: [
            { label: "Agent Analysis", slug: "agent-analysis" },
            { label: "Agent Companion Chat", slug: "agent-companion-chat" },
            { label: "Code Intelligence", slug: "code-intelligence" },
            { label: "Knowledge Base", slug: "knowledge-base" },
            { label: "Section Search", slug: "section-search" },
            { label: "Custom MCP Agent", slug: "custom-mcp-agent" },
            { label: "MCP Connector", slug: "mcp-connector" },
            { label: "MCP Server", slug: "mcp-server" },
          ],
        },
        {
          label: "Integration & Extensions",
          items: [
            { label: "Feature Platform", slug: "feature-platform" },
            {
              label: "Feature Platform Developer Guide",
              slug: "feature-platform-developer-guide",
            },
            {
              // Registered as the AWS Marketplace listing's post-subscribe /
              // "Account login details" URL. Buyers land here straight from
              // Marketplace, so this slug is effectively a public contract —
              // renaming it breaks the listing until the seller updates it.
              label: "After Subscribing on AWS Marketplace",
              slug: "marketplace-subscription-next-steps",
            },
            {
              label: "Extensions",
              items: [
                {
                  label: "Auto Optimizer (Beta)",
                  slug: "extensions/auto-optimizer",
                },
                {
                  label: "Decision Model: Strands Decider",
                  slug: "extensions/decision-model-decider",
                },
                {
                  label: "IDP Monitor",
                  slug: "extensions/idp-monitor",
                },
                {
                  label: "PII Anonymization",
                  slug: "extensions/pii-anonymizer",
                },
                {
                  label: "Test Set - ConfBench",
                  slug: "extensions/confbench-testset",
                },
                {
                  label: "Test Set Generator",
                  slug: "extensions/idp-data-generator",
                },
                {
                  label: "Sample: Document Status (feature add-on)",
                  slug: "extensions/sample-document-status",
                },
                {
                  label: "Sample: Health Insurance Review",
                  slug: "extensions/sample-health-insurance-review",
                },
              ],
            },
            {
              label: "Document Attributes",
              slug: "document-attributes",
            },
            {
              label: "Document Versions",
              slug: "document-versions",
            },
            {
              label: "Post-Processing Lambda Hook",
              slug: "post-processing-lambda-hook",
            },
            {
              label: "Document Status Events",
              slug: "document-status-events",
            },
            {
              label: "Lambda Hook Inference",
              slug: "lambda-hook-inference",
            },
            {
              label: "Decision Models",
              slug: "decision-models",
            },
            { label: "Nova Fine-Tuning", slug: "nova-finetuning" },
            { label: "Custom Model Fine-Tuning", slug: "custom-model-finetuning" },
            { label: "Service Tiers", slug: "service-tiers" },
          ],
        },
        {
          label: "Monitoring & Operations",
          items: [
            { label: "Monitoring", slug: "monitoring" },
            { label: "Reporting Database", slug: "reporting-database" },
            { label: "Reporting SQL Layer", slug: "reporting-sql-layer" },
            { label: "Capacity Planning", slug: "capacity-planning" },
            { label: "Cost Calculator", slug: "cost-calculator" },
            { label: "Circuit Breaker", slug: "circuit-breaker" },
            { label: "Cross-Account Bedrock", slug: "cross-account-bedrock" },
            { label: "Version Update Indicator", slug: "version-update-indicator" },
            // The publish-to-public-buckets procedure. Kept out of the
            // "Release Validation" group, whose entries are per-release records
            // written once and never overwritten; this page is a live procedure.
            { label: "Release Runbook", slug: "release-runbook" },
          ],
        },
        {
          label: "Planning & Security",
          items: [
            { label: "Threat Model", slug: "threat-model" },
            { label: "Malware Scanning", slug: "malware-scanning" },
            { label: "Customer Managed KMS Key", slug: "customer-managed-kms-key" },
            {
              label: "Well-Architected Review",
              slug: "well-architected",
            },
            {
              label: "AWS Services & IAM Roles",
              slug: "aws-services-and-roles",
            },
            {
              label: "Role-Based Access Control (RBAC)",
              slug: "rbac",
            },
            { label: "External Identity Provider", slug: "external-idp" },
            {
              label: "GovCloud",
              collapsed: false,
              items: [
                { label: "Deployment", slug: "govcloud-deployment" },
                { label: "Architecture", slug: "govcloud-architecture" },
                { label: "Operations", slug: "govcloud-operations" },
                { label: "Batch API", slug: "govcloud-batch-api" },
              ],
            },
            {
              label: "EU Region Model Support",
              slug: "eu-region-model-support",
            },
            {
              label: "Canada (Central) Model Support",
              slug: "canada-region-model-support",
            },
            { label: "OpenAI Models", slug: "openai-models" },
            { label: "xAI Grok Models", slug: "grok-models" },
          ],
        },
        {
          label: "Development Setup",
          items: [
            { label: "Setup: Linux", slug: "setup-development-env-linux" },
            { label: "Setup: macOS", slug: "setup-development-env-macos" },
            { label: "Setup: WSL", slug: "setup-development-env-wsl" },
            { label: "Setup: Windows", slug: "setup-development-env-windows" },
            {
              label: "Using Notebooks",
              slug: "using-notebooks-with-idp-common",
            },
            { label: "Dependency Mirroring", slug: "dependency-mirroring" },
            {
              label: "Installing First-Party Packages",
              slug: "dependency-confusion",
            },
          ],
        },
        {
          // Maintainer records of how each release was measured and validated.
          // Grouped here by purpose only: every page keeps its slug, so the
          // release-validation skill and `make benchmark-release` write to the
          // same paths and existing links resolve.
          label: "Release Quality",
          items: [
            { label: "Benchmarking Guide", slug: "benchmarking" },
            {
              label: "Release Audit Trail",
              // README.md is the index; per-release vX.Y.Z.md entries auto-list.
              items: [{ autogenerate: { directory: "benchmarking/releases" } }],
            },
            {
              label: "Release Validation",
              // README.md is the index; per-release vX.Y.Z.md entries auto-list.
              items: [{ autogenerate: { directory: "release-validation" } }],
            },
            {
              label: "Benchmark Studies",
              // One-off, harness-measured investigations; README.md is the index.
              items: [{ autogenerate: { directory: "benchmarking/studies" } }],
            },
          ],
        },
        {
          label: "Migration",
          items: [
            {
              label: "v0.6.18 → v0.7.0 Migration",
              slug: "migration-v0618-to-v070",
            },
            {
              label: "v0.6.17 → v0.6.18 Migration",
              slug: "migration-v0617-to-v0618",
            },
            {
              label: "v0.6.16 → v0.6.17 Migration",
              slug: "migration-v0616-to-v0617",
            },
            {
              label: "v0.6.15 → v0.6.16 Migration",
              slug: "migration-v0615-to-v0616",
            },
            {
              label: "v0.6.12 → v0.6.13 Migration",
              slug: "migration-v0612-to-v0613",
            },
            { label: "v0.5 → v0.6 Migration", slug: "migration-v05-to-v06" },
            { label: "v0.4 → v0.5 Migration", slug: "migration-v04-to-v05" },
            {
              label: "Granular Assessment Retirement",
              slug: "migration-granular-retirement",
            },
            {
              label: "Data Mart Migration Runbook",
              slug: "data-mart-migration-runbook",
            },
          ],
        },
        // AUTO-SIDEBAR-START
        {
          label: "New & Uncategorized",
          items: [
            { label: "Workflows Api", slug: "workflows-api" },
            { label: "Workflows Design", slug: "workflows-design" },
          ],
        },
        // AUTO-SIDEBAR-END
      ],
    }),
  ],
  // Disable image optimization for content images (our docs reference ../images/ which are symlinked)
  image: {
    service: {
      entrypoint: "astro/assets/services/noop",
    },
  },
});
