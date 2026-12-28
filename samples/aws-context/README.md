# Sample: IDP's reporting tables in AWS Context

This sample connects an IDP stack's reporting database to
[AWS Context](https://aws.amazon.com/data/context/) and shows an agent finding,
explaining and querying the data IDP extracted from documents.

The connection is for principals already entitled to the whole reporting database: it
has no per-user scoping, and IDP's configuration-profile scope does not apply to it.
[AWS Context](../../docs/aws-context.md) in the documentation explains why, and what to
check before you connect real data.

IDP writes everything it extracts to AWS Glue tables in the stack's reporting
database: one `document_sections_<class>` table per document class, plus the
metering, evaluation and review tables (see
[Reporting Database](../../docs/reporting-database.md)). Each section table and
column carries the description its class and attribute have in the IDP
configuration. AWS Context reads those descriptions with the table metadata, so
an agent sees that `inference_result.ytdnetpay` is "year-to-date net pay", and
not only a column name.

## What the script does

`aws_context_demo.py` has one subcommand per step:

| Subcommand | What it does |
|---|---|
| `create` | Creates an IAM ingestion role, an AWS Context **connection** to the Glue Data Catalog scoped to the stack's reporting database, and an **agent context** over that connection, mapped to the built-in Data ontology. Records the IDs in a state file. |
| `demo` | Prints one section table's description and column comments as IDP wrote them, then searches the agent context, asks a question and prints the cited answer, and runs a SQL query through AWS Context. |
| `search`, `ask`, `sql` | Run one search, question or SQL statement of your own. |
| `mcp` | Prints the command that connects Claude Code to the agent context over MCP. |
| `delete` | Deletes the agent context, the connection and the role. |

The data never leaves the reporting bucket. AWS Context indexes the catalog
metadata, and `ExecuteSql` and agentic retrieval read the Parquet files in place
when an answer needs the values.

## Prerequisites

- An IDP stack in a Region where AWS Context is available: **us-east-1,
  us-west-2 or eu-west-1**. It is not available in AWS GovCloud (US).
- At least one processed document, so that a `document_sections_*` table exists.
  For example:

  ```bash
  idp-cli run-inference --stack-name <stack-name> --dir ../ --file-pattern lending_package.pdf --monitor
  ```

  Tables created by an IDP release without column descriptions are backfilled
  by the next document of each class that the stack processes.
- Python 3.12 and the AWS SDK versions in `requirements.txt` (the first with an
  AWS Context client):

  ```bash
  python3 -m venv .venv && . .venv/bin/activate
  pip install -r requirements.txt
  ```

- Credentials that can create an IAM role and pass it to AWS Glue, call the
  `context:*` operations the script uses, read the stack's outputs
  (`cloudformation:DescribeStacks`), check and set Glue catalog discovery
  (`glue:GetCatalogDiscovery`, `glue:PutCatalogDiscovery`), and read the
  reporting database and bucket (`glue:GetTable`, `glue:GetTables`,
  `glue:GetPartitions`, `s3:ListBucket` and `s3:GetObject`). The script reads data with **your own
  credentials**, so each caller sees only what their own IAM permissions allow.
- **AWS Glue catalog discovery** turned on for the account and Region. Glue sends
  metadata to AWS Context only when it is on. It is an account-wide setting, so
  `create` refuses to change it unless you pass `--enable-catalog-discovery`,
  and `delete` leaves it as it is.

## Run it

```bash
python3 aws_context_demo.py --region us-east-1 create --stack-name <stack-name>
# Glue sends the metadata in the background; allow a few minutes.
python3 aws_context_demo.py --region us-east-1 demo
python3 aws_context_demo.py --region us-east-1 ask "What is the average year-to-date net pay on processed payslips?"
python3 aws_context_demo.py --region us-east-1 sql 'SELECT COUNT(*) AS "n" FROM {metering}'
python3 aws_context_demo.py --region us-east-1 mcp
python3 aws_context_demo.py --region us-east-1 delete
```

In `sql`, write each table as `{table_name}`. The script replaces it with the
table's quoted Glue ARN, which is how `ExecuteSql` names tables, and lists the
tables in the request. Quote every column name: column names are lowercase, and
an unquoted identifier is upper-cased.

⚠️ **A column whose attribute name has capital letters cannot be selected by
name through `ExecuteSql`.** Glue stores column names in lowercase, and IDP's
Parquet files keep the case of the class schema. AWS Context checks a query
against the lowercase catalog name and then reads the file by that name, so
`"inference_result.ytdgrosspay"` is not found in the file, and the Parquet
spelling `"inference_result.YTDGrossPay"` is refused as not in the catalog.
Classes with snake_case attribute names, such as `W2` and `Bank-Statement` in
the lending preset, query normally, and so do IDP's own columns such as
`document_id` and `config_version`. `SELECT *` returns every column whatever
its case. Agentic retrieval (`ask`) falls back to it, so questions still get
answered from the data. Athena ignores case, so this affects only AWS Context.

## Cost

Creating and storing the context graph for Glue Data Catalog metadata has no
charge. Searches, questions and SQL queries are agentic operations, billed per
agent-unit, and a new account has a one-time trial allowance. See
[AWS Context pricing](https://aws.amazon.com/data/context/pricing/). Run
`delete` when you are done.

## Things to know before using this with real data

- **The agent context sees the whole reporting database.** IDP's reporting
  tables are not divided by user or by configuration-version scope, so an IDP
  user restricted to some configuration versions in the web UI is not
  restricted here. Access is decided by the caller's IAM and AWS Lake Formation
  permissions on the tables. Scope the connection, or grant Lake Formation
  permissions, before you give other people access.
- **What the agent retrieves is document text, so treat it as untrusted.** The
  rows `ask` and the MCP tools return were extracted from documents someone
  uploaded, and a document can carry text written to steer whatever model reads
  it. That matters most on the `mcp` path, which puts the rows in front of a
  coding agent that can run commands: do not let such a session act on
  instructions found in the data, and keep its tool permissions narrow. The
  same goes for the table and column descriptions: when a class was created by
  Discovery, its descriptions were written by a model from an uploaded document,
  and an agent reads catalog descriptions as schema documentation.
- **Extracted data is often personal data.** Lending, healthcare and tax
  documents produce names, account numbers and identifiers. Check your data
  handling requirements before connecting the reporting database to another
  service.
- **Descriptions come from configuration.** IDP fills a column's comment only
  when the column has none, so a comment written in the Glue catalog is never
  overwritten, and editing a description in the IDP configuration does not
  change a comment already written. To pick up an edited description, remove the
  column's comment in Glue; the next document of that class writes the current
  one.
