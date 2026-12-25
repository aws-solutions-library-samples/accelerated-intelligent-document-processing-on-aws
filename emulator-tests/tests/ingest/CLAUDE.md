# ingest

Tests here assert what happens between a document's arrival and the start of its workflow.

**Belongs here:** the upload event, the document queue, the tracking row, the limit on
workflows that run at once, a document that waits or is sent back to the queue.

**Goes elsewhere:** what the workflow does with the document (`processing`), and how the
document was sent (`cli`, `web_ui`).

Use a profile with one class and no optional step, so that extraction is the only call to
the model. `data/concurrency_limit/profile.yaml` is one.

The application corrects a workflow counter that does not match the workflows that are
running. To test the limit, change the limit and not the counter.
