---
title: "AWS Context"
description: "Connecting the reporting database to AWS Context, for principals entitled to the whole database"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# AWS Context

[AWS Context](https://aws.amazon.com/data/context/) builds a context graph of business
terms and definitions over data sources it connects to, and lets agents search it, ask
questions with cited answers, and run SQL across those sources. The accelerator writes
everything it extracts to AWS Glue tables in the stack's
[reporting database](reporting-database.md), with each table and column described from
your configuration, so an IDP stack's reporting database can be connected to AWS Context
as a source. This page describes that connection, who it is for, and what to check
before you make it.

The connection is something you create in your own account with the customer-run sample
under [`samples/aws-context/`](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/samples/aws-context/README.md).
The stack does not create it, and no stack parameter or extension turns it on.

## Who the connection is for

⚠️ **Connect AWS Context only for principals already entitled to the whole reporting
database.** The connection has no per-user scoping. Everyone who can query it sees every
row their own AWS Identity and Access Management (IAM) and AWS Lake Formation permissions
allow on the reporting tables, whatever the accelerator would let them see.

The accelerator limits what a web UI user sees by
[configuration-profile scope](rbac.md#scope-enforcement-points), and that limit is
enforced in the accelerator's own code, not in the data:

- The reporting tables keep the rows of every configuration profile in one Glue
  database, told apart by a column (`config_version`, or `profile` in
  `document_reviews`), and Test Studio runs' documents sit beside production ones.
- The Analytics agent rewrites each query before Amazon Athena sees it, so that a scoped
  user gets only the rows of their profiles and no Test Studio documents unless they
  have Test Studio ([Analytics queries return only the caller's rows](rbac.md#analytics-queries-return-only-the-callers-rows)).
  Tables that record no profile, such as the rule validation tables and the hourly
  rollups, are refused to a scoped user rather than filtered.
- No template in the accelerator declares a Lake Formation resource.

So any reader that queries the tables directly, AWS Context included, sees all of it,
and a user restricted to some profiles in the web UI is not restricted there. The
connection adds no access that a principal with Glue and Amazon S3 read access to the
reporting database does not already have; it is that access, offered through an agent.

Before you give anyone else access, scope the connection to the tables they may read,
or grant Lake Formation permissions on the tables, and treat the people you give it to
as entitled to everything those tables hold.

## What the sample does

`aws_context_demo.py` has one subcommand per step:

| Subcommand | What it does |
|---|---|
| `create` | Creates an IAM ingestion role, an AWS Context connection to the Glue Data Catalog scoped to the stack's reporting database, and an agent context over that connection. Records the IDs in a state file. |
| `demo` | Prints one section table's description and column comments, searches the agent context, asks a question, and runs a SQL query through AWS Context. |
| `search`, `ask`, `sql` | Run one search, question or SQL statement of your own. |
| `mcp` | Prints the command that connects Claude Code to the agent context over MCP. |
| `delete` | Deletes the agent context, the connection and the role. |

The sample's README gives the commands, the IAM permissions the credentials need, and
the SDK version, which is the first with an AWS Context client. The sample reads data
with the caller's own credentials.

AWS Context indexes the catalog metadata. The sample's README states that `ExecuteSql`
and agentic retrieval read the Parquet files in the reporting bucket in place when an
answer needs the values, so the data stays in the bucket.

## Before you start

- **Region.** The sample's README lists AWS Context in us-east-1, us-west-2 and
  eu-west-1, and not in AWS GovCloud (US). Check the
  [AWS Context documentation](https://docs.aws.amazon.com/context/) for the current list.
- **Glue catalog discovery.** Glue sends metadata to AWS Context only while catalog
  discovery is on for the account and Region. It is an account-wide setting, so the
  sample's `create` refuses to change it unless you pass `--enable-catalog-discovery`,
  and `delete` leaves it as it is.
- **At least one processed document,** so that a `document_sections_<class>` table
  exists.
- **Cost.** The sample's README states that building and storing the context graph from
  Glue Data Catalog metadata has no charge, and that searches, questions and SQL queries
  are billed per agent-unit. See [AWS Context pricing](https://aws.amazon.com/data/context/pricing/)
  for the current rates, and run `delete` when you are done.

## Data handling

- **Extracted data is often personal data.** Lending, healthcare and tax documents
  produce names, account numbers and identifiers. Check your data handling requirements
  before you connect the reporting database to another service. Under a profile that
  uses the [PII Anonymizer](extensions/pii-anonymizer.md) extension, the source document
  is redacted or tokenized before classification and extraction, so its reporting rows
  hold redacted values or tokens rather than the originals; that extension is
  experimental and is not meant to be the only control.
- **Treat what the agent retrieves as untrusted.** The rows were extracted from documents
  someone uploaded, and a document can carry text written to steer the model that reads
  it. This matters most on the MCP path, which puts the rows in front of a coding agent
  that can run commands: do not let such a session act on instructions found in the
  data, and keep its tool permissions narrow. The same applies to the table and column
  descriptions: a class created by [Discovery](discovery.md) has descriptions a model
  wrote from an uploaded document.

## Column descriptions and names

Each `document_sections_<class>` table and `inference_result.*` column carries the
description its class and attribute have in the configuration, and the evaluation,
review, metering and rollup tables are described too
([Table and Column Descriptions](reporting-database.md#table-and-column-descriptions)).
A comment is written only when the column has none, so a comment edited in the Glue
catalog is never overwritten, and editing a description in the configuration does not
change a comment already written. To pick up an edited description, remove the column's
comment in Glue; the next document of that class writes the current one.

⚠️ The sample's README records that a column whose attribute name has capital letters
cannot be selected by name through `ExecuteSql`. Glue stores column names in lowercase,
while the accelerator's Parquet files keep the case of the class schema. Classes with
snake_case attribute names query normally, `SELECT *` returns every column, and Athena
is not affected.
