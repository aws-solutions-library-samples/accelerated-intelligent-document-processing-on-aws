# processing

Tests here assert what the document workflow does with a document, and what it writes.

**Belongs here:** the steps from OCR to summarization and evaluation, a section split into
shards, a retry, a caught error, the results in the output bucket.

**Goes elsewhere:** how the document reached the workflow (`ingest`), and how a person reads
the results (`web_ui`, `cli`).

Assert the state that did the work, not only the values. `scenario.states_entered(key)`
lists the states in order, those of a Map included.

- With one class and one page, the pipeline does not call the model to classify. Add a
  second class to get that call.
- A request for a later shard also has the document's first page as context. Put the later
  shard's answer first in `answers.yaml`, and match on text only that shard has.
- The emulator's Textract reads the page itself, and mistakes some letters. The harness
  refuses a document that has them.
