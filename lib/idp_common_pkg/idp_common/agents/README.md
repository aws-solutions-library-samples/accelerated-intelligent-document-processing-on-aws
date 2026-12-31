# Conversational Agent System

A multi-turn conversational AI system that provides intelligent assistance through specialized agents with persistent memory and real-time streaming responses.

## Overview

The Conversational Agent System enables natural, multi-turn conversations with AI agents that can help with document analysis, data analytics, error diagnosis, and more. The system automatically routes user queries to the most appropriate specialized agent and maintains conversation history for contextual responses.

### Key Features

- **Multi-Turn Conversations**: Maintains context across multiple exchanges
- **Persistent Memory**: Stores conversation history in DynamoDB
- **Real-Time Streaming**: Streams responses as they are generated, over a Lambda Function URL with `InvokeMode=RESPONSE_STREAM`
- **Automatic Agent Selection**: Orchestrator routes queries to the best agent
- **All Agents Available**: No manual agent selection needed
- **Session-Based**: Each conversation has a unique session ID

## Architecture

```
User Message
    ↓
Browser SigV4-signs and POSTs directly to the chat streaming
Lambda Function URL (POST /chat/agent, InvokeMode=RESPONSE_STREAM)
    ↓
Create Conversational Orchestrator
    ├─ Load conversation history from memory
    ├─ Include all registered agents
    └─ Configure context management
    ↓
Stream Response as Server-Sent Events on the open response body
    ├─ Emit each chunk as one SSE frame in real time
    ├─ Store in memory table
    └─ Emit the final response event
    ↓
User receives streaming response
```

There is a second, non-streaming delivery path for environments where Lambda
Function URLs are unavailable (notably AWS GovCloud, where `streamUrl` in the UI's `runtime-config.json` is
empty). In that case the UI calls the `sendAgentChatMessage` field on the API
Gateway REST API, which routes through the dispatcher to `AgentChatResolver`;
that Lambda stores the user message in `ChatMessagesTable` and async-invokes
`AgentChatProcessor`, and the UI polls `getChatMessages` until the final
assistant message appears (see `src/ui/src/api/chat-poll.ts`). Because the
processors persist only the final message, this path shows a spinner followed by
the complete answer rather than token-by-token output.

## Components

### 1. Lambda Functions

#### AgentChatResolver
- **Purpose**: Entry point for user messages
- **Location**: `nested/api-resolvers/src/lambda/agent_chat_resolver/`
- **Responsibilities**:
  - Validates incoming messages
  - Stores user messages in DynamoDB
  - Invokes the processor asynchronously
  - Returns immediate acknowledgment

#### AgentChatProcessor
- **Purpose**: Processes messages and generates responses
- **Location**: `src/lambda/agent_chat_processor/`
- **Responsibilities**:
  - Refuses a turn on a session id another user owns, before any memory loads
    (`idp_common.chat_session_owner`; the entry paths check first)
  - Creates conversational orchestrator with all agents, keyed on the verified
    caller's Cognito `sub` from the event's `identity`, never on a request-body value
  - Loads conversation history from memory
  - Streams responses in real-time
  - Stores responses in memory

### 2. Core Modules

#### Agent Factory (`factory/agent_factory.py`)
Central factory for creating and managing agents.

**Key Method**:
```python
create_conversational_orchestrator(
    agent_ids: List[str],
    session_id: str,
    config: Dict[str, Any],
    session: Any,
    user_id: str = "",
) -> Agent
```

Creates an orchestrator with:
- Memory hooks for conversation history, keyed on `user_id` and `session_id`. With
  no `user_id` the orchestrator is built without memory: it neither loads nor stores
  an earlier turn. `create_conversational_agent` takes the same argument.
- Conversation manager for context optimization
- All specified agents as tools

#### Memory Provider (`utils/memory_provider.py`)
Manages conversation history persistence in DynamoDB.

**Features**:
- Stores each conversation under the user and the session it belongs to, so two
  users who send the same session id never see each other's history. `user_id` is
  required and must not contain `#`.
- Stores messages in JSON arrays within DynamoDB items
- Automatically loads recent conversation history
- Groups messages into turns for efficient context
- Handles message size limits with truncation
- Creates new items when approaching 400KB DynamoDB limit

**Usage**:
```python
from idp_common.agents.utils.memory_provider import DynamoDBMemoryHookProvider

memory_provider = DynamoDBMemoryHookProvider(
    table_name="IdpHelperChatMemoryTable",
    session_id="user-session-123",
    user_id="<cognito sub of the signed-in user>",
    region_name="us-east-2",
    max_history_turns=20
)

# Add to agent
agent.hooks.add_hook(memory_provider)
```

#### Conversation Manager (`utils/conversation_manager.py`)
Optimizes conversation context to stay within token limits.

**Features**:
- Drops verbose tool results to reduce context size
- Applies sliding window to keep recent turns
- Preserves important context
- Configurable tool dropping and window size

**Usage**:
```python
from idp_common.agents.utils.conversation_manager import DropAndSlideConversationManager

conversation_manager = DropAndSlideConversationManager(
    tools_to_drop=("read_multiple_files",),
    keep_call_stub=True,
    window_size=20,
    should_truncate_results=True
)

# Add to agent
agent.conversation_manager = conversation_manager
```

