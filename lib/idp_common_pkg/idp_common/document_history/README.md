# Document history (`idp_common.document_history`)

A durable, server-written history for every document: field edits, every review
cycle with its results and notes, uploads, processing runs, reprocessing and page
edits. Entries survive Reprocess from any step, Process Changes re-extraction,
re-upload and any replacement of the tracking row, and are read newest first by
`listDocumentHistory`, the SDK's `document.get_history` and `idp-cli document-history`.

## Storage

Each entry is one item in the tracking table, in the document's partition beside the
tracking row and the run items:

| Attribute | Value |
|---|---|
| `PK` | `doc#<object key>` |
| `SK` | `hist#<at ms, 13 digits>#<source>#<source id>` |
| `RecordType` | `history` |
| `At`, `Event`, `Actor`, `Source`, `SourceId`, `CycleId`, `RunId` | the entry |
| `Details` | a map, bounded to 32 KB (long strings and `changes` are cut, with `truncated: true`) |
| `Legacy` | `true` only for an entry copied from a source written before the history existed |
| `ExpiresAfter` | the tracking row's `ExpiresAfter` when the entry was written |

- The row's Put writes only `SK = none`, so a replacement of the row keeps every entry.
- Entries never carry `ItemType`, `InitialEventTime`, `ObjectStatus` or any other
  attribute a tracking-table index or row reader selects on (`keys.FORBIDDEN_ATTRIBUTES`).
- `source` is `queue`, `doc`, `edit`, `run` or `legacy`. `source_id` is deterministic
  per action (an S3 object version, an execution ARN, a run message id, a review
  cycle), so a retried action writes the same key once.
- An entry takes the row's TTL, so it is kept for the document's data retention and
  never outlives the row. When a re-upload or a Reprocess from the beginning
  recreates the row with a later TTL, older entries keep theirs. With no row, no
  entry is written.
- Deleting the document (`delete_documents.delete_single_document`, from the UI,
  the SDK and the CLI) deletes its `hist#` items with its run records.

## Writing

- `DocumentHistoryEntry.new(object_key, event, source=…, source_id=…, actor=…,
  details=…)` builds an entry stamped now. `event` must be one of `events.HISTORY_EVENTS`.
- `DocumentHistoryStore(table).record(entry)` writes it once with a conditional Put
  and never raises: a failure is logged at WARNING as
  `event=document_history_put_failed code=<event>`, without the details, and counted
  in the `DocumentHistoryWriteFailures` metric. `record_many` writes several in batch.
- `history_store_from_env()` builds the store from `DOCUMENT_HISTORY_TABLE`, else
  `TRACKING_TABLE`, and returns None (record nothing) when neither is set.
- A review queue writes the entry inside the transaction that writes its own history
  item (`keys.queue_twin_put`), so the two cannot disagree.

### Writers

Every writer is on the server, builds its store with `history_store_from_env()` on
first use (the Lambda gets `DOCUMENT_HISTORY_TABLE` and `dynamodb:PutItem` on the
tracking table), and writes after its action, except the review queue, whose entry is
part of the action's transaction. Each key is stable for the action, and the time is
the action's own where it has one, so a retry or a redelivered event writes the same
item:

| Event | Writer | `source` / `source_id` | Time |
|---|---|---|---|
| Queue events (`QUEUE_EVENTS`) | `review_queues.store` (`queue_twin_put`) | `queue` / the queue history item's key | the queue item's |
| `uploaded`, `reuploaded` | QueueSender | `doc` / the S3 object version, else the event's `sequencer` | the S3 event's |
| `run_finished` | WorkflowTracker, at every terminal status | `run` / the execution ARN | the execution's `stopDate` |
| `overridden_by_routing` | The Review Routing function, for an `override` outcome of a table at a hook point (`review_queues.routing_step.override_history_entries`) | `run` / `<execution ARN>/<stage>/<table id>` | now |
| `reprocessed` | `run_plan.reprocess.ReprocessService` | `doc` / the run's message id | now |
| `superseded_by_reprocess` | the same, for a finished review a run replaces | `doc` / the review-history entry's `historyId` | that entry's |
| `changes_processed`, `page_text_edited`, `page_class_reset`, `reextracted`, `page_grouping_edited` | ProcessChangesResolver | `doc` / the run's message id | now |
| `section_reviewed` | CompleteSectionReview | `doc` / the review record's `historyId` | `reviewedAt` |
| `skip_all` | `review_queues.legacy_skip` | `doc` / the review record's `historyId` | `reviewedAt` |
| `field_edited` | `field_edits.save_section_edits` (the direct save), CompleteSectionReview, and `review_queues.finalize` at a queue review's finalize (with `cycle_id`) | `edit` / the `_editHistory` entry's `historyId` | the entry's `timestamp` |

