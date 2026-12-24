Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Utils Module

The Utils module provides common utility functions used across the IDP pipeline.

## Public Functions

| Function | Description |
|----------|-------------|
| `build_s3_uri(bucket, key)` | Construct an `s3://bucket/key` URI from components |
| `parse_s3_uri(s3_uri)` | Parse an S3 URI into `(bucket, key)` tuple |
| `merge_metering_data(existing, new)` | Merge token usage / metering dictionaries (sums numeric values) |
| `cumulative_metering(doc)` | A document's cumulative usage: `doc.metering_baseline` (earlier runs) plus `doc.metering` (this run's own), on deep copies. Accepts any object with a `metering` attribute; a missing baseline counts as empty |
| `subtract_metering(total, baseline)` | The usage added since `baseline`, per service/unit, as floats: the inverse of `cumulative_metering`. A unit that did not grow is dropped, and one below its baseline is dropped with a warning rather than reported as negative. The workflow tracker uses it to recover a failed run's own usage |
| `get_bedrock_region()` | Get the AWS region for Bedrock API calls |
| `extract_structured_data_from_text(text)` | Extract JSON or YAML structured data from LLM response text |
| `repair_truncated_json(text)` | Recover the complete part of a JSON object a model's reply cut off at its output limit, as `(data, repair_info)`. It reads the reply once and parses at most a few dozen candidates, whatever the reply's length, It first closes whatever is open at the end of the reply, which keeps a string the reply was writing in its truncated form; when that does not parse, it cuts before a comma or after a closing bracket, never inside a value. Either way the last row or object can hold only the fields written before the cut. The confidence pass and simple extraction use it; see the [assessment README](../assessment/README.md#truncation-aware-adaptive-batch-splitting) |
| `sanitize_event_for_logging(event)` | Deep-copy an event with denylisted keys redacted and long content-field strings truncated, for safe `logger` output. ⚠️ **Has vendored copies — see below** |
| `scrub_jwts_in_string(text)` | Replace anything JWT-shaped in free-form text with `***REDACTED***` (not applied by `sanitize_event_for_logging`) |
| `agent_request_size.install_agent_request_size_guard(agent)` | Hold every request a Strands agent's Bedrock model sends under `image.BEDROCK_REQUEST_MAX_IMAGE_ENCODED_BYTES`, re-encoding an over-budget request's outgoing copy and refusing one it cannot fit with `RequestImagePayloadTooLarge`. Installed by agentic extraction and multi-document discovery; see the [extraction README](../extraction/README.md#every-agent-model-call-is-held-to-the-request-size--idp_commonutilsagent_request_size) |

## Usage

### S3 URI Helpers

```python
from idp_common.utils import build_s3_uri, parse_s3_uri

# Build a URI
uri = build_s3_uri("my-bucket", "documents/sample.pdf")
# Returns: "s3://my-bucket/documents/sample.pdf"

# Parse a URI
bucket, key = parse_s3_uri("s3://my-bucket/documents/sample.pdf")
# Returns: ("my-bucket", "documents/sample.pdf")
```

### Metering Data

```python
from idp_common.utils import merge_metering_data

# Merge token usage from multiple LLM calls
combined = merge_metering_data(
    existing={"inputTokens": 100, "outputTokens": 50, "requests": 1},
    new={"inputTokens": 200, "outputTokens": 75, "requests": 1}
)
# Returns: {"inputTokens": 300, "outputTokens": 125, "requests": 2}
```

Both metering helpers live in the stdlib-only `idp_common/utils/metering.py` and are
re-exported from `idp_common.utils`. A document's `metering` holds only the current
run's usage; `queue_processor.start_workflow` moves the usage a resubmitted document
arrives with into `metering_baseline`. The tracking-table `Metering` attribute stores
the sum, and reporting and the run record read `metering` alone:

```python
from idp_common.utils import cumulative_metering

total = cumulative_metering(document)  # baseline + own; neither input is modified
```

### Transient-error classification (`transient_errors`)

Step Functions retries a Lambda task by the reported error *name*. The extraction,
shard-runtime, assessment and rule-validation handlers therefore classify a failure
with `is_transient_error(exc)` and re-raise a transient cause as `TransientError`, the
one name `workflow.asl.json` lists for those eight tasks (#787, #1101). Rules: the exception's own
verdict first (a `ClientError` is judged by its code alone — `ValidationException`
and `ModelErrorException` are deterministic at the task level, the Bedrock retry
codes, S3's `SlowDown` / `ServiceUnavailable` / `InternalError` and the stream error
are transient); botocore / urllib3 / stdlib network and timeout exception types are
transient — botocore's are its two transient transport bases,
`model_utils.BOTOCORE_TRANSIENT_TRANSPORT_ERRORS`, the set every Bedrock retry ladder
catches, so a TLS session that broke (`SSLError`) or an opaque `HTTPClientError` that
outlasts a ladder is retried by the task too (#2386). What arrives under those bases
and fails the same way every time is not transient: a certificate that failed
verification, a TLS negotiation
the peer refused (an OpenSSL reason in `model_utils._DETERMINISTIC_TLS_REASONS`, such as
`WRONG_VERSION_NUMBER` for an `https` client on a plaintext port), a CA bundle path
naming no file, and an `HTTPClientError` wrapping a `ValueError` or `TypeError`,
which is how botocore reports a request it could not build (an invalid header value,
a malformed proxy URL) — `model_utils.is_deterministic_transport_failure`, the same rule
every Bedrock retry ladder applies; only explicit `raise ... from` links are followed (`__context__` is not, so
a retry loop's chained attempts or a swallowed transient error cannot make an
unrelated deterministic failure look transient); message markers are limited to
transport text (`Read timed out`, `Connection reset`, ...).

A `ClientError` whose code is a bare HTTP status — botocore's code when a reply names
no error type, such as `"500"` with the message `"Internal Server Error"` — is
transient for 500, 502, 503 and 504 (#2036), and for 429, a throttle (#2112). The status of a *named* code is not
consulted: Lambda answers several deterministic errors with a 502, so the name still
decides. The Bedrock ladders go further and retry any 5xx of those four by status
(see the [bedrock README](../bedrock/README.md#resilience-features)).

An exception that carries its own retry verdict, a `retry_later` attribute holding a
`bool`, is judged by that verdict alone, and its cause chain is not consulted. The
decision-model client sets it on every `DecisionModelError` (False unless the request
never ran), so a bare `"500"` from Lambda that the client did not retry stays not
transient even though the `ClientError` it chains would be. Section classification
and the assessment step therefore treat one decision-model failure the same way
(#2112).

⚠️ **The throttling half of the vocabulary is read from botocore, not listed here.**
AWS has at least six spellings meaning "you are being rate limited" — `Throttling`,
`ThrottlingException`, `ThrottledException`, `RequestThrottled`,
`RequestThrottledException`, `TooManyRequestsException` — and different services answer
with different ones. Knowing only `ThrottlingException` meant a service using the legacy
`Throttling`, which CloudFormation does, had its throttle judged **deterministic**: the
failure was recorded as a permanent diagnosis and the state machine did not retry it,
so the document failed on its first attempt for a condition that would have cleared
(#1132). `_botocore_retry_codes()` therefore reads botocore's own
`ThrottledRetryableChecker._THROTTLED_ERROR_CODES` and
`TransientRetryableChecker._TRANSIENT_ERROR_CODES`, so a spelling AWS adds arrives with
a dependency bump rather than with an incident. Those attributes are private, so there
is an audited pin (`_PINNED_BOTOCORE_RETRY_CODES`) as the fallback, and a test that
fails when botocore's live sets differ from it — that failure is a prompt to decide
about the new code, not an outage. `LimitExceededException` is the one code botocore
calls a throttle that this does not: on some services it is a rate limit, on others a
quota that is genuinely full, and the code alone cannot tell you which. Widening the
vocabulary is a **per-service decision**, so add to `_NOT_TRANSIENT_AT_TASK_LEVEL` with
a written reason rather than reaching for the message text.

One exception cuts the other way. `DETERMINISTIC_MESSAGE_MARKERS` lists message text
that marks a **reproducible** outcome even though the error *code* carrying it is
transient, and it is evaluated **first** for each node — ahead of the `ClientError`
code lookup, the exception-type check and the class-name lookup — so it beats the
verdict those would give. The only entry today is Bedrock's `Model produced invalid
sequence as part of ToolUse` (#895): `modelStreamErrorException` stays transient as a
code, because `ConverseStream` genuinely does break mid-stream for transport reasons,
but a model that emits a malformed `toolUse` block emits it again on attempt 8 (the
shard retrier's `MaxAttempts`). `is_model_tool_use_sequence_error(exc)` is the matching
predicate, used by `extraction/agentic_idp.py` to raise `ModelInvalidToolUseSequence`
with the model id and the remedies. Keep the tuple narrow: text that merely sounds deterministic
("invalid request", "unsupported") also appears inside genuinely transient wrappers.

```python
from idp_common.utils.transient_errors import raise_if_transient

try:
    ...
except Exception as e:
    raise_if_transient(e, where="extraction section 3")  # TransientError when transient
    raise  # hard errors keep their own name and are not retried
```

**Two entry points, and picking the wrong one fails silently.** `raise_if_transient`
returns without raising when the exception *already is* a `TransientError`, because it
is written for the block above — the bare `raise` is what keeps the name. An `except`
that instead **returns** a value has no such `raise`, so with `raise_if_transient`
alone an exception another site had already classified gets swallowed there and the
classification is undone. Use `reraise_if_transient` at any site that swallows:

```python
from idp_common.utils.transient_errors import reraise_if_transient

try:
    ...
except Exception as e:
    reraise_if_transient(e, where="rule validation rule 'must be employed'")
    return fallback_result  # reached only for a DETERMINISTIC failure
```

Neither ever wraps a `TransientError` in another one, so a failure that passes through
several nested handlers still reports one name and one cause.

`reraise_if_transient(e, where=..., metering=m)` also attaches `m`, the usage of the
calls the failed attempt completed, to the raised `TransientError`
(`attach_failure_metering`), so the Lambda can record that spend before Step
Functions retries the step. It replaces anything already attached, so `m` must
include `failure_metering(e)` when `e` carried some. Rule validation is where
this matters most, because its blocks nest: a transient re-raised for one rule travels
up through `asyncio.gather` into a document-level `except` that returns a document
marked failed (#1101).

### What the agentic retry ladder treats as a transport failure

`async_exponential_backoff_retry` retries botocore's four transport failures for a
call that got no response — `ReadTimeoutError`, `ConnectTimeoutError`,
`EndpointConnectionError` (a connection refused or unreachable, or an endpoint name that
did not resolve, so the request never left the process) and `ConnectionClosedError`, a
connection closed before the response arrived — by **type**, and wherever they sit on the exception's `__cause__` chain. The
chain matters because Strands delivers the failure in two forms, measured with a real
Strands 1.48 `Agent` over a real botocore client with only urllib3's `urlopen`
replaced, on both `converse` and `converse_stream` (production's mode): raw from the
first model call of an invocation, and wrapped in Strands' `EventLoopException` from the
model call of any cycle that follows a tool use, which on the agentic extraction path is
most of them. Neither form carries a name or message that the substring vocabulary
(`DEFAULT_RETRYABLE_ERRORS`) matches — botocore words a read timeout "Read timeout on
endpoint URL" — so such a dropped connection was never retried and such a read timeout
only on the first cycle (#1730). `EndpointConnectionError` was not retried in either
form until #1745, although the synchronous ladder in `bedrock/client.py` always retried
it. An endpoint name that never resolves, such as a region without Bedrock, is retried
too: measured on the production decoration, six or seven attempts and the full 90 s
backoff allowance before the error is raised, so a misconfigured endpoint costs about
90 s per agentic call. The handler then classifies `EndpointConnectionError` as
transient (`transient_errors`), so the task-level retrier runs the shard again.

A failure partway through a streamed response, after botocore has returned the event
stream, is not rewrapped by botocore. A stall there surfaces as urllib3's
`ReadTimeoutError`, whose message the substring vocabulary matches. A connection reset
there surfaces as urllib3's `ProtocolError`, raw or as the `__cause__` of
`EventLoopException`, and is in the type list for that reason (#1745). Retrying a
reset that late is safe because Strands 1.48 keeps nothing from a stream it could not
finish reading: it appends the assistant message, and runs any tool the model asked
for, only after the last event has been read. Measured with a hand-built event stream
cut after a complete `toolUse` block and `messageStop`: the tool ran zero times and
`agent.messages` was unchanged, so the retry resumes exactly the request the reset
interrupted. The chunks already streamed did reach the agent's callback handler, so
partial text may be printed twice; nothing else repeats.
`test_strands_keeps_nothing_from_a_stream_reset_partway` pins that premise, and goes
red if Strands starts acting on a partial stream.

On agentic extraction a throttle is retried by this ladder alone. Every extraction
caller passes `strands_throttle_retries=False` to `structured_output_async`, which then
builds the agent with `retry_strategy=None`, Strands' spelling for one attempt per model
call, for the reason botocore is held to one attempt: a retry inside the call is one neither the
cumulative allowance nor the Lambda deadline can see. Strands' default
`ModelRetryStrategy` sleeps 4, 8, 16, 32 and 64 s on `ModelThrottledException` within a
single model call, and starts that schedule again after every call that succeeds.
Measured on the production construction with a real botocore client, only `urlopen`
replaced and time virtual (#1759): under persistent throttling the call slept 834 s
across 36 requests, 744 s of it inside Strands, and with 30 s to the deadline it slept
124 s. With one attempt it sleeps the ladder's 90 s allowance and raises the throttle,
which `transient_errors` classifies as transient. `retry_strategy` rejects a subclass
of `ModelRetryStrategy`; a separate Strands hook could read the deadline, but it would
still be a second ladder outside the allowance. What deferring costs: a section that
throttling stalls for longer than the allowance is handed to the task-level retrier
instead of riding it out inside the invocation, and the model calls that invocation
completed are billed and not metered, because usage is recorded only when the call
returns. The flag defaults to keeping Strands' strategy, and agentic rules discovery
(`discovery/rules_discovery.py`) keeps it: that job runs from an SQS-triggered Lambda
with no published deadline and no Step Functions retrier, so Strands' in-call retries
are the throttle tolerance it has beyond the ladder's allowance.
`tests/unit/extraction/test_agentic_throttle_is_retried_once.py` measures both bounds,
and `tests/unit/extraction/agentic_idp/test_throttle_retry_ownership.py` checks which
callers' agents carry which strategy, read from the agent Strands built.

**A stream reset partway is not metered, and cannot be.** Bedrock reports a streamed
response's token usage once, in the `metadata` event after `messageStop` — botocore's
model of `ConverseStream` gives no other event a usage member — so a stream reset
before that event reports none and the tokens Bedrock counted for it are unknown here.
They are not estimated. Every usage Bedrock did report is metered, including the earlier
model calls of an attempt the reset ended, provided the ladder then succeeds, because
Strands accumulates usage on the agent across the ladder's invocations;
`test_a_reset_stream_meters_exactly_the_usage_bedrock_delivered` pins that.

Only `__cause__`, the explicit
`raise ... from` link, is followed: `__context__` is set on any exception raised while
another is being handled, so following it would make a deterministic failure raised
inside an `except` inherit the transience of what was being handled.
`transient_errors` follows the same rule for the same reason.

### The one `ValidationException` the retry decorators retry

Both `exponential_backoff_retry` and `async_exponential_backoff_retry` retry a
`ValidationException` only when it is a content-filter block
(`is_content_filter_block`: the model's reply was withheld, and a regenerated reply
can pass). Every other `ValidationException` is a refusal of the request itself and is
raised on the first attempt. Both decorators decide that through one function,
`is_unretryable_validation_error`, in the `ClientError` branch and, in the async
decorator, in the branch that sees a Strands-wrapped error too. It compares the code
case-insensitively and walks the `__cause__` chain, because an error raised inside a
`ConverseStream` reply carries the event-stream member name, `validationException`,
as its code, and Strands wraps the Bedrock error in `EventLoopException` from every
model call after a tool use. Compared case-sensitively, as it was, the in-stream form
fell through to the case-folded retryable vocabulary, which lists
`ValidationException`, so an in-stream refusal was retried; on agentic extraction a
persistent one was sent six times, until the 90-second backoff allowance ran out
(measured with the harness below, raw and Strands-wrapped alike). The wrapped form was
retried by substring whatever it said.
`tests/unit/utils/test_validation_exception_retry_rule.py` measures both forms with a
real Strands agent over a real botocore client and hand-framed event streams.

### One rule for reading a Bedrock error code

`is_image_request_rejection`, `is_image_count_rejection`, `is_input_token_overflow`,
`is_content_filter_block` and `is_unretryable_validation_error` all read the code
through `_chain_error_code`: the first exception on the explicit `__cause__` chain
that carries a code decides, compared case-insensitively. A code other than
`ValidationException` means "not this", whatever the text says; with a
`ValidationException` on the chain, the text judged is that exception's own, so a
wrapper's added wording cannot make a match; with no code anywhere the exception's
own text is judged. Before this, the image and overflow matchers compared
`code != "ValidationException"` on the outermost exception only, so an in-stream
`validationException` image rejection was not recognised, and a Strands
`ModelThrottledException` (no code of its own) whose text mentioned an image limit
was taken for a deterministic rejection.

The one exception the matchers recognise by **type** rather than by code and text is
`RequestImagePayloadTooLarge`, which the image module raises before a request is sent
when its images cannot be brought under the total request size (#2567).
`find_request_image_payload_too_large` finds it on the `__cause__` chain;
`is_image_request_rejection` and `is_image_count_rejection` return `True` for it (it is
deterministic, and fewer images per request fixes it), and `is_input_token_overflow`
returns `False`, because a larger window does not help.

In the async decorator's generic branch, `"ValidationException"` is no longer
matched as a message substring: every wrapper Strands 1.48 raises around a Bedrock
error is raised `from` it, so the code is on the chain, and the substring only
matched text that quoted a refused request's code. A block is retried there only
with its `ValidationException` on the chain (`_is_retryable_validation_error`).
`tests/unit/utils/test_bedrock_error_code_rule.py` measures this with real
in-stream errors.

### A reply withheld with a stop reason (`ModelOutputWithheld`)

A Converse `stopReason` of `content_filtered` or `guardrail_intervened`
(`WITHHELD_OUTPUT_STOP_REASONS`) is a 200 whose text is not the model's answer.
`guardrail_intervened` counts only when `trace.guardrail` records a policy whose
`action` is `BLOCKED`: a guardrail that only anonymised sensitive information stops
with the same reason and returns the model's answer, masked. With no trace the reply
is read as an answer, as before; `guardrail_config_from_env` always enables the
trace.
`raise_if_output_withheld(response)` raises `ModelOutputWithheld` for it, with the
envelope's metering attached (`utils.failure_metering`), and
`is_content_filter_block` recognises that exception, so a step's existing
block handling applies. Classification (`_invoke_bedrock_model`), Simple extraction
and its escalation call, assessment and summarization call it after their model
call; agentic extraction raises it when its last regeneration round is withheld
too. `BedrockClient` itself does not, because document chat shows a guardrail's
message to the user as the intended reply. Every block branch that catches it merges
`utils.failure_metering(e)`, so the billed call is metered: the classification page,
splitting-call and segment-labelling branches, the summarization stub, and the Assessment Lambda's
deterministic-failure branch. In `assessment.batching`, a withheld list batch is
caught in `_assess_chunk` and becomes per-row placeholders
(`_UNASSESSED_CONTENT_FILTER_REASON`), and the recovery rungs use a call that scores
nothing on a block instead of raising, so the other batches keep their scores; the
first call of a section without list batching still raises and degrades it. Not
covered: a withheld reply inside a Distributed Map extraction shard
(`run_one_section_shard`), which fails the document as any failed shard does. `content_block_wording` gives the steps
one wording, and tells a guardrail block to review the guardrail rather than change
models. `tests/unit/test_withheld_reply_stop_reason.py` drives each step.

### A retry frees the attempt it replaces (`idp_common.failed_attempt`)

`async_exponential_backoff_retry`, the ladder around the agentic extraction call,
retries in a loop, so each attempt starts after the previous handler has exited and
the failure is unreachable by then. That alone did not free it: a read timeout or a
dropped connection leaves a botocore reference cycle behind it
(`Endpoint._send_request` holds the exception it raises in a local), so the failed
attempt's serialised request, page images included, stayed in memory until the cyclic
garbage collector next ran. Measured with a real botocore client and an 8 MB request
with the collector off, 8, 16, 24 and 32 MB were still held at attempts 2 to 5 of a
read timeout, whether the botocore error arrived raw or raised `from` a wrapper. The
retrying branch now
calls `drop_failed_attempt`, the helper `bedrock/client.py` uses, which detaches the
tracebacks along the failure's chain and stops at any exception the caller was already
handling. It lives in the leaf module `idp_common/failed_attempt.py` so that both
modules can import it without importing each other.

Two things are deliberately left alone, because each measured flat: the `ClientError`
branch of both decorators (a botocore throttle leaves no cycle), and the synchronous
`exponential_backoff_retry`, which retries only `ClientError`.
`tests/unit/utils/test_retry_decorators_release_failed_attempts.py` measures the
retrying routes and keeps the throttle as its control (#1706).

### The shard invocation's time budget (`idp_common.timeout_budget`)

The retry ladder in `bedrock_utils` spends part of a budget it does not own. The whole
of it lives in **`idp_common/timeout_budget.py`** — a leaf module that imports nothing,
for a reason given below — and its constants are only correct **relative to each
other**, so they are defined together rather than at the call sites that use them:

| Constant | Value | Bounds |
|---|---|---|
| `LAMBDA_MAX_TIMEOUT_SECONDS` | 900 | The shard function's `Timeout`, which is also Lambda's maximum |
| `AGENT_READ_TIMEOUT_SECONDS` | 600 | One socket read on the **streamed** agentic call — time to first event, then each inter-event gap |
| `CONFIDENCE_READ_TIMEOUT_SECONDS` | 300 | One socket read on the `bedrock/client.py` call: the whole response for a **non-streamed** `converse`, and the time to first event, then each gap between events, for the **streamed** call simple-mode extraction makes |
| `BOTOCORE_TOTAL_MAX_ATTEMPTS` | 1 | How many times botocore may attempt a call, and therefore the multiplier on both timeouts above |
| `AGENT_MAX_TOTAL_BACKOFF_SECONDS` | 90 | Total sleep the retry ladder may spend across all attempts |
| `AGENT_MAX_BACKOFF_SECONDS` | 60 | A single sleep |

A shard invocation can stall on **two** Bedrock clients, not one. The streamed agentic
call is always there; the non-streamed one runs inside the same invocation whenever
confidence is in `separate` mode, because `ExtractionService._build_assess_runner` hands
`extract_one_shard` a closure over `AssessmentService.assess_results`. (In `integrated`
mode the extraction agent emits confidence inline, so only the streamed term applies.)

⚠️ **The constants are sized for the work; the LADDER is what is bounded.** It is
tempting to require the terms above to sum to less than 900, and that was the first
form of this invariant:

```
BOTOCORE_TOTAL_MAX_ATTEMPTS * (AGENT_READ_TIMEOUT_SECONDS + CONFIDENCE_READ_TIMEOUT_SECONDS)
    + AGENT_MAX_TOTAL_BACKOFF_SECONDS
    + <room for the work>
<= LAMBDA_MAX_TIMEOUT_SECONDS
```

The only way to satisfy it was to cut `AGENT_READ_TIMEOUT_SECONDS` from 600 to 180, and
that number is not free to choose: it is the longest gap a streamed **agent turn** may
leave between events, which includes the whole wait between submitting a tool result and
the first event of the model's reply. Measured on `samples/Nuveen.pdf` (532 table rows,
17 page images, a ~52k-token cached prefix) that gap exceeds 180 s reproducibly. Every
attempt then ended in `ReadTimeoutError`, the ladder resumed the same conversation and
stalled identically, five attempts filled the invocation, and the shard died on the wall
clock — reaching the #1014 outcome through the other door
([#1310](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1310)).

So the bound lives in the ladder instead. `lambda_deadline.attempt_cannot_finish` refuses to **begin**
an attempt the size of the one that just failed when the remaining invocation cannot hold
it, and raises the underlying error. It measures rather than estimating, so it needs no
constant, and it covers whatever an attempt actually spends — a stalled stream, the
in-shard confidence call, or both. What still has to hold arithmetically is only that one
agentic stall plus the whole backoff allowance leaves room to **return**:

```
AGENT_READ_TIMEOUT_SECONDS + AGENT_MAX_TOTAL_BACKOFF_SECONDS + <room to return>
<= LAMBDA_MAX_TIMEOUT_SECONDS
```

600 + 90 = 690 leaves 210 s to unwind, persist the shard's failure and raise.

Why returning matters more than one more attempt: when the shard is killed by the Lambda
timeout, Step Functions reports `Sandbox.Timedout`, which is classified **deterministic**
with one attempt — so the transient failure a retry would have cleared becomes the one
that is not retried, and `ExtractionShardMap`, which tolerates no shard failures,
discards the sibling shards that had already succeeded
([#1014](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1014)).
A raised transient error is wrapped as `TransientError` and retried eight times against a
state-machine budget of 21,600 s.

⚠️ **A stall on both clients can still exceed the invocation** — 600 + 300 + 90 is over
900 — and that residual is deliberate rather than denied. Both ladders consult the gate
now, but neither can refuse its **first** attempt: with nothing measured yet there is
nothing to compare the remaining time against. The bound each carries is therefore "at
most one doomed attempt", so one full stall on each client remains possible.
`test_the_confidence_client_can_still_overrun_and_that_is_recorded_not_hidden` asserts
the residual is still real, so if the numbers ever do fit, this paragraph is stale and
should go rather than understate what holds.

⚠️ **`total_max_attempts`, never `max_attempts`.** In *client config* botocore's
`max_attempts` means max **retries** and is normalised to `total_max_attempts =
max_attempts + 1` (`botocore.args.ClientArgsCreator._compute_retry_max_attempts` says
so in its own comment). So `max_attempts=1` permits **two** attempts — one doubling of
the read timeout — and `max_attempts=7` permits **eight**. `total_max_attempts` passes
through verbatim and takes precedence, so it is the only spelling that means what it
says; the constant is named after that key on purpose. This matters because botocore
treats a read timeout as transient (`ReadTimeoutError` subclasses `HTTPClientError`,
which its `TransientRetryableChecker` lists) and retries it *inside the call*, where
neither the application ladder nor the deadline check can observe it.

**Why the constants are a leaf module and not part of this package.**
`settings_helper` builds an SSM client at *module scope*, so importing anything from
`idp_common.utils` requires a resolvable AWS region before any handler code runs. That
requirement is transitive: putting the budget here made `import idp_common.config`
need a region (via `merge_utils` → `idp_common.bedrock` → `bedrock.client`), and it
also broke `extraction/runtime.py`'s documented import-lightness — where the import
cannot be deferred, because it supplies a default argument, which is evaluated at
import time. `idp_common/timeout_budget.py` imports nothing, so it is free to be
imported from anywhere. `tests/unit/test_import_surface_region_free.py` holds that
property, in both directions.

`AGENT_READ_TIMEOUT_SECONDS` is the default of every `read_timeout` parameter in the
extraction modules — a constant the callers do not read would satisfy the arithmetic
and change nothing.

`tests/unit/extraction/test_shard_timeout_budget.py` asserts the whole inequality; that
both extraction modules take their default from the constant; that **both clients'
resolved botocore configurations** carry the budget's timeout and attempt count (read
off the live client, because a source scan cannot see botocore's normalisation); that
the deployed function's `Timeout` still matches the assumed ceiling; and — on a
simulated clock — that a shard meeting an injected `ReadTimeoutError` returns it as a
transient error with a full read-timeout window still left to retry in.

⚠️ **These constants do not bound the ladders in `bedrock/client.py`; the gate does.**
That module's four application-level ladders — `converse` (non-streamed and streamed), embedding,
LambdaHook and the OpenAI Responses endpoint — each make `max_retries` attempts backing
off `initial_backoff` doubling to `max_backoff`, with no cumulative allowance, so their
nominal worst case is outside one invocation however the arithmetic above comes out:
eight non-streamed `converse` attempts at `CONFIDENCE_READ_TIMEOUT_SECONDS` is 2,400 s
of a 900 s function, and three fill it exactly. Each of them now consults
`lambda_deadline.attempt_cannot_finish` at every retry decision — about the **costliest**
attempt it has measured, not the last one, because a ladder's costs are not monotonic and
a cheap throttle between two stalls would otherwise reset the comparison — and clamps
every sleep with `clamp_sleep_to_budgets`, which is the same rule and the same
implementation the streamed ladder uses
([#1362](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/issues/1362)).
`tests/unit/bedrock/test_invocation_budget_guard.py` asserts the behaviour and derives
the set of retry sites from the source, so a fifth ladder fails there rather than
arriving unguarded.

The gate is **inert unless a handler publishes the deadline**, and that is the half most
easily left undone: a handler computes `context.get_remaining_time_in_millis()` and
threads it somewhere specific without calling `set_lambda_deadline_epoch`. Three call
sites publish it today — both extraction entry points and the assessment function — and
the same test file asserts that they do, as real statements rather than as text.

⚠️ **This client runs in many more Lambda functions than those three, and in the others
the gate is a no-op.** OCR, classification, summarization, evaluation, rule validation,
discovery, the agent functions and the configuration resolver all reach it without
publishing a deadline, so their ladders behave exactly as they did before. Publishing it
in each is a behaviour change per function rather than a mechanical edit — the state
machine's retry policy for that task decides whether an early transient failure is
better than a wall-clock one — so it is a separate decision, not an omission to be
tidied up.

⚠️ **The published deadline is readable from a thread, and it has to be.** A ContextVar
survives `asyncio.run`, `gather`/`create_task` and `asyncio.to_thread`, and does **not**
survive a raw `ThreadPoolExecutor` — and two of this library's Bedrock fan-outs are raw
pools: `assessment.batching` maps concurrent confidence batches over one, and
`bedrock.client.generate_embeddings_batch` submits to one. A deadline visible only in
the calling context would therefore leave the gate inert in exactly the concurrent
confidence batch a 300 s request is retried in. `set_lambda_deadline_epoch` writes a
process-wide value alongside the ContextVar and `get_lambda_deadline_epoch` falls back
to it, so no fan-out site has to remember `contextvars.copy_context().run`.

⚠️ **The cost is that a published deadline outlives its invocation unless something
takes it back**, so the contract on `set_lambda_deadline_epoch` is that it is called
inside `lambda_deadline.lambda_deadline_scope`, which each publishing handler wraps
around its whole invocation. On return or raise the scope puts both stores back to
what they held on entry. Without it, whatever runs next in the same process — the next
warm invocation until it publishes its own, or a later test in the same pytest run —
reads a deadline that belongs to an invocation that has ended, and once that deadline
has passed every retry ladder there gives up after its first failure.
`tests/unit/lambdas/test_handler_deadline_scope.py` drives each publishing handler and
asserts its deadline is gone once it returns or raises, and derives the set of
publishers from the tree, so a new one that is not driven there fails.

Note what a reserve cannot promise. `clamp_sleep_to_budgets` keeps
`DEADLINE_RESERVE_SECONDS` of the remaining budget unspent so a sleep does not end
exactly at the wall, but an agent call can legitimately take minutes, so the reserve is
a floor on usefulness rather than a guarantee that the next attempt completes. It also
only ever **shortens** a sleep: it never converts one into a failure, because being
killed by the Lambda timeout is retried by the caller while the underlying error name
is not.

### Parse LLM Responses

```python
from idp_common.utils import extract_structured_data_from_text

# Extract JSON or YAML from LLM response text
data, format_type = extract_structured_data_from_text(llm_response_text)
# data: parsed dict/list
# format_type: "json" or "yaml"
```

### Log redaction (`log_sanitizer`) — has vendored copies

```python
from idp_common.utils.log_sanitizer import sanitize_event_for_logging

logger.info("Invoked with: %s", json.dumps(sanitize_event_for_logging(event)))
```

Returns a deep copy — the caller's object is never mutated — in which any key
whose name matches `_DEFAULT_DENY_KEY_SUBSTRINGS` (case-insensitive substring, at
any nesting depth) becomes `"***REDACTED***"`, and a string held directly under a
content-shaped key (`prompt`, `text`, `content`, `extracted_text`, …) is capped at
500 characters. It never raises: a non-dict input is returned unchanged, and an
object that cannot be deep-copied comes back as `"<uncopyable Foo>"`.

It is a **denylist**, so a newly added sensitive API field is not protected until
its name is added to `_DEFAULT_DENY_KEY_SUBSTRINGS` (or passed as
`extra_deny_keys=`). That is a deliberate trade: an allowlist would redact the
argument and field *names* operators need to read a log at all.

⚠️ **`log_sanitizer.py` is the one file in this package with committed copies
elsewhere in the repo, and editing it is not a one-file change.** Lambda functions
under both `nested/api-resolvers/src/lambda/` and `src/lambda/` do not install
`idp_common`: a function's image holds its own source directory (its
`Metadata.IdpImage.source`) and the packages its `requirements.txt` names, so
these can reach neither this library nor a sibling function's directory at
runtime — and adding `idp_common` and its dependencies (Pillow, pypdfium2,
requests: tens of MB) to a handful of tiny resolvers and custom resources to reach
a stdlib-only module is the wrong trade. So each of them holds a **byte-identical** copy as `log_sanitizer.py` and
imports it as a top-level sibling module. The count is deliberately not quoted
here: it changes whenever a function without `idp_common` starts logging its event, and the
authoritative answer is whatever `scripts/sync_resolver_log_sanitizer.sh` reports
on its last line.

The contract:

1. **Edit only this file.** Never edit a copy.
2. Then run **`scripts/sync_resolver_log_sanitizer.sh`**, which rewrites every
   copy. It derives its destinations from the handler sources — a directory is a
   destination because a file in it imports the sibling `log_sanitizer` module — so
   there is no target list to keep in step.
3. `scripts/tests/test_resolver_log_sanitizer.py` is a **blocking** test. It fails
   if any copy differs by one byte, if a function imports the sibling module
   without holding a copy (or holds an unused one), if a function imports the
   canonical module while its `requirements.txt` does not name `lib/idp_common_pkg`
   (an ImportError at cold start), if the sync script stops scanning the same
   Lambda trees the test does, if any handler hand-rolls a local key list again, or
   if any handler under either tree logs its whole invocation event without passing
   it through `sanitize_event_for_logging`.

Keep this file `ruff format`-clean and stdlib-only. Adding a third-party import
would break every copy in a function without `idp_common` at cold start, and a formatting difference
between this file and a copy breaks byte-identity.