**Summarizing instead of trimming**: use `MeteredSummarizingConversationManager`
from the same module, not Strands' `SummarizingConversationManager`. Strands'
manager summarizes with a direct call to the agent's model that the event loop
never records, so the summary's tokens are missing from
`agent.event_loop_metrics.accumulated_usage` and from any metering read from it.
The metered subclass summarizes exactly as Strands does and adds each summary's
usage to the agent's metrics. It takes the same arguments except
`summarization_agent`, which it refuses, because that agent would record the usage
on its own metrics. Agentic extraction uses it; see the
[extraction module README](../extraction/README.md#a-failed-agent-run-is-still-metered--idp_commonutilsmeteringfailure_metering).

### 3. Data Storage

#### ChatMessagesTable (DynamoDB)
Stores all chat messages for display and retrieval.

**Schema**:
- **PK**: `session_id` (e.g., "user-session-123")
- **SK**: `timestamp` (ISO-8601 format)
- **Attributes**: role, content, isProcessing, ExpiresAfter

The key carries no user, so every read and delete of it is preceded by an ownership
check against `ChatSessionOwnersTable` below.

#### ChatSessionOwnersTable (DynamoDB)
Records which signed-in user each chat session id belongs to. Written and read by
`idp_common.chat_session_owner` (vendored verbatim into the chat resolvers, which
do not include `idp_common` in their images).

**Schema**:
- **PK**: `sessionId`
- **Attributes**: `ownerSub` (the owner's Cognito `sub`), `ExpiresAfter`, and
  `dataResultsAt` (epoch seconds; present once the session holds Analytics or Error
  Analyzer results, see [Opt-in agents per session](#opt-in-agents-per-session))

The first user to use an id registers it with a conditional write; a second user can
neither register it nor read its history. A path that writes a turn registers an
unused id; `getChatMessages` and `deleteChatSession` never do. An id that already has
stored messages and no owner predates the table, and is registered only to the caller
holding the earlier record of using it (their `ChatSessionsTable` row, or the
Chat-with-Document ownership row). The expiry moves forward on every turn, so the row
outlives the messages written under it.

#### IdHelperChatMemoryTable (DynamoDB)
Stores conversation history for agent memory.

**Schema**:
- **PK**: `conversation#{user_id}#{session_id}`, where `user_id` is the caller's
  Cognito `sub` from verified claims. Memory written under the earlier
  `conversation#{session_id}` key is not read.
- **SK**: `timestamp` (ISO-8601 format)
- **Attributes**: conversation_history (JSON), message_count, last_updated,
  conversation_version, ExpiresAfter (the retention period after the item's last
  write, when `DATA_RETENTION_DAYS` is set)

Appending a message rewrites the whole newest item, so `conversation_version`
guards it: the write is conditional on the value that was read and advances it in
the same call, and a rejected write is rebuilt on a fresh read rather than
replacing the message another writer appended in between. Two invocations serving
one session — a resubmitted request, or a retried Lambda — are what make that
overlap possible. Items written before the guard existed carry no version
attribute; the first append to one adds it, so no migration is needed.

#### AgentTable (DynamoDB)

Stores the analytics agent's job records, including the conversation transcript the
analytics UI replays. Written by `DynamoDBMessageLogger` in
`agents/common/dynamodb_logger.py`.

**Schema**:
- **PK**: `agent#{user_id}`
- **SK**: `job_id`
- **Attributes**: `agent_messages` (JSON **string**, not a list), `agent_messages_version`

Each message inside `agent_messages` carries a `sequence_number`, and it is the
message's 1-based position in the stored array. The writer computes it as
`len(stored) + 1` from the array it read, inside the same conditional write — so it
costs no extra round trip, and the condition is what makes it exact: a write commits
only if nothing appended in between, so no two stored messages can have computed the
same length. It is unique across every logger writing the record, which matters
because each sub-agent in a turn has its own.

It is **not** a sort key: the writer appends, so the stored array is already in commit
order and the UI renders that order as it is. What the ordinal is for is naming one
message unambiguously. Two limits on how far to read it. Among messages written by this
code the series is `1..N` with no duplicates and no gaps, but a transcript written
before this behaviour existed keeps whatever its per-logger counters produced, and
during the Lambda version rollover a writer still on pre-upgrade code appends without
touching the version attribute, so the two can collide or skip — the same window the
version guard itself cannot close. And a position in the stored array is not a row
number on screen: the UI drops empty-content messages and splits a mixed
text-plus-`toolUse` assistant message into several rows.

`agent_messages` is the whole transcript held in one attribute, so appending a
message means reading the array, growing it by one and writing it back.
`agent_messages_version` guards that: each write is conditional on the value that
was read and advances it in the same call, so an append that overlapped another
writer's is rejected by DynamoDB and rebuilt on a fresh read instead of replacing
the other writer's message. Items written before the guard existed carry no version
attribute; the first append to one adds it, so no migration is needed.

Two things differ from `IdHelperChatMemoryTable` above, and both raise the stakes:

- **The overlap is the normal case, not an edge case.** Every sub-agent in a turn
  builds its own logger on the *same* `PK`/`SK`, and nothing caps how many
  sub-agents a turn may use, so several writers on one record is the ordinary
  shape rather than something a retry has to produce.
- **A rejected append is retried with jittered backoff**, because re-reading alone
  paces the loop without lowering the collision rate — the losers simply re-enter
  the same race in phase. The measured retention across writer counts is recorded
  in the module beside `_MAX_APPEND_ATTEMPTS`.

A message that still cannot be stored after the retry budget is dropped rather than
forced through by overwriting the transcript, which would trade one lost message for
all of them. The drop is logged with the job id and the message's role and timestamp
**and** counted on the `AgentTranscriptMessageDropped` CloudWatch metric in the
stack's namespace, which `AgentTranscriptMessageDroppedAlarm` reads. The metric
matters because a log line cannot be alarmed on, and invisibility is why the
unguarded version of this append went unnoticed
([#1098](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1098)).
The log line names role and timestamp rather than a sequence number because a message
that was never stored has no position in the transcript to name.

**The write pool is drained at `IDPAgent.__exit__`.** Writes are queued on a thread
pool so a DynamoDB round trip stays off the agent's critical path, and a Lambda
invocation ends with the execution environment being *frozen* rather than shut down —
the process is not signalled and does not exit, so nothing flushes the queue on its own.
An interpreter-exit hook is no substitute: the mechanism that would flush a pool is
`threading._register_atexit(_python_exit)` in `concurrent/futures/thread.py`, which
`join`s every worker with **no timeout**, and reaching it needs an orderly interpreter
shutdown that neither a freeze nor Python's default `SIGTERM` disposition provides.
`__exit__` calls the tracker's `shutdown`, and every logger built in production belongs
to an agent that passes through it: `agent_processor`'s `with agent:` and a sub-agent's
`with specialized_agent:` in the orchestrator.

The drain is **bounded** (`_DRAIN_TIMEOUT_SECONDS`, two seconds) because for a
sub-agent that exit happens mid-turn with the user waiting, and anything still
outstanding when the bound expires is reported on a **second** metric,
`AgentTranscriptDrainIncomplete`, rather than waited on indefinitely. It is a separate
metric from `AgentTranscriptMessageDropped` because the two license different
conclusions: a dropped message is gone, whereas `shutdown` stops waiting without
cancelling, so an abandoned write frequently commits when that execution environment is
next thawed — just after the session reading the transcript has moved on. It is lost
only if the environment is reclaimed instead of reused. Closing the pool also releases
its worker thread, which is not a daemon thread and otherwise idles for the remaining
life of a warm execution environment — one per sub-agent.

The drain is at `__exit__` rather than on the hook registry's own
`AfterInvocationEvent`, which does exist for teardown, because `shutdown` closes the
pool and `submit` then raises: an agent invoked twice would silently stop transcribing
after the first call.

⚠️ **Only the analytics agent records a transcript at all.** A tracker needs `job_id`
and `user_id`, which agent chat does not pass, and `AGENT_TABLE`, which is set on
`AgentProcessorFunction` and on `AgentCoreMCPHandlerFunction` (which builds no agent)
and on nothing else. Agent chat's multi-turn history lives in
`IdHelperChatMemoryTable` above, which is a different attribute with its own guard.

### 4. GraphQL API

#### Mutation: sendAgentChatMessage
Send a message to the conversational agent system.

```graphql
mutation SendMessage {
  sendAgentChatMessage(
    prompt: "How can I analyze document processing errors?"
    sessionId: "user-session-123"
    method: "chat"
  ) {
    role
    content
    timestamp
    isProcessing
    sessionId
  }
}
```

#### Receiving the reply: the SSE stream

There is no subscription to receive replies on. `onAgentChatMessageUpdate` is
declared in `nested/api-resolvers/src/api/schema.graphql` and the UI still
imports its operation document, but `src/ui/src/hooks/use-agent-chat.ts` sets
`useHttpApiTransport` to a constant `true`, so the effect that would open the
subscription returns immediately and the `client.graphql` call inside it is
unreachable. The REST client would hand back a no-op handle anyway, and the
field has no entry in the dispatcher's RBAC manifest, so it is default-denied
with a 403.

Replies arrive one of two ways, chosen by whether a streaming Function URL is
configured:

**With a Function URL (the commercial default)** the hook calls `streamChat`
against the Lambda Function URL, which runs with
`InvokeMode=RESPONSE_STREAM`. The browser reads the body as Server-Sent
Events, and each event carries the same shape the subscription used to
deliver, so events feed straight into the message list. This is the only
true token-by-token path.

```
POST <streamUrl>/chat/agent        (SigV4, IAM-authed)
body: { prompt, sessionId, method, enableCodeIntelligence, enableExternalMcpAgents, locale }

→ text/event-stream; one event per chunk, terminal event marks completion
```

**Without one (for example GovCloud)** the hook sends
`sendAgentChatMessage` over the REST API, which async-invokes the processor,
and then polls `getChatMessages` for the new assistant reply
(`src/ui/src/api/chat-poll.ts`). It baselines the existing assistant message
keys *before* sending so the poll matches only the new reply, which keeps it
independent of client and server clocks. Because the processor persists only
the final message, this path shows a spinner and then the complete answer.

#### Query: getChatMessages
Retrieve conversation history.

```graphql
query GetHistory {
  getChatMessages(sessionId: "user-session-123") {
    role
    content
    timestamp
    sessionId
  }
}
```

⚠️ Use `getChatMessages`, not `getAgentChatMessages`. The latter is declared in
the schema but is routed from nowhere and has no manifest entry, so it returns
403 to every caller including Admin — see the `getAgentChatMessages` row in
[docs/rbac.md](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/docs/rbac.md).
Reads through `getChatMessages` are session-scoped: it requires any assigned
group and additionally verifies that the caller owns the session.

## Available Agents

The system includes several specialized agents:

1. **Document Analysis Agent**: Analyzes document processing workflows
2. **Analytics Agent**: Queries and visualizes data from Athena
3. **Error Analyzer Agent**: Diagnoses errors in CloudWatch logs
4. **Sample Calculator Agent**: Performs calculations and data analysis
5. **External MCP Agents**: Connects to external MCP servers. These are not
   registered at import: the factory asks `external_mcp.registration` for the
   agents of the stack the current call serves (`IDPAgentFactory(dynamic_agents=...)`),
   which reads that stack's `<stack>/external-mcp-agents/credentials` secret once
   per process, keyed by the secret's Region and name. A process serving several
   stacks through `deployment_env.agent_scope` (the SDK's chat) gives each stack
   only its own agents and server configurations; a Lambda, outside any scope,
   reads the one its environment names. Look an agent up with
   `agent_factory.agent_info(agent_id)` rather than the private registry, which
   holds only the agents registered at import
6. **Quick Start Agent** (`quick_start/`): Drafts a document-class schema from a
   description, saves it as a configuration profile and activates it; see
   [Quick Start](../../../../docs/quick-start.md)

Every agent is available to the orchestrator except Quick Start, which runs on its own
surface (below), and the opt-in ones below.

### Opt-in agents per session

`idp_common.chat_session_agents` decides which agents an orchestrator is built
with, on every route that builds one: each calls `orchestrator_selection`, which
returns the agent ids (`select_orchestrator_agent_ids`) and the `SessionAgentGate`
for them. An agent registered with `opt_in` (`register_agent(..., opt_in=...)`,
reported by `list_available_agents()`) sends its query to a service outside the
deployment: the Code Intelligence Agent (`opt_in="code_intelligence"`) and every
External MCP agent (`opt_in="external_mcp"`). Each is included only when the request
opts in to its kind, and how a request opts in depends on the route:

| Route | Opt-in | Gate lifetime |
|---|---|---|
| Agent Chat processors (`agent_chat_processor`, `chat_stream_processor`) | `enableCodeIntelligence`, `enableExternalMcpAgents` (literal `true`, off by default) | one turn; the session flag below carries it to later turns |
| `submitAgentQuery` processor (`agent_processor`) | naming the agent in `agentIds` (`requested_agents`) | one job, which has no memory; a job naming one agent runs it directly with no gate |
| SDK/CLI chat (`idp_sdk._core.chat_processor`) | `client.chat` `enable_code_intelligence`, `enable_external_mcp_agents`; `idp-cli chat --enable-code-intelligence`, `--enable-external-mcp-agents` | the orchestrator, which is one session in one process; an opt-in orchestrator is built only for a newly generated session and never rebuilt, and any other request naming that session raises `ChatSessionRefusedError` (`ChatProcessor.open_session`) |

The data agents (`DATA_AGENT_IDS`: Analytics, Error Analyzer) read the deployment's
own data, and their results reach later turns through memory. The two never share a
session:

- The route hands the orchestrator its `SessionAgentGate` as
  `session_gate` (popped by `create_orchestrator_agent`, never forwarded to a
  sub-agent). A data agent's tool calls `note_data_result` before it yields its
  result — also when its stream ends without a `result` event — and the first call
  in a session records `dataResultsAt` on the owner row
  (`chat_session_owner.record_data_results`, conditional on `#owner = :owner`,
  first time kept; only the Agent Chat processors record). If the record cannot be
  written, the tool yields an error in place of the result. From then on an opt-in agent's tool answers
  `UNAVAILABLE_MESSAGE` without building its sub-agent.
- On every later turn an Agent Chat processor reads the flag
  (`chat_session_owner.holds_data_results`; a failed read counts as set) and
  `select_orchestrator_agent_ids` leaves every opt-in agent out.
- A turn that opts in on a flagged session (`needs_new_session`) runs in a new
  session id instead, which has no memory: the agent_chat resolver does this before
  it stores the user message and returns the new id, and on the streaming path the
  processor does it and sends a `session_replaced` event. When the processor is
  invoked with `persistUserMessage: false` it cannot move the turn, so it only
  leaves the agents out. It also sends `session_data_results` whenever the session
  is flagged, which the web UI uses to start a new session when an opt-in is turned
  on.

An opt-in agent's tool also re-reads the flag (`SessionAgentGate(recheck=...)`, a
failed read counting as set) before it runs, which covers a second turn on the same
session recording a data result after this turn's first read and before it loaded
memory: the flag is always written before the result reaches memory.

The flag lives as long as the owner row, whose expiry is the retention period plus
an hour after the last turn. Memory items carry `ExpiresAfter` set to the
retention period (`DATA_RETENTION_DAYS`) after their last write
(`DynamoDBMemoryHookProvider(expires_after_seconds=...)`), so memory expires
before the flag that describes it. The factory reads `DATA_RETENTION_DAYS` through
`idp_common.deployment_env.getenv`: a chat Lambda has it in its environment, set
from the stack's `DataRetentionInDays`, and the SDK's chat binds its stack's value
in `agent_scope`, read from the host's contract (revision 7) or the stack's
parameters, or the template's default of 365 days when neither answers, so two
stacks chatting in one process each write their own expiry. An item past its
`ExpiresAfter` is not read, since DynamoDB deletes expired items some time later
and per table. Items written before the expiry existed carry none and are still
read.

### What the analytics agent's tools read

The analytics agent writes its own SQL and its own Python, so both tools that move
data are bounded in code rather than by the prompt:

- **`run_athena_query`** runs exactly one read-only statement: a `SELECT` (optionally
  opening with `WITH` or parentheses), or a `SHOW` or `DESCRIBE` statement.
  `analytics/query_validation.py` checks the statement before Athena is called and
  refuses more than one statement, any other leading keyword, and the keywords in
  `REFUSED_KEYWORDS` (writes, DDL, `UNLOAD`, `PREPARE`/`EXECUTE`, external and
  inline functions, table functions, session statements) anywhere outside string
  literals, quoted identifiers and comments. A refused query returns
  `{"success": False, "state": "NOT_RUN", "error": ...}` and is not sent.
- **`run_athena_query` returns only the caller's rows.** After that check,
  `analytics/query_scope.py` applies the limits `caller_context.reporting_limits()`
  gives for the turn. For a caller with a configuration-profile scope, or without
  Test Studio, it parses the statement with sqlglot's `athena` dialect, accepts only
  one `SELECT` query, resolves each table reference lexically (a `WITH` name is not
  a table), and replaces each reporting table with
  `(SELECT * FROM <table> WHERE <limit>) AS <alias>`. The limit keeps rows whose
  profile column the scope allows and, for a caller without Test Studio, drops rows
  whose document a Test Studio run submitted (`caller_context.studio_run_submissions`,
  read from the tracking table's `TypeDateIndex` once the newest execution of the
  index backfill state machine has succeeded, and cached per container for
  `STUDIO_RUNS_CACHE_TTL_SECONDS`; while the backfill runs or after it fails the
  query is refused), and drops every row whose key's first folder has a run id's
  shape (`TEST_RUN_ID_FOLDER_PATTERN`), which covers a run deleted since and so
  no longer listed. The statement sent is the one
  sqlglot generates from the rewritten tree, parsed once more to check that every
  table reference carries its limit. `REPORTING_TABLES` names each table and its
  profile and document columns, `REPORTING_TABLE_PREFIXES` the crawler's
  `document_sections_*` tables; a table not listed, a table with no column for a
  limit the caller needs, and a statement the rewrite cannot read are refused, and
  nothing runs. An unrestricted caller's statement is sent as written. The result
  reports the agent's own query, not the rewritten one.
- **`search_document_sections`** exists only on a stack with section search
  (`SECTION_VECTOR_INDEX_ARN`, see `idp_common/section_vectors/README.md`), and is
  added to the tool list and the system prompt (`SECTION_SEARCH_PROMPT`) only
  there. It embeds the search text with the stack's pinned model and queries the
  section vector index, filtered to that model's unexpired vectors. It applies the
  caller's limits itself, in `analytics/tools/section_search_tool.py`: it refuses
  with no recorded caller (`reporting_limits()`), filters the query on a
  literal-only `allowedConfigVersions` scope (a pattern scope is applied to each
  hit's profile instead), and passes every hit through `authorize_document` before
  returning it, so the profile on the document's tracking row and the Test Studio
  rule decide, and a hit whose document no longer exists is dropped for a scoped
  caller. It returns document ids, section ids, classes, pages and similarities,
  never page content.
- **`get_database_overview` and `get_table_info` describe the active profile's
  tables, whoever the caller is.** `analytics/schema_provider.py` reads the
  configuration with `get_config(as_model=True)` and no version, which is the active
  Configuration Profile, and lists its document classes, their
  `document_sections_*` tables and the attribute names and descriptions behind each
  column. That description is schema metadata, not document data: the rows a query
  returns are still limited by `query_scope`. A scoped caller whose profiles are not
  the active one therefore sees the active profile's classes described, and not
  their own profiles' classes.
  A class's table name comes from the reporting writer's own rule
  (`idp_common.reporting.object_names.resolve_section_table_name`), applied to the
  section tables `glue:GetTables` lists in `ATHENA_DATABASE` (read once a minute at
  most, with short timeouts), so the prompt names the suffixed table of a class whose
  default name another class holds, quotes a name that needs quotes, and marks a
  table not created yet. Without the listing it names each class's default table.
  A table created within the last minute can still be marked not created yet,
  until the cached listing is read again.
- **`write_query_results_to_code_sandbox`** takes no arguments. It copies the result
  object of the agent's most recent successful query, at the location Athena
  reported for it, into the Code Interpreter session as `query_results.csv`. The
  agent's Athena tool clears that location before every query and sets it only when
  one succeeds, so a failed or refused query leaves nothing to copy, and the tool
  refuses when no query has succeeded. Its reply names the query whose results it
  wrote. The query validator also refuses a quoted `"lambda:<function>"` catalog and a
  backslash in `SHOW`/`DESCRIBE` (run on Athena's Hive engine).

- **`execute_python`** runs the agent's code only if `analytics/sandbox_code_checks.py`
  accepts it. What is accepted is listed: imports of `IMPORTABLE_MODULES` (data,
  charting and standard-library computation) and of the dotted paths in
  `IMPORTABLE_SUBMODULES`; attribute chains from an imported module only through
  `MODULE_NAMESPACES`, `CLASS_NAMESPACES` and `OBJECT_NAMESPACES` (colormaps and
  SciPy distributions; an
  imported module may be used only to reach an attribute, never as a value, its
  attributes cannot be assigned, and a name in `SUBMODULE_NAMES` reached through a
  module or bound by `from ... import` may only be called); `READERS` among the `read_*` functions; and, for `agg`,
  `aggregate`, `apply`, `transform` and `aggfunc=`, a callable or a name in
  `AGGREGATION_NAMES`. Readers, `PATH_OPENERS` and `PATH_WRITERS` must be called
  directly, without unpacked arguments, with a file name in the working directory
  ending in one of `FILE_SUFFIXES`, written as a literal or a name bound only to such
  literals (a reader may also read an `io.StringIO(...)`, and a writer may target an
  empty `io.BytesIO()`/`StringIO()` or a `pd.ExcelWriter` on such a file name). On
  receivers known only at run time the check refuses by name: attributes starting
  with `_` other than `__name__`, `REFUSED_MODULE_NAMES` (every standard-library module outside the import
  list, `io`, and third-party and package-internal names), `REFUSED_NAMES`,
  `REFUSED_NAME_PREFIXES` and `REFUSED_NAME_PARTS`, and the built-ins in
  `DYNAMIC_NAMES`. It also refuses `**` keyword unpacking, `REFUSED_KEYWORDS`,
  `allow_pickle` other than `False` as a keyword or at the position
  `PICKLE_FLAG_POSITIONS` gives for `load` and `save`, string literals holding `://`, a
  double-underscore name or a refused format field, `DataFrame.query` with anything
  but a plain literal expression, matplotlib setting keys that are computed or in
  `REFUSED_SETTINGS`, and pandas options other than full `display.`, `mode.` and
  `future.` keys. An annotation must be a type written as names, attribute chains,
  subscripts of those, `X | Y`, `None` or `...`, and the functions that evaluate
  annotations (`get_type_hints`, `functools.singledispatch`) are refused, because an
  annotation can hold text built at run time. Refused code is returned to the agent
  as `{"isError": true, "error": ...}`. The check reads text and syntax only, so it is
  not a boundary; it is checked after the optional description is prepended, so the
  text checked is the text that runs after the run-time guard below.

  The session is stopped when the agent invocation that started it ends:
  `create_analytics_agent` adds `StopSandboxSessionAfterInvocation`, a Strands hook on
  `AfterInvocationEvent`, which Strands raises in a `finally` whether the invocation
  succeeded or raised, so this holds on every route the agent runs through (the
  agent processor, Agent Chat, the MCP search tool). A failed stop is logged and
  does not fail the answer. `cleanup_code_interpreter()` still stops the last
  registered session for a caller that wants to stop it itself.

  Every `executeCode` call starts with the run-time guard in
  `analytics/sandbox_runtime_guard.py` (`guarded_code`). In the session's Python
  process it imports the data and charting libraries and then adds a
  `sys.addaudithook` hook that raises `PermissionError` on starting or signalling a
  process (including `_posixsubprocess.fork_exec`, which raises no audit event and is
  replaced), creating a socket or resolving a name, the `ctypes` operations that
  raise an audit event, importing the modules in `REFUSED_IMPORTS`, unpickling
  anything that names a function or a class (`pickle.find_class`, which every
  unpickler calls, so this holds for `pickle`, `np.load` and `pd.read_pickle` alike
  and however their pickle flag was given), building a code object, walking the
  garbage collector's object lists, replacing a function's code, reading or listing a
  file outside the directories the session needs, and always `/proc`, `/sys` and
  `/dev`, an `os.open` of a relative path (it may be relative to a directory
  descriptor the event does not carry) and a relative path given with a descriptor
  to the file changes in `DIR_FD_POSITIONS`, writing outside the working and temporary
  directories or writing a file Python would import (`CODE_SUFFIXES`), and changing
  directory. The readable directories are computed when the guard is installed,
  from the process's own state: the working and temporary directories, the absolute
  `sys.path` entries, the directory of every loaded module's top-level package,
  matplotlib's data, configuration, cache and font directories, `zoneinfo.TZPATH`,
  and the files in `READABLE_FILES`. It installs the hook once per process,
  and because it is part of every call it is in place again before any analytics
  code runs if the session's process restarts; if the hook cannot be added, the call
  fails before the code runs. It works whatever the code's text says, so it covers
  what the text check cannot see, but it is a guard inside the process, not an
  isolation boundary: the boundary is the Code Interpreter's own. Audit events do not
  cover every native operation and numpy loads `ctypes`, so the absence of native
  code and of network access holds for code that cannot run arbitrary Python, which
  is what the text check and the refusal of loading code from data keep it from
  doing. Measured in a `us-west-2` session: a pandas, matplotlib, seaborn and SciPy
  chart runs, the `writeFiles`, `listFiles` and `readFiles` tools work after the
  guard, and `os.system`, `os.popen`, sockets (including to the instance metadata
  address and a raw socket), name resolution, reads of `/proc` and of files outside
  the readable directories, and loading a pickle that names a function are refused.
  `tests/unit/agents/analytics/test_sandbox_runtime_guard.py` runs every refused
  case, each in its own namespace, in one interpreter started with the guard (as a
  session that keeps its context runs successive calls), and the same cases in one
  started without it, so each refusal is shown to be the guard's.
  `test_sandbox_code_checks.py::test_no_route_from_an_importable_module_is_accepted`
  walks the module attributes and submodules reachable from each importable module
  and fails on any module the check accepts as a value and on any route it accepts to
  a process, native, import, lookup, deserialisation or file function;
  `test_every_submodule_of_an_importable_package_is_refused_as_a_value` requires
  every submodule of the installed packages that the namespace lists do not name to
  be refused as a value and unnavigable, and `TestEveryListEntryIsEnforced`
  checks each list member on its own. The walk follows modules, not classes or
  instances, and covers the library versions the tests install: the standard
  library and the pandas, numpy, SciPy, matplotlib and seaborn versions the `[test]`
  extra installs. A library version in the
  sandbox that adds a route under a new name is covered only once that name is added.

Tests: `tests/unit/agents/analytics/test_query_validation.py` (the accepted and
refused statement corpus), `test_query_scope.py` (each query form run in SQLite
against fixture rows, each refusal, and the tool's wiring), `test_code_interpreter_tools.py`,
`test_sandbox_code_checks.py` and `test_sandbox_runtime_guard.py`. The repository gate
`scripts/tests/test_tool_resource_arguments.py` requires a Strands tool parameter that
names a resource (`query`, `*_uri`, `*_key`, `path`, ...) to be passed to a registered
validator before any other use.

### Agent tools answer as the caller

An agent's tools run with the processor's role, which reads every document, log
group and trace of the stack, so a tool that reads one of them on a user's behalf
applies that user's limits itself. `agents/common/caller_context.py` holds them:

- **`caller_scope(claims)`** records the verified claims of the user a turn answers.
  `agent_chat_processor.handler` wraps the whole turn in it, and
  `agent_processor` wraps each `process_agent_query`. The claims come from the
  invoking transport's `identity` (groups, `email`, `sub`), never from the request
  body or from model output. They live in a `ContextVar`: Strands runs each tool in
  a worker thread with a copy of the invoking context, and a sub-agent runs inside
  the orchestrator's tool call, so every tool of the turn sees that turn's caller.
- **`authorize_document(key, item=...)`** applies the `getDocument` checks: the
  document's profile is in the caller's `allowedConfigVersions`
  (`document_scope.assert_document_in_scope`), and a Test Studio run's document is
  refused to a caller with no Test Studio group
  (`document_scope.assert_not_hidden_test_run_document`), as is a key no document
  is tracked under.
- **`authorize_stack_wide_read(operation)`** applies the rule of
  `listDocumentsDateHour`, for a read that returns rows for every document: Admin,
  Author or Annotator, and no configuration scope.
- **`authorize_profile(version)`** holds a named profile to the caller's scope.
- **`reporting_limits()`** returns the caller's scope and whether Test Studio rows
  are hidden from them, for the Analytics agent's Athena tool.

Two callers are recorded differently. The MCP `search` tool records the caller the
gateway interceptor verified with `caller_scope(claims, config_scope=...)`, passing
the scope the interceptor resolved and signed. The SDK's chat records
`operator_scope()` around each step of the orchestrator's stream, and `idp-cli chat`
streams through the SDK: both run with the operator's own AWS credentials, which can
read everything the tools read, so no per-user limit applies. Nothing that serves a
signed-in user uses `operator_scope`, and `test_query_scope.py` fails if anything
other than the SDK's chat and the manual agent scripts does.

Each raises `PermissionError` with the standard `Unauthorized` refusal, and with no
caller recorded each refuses. The Error Analyzer's tools call them before any AWS
read:

| Tool | Check |
|------|-------|
| `fetch_document_record`, `retrieve_document_context`, `analyze_workflow_execution`, `analyze_document_trace`, `search_cloudwatch_logs` with a `document_id` | `authorize_document` |
| `fetch_recent_records`, `search_cloudwatch_logs` with no `document_id`, `search_performance_issues` | `authorize_stack_wide_read` |
| `fetch_pipeline_configuration` | `authorize_profile` |
| `analyze_system_performance` | none: any agent caller, and a turn with no recorded caller too |

`analyze_system_performance` returns this stack's aggregate trace counts, error and
throttle rates and the names of its functions and state machines, and no
document's content, record or log lines, so it applies no caller check.

Their AWS reads are this stack's own. A document's trace id comes from this stack's
tracking row only; an `annotation.document_id` query matches every deployment in
the account, so none is run. `analyze_system_performance` analyses the stack named
by `AWS_STACK_NAME` and ignores a `stack_name` argument, refuses to run without it,
and keeps only service-map nodes whose name is the stack name or starts with the
stack name followed by a hyphen (`_belongs_to_stack`), since CloudFormation names
the stack's functions and state machines `<stack>-<LogicalId>-<suffix>`. A bare
prefix match would also keep the nodes of `idpx` or `idp2` for a stack `idp`; the
hyphen rule still keeps those of a stack named `idp-prod`, which no rule on the name
alone can separate. When `search_cloudwatch_logs` finds no log lines by the
document's Lambda request ids, `search_by_document_fallback`
(`idp_common.monitoring.cloudwatch_logs_service`) searches for the document's full
object key as one quoted phrase (`document_phrase_pattern`) and keeps only error
lines that name the key itself rather than a longer key holding it
(`_names_document`), which is how the pipeline's log lines name a document
(`Document.id` is the input object key). A requested `hours_back`, `max_log_groups` or `max_log_events` is
clamped to the advertised maximum (168, 50, 50), as the configured defaults are.
`analyze_system_performance` clamps its `hours_back` to `[1, MAX_HOURS_BACK]` (24),
reads at most `MAX_TRACE_SUMMARY_PAGES` pages of trace summaries and returns
`traces_truncated: true` when X-Ray still has more, and reports the windows it used
(`hours_analyzed`, and the service map's own, which `xray_analysis_hours` bounds).

Stack traces are shown to an Admin only, as `getStepFunctionExecution` shows them.
Every tool in the first two rows of the table carries `@withholds_stack_traces`
(from `caller_context`, placed below `@tool`), which passes the tool's result
through `idp_common.stack_traces.withhold_stack_traces` unless
`caller_sees_stack_traces()` is true: an Admin, or `operator_scope`. That removes
Python and Node.js frames from text (raw or JSON-escaped, as in a JSON log line),
the `stackTrace` member of a Lambda error payload or a Step Functions cause, and the
`stack` of an X-Ray exception, and keeps each failure's error type and message.
`tests/unit/agents/error_analyzer/test_stack_trace_redaction.py` runs each of those
tools as a Viewer, an Author and an Admin.

A new tool that reads documents, logs or traces calls one of these before it reads,
and carries `@withholds_stack_traces` when it returns log, execution, record or
trace text.
Its tests run under a caller: `tests/unit/agents/error_analyzer/conftest.py` records
an Admin for the suites that test what a tool does with data it may read, and
`test_caller_limits.py` sets each caller it tests.

The processors that run agents need `USERS_TABLE_NAME` and read access to
`UsersTable` and its `EmailIndex` for the scope lookup (`AgentChatProcessorFunction`,
`ChatStreamProcessorFunction`, `AgentProcessorFunction`).

#### Recording the caller outside the host's processors

Any other code that runs these tools, such as an extension's backend, records the
caller itself, or every call is refused:

```python
from idp_common.agents.common.caller_context import caller_scope

claims = event["requestContext"]["authorizer"]["jwt"]["claims"]  # HTTP API
with caller_scope(claims):
    result = agent(prompt)
```

The groups are read with `document_scope.caller_groups`, which accepts the HTTP API
JWT authorizer's bracketed `"[Admin Reviewer]"` string as well as a list and the
REST API's comma-joined string (the parser is `idp_common.cognito_groups`, shared
with `api_adapter`). Background or scheduled work has no request claims and must
resolve the claims of the user who owns the work, at least `email` or `sub` plus
`cognito:groups`; empty claims leave the scope impossible to look up, so every call
is refused.

The function needs `kms:Decrypt` on the stack's customer managed key (host value
`CustomerManagedEncryptionKeyArn`), which encrypts the tables below,
`dynamodb:GetItem` on the users table and `dynamodb:Query` on its `EmailIndex`
(`USERS_TABLE_NAME`), and `dynamodb:GetItem` and `dynamodb:Scan` on the
configuration table (`CONFIGURATION_TABLE_NAME`): the scan is
`ConfigurationManager.list_config_versions`, which resolving the active profile
falls back to when the active-profile pointer is absent or cannot be read. For a caller without
Test Studio, `run_athena_query` also reads the tracking table's `TypeDateIndex`
(`dynamodb:Query`, `TRACKING_TABLE_NAME`) and the newest execution of the index
backfill state machine (`states:ListExecutions`,
`TRACKING_INDEX_BACKFILL_STATE_MACHINE_ARN`), and refuses the query without them.

### The web UI's language reaches the agents that write what the user reads

Every agent chat request carries `locale`, the language the web UI is in (`intl.locale`
in `use-agent-chat.ts`), on both delivery paths: the streaming body of `/chat/agent`,
and the `locale` argument of `sendAgentChatMessage`, which `agent_chat_resolver` passes
to the processor when it is a string of at most 35 characters. So does every
`submitAgentQuery` from the Document Analytics page and the Troubleshoot dialog:
`agent_request_handler` passes `locale` on in the processor's invoke payload under the
same bound, and `agent_processor` resolves it the same way and passes it to
`process_agent_query` as `ui_locale`, which hands it to the single agent or the
orchestrator it builds. `locale` is optional on `submitAgentQuery` and
`process_agent_query(..., ui_locale=None)` defaults to English, so a caller that sends
none, such as the SDK or an extension, gets the English prompts. The request is
untrusted, so the processor reads it through
`idp_common.ui_language.resolve_ui_locale`, which returns it only when it is exactly one
of the translated UI languages (`fr-CA`, `ko`) and `None` otherwise, English included.
The processor passes the result to the factory as `ui_locale`.

`create_quick_start_agent` and `create_orchestrator_agent` add
`language_instruction(ui_locale)` to their system prompts. For `None` that is an empty
string, so an English turn's prompt is the same text as before. For a translated
language it is a block that sets the reply language and maps each screen, menu item,
setting and extension the prompts name in English to the label that user's screens
show. The document chat (`chat_with_document_processor`) adds the same instruction
without the labels to its profile's system prompt.

`create_analytics_agent` and `create_error_analyzer_agent` take an optional `ui_locale`
keyword (English by default) and add
`tool_agent_language_instruction(ui_locale)`, again empty for English. It moves only the
text the user reads to the language (a text answer, chart titles, axis labels and table
column headings, the Error Analyzer's analysis and its headings) and keeps every tool
argument, SQL and Python identifier included, and every result-format key and value as
it would be in English, because those are what the tools and the UI's result parser
read. The orchestrator passes a translated `ui_locale` on to the sub-agents it builds,
so the text an Analytics or Error Analyzer sub-agent streams into the tool-activity
block is in the user's language too; for English it passes nothing, so an English
sub-agent is built with the same arguments as before. The Code Intelligence and External
MCP creators ignore it: their queries go to services outside the deployment, whose
search behaviour under a translated query was not measured.

The labels come from `idp_common/ui_language/labels.json`, which
`scripts/generate_agent_ui_labels.py` writes from the UI's message catalogs
(`src/ui/src/i18n/<locale>.json`, by message id, English where a catalog has no
translation, as the UI shows it) and from the `translations` of the extensions the
release catalogs. `scripts/tests/test_agent_ui_labels.py` fails when the file is out
of date, and when a label the generator lists is no longer named in either prompt, so
a renamed screen has to be renamed in the prompt too.

### Quick Start runs outside the orchestrator

The web UI's Quick Start panel sends its messages with `method: "quick_start"`.
For that method the processor runs `Quick-Start-Agent` directly through
`agent_factory.create_conversational_agent`, with the same DynamoDB memory keyed by
session id, and records the session under the `quick_start` surface so its history
lists apart from Agent Chat's. Every other method removes `Quick-Start-Agent` from
the orchestrator's agent list, `listAvailableAgents` leaves it out, and Document
Analytics' `submitAgentQuery` and its processor refuse it, so the panel is its only
entry point. Its tools (`quick_start/tools/bootstrap_tools.py`)
write the Configuration table and, when the Test Set Generator extension is
installed, enqueue generation on that extension's queue. Because it creates a
configuration profile and can activate it, a `quick_start` turn is
Admin only: the `agent_chat_resolver` refuses it from any other group with a 403,
and the processor's `_enforce_agent_chat_groups` refuses it again from the groups
either chat route forwards (`_QUICK_START_ROLES`). On a stack deployed with
`EnableQuickStartWidget=false`, both refuse a `quick_start` turn from everyone: the
template passes the parameter to the resolver and to both processors as
`QUICK_START_ENABLED`, and an unset variable reads as the parameter's default,
`true`.

Quick Start's own profile writes (`create_config_version`), `idp-cli bootstrap` and
the Test Set Generator's processor all go through
`synthesis.bootstrap.merge_class_into_version`. It calls `refuse_protected_profile`
first, which raises `ProtectedProfileError` for `default` and for any profile
`list_config_versions` reports as `managed`: a stack update records a new revision of
a managed profile from its preset, so a class written there would be lost, and a
class in `default` applies to every document. The listing is read with
`raise_errors=True`, so a listing that cannot be read refuses the write rather than
reading as "nothing is managed". `request_document_generation` calls
`refuse_protected_profile` itself before it enqueues a generation job, so a job
aimed at a protected profile is refused in the chat rather than failing later in the
processor, and `set_processing_options` calls it before it reads the profile.
`request_document_generation` and `generate_from_existing_config` also hold the
signed-in caller to the host's profile-write rule, with the scope
`caller_context.profile_writer()` resolves: the profile written must be one the
caller may write, and a profile a class is read from must be in their scope, or the
tool returns `"refused": true`. Both put that decision on the job as `writer`
(`config.profile_writer`), which the processor applies again to the profile it
actually writes. `create_config_version` returns a refusal as an
`error` rather than raising, and the processor fails the job without asking SQS to
retry it. Generating a test set from a class that already exists
(`generate_from_existing_config`, or the generator's own generate-from-configuration)
sends `fromExistingConfig`, and the processor writes nothing back to that profile.

`set_processing_options` writes three settings into a profile; the prompt has the
agent pass only a profile it saved in the conversation, and the code refuses `default`
and stack-managed ones. It writes them through
`synthesis.bootstrap.set_processing_options` and the same guard: section splitting
(`classification.document_shape.sectionSplitting`, from `documents_per_file` "one",
"several" or "one_per_page", see `DOCUMENTS_PER_FILE`), `extraction.mode`
(`long_tables` picks "advanced" or "simple") and `summarization.enabled`. `mode` is
the setting to write rather than `extraction.agentic.enabled`, because the config
model derives `agentic.enabled` from `mode` and `default` sets `mode: simple`. Only
those keys change; the profile is saved as a full copy of its configuration, as every
profile save is, so a later change to `default` does not reach it. A pre-0.9 flat
`classification.sectionSplitting` needs no special case, because reading the profile
migrates it into `classification.document_shape`; `long_tables` is refused when the
extraction model the profile runs with, its own or the one it inherits from `default`,
is an OpenAI GPT-5.x Responses model, which the advanced engine cannot call. The prompt has
the agent choose them from the description and examples rather than ask, ask one plain
question only when it cannot tell, and fix a wrongly split document, or rows missing
from a long table, itself instead of sending the user to Agent Chat. Other extraction
settings are deliberately not offered. Agent Chat's orchestrator prompt points
processing-settings requests at the Configuration page's sections and names Quick
Start only for the settings it can write.

Documents attached in the panel are written by Discovery through the discovery upload
resolver, which does not call that guard: the Discovery page saves into a profile the
user picks, stack-managed ones included. For Quick Start the target is chosen in the
browser, in `AgentChatLayout.tsx`: a new `quickstart-<date>-<time>-<code>` profile,
one per conversation. The panel decides activation when Discovery finishes, from the
profile list `fetchVersions` reads from the server at that moment, before the hook's
own scope filter, and a failed read means it asks. It activates without asking only
when that profile is already active or the stack has no profile of its own yet:
`default` active and every other profile stack-managed, as a stack is deployed.
Otherwise it leaves the agent to ask. The agent is told the profile is active only
after the activation has succeeded.

The panel adds instructions for the agent to the messages it sends, such as that
attached documents are being analysed, or what Discovery found and how to present it.
These travel inside `<panel-context>...</panel-context>` blocks. The agent reads them,
and the prompt tells it never to quote them. The user does not see them:
`panelContext.ts` strips them before a user message is rendered, live or loaded from
history, and a message with nothing left is not shown. The session title and the
session list's last-message preview strip them too, through
`agents.common.chat_text.visible_chat_text` in both chat processors and a local copy
of the same pattern in the `agent_chat_resolver`, which carries no `idp_common`.
`tests/unit/agents/common/test_chat_text.py` holds the copies to one pattern.

Its system prompt names screens and navigation paths (Upload Documents,
Configuration › View/Edit Configuration, Test Studio › Test Sets, Agent Chat), so a
change that renames one of them updates the prompt in the same change.

### A result is found wherever it is in the reply

The agents are told to reply with the result JSON alone (`responseType` `text`,
`table` or `plotData`, as `common/config.py`'s `load_result_format_description`
defines it), and sometimes write a sentence before it, put it in a code fence or
add a remark after it. `common/response_utils.py`'s `find_agent_response_json`
returns the last JSON object in the reply that `is_valid_agent_response` accepts
(the type's fields are present: a string `content`, `headers` and `rows` lists, or
a `data` object with `datasets`), ignoring the prose around it. It only parses,
with the standard JSON decoder, and nothing in the reply is evaluated.

Only a reply from an agent told to reply with the result format alone is searched:
the agents in `RESULT_FORMAT_AGENT_IDS` (the Analytics agent). Any other agent
answers in prose, and a result-format example it quotes, such as the Code
Intelligence agent explaining how this repository formats a table, is part of its
answer. The orchestrator's own reply on the Document Analytics page is not searched
either, because it writes a text answer as prose, which can relay such an example.
Its prompt tells it to pass a table or chart through as the raw JSON, which the
default path parses, so a multi-agent selection shows a table or chart when the
orchestrator does that. An orchestrator reply that puts a sentence before the JSON
is still shown as text, as before; searching it for table and chart objects only
would let a table example quoted in a prose answer replace that answer.
`test_response_utils.py` derives `RESULT_FORMAT_AGENT_IDS` from the agents' code, so
an agent that starts loading the format fails there until it is added. `parse_agent_response(response, find_result_anywhere=...)`, which the
Document Analytics and Troubleshoot jobs use, returns the object found; with none,
or without the flag, a reply that starts with `{` or a code fence is parsed as it is,
and any other reply is a text response holding the whole reply. The orchestrator's
sub-agent tool does the same for each sub-agent's result, so an Analytics table or
chart in a prose-wrapped reply is still sent to Agent Chat as structured data, and a
prose answer holding a code block is handed on whole.

Agent Chat chooses the result object in the reply it receives with the same
object-selection rule: `src/ui/src/utils/agent-response-json.ts` is a TypeScript
copy of `find_agent_response_json` and `is_valid_agent_response`. It finds the `}`
that closes each candidate with string values skipped, so a `{` or `}` inside a
header, a cell or a chart label is part of that string, parses the candidate with
`JSON.parse`, and takes the last valid result. The final reply is the
orchestrator's and reaches the chat with no agent id, so the server applies the
`RESULT_FORMAT_AGENT_IDS` gate for it: the orchestrator's sub-agent tool yields
`RESULT_FORMAT_EVENT` when one of those agents returned a valid result object, and
`agent_chat_processor` records that as `resultFormat` on the final streamed message
and on the stored reply, which `getChatMessages` returns for the polling path and a
reopened session. The chat searches a reply only when `resultFormat` is true, so a
Code Intelligence answer quoting the format's example table stays text; a reply
stored before the mark was recorded has no `resultFormat` and is searched, as it
always was. A turn that calls the Analytics agent and another agent is searched
whole. `structured_data_detected`, which makes the chat show a placeholder until a
table or chart arrives, is yielded under the same gate, so a bare JSON table from
another agent is handed on as its JSON but announced as nothing and shown as text. The two are measured against one fixture
table, `src/ui/src/utils/__tests__/agent-response-json.fixtures.json`, which holds
the recorded reply above: the vitest suite beside it checks the copy and
`scripts/tests/test_agent_response_json_mirror.py` checks this module, so a change
to the rule goes into both, with its cases added to the table. The parsers differ in
two ways no result type depends on, and which the table cannot show because each
side parses the expected values with its own parser: Python's decoder accepts `NaN`
and `Infinity` and `JSON.parse` does not, and an integer beyond 2^53 decodes exactly
in Python and is rounded by `JSON.parse`.

The orchestrator's prompt describes each result type in the shape it is passed on
in: a text answer's `content`, a table's `headers` and `rows`, and a chart's
Chart.js `data` (with its `datasets`), `options` and `type`.
`tests/unit/agents/orchestrator/test_orchestrator_result_shape_prompt.py` checks
that, and that every example in `load_result_format_description` is a valid result
and its schema block names only the fields those examples use.

### A system prompt names only tools its agent registers

An agent's system prompt is the model's only guide to choosing among its tools,
and Strands gives the model nothing beyond the tools passed to `strands.Agent`. A
prompt that names any other tool sends the model after something it does not have,
with no error anywhere. For the Error Analyzer the registered names are the
function names in `error_analyzer/tools/` (there is no `@tool(name=...)` aliasing),
and the shipped prompt lives in `config/system_defaults/base-agents.yaml` with a
mirror in the `ErrorAnalyzerConfig` and `ChatCompanionConfig` defaults in
`config/models.py`.

`tests/unit/agents/error_analyzer/test_prompt_tool_names.py` builds the real agent,
reads the tool names and parameters out of its Strands registry, and checks every
shipped copy of the prompt — those model defaults plus every YAML file git sees
(tracked, or untracked and not ignored) that sets `agents.error_analyzer.system_prompt`
or `agents.chat_companion.system_prompt` — in both directions: every
underscore-joined identifier must be a registered tool, a parameter of one, or a
listed data field, every registered tool must be named, and an argument list
written as `tool (a, b)` may hold only that tool's own parameters. When you add, rename or remove a tool,
update the prompt in the same change. Prefer a preset that inherits the default
prompt to one that carries a copy, because a copy is what went stale here.

### A configured default reaches a tool only through a `None` signature default

Strands invokes a tool with only the arguments the model supplied, so Python fills
the rest from the function signature. A tool that declares `hours_back: int = 24`
and then falls back to configuration can never reach the configuration: the
signature default is always present. For a setting meant to supply the default,
declare the argument `Optional[...] = None` and resolve `None` to the configured
value inside the tool. The Error Analyzer's `search_cloudwatch_logs` and
`search_performance_issues` resolve `hours_back` from
`agents.error_analyzer.lookback_hours` this way, both resolve `max_log_events` from
`parameters.max_log_events`, and `search_cloudwatch_logs` resolves `max_log_groups`
from `parameters.max_log_groups`. A configured value is clamped to the maximum the
tool description advertises (168 hours, 50 events, 50 groups), because the
configuration model accepts any positive value and a saved profile must still load.
`tests/unit/agents/error_analyzer/test_config_reaches_tools.py` invokes both through
the real agent with no arguments and asserts the window, event limit and group count
on the CloudWatch Logs requests.

Changing a configured default that saved profiles already store takes a
configuration-format migration, because every profile and revision stores a full
snapshot. `max_log_events` is the worked example: its default moved from 5 to 10,
the limit the tools applied while they ignored it, and
`idp_common/config/migrations/v09_to_v010.py` reads a stored `5` in a pre-0.10
configuration as `10` so no deployment's event limit changes. See the
[configuration module README](../config/README.md#config-format-migrations).
`parameters.time_range_hours_default` is an unused alias kept so saved profiles that
carry it still validate; see
[Advanced parameters](../../../../docs/error-analyzer.md#advanced-parameters-config-file-only).

### An agent's model is built where a hook-only profile can refuse it

A hook-only profile (`model_routing.require_lambda_hook`) sends every model call to
a LambdaHook, and a Strands agent calls a model only through the model object it is
given. So build an agent's model with `common/strands_bedrock_model.py`'s
`create_strands_bedrock_model`, which refuses while the active profile is hook-only,
or on the hook with `common/lambda_hook_model.py`'s `LambdaHookModel`, as agentic
extraction does. Never pass `BedrockModel(...)`, a model id string or no model to
`strands.Agent`: the last two make Strands build a default `BedrockModel` of its
own. An agent built for one known profile rather than the active one refuses with
`config/hook_only.py`'s `refuse_direct_agent_model_for_hook_only_profile(config,
model_id)` before building a Bedrock model.

`scripts/tests/test_strands_agents_hook_only.py` finds every Strands `Agent` in the
tree by scanning the source, traces each one's `model` to where it is built, and
fails on one it cannot trace to a registered builder; each builder is then driven
under a hook-only profile. See
[Hook-only profiles](../../../../docs/lambda-hook-inference.md#hook-only-profiles).

## Usage Examples

### Basic Conversation

```python
# Send a message
response = lambda_client.invoke(
    FunctionName='AgentChatResolverFunction',
    Payload=json.dumps({
        "arguments": {
            "prompt": "What agents are available?",
            "sessionId": "user-session-123",
            "method": "chat"
        }
    })
)

# The processor will:
# 1. Load conversation history
# 2. Create orchestrator with all agents
# 3. Stream response in real-time
# 4. Store in memory for next turn
```

### Multi-Turn Conversation

```python
# First message
send_message("Tell me about document processing", "session-456")

# Second message (has context from first)
send_message("How do I fix errors?", "session-456")

# The agent remembers the context about document processing
```

### Testing

Run the backend test script:

```bash
python tests/test_agent_chat_backend.py --stack-name IDP --region us-east-2
```

This tests:
- Message storage in DynamoDB
- Processor invocation
- Assistant response generation
- Memory persistence
- Multi-turn conversations

## Configuration

### Environment Variables

#### AgentChatResolver
- `CHAT_MESSAGES_TABLE`: DynamoDB table for messages
- `AGENT_CHAT_PROCESSOR_FUNCTION`: Processor function name
- `DATA_RETENTION_DAYS`: TTL for messages, the stack's `DataRetentionInDays` (the template's default is 365)

#### AgentChatProcessor
- `CHAT_MESSAGES_TABLE`: DynamoDB table for messages
- `ID_HELPER_CHAT_MEMORY_TABLE`: DynamoDB table for memory
- `BEDROCK_REGION`: AWS region for Bedrock/DynamoDB
- `MEMORY_METHOD`: Memory storage method (default: "dynamodb")
- `STREAMING_ENABLED`: Enable streaming (default: true)
- `MAX_CONVERSATION_TURNS`: Max turns to load (default: 20). `0` loads no history at
  all, which is how to turn conversation memory off
- `MAX_MESSAGE_SIZE_KB`: Max message size (default: 8.5)
- `APPSYNC_API_URL`: **Vestigial and always the empty string.** AppSync has been
  removed, but the root `template.yaml` still sets `APPSYNC_API_URL: ""` on about
  a dozen Lambdas (including this one) on purpose: the pre-migration publish
  helpers check the variable and no-op when it is empty, falling back to writing
  DynamoDB directly. If you grep and find it, that is why — do not set it to a
  URL, and do not expect streaming to depend on it.

#### Reading a stack value from agent code

Read a stack value (`TRACKING_TABLE_NAME`, `AWS_STACK_NAME`, `ATHENA_DATABASE`,
`AWS_REGION` and the others in `idp_common.deployment_env.AGENT_VARIABLES` and
`SCOPED_VARIABLES`) with `deployment_env.getenv`, not `os.environ`, and build a
boto3 client or session with `region_name=deployment_env.bound_region()`. In a
Lambda both read the environment exactly as before. The SDK's chat
(`idp_sdk/_core/chat_processor.py`) serves several stacks from one process and
binds each stack's values with `deployment_env.agent_scope` rather than setting
them in the environment, so a reader of `os.environ` would get another stack's
value, or none. A process-wide cache of something stack-specific must be keyed by
the binding.

### CloudFormation Resources

The system is deployed via CloudFormation with these key resources:

- `ChatStreamProcessorFunction` / `ChatStreamProcessorUrl`: the streaming endpoint
  (root `template.yaml`) — a Lambda behind the AWS Lambda Web Adapter with a
  Function URL (`AuthType=AWS_IAM`, `InvokeMode=RESPONSE_STREAM`). It runs the
  *same* processor source in-process and emits SSE frames.
- `AgentChatResolverFunction`: Resolver Lambda for the non-streaming path
  (`nested/api-resolvers/template.yaml`), reached via the REST API dispatcher's
  `sendAgentChatMessage` → function mapping
- `AgentChatProcessorFunction`: Processor Lambda
- `ChatMessagesTable`: Message storage
- `IdHelperChatMemoryTable`: Memory storage

## How It Works

### 1. User Sends Message

On the streaming path the browser POSTs the message straight to the chat
streaming Function URL, SigV4-signed with the caller's Cognito Identity Pool
credentials:

```
POST https://<id>.lambda-url.<region>.on.aws/chat/agent
{"sessionId": "session-123", "prompt": "Hello"}
```

On the non-streaming fallback path the UI instead calls the REST API's
`sendAgentChatMessage` field (`POST <apiBaseUrl>/op/sendAgentChatMessage`), which
the dispatcher routes to `AgentChatResolver`.

### 2. Resolver Stores Message (non-streaming path only)

`AgentChatResolver` Lambda:
- Validates the message
- Stores in `ChatMessagesTable` with PK=sessionId, SK=timestamp
- Invokes `AgentChatProcessor` asynchronously
- Returns immediate acknowledgment

On the streaming path there is no separate resolver hop: the streaming function
runs the processor code in-process so it can emit deltas on the response body as
they are produced.

### 3. Processor Creates Orchestrator

`AgentChatProcessor` Lambda:
- Gets ALL registered agents automatically
- Creates conversational orchestrator with:
  - Memory provider (loads last 20 turns)
  - Conversation manager (optimizes context)
  - All agents as tools

### 4. Orchestrator Processes Message

The orchestrator:
- Analyzes the user's query
- Selects the most appropriate agent
- Routes the query to that agent
- Generates a response

### 5. Response Streams Back

As the response is generated:
- Each chunk is written as one Server-Sent-Events frame on the still-open Function
  URL response body (`data: {...}\n\n`)
- The frontend reads the frames incrementally from that response — the event
  shapes are the same objects the old subscription delivered, so the UI's message
  handling is unchanged
- Thinking tags are removed for clean display
- Final response is stored in memory

On the non-streaming fallback path nothing is emitted mid-flight: only the final
assistant message is written to `ChatMessagesTable`, and the UI polls
`getChatMessages` for it.

### 6. Memory Persists

After the response:
- Full conversation stored in `IdHelperChatMemoryTable`
- Available for next turn in the conversation
- Grouped into turns for efficient loading

## Development

### Adding a New Agent

1. Create agent implementation in `agents/{agent_name}/`
2. Register with factory in `agents/__init__.py`:

```python
from .factory import agent_factory
from .my_agent import create_my_agent

agent_factory.register_agent(
    agent_id="my-agent",
    agent_name="My Agent",
    agent_description="Does something useful",
    creator_func=create_my_agent,
    sample_queries=["example query"]
)
```

3. Agent is automatically available to orchestrator!

### Testing Your Agent

```python
# Unit test
from idp_common.agents.factory import agent_factory

agent = agent_factory.create_agent(
    agent_id="my-agent",
    config=config,
    session=session
)

response = agent("test query")
```

### Running Tests

The offline unit tests for this subpackage live in
`lib/idp_common_pkg/tests/unit/agents/` and run in the normal gate:

```bash
cd lib/idp_common_pkg && make test-unit
```

The scripts in `lib/idp_common_pkg/manual_tests/agents/` are a different thing:
they drive real Bedrock, Athena and DynamoDB, so they are run by hand against a
deployed stack and are excluded from every automated invocation. See
`manual_tests/agents/README.md` for the credentials and `.env` they need.

```bash
cd lib/idp_common_pkg
python manual_tests/agents/test_analytics.py -q "How many documents were processed today?"
python manual_tests/agents/test_orchestrator_with_subagents.py
```

## Troubleshooting

### No Assistant Response

**Check CloudWatch Logs**:
```bash
aws logs tail /aws/lambda/{ProcessorFunctionName} --follow --region us-east-2
```

Look for:
- Import errors
- Bedrock permission issues
- Memory table access errors
- Orchestrator creation failures

### Memory Not Persisting

**Verify table access**:
- Check IAM permissions for `IdHelperChatMemoryTable`
- Verify `BEDROCK_REGION` environment variable
- Check CloudWatch logs for DynamoDB errors

### Streaming Not Working

**Check the streaming Function URL**:
- Verify that `streamUrl` in the deployed `runtime-config.json` (the stack's
  `WebUIRuntimeConfigUrl` output) is the `ChatStreamProcessorUrl` Function URL. When it is empty the UI silently falls back to the non-streaming polling
  path, which looks like "streaming is broken" but is working as designed.
- Check that the authenticated Cognito role grants both
  **`lambda:InvokeFunctionUrl`** and **`lambda:InvokeFunction`** on
  `ChatStreamProcessorFunction`, the pair the Lambda Developer Guide requires for
  an `AWS_IAM` function URL caller. Without `lambda:InvokeFunction` the call
  returns a 403 `AccessDeniedException` at invoke time, and the guide's note says
  function URLs created from October 2025 require `lambda:InvokeFunctionUrl` too.
- Confirm the browser request is SigV4-signed with Identity Pool credentials; the
  Function URL is `AuthType=AWS_IAM`, so an unsigned request is rejected at the
  function edge before any code runs.
- Ignore `APPSYNC_API_URL` here. It is deliberately empty (see Environment
  Variables above) and has nothing to do with streaming.

### Context Not Maintained

**Check memory loading**:
- Verify `MAX_CONVERSATION_TURNS` is set
- Check memory table has conversation history
- Look for "Loaded X conversation turns" in logs

## Performance

- **Cold Start**: ~5-10 seconds (first invocation)
- **Warm Start**: ~1-2 seconds (subsequent invocations)
- **Response Time**: 30-60 seconds (depends on agent complexity)
- **Memory Size**: 128 MB (resolver), 3072 MB (processor)
- **Timeout**: 30 seconds (resolver), 600 seconds (processor)

## Security

- **Authentication**: the REST API's Cognito User Pools authorizer for the
  `sendAgentChatMessage` path; IAM (SigV4 with Identity Pool credentials) at the
  Function URL for the streaming path
- **Authorization**: enforced in the resolver/processor code from the caller's
  identity — group membership from the `cognito:groups` claim, plus session
  ownership checks against the caller's Cognito `sub`. The REST authorizer only
  authenticates; it does not evaluate any group policy.
- **Encryption**: KMS encryption for DynamoDB tables
- **TTL**: Messages expire on the stack's retention period (`DataRetentionInDays`, default 365 days)
- **VPC**: Not required (uses AWS service APIs)

## Monitoring

### Key Metrics

- Lambda invocations (resolver and processor)
- Lambda duration and errors
- DynamoDB read/write capacity
- API Gateway request count and 4xx/5xx rate on the REST API
- Invocations, duration and errors on the streaming function
- Bedrock API calls

### CloudWatch Logs

- `/aws/lambda/{ResolverFunctionName}`: Resolver logs
- `/aws/lambda/{ProcessorFunctionName}`: Processor logs

### Alarms

Consider setting up alarms for:
- Lambda errors > 5%
- Lambda duration > 500 seconds
- DynamoDB throttling
- Bedrock API errors

## Cost Optimization

- **DynamoDB**: On-demand pricing, TTL reduces storage
- **Lambda**: Pay per invocation, warm starts reduce cost
- **Bedrock**: Pay per token, context management reduces usage
- **API Gateway**: Pay per request on the REST API transport
- **Streaming function**: Pay for the invocation's full duration (the Lambda stays
  billed while the response streams) plus streamed-response data transfer

## Future Enhancements

- [ ] Support for file attachments
- [ ] Agent-specific memory (per-agent context)
- [ ] Conversation branching
- [ ] Export conversation history
- [ ] Custom agent selection
- [ ] Rate limiting per user
- [ ] Cost tracking per conversation

## Support

For issues or questions:
1. Check CloudWatch logs
2. Review this documentation
3. Run backend test script
4. Check DynamoDB tables for data
5. Verify environment variables

## License

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0