`details` are snake_case. A result event (`RESULT_EVENTS`) carries `details.review`,
the `ReviewResultEntry` just recorded. `field_edited` carries `section_id`, `changes`
(`[{"field", "from", "to"}]`), `change_count`, `history_id` and `baseline` (whether
the evaluation baseline changed too). `overridden_by_routing` carries `stage`,
`table_id`, `rule_id`, `rule_label`, `override_keys` (the keys it changed) and
`routed_by`, the routing record with the values it read and set. It has no
`run_id`: a run's id is built from the time the run ends, and the entry is written
while the run goes on. An entry written from an existing dict marks
that dict with `historyId`, and a queue history item it mirrors with `Mirrored`.

## Field edits

A section result's `_editHistory` is built on the server only (`field_edits.py`):
any list a client sends is discarded, one entry is appended per save with a
`historyId` naming the history entry that records the same edit, and the list keeps
the newest 100. The result's `review` record is server-owned too: only a finished
review queue cycle writes it (`review_queues.apply_review`), and both saves below
write the stored record (or none) whatever the posted object carries. A save that
changes top-level keys outside `inference_result` (`document_class`, `metadata`,
`explainability_info`, …) is written and recorded like a field edit, with those keys
named in the entry's `predictionEdits.otherChangedKeys` and in the history entry's
`details.other_changed_keys` (keys, not leaf diffs). `server_edit` builds the result
and entry for a save with no base check (the legacy section review).
`save_section_edits` is the direct save behind `saveDocumentSectionEdits`:

1. The stored result must hash (sha256 of its bytes) to `base_hash`, and the stored
   baseline to `baseline_base_hash` when one is given; otherwise `StaleEditError`
   (`STALE_EDIT: …`), and nothing is written. With no baseline hash, the baseline is
   written over the object read in the same call.
2. The changes are diffed over `inference_result` (`diff_fields`), and the other
   top-level keys compared (`other_changed_keys`). With no change, nothing is
   written. `diff_fields` is `idp_common.field_diff.diff_field_values`, the diff the
   Test Studio label edit history uses too: paths are the confidence curve's, and a
   list's rows are matched by content (the unchanged head and tail, then a longest
   common subsequence, by position beyond `MAX_ALIGNMENT_CELLS` comparisons), so a
   row removed or added is one change at the row's path carrying the whole row, and
   only a row paired with a differing one is diffed value by value. `server_edit` and
   a queue review's finalize (`review_queues.finalize`) record their entries with the
   same diff.
3. The result is written with `IfMatch` on the stored ETag, then the baseline at the
   same key in the evaluation baseline bucket (`IfMatch`, or `IfNoneMatch="*"` when
   there is none), each with the same entry. A conditional failure is a
   `StaleEditError` too.
4. One `field_edited` entry is recorded. The returned `SavedSection` holds the text
   written and its hash, for the next save.

## Reading

`reader.list_history(tracking, object_key, kind, limit, position, hitl=, s3=)` reads
one page, newest first, in two phases:

1. The `hist#` entries: one Query, `begins_with(SK, "hist#")`,
   `ScanIndexForward=False`, with `kind` (`HistoryKind`: `all`, `field_edits`,
   `review`, `review_results`) applied as a `FilterExpression` on `Event`. `limit`
   (default 50, at most 200) bounds the items examined, so a page can be short, or
   empty with a next position.
2. The legacy phase (`legacy.collect`), once the `hist#` entries are exhausted: the
   records a document kept before the history existed, mapped to entries with
   `legacy=True` and `source="legacy"`, sorted newest first and paged by offset. It
   reads the row's whole `HITLReviewHistory` (with its folded part,
   `idp_common.stored_pages.stored_review_history`) entries without `historyId`,
   and maps the `review_history_elided` marker to an entry of that event only when
   it stands for removed entries that had no `historyId`, the review
   queue's `H#` items without `Mirrored` (with `hitl`; not on a headless stack), the
   queue item's recorded results only when the document has no native result entry,
   and each section result's `_editHistory` entries without `historyId` (from S3, 8
   at a time).

A position is `{"p": "h", "k": <LastEvaluatedKey>}` or `{"p": "l", "o": <offset>}`,
and `validate_position` refuses one for another document (`BAD_CURSOR`). The API
seals it with `idp_common.page_tokens`, bound to the caller, the document and the
kind. The SDK, which runs with the operator's AWS credentials, passes it as an
unsealed URL-safe base64 token (`list_history_page`, `encode_unsealed_token`,
`decode_unsealed_token`).

## Carry-forward

Reprocess, Process Changes and a re-upload delete section results, and a re-upload
replaces the row, which would lose the records the legacy phase reads. Just before
they do, `carry.py` copies the unmarked ones into `hist#` as `legacy` entries:
`carry_section_edits` (Reprocess, Process Changes), and `carry_before_row_replaced`
(QueueSender, which also learns from the same read whether the upload is a
re-upload). The copies use the legacy reader's own mappers, so a copied record has
the key the read-through gives it and is never shown twice. Best-effort: nothing in
it raises.

## Events

`events.py` lists the codes (`QUEUE_EVENTS`, `LEGACY_EVENTS`, `DOCUMENT_EVENTS`) and
their English labels (`EVENT_LABELS`), which the UI's
`src/ui/src/components/document-history/history-event-labels.ts` repeats;
`scripts/tests/test_history_event_ui_parity.py` keeps the two equal.
