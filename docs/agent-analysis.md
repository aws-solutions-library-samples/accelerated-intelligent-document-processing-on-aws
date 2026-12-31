---
title: "Agent Analysis Feature"
description: "Natural language analytics and data visualization feature"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Agent Analysis Feature

The GenAIIDP solution includes an integrated Agent Analysis feature that provides intelligent document analysis capabilities through multiple specialized AI agents. This feature enables you to interactively query and analyze your processed document data using natural language, with an intelligent orchestrator that routes queries to the most appropriate specialized agent.

## Overview

The Agent Analysis feature provides intelligent data exploration and analysis capabilities through:

- **Multi-Agent Architecture**: Multiple specialized agents handle different types of queries
- **Intelligent Orchestration**: Automatic routing of queries to the most appropriate agent
- **Natural Language Querying**: Ask questions about your document data in plain English
- **Automated SQL Generation**: Analytics agents convert questions into optimized SQL queries
- **Interactive Visualizations**: Generate charts, graphs, and tables from query results
- **Real-time Analysis**: Get insights from your processed documents without manual data analysis
- **Sandboxed Code Execution**: Python visualization code runs in AWS Bedrock AgentCore Code Interpreter sessions, which hold no AWS credentials and cannot reach public internet hosts, but can reach Amazon S3 in their own region (see [Network reach of the Python interpreter](#network-reach-of-the-python-interpreter))
- **MCP Integration**: Connect external systems and tools via Model Context Protocol (MCP) servers

https://github.com/user-attachments/assets/e2dea2c5-5eb1-42f6-9af5-469afd2135a7

## Key Features

- **Multi-Agent System**: Specialized agents for different types of queries (analytics, calculations, etc.)
- **Intelligent Orchestration**: Automatic query routing based on content analysis and agent capabilities
- **Multi-Agent Selection**: Select multiple agents simultaneously for complex analysis workflows
- **MCP External Integration**: Connect custom external tools and systems via MCP servers
- **Sandboxed Architecture**: All code execution happens in AWS Bedrock AgentCore Code Interpreter sessions, not in Lambda functions; a session has no AWS credentials and cannot reach public internet hosts, but can reach Amazon S3 in its own region (see [Network reach of the Python interpreter](#network-reach-of-the-python-interpreter))
- **Database Schema Discovery**: Analytics agents automatically explore and understand your database structure
- **Flexible Visualization**: Supports multiple chart types including bar charts, line charts, pie charts, and data tables
- **Query History**: Track and manage previous questions through the web interface with agent selection memory
- **Real-time Progress**: Live display of agent thought processes and execution steps
- **Error Handling**: Intelligent retry logic for failed queries with automatic corrections

## Architecture

The architecture of the Agent Analysis feature is shown below. The Web UI and the API Gateway REST API it calls are the same components the rest of the IDP system uses — this feature adds new operations to the existing single `POST /op/{field}` route rather than a new API. Note the inclusion of Amazon Athena and the AgentCore Code Interpreter is specific to the Analytics Agent, but the Agent Request Handler and Processor lambdas along with jobs table are used for all agents, including [MCP agents](./custom-MCP-agent.md).

![Architecture Diagram](../images/IDP-AnalyticsAgent.drawio.png)

### Multi-Agent System

The Agent Analysis feature uses a multi-agent architecture with:

1. **Orchestrator Agent**: Routes queries to appropriate specialized agents based on query content and agent capabilities
2. **Analytics Agent**: Handles data analysis, SQL generation, and visualization creation
3. **External MCP Agents**: Custom agents connected via Model Context Protocol servers

### Agent Workflow

1. **Question Processing**: User submits a natural language question through the web UI
2. **Agent Selection**: User can choose multiple specific agents or let the orchestrator decide automatically
3. **Query Routing**: Orchestrator analyzes the query and routes it to the most appropriate specialized agent
4. **Specialized Processing**: Selected agent processes the query using its specific tools and capabilities
5. **Result Generation**: Agent generates appropriate responses (visualizations, calculations, text, etc.)
6. **Result Display**: Final results are displayed in the web interface with agent conversation history

### Analytics Agent Workflow

For data analysis queries, the Analytics Agent follows this workflow:

1. **Database Discovery**: Agent explores database schema using `get_database_info` tool
2. **SQL Generation**: Agent converts the question into optimized SQL queries with proper column quoting
3. **Query Execution**: One read-only SQL statement at a time is executed against Amazon Athena, with results stored in S3
4. **Data Processing**: The results of the last successful query are copied into the AWS Bedrock AgentCore sandbox
5. **Visualization Generation**: Python code generates charts or tables from the data
6. **Result Display**: Final visualizations are displayed in the web interface

### Security Architecture

The Agent Analysis feature implements a security-first design:

- **Sandboxed Execution**: All Python code runs in the AWS-managed Bedrock AgentCore Code Interpreter. A session holds no AWS credentials and cannot reach public internet hosts, but it can reach Amazon S3 in its own region; see [Network reach of the Python interpreter](#network-reach-of-the-python-interpreter)
- **Caller's Rows Only**: Every query returns only the rows of the documents the signed-in user may read: their configuration-profile scope, and no Test Studio run documents for a role without Test Studio. The limit is applied in code by rewriting the query before Athena runs it, and a query that cannot be limited is refused; see [Analytics queries return only the caller's rows](./rbac.md#analytics-queries-return-only-the-callers-rows)
- **Table Descriptions From the Active Profile**: The agent describes the document classes, tables and attribute names of the active configuration profile, whatever the user's scope. The description holds no document data, and the rows a query returns stay limited as above
- **Secure Data Transfer**: Query results are transferred via S3 and AgentCore APIs, never through direct file system access
- **Session Management**: The agent's Code Interpreter session is stopped when the agent's answer ends, whether it succeeded or failed, rather than left to its timeout; the next question starts a new one
- **Minimal Permissions**: Each component requests only the necessary AWS permissions
- **Audit Trail**: Comprehensive logging and monitoring for security reviews

#### Network reach of the Python interpreter

The Python tool runs code on `aws.codeinterpreter.v1`, the AWS-managed interpreter
the `bedrock_agentcore` SDK uses by default. What a session on it can reach is set by
the managed service, not by this solution, and a session on that interpreter is not
fully cut off from the network. Measured from a session in `us-west-2` on 2026-11-10:

| From inside a session | Result |
|---|---|
| DNS lookup of a public name (`example.com`) | fails: the name does not resolve |
| HTTPS GET to `https://example.com` | fails: the name does not resolve |
| TCP connection to a public address (`1.1.1.1:443`) | fails: network unreachable |
| DNS lookup of Amazon S3 in the session's region | succeeds |
| HTTP PUT to a presigned URL for a bucket in the session's region | succeeds, and the object arrives in the bucket |
| TCP connection to Amazon S3 in another region, or HTTPS to regional STS | fails: network unreachable |
| TCP connection to other AWS endpoints in the region (DynamoDB, Lambda, Bedrock runtime, CloudWatch Logs), checked once by hand | fails: network unreachable |
| Instance metadata service at `169.254.169.254` | answers (it issues a session token) but lists no role |
| AWS credentials in the environment, in `~/.aws`, from the instance metadata service or a container credential endpoint | none present |

So code running in a session has no credentials of its own and no general internet
access, but it can send data to Amazon S3 in that region. The measured PUT went to a
bucket in the same account; a presigned URL carries its own signature, so a bucket in
another account in that region is expected to accept a PUT the same way, but that case
was not measured. Treat the result of every query the agent runs as data that code in
the session can read and can write to such a location. Only `us-west-2` was measured,
and AWS endpoints other than those listed were not tested; another region may differ.

To re-measure, run `make stacktest-sandbox-network` (it needs no stack, and creates
and deletes its own bucket). It prints a pass/fail table against the posture above
and exits 1 if the posture has changed. That table describes the session itself, as
measured by fixed code that runs without the guard described next.

#### What the agent's code can do in a session

The analytics agent's Python runs only after two layers:

1. **A check on the code's text.** Before the code is sent, the solution reads it and
   refuses code that imports anything outside a list of data, charting and
   standard-library computation modules, reads or writes any file other than a
   literal file name in the working directory, or uses dynamic lookup, evaluation,
   type annotations that are not plain type names, or the functions that evaluate
   annotations. Refused code is returned to the agent with the reason, so it can
   rewrite it.
2. **A guard in the session's Python process.** Every call the agent makes starts by
   installing an audit hook in the session's Python process, which then refuses,
   whatever the code says: starting a process or running a shell command, opening a
   socket or resolving a host name from Python, loading native code through `ctypes`,
   loading code from data (unpickling anything that names a function or a class,
   whichever library reads the pickle), reading or listing a file outside the
   directories the session needs (the working and temporary directories, the Python
   and library installation, matplotlib's data, fonts and caches, and the time zone
   database), and always `/proc`, `/sys` and `/dev`, writing outside the working and
   temporary directories, and writing a file Python would import. The data and
   charting libraries are loaded before the hook is added, so charts, tables and
   statistics work as before. If the guard cannot be installed, the code does not
   run.

Together the two layers keep the agent's code to data computation: with no way to run
arbitrary Python, it has no network access, including to Amazon S3 and the instance
metadata address, and no native code. That rests on both layers rather than on the
guard alone, because the guard works inside the process the code runs in and not
every native operation raises an event it sees; code that did run arbitrary Python
could reach native code and, through it, the network the session itself has. Neither
layer is an isolation boundary on its own. The boundary is the Code Interpreter
session, which holds no credentials, as measured above.

### Data Flow

```
User Question → Analytics Request Handler → Analytics Processor → Agent Tools:
                                                                  ├── Database Info Tool
                                                                  ├── Athena Query Tool
                                                                  ├── Code Sandbox Tool
                                                                  └── Python Execution Tool
                                                                       ↓
Results ← Web UI (polls getAgentJobStatus over the REST API) ← DynamoDB ← Agent Response
```

## Available Tools

The analytics agent has access to four specialized tools:

### 1. Database Information Tool

- **Purpose**: Discovers database schema and table structures
- **Usage**: Automatically called to understand available tables and columns
- **Output**: Table names, column definitions, and data types

### 2. Athena Query Tool

- **Purpose**: Executes SQL queries against the analytics database
- **Statements**: each call runs exactly one read-only statement — a `SELECT`
  (optionally starting with `WITH`), or a `SHOW` or `DESCRIBE` statement for schema
  discovery. Anything else (more than one statement, DDL, `INSERT`/`UPDATE`/`DELETE`/`MERGE`,
  `UNLOAD`, `EXPLAIN`, `PREPARE`/`EXECUTE`, external or inline functions, table
  functions, Lambda-backed catalogs, session statements) is refused before it reaches
  Athena, and the agent is told why so it can rewrite the query
- **Features**:
  - Automatic column name quoting for Athena compatibility
  - Query result storage in S3
  - Error handling and retry logic
  - Support for both exploratory and final queries

### 3. Code Sandbox Tool

- **Purpose**: Copies the results of the agent's most recent successful query into the
  AgentCore sandbox as `query_results.csv`
- **Input**: none. The tool takes no S3 location; it reads only the result object Athena
  reported for the last query the agent ran successfully, refuses when there is none,
  and names that query in its reply
- **Environment**: Runs in the Code Interpreter session, with no access to the Lambda file system, no AWS credentials, and no public internet access, though it can reach Amazon S3 in the session's region (see [Network reach of the Python interpreter](#network-reach-of-the-python-interpreter))
- **Data Format**: CSV files containing query results

### 4. Python Execution Tool

- **Purpose**: Generates visualizations and tables from query data
- **Libraries**: Pandas, NumPy, Matplotlib and standard-library computation
  modules; the check also accepts SciPy and seaborn, which run only if the session
  provides them. Before the code runs, it is checked against a list of what
  analysis needs: it may import only those modules and a listed set of their
  submodules (such as `matplotlib.pyplot`, `numpy.random` and `scipy.stats`), and may
  reach into a module only through a listed path, so a module's internals and the
  modules it imported are refused
  however they are spelled. It may read and write only literal file names in the
  working directory with a data or image suffix (`.csv`, `.json`, `.png`, ...), and
  pandas' `agg`, `apply`, `transform` and `aggfunc=` take a function or a name such
  as `'sum'`. Code that loads native libraries, imports or evaluates code by a
  computed name, deserialises with pickle (`read_pickle`, `allow_pickle=True`), runs
  a process, reaches frames or double-underscore attributes, contains a URL, or
  changes a pandas or matplotlib setting that loads code by name is returned to the
  agent with an error instead of being run
- **What the check is**: a check on the code's text, not a sandbox boundary. A
  construction it does not recognise still runs. While the code runs, a guard in the
  session's Python process refuses processes, sockets, the audited native-code
  operations, loading code from data and files outside the directories the session
  needs whatever the code says (see
  [What the agent's code can do in a session](#what-the-agents-code-can-do-in-a-session)),
  and the session itself is set by the Code Interpreter (see
  [Network reach of the Python interpreter](#network-reach-of-the-python-interpreter)).
  The session holds only the result of the caller's own query
- **Output**: JSON-formatted charts and tables for web display

## Using Agent Analysis

### Accessing the Feature

1. Log in to the GenAIIDP Web UI
2. Open the **Document Analytics** page by its address: append `#/documents/agents`
   to the Web UI URL. The side navigation has no link to it; the breadcrumb trail
   reads **Document Processing › Documents › Document Analytics**. For a
   conversational interface reachable from the navigation, use
   [Agent Chat](agent-companion-chat.md)
3. You'll see a chat-like interface for querying your document data

The page's agents come from `listAvailableAgents`, and queries go through
`submitAgentQuery`; both allow the Admin, Author and Viewer groups (see
[rbac.md](rbac.md)).

### Agent Selection

The Agent Analysis interface allows you to select from multiple available agents:

**Multi-Agent Selection:**

- Select multiple agents simultaneously for complex analysis workflows
- Use "Select All Agents" / "Deselect All Agents" for bulk selection
- Each agent brings specialized capabilities to your analysis

**Available Agent Types:**

- **Analytics Agent**: Database queries, SQL generation, and data visualization
- **Error Analyzer Agent**: Diagnoses document processing failures (see [error-analyzer.md](error-analyzer.md))
- **Code Intelligence Agent**: Code-related assistance and technical documentation (see [code-intelligence.md](code-intelligence.md))
- **External MCP Agents**: Custom tools and systems integrated via MCP servers

The registered agents are in `lib/idp_common_pkg/idp_common/agents/factory/registry.py`,
except the External MCP agents, which are read from each stack's secret by
`lib/idp_common_pkg/idp_common/agents/external_mcp/registration.py`.
The **Quick Start** agent is registered in `registry.py` too, but it is left out of this list:
it runs only from its own panel, which offers it to Admins (see
[Quick Start](quick-start.md)), and `submitAgentQuery` refuses a query that names it.

**Selecting Code Intelligence or an External MCP agent with a data agent.** Both
send their query to a service outside your deployment, so a query uses them under
the same rule as the Agent Companion Chat (see
[Opt-in agents and conversations that hold your data](agent-companion-chat.md#opt-in-agents-and-conversations-that-hold-your-data)).
Selecting one is what opts in to it. Once the Analytics Agent or the Error Analyzer
Agent has returned a result while answering the query, an opt-in agent that is also
selected answers that it is not available instead of running. One that is used
before any data agent has returned a result runs normally, and one selected on its
own always runs, because no data-agent result can reach it. So "Select All Agents"
still works; to get both a code answer and an answer about your data, ask them as
two separate queries. While the selection holds a data agent together with another
agent, which "Select All Agents" does whenever the deployment has both, a note under
the agent list says so before you submit.

**Agent Selection Tips:**

- Select specific agents when you know what type of analysis you need
- Choose multiple agents for comprehensive analysis requiring different capabilities
- The system intelligently routes your question to the most appropriate selected agents

### MCP Integration

**Custom System Integration:**

- Click "🚀 NEW: Integrate your own systems with MCP!" to learn about connecting external tools
- Add custom agents without code changes or redeployments
- Integrate APIs, databases, and specialized tools via Model Context Protocol servers

For detailed MCP setup instructions, see the [Custom MCP Agent Documentation](./custom-MCP-agent.md).

### Asking Questions

The agent can answer various types of questions about your processed documents:

**Document Volume Questions:**

- "How many documents were processed last month?"
- "What's the trend in document processing over time?"
- "Which document types are most common?"

**Processing Performance Questions:**

- "What's the average processing time by document type?"
- "Which documents failed processing and why?"
- "Show me processing success rates by day"

**Content Analysis Questions:**

- "What are the most common vendor names in invoices?"
- "Show me the distribution of invoice amounts"
- "Which documents have the highest confidence scores?"

**Comparative Analysis Questions:**

- "How do confidence scores vary by document type?"
- "What's the relationship between document size and processing time?"

### Sample Queries

Here are some example questions you can ask:

```
"Show me a chart of document processing volume by day for the last 30 days"

"What are the top 10 most common document classifications?"

"Create a table showing average confidence scores by document type"

"Plot the relationship between document page count and processing time"

"Which extraction fields have the lowest average confidence scores?"
```

### Understanding Results

The agent can return three types of results:

1. **Charts/Plots**: Visual representations of data trends and patterns
2. **Tables**: Structured data displays for detailed information
3. **Text Responses**: Direct answers to simple questions

Each result includes:

- The original question
- SQL queries that were executed
- The final visualization or answer
- Agent reasoning and thought process

### In French (Canada) or Korean

The agents answer in the language the web UI is in (see
[Interface language](web-ui.md#interface-language)), whichever language the question is
asked in. A text answer is written in that language, and so are the title, axis labels and
legend of a chart and the column headings of a table. The SQL the Analytics Agent runs, the
Python it writes, and the values it returns (document IDs, document class names, dates and
amounts as the database holds them) are as they would be in English, so a question is
answered with the same queries in every language. If you ask for another language in the
question, the agent uses it.

The Code Intelligence agent and external MCP agents are the exception. Their queries go to
services outside the deployment, so they are not given the UI's language, and when one of
them is the only agent selected on the Document Analytics page its answer is in English
unless the question asks for another language. When another agent is selected as well, the
answer comes from the orchestrator, which writes it in the UI's language.

The page sends the UI's language with each question (`locale` on `submitAgentQuery`), and
the processor uses it only when it is exactly one of the languages the UI ships translated;
any other value, or none, is treated as English, and in English the agents' instructions
are unchanged. A caller that sends no `locale`, such as a script or an extension calling the
API, gets English answers as before.

## Testing with Sample Data

The solution includes sample W2 tax documents for testing the analytics feature:

### Sample Documents Location

- **Path**: `/samples/w2/`
- **Files**: 20 sample W2 documents (W2_XL_input_clean_1000.pdf through W2_XL_input_clean_1019.pdf)
- **Purpose**: Realistic test data for exploring analytics capabilities
- **Source**: Sample W2 documents are from [this kaggle dataset](https://www.kaggle.com/datasets/mcvishnu1/fake-w2-us-tax-form-dataset) and are 100% synthetic with a [CC0 1.0 public domain license](https://creativecommons.org/publicdomain/zero/1.0/).

### Testing Steps

1. **Upload Sample Documents**:

   - Use the Web UI to upload documents from the `/samples/w2/` folder
   - Or copy them directly to the S3 input bucket

2. **Wait for Processing**:

   - Monitor document processing through the Web UI dashboard
   - Ensure all documents complete successfully

3. **Try Sample Queries**:

   ```
   "How many W2 documents have been processed?"

   "Make a bar chart histogram of total earnings in all W2s with bins $25000 wide"

   "What employee from the state of California paid the most tax?"

   "What is the ratio of state tax paid to federal tax paid for the following states: Vermont, Nevada, Indiana, and Oregon?"
   ```

## Configuration

The Agent Analysis feature is configured through the configuration editor, not
through CloudFormation parameters.

### Model Selection

The model is `agents.chat_companion.model_id`, editable under Agents in the
configuration editor without a stack update:

```yaml
agents:
  chat_companion:
    model_id: us.anthropic.claude-haiku-4-5-20251001-v1:0
```

**Supported Models:** the configuration editor offers every model in the
`agents.chat_companion.model_id` enum of the configuration schema in
`patterns/unified/template.yaml`, in its `us.`, `eu.` and `global.` forms. Common
choices:

- `us.anthropic.claude-haiku-4-5-20251001-v1:0` (Default)
- `us.anthropic.claude-sonnet-4-6` (recommended for complex reasoning)
- `us.anthropic.claude-sonnet-5`
- `us.anthropic.claude-sonnet-5-5`
- `us.anthropic.claude-sonnet-5-6` and `us.anthropic.claude-opus-5-6` (thinking cannot be turned off; no `eu.` profile, so EU stacks use the `global.` forms)
- `us.anthropic.claude-haiku-5-5`
- `us.anthropic.claude-sonnet-4-5-20250929-v1:0` (legacy; end of life 2027-04-08)
- `us.amazon.nova-pro-v1:0`
- `us.amazon.nova-lite-v1:0`

### Infrastructure Components

The feature automatically creates:

- **DynamoDB Table**: Tracks analytics job status and results
- **Lambda Functions**: Request handler and processor functions
- **API Resolvers**: the agent operations the REST API dispatcher routes to (`nested/api-resolvers/`)
- **IAM Roles**: Minimal permissions for secure operation

### Environment Variables

Key configuration settings:

- `ANALYTICS_TABLE`: DynamoDB table for job tracking
- `ATHENA_DATABASE`: Database containing processed document data
- `ATHENA_OUTPUT_LOCATION`: S3 location for query results
- `CHAT_COMPANION_MODEL_ID`: AI model for agent processing

## Best Practices

### Query Optimization

1. **Start Broad**: Begin with general questions before diving into specifics
2. **Be Specific**: Clearly state what information you're looking for
3. **Use Follow-ups**: Build on what you learned in previous questions to explore topics in depth (note: each question is independent; there is no actual conversation history)
4. **Check Results**: Verify visualizations make sense for your data

### Security Best Practices

1. **Data Access**: Only authenticated users can access analytics features
2. **Query Isolation**: Each user's queries are isolated and tracked separately
3. **Audit Logging**: All queries and results are logged for security reviews
4. **Sandbox Reach**: Python code runs with no AWS credentials and no public internet access, but it can reach Amazon S3 in the session's region (see [Network reach of the Python interpreter](#network-reach-of-the-python-interpreter))

## Troubleshooting

### Common Issues

**Agent Not Responding:**

- Check CloudWatch logs for the Analytics Processor Lambda function
- Verify Bedrock model access is enabled for your selected model
- Ensure sufficient Lambda timeout (15 minutes) for complex queries

**SQL Query Errors:**

- Agent automatically retries failed queries up to 5 times
- Check that column names are properly quoted in generated SQL
- Verify database permissions for Athena access

**Visualization Errors:**

- Check that query results contain expected data types
- Verify Python code generation in AgentCore sandbox
- Review agent messages for detailed error information

**Performance Issues:**

- Consider using simpler queries for large datasets
- Try breaking complex questions into smaller parts
- Monitor Athena query performance and optimize if needed

### Monitoring and Logging

- **CloudWatch Logs**: Detailed logs for both Lambda functions
- **DynamoDB Console**: View job status and results directly
- **Athena Console**: Monitor SQL query execution and performance
- **Agent Messages**: Real-time display of agent reasoning in web UI

## Cost Considerations

The Agent Analysis feature uses several AWS services that incur costs:

- **Amazon Bedrock**: Model inference costs for agent processing
- **AWS Bedrock AgentCore**: Code interpreter session costs
- **Amazon Athena**: Query execution costs based on data scanned
- **Amazon S3**: Storage costs for query results
- **AWS Lambda**: Function execution costs
- **Amazon DynamoDB**: Storage and request costs for job tracking

To optimize costs:

- Choose appropriate Bedrock models based on accuracy vs. cost requirements
- Monitor usage through AWS Cost Explorer

## Integration with Other Features

The Agent Analysis feature has access to _all_ tables that the GenAIIDP stores in Athena. Therefore it integrates seamlessly with other GenAIIDP capabilities:

### Evaluation Framework Integration

- Query evaluation metrics and accuracy scores
- Analyze patterns in document processing quality
- Compare performance across different processing patterns

### Assessment Feature Integration

- Explore confidence scores across document types
- Identify low-confidence extractions requiring review
- Analyze relationships between confidence and accuracy
