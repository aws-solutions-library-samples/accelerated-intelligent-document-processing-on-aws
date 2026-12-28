---
name: product-demo
description: "Use when recording a narrated product demo video of changelog entries, a PR or MR, or a named feature against a live stack."
---

# Skill: Record a product demo video — GenAI IDP Accelerator

Use this when the user wants a **video that shows a feature to other people** —
"make a demo of the unreleased changes", "record a product demo of PR #912",
"demo the test-set editing feature for the team", "turn the 0.6.9 changelog into
a walkthrough".

This is the sibling of `.claude/skills/ux-test/SKILL.md`. That skill *judges* the UI and
its video ends on a Findings card; this one *shows* the UI and its video ends on a
Key takeaways card. Same browser, same recorder (`scripts/ux_recorder.py`), same
Polly narration and captions — different purpose, different audience, and a
different rule about mistakes: a review keeps a mis-click and reports it, a demo
re-takes it.

**The run is collaborative by design.** You propose three demos, the user picks
one, you write the storyboard, the user confirms it, and only then does a browser
get driven. Do not skip the proposal step because the request looked specific:
"demo PR #912" still has three defensible cuts (the headline change, the whole PR,
the user story it fixes), and the user is the one who knows who will watch it.

**Drive the browser and record what it shows.** Never narrate a screen you did not
load, and never describe a capability the stack does not have deployed.

---

## The shape of a run

1. **Gather the material** — changelog entries, a PR/MR, or a named feature.
2. **Check the stack has it** — version and build date at the bottom of the side
   navigation; a change on an unmerged branch is not demoable on a stack that does
   not run it.
3. **Propose three storyboards** and let the user pick one (`AskUserQuestion`).
4. **Write the chosen storyboard in full** into `scripts/demo_storyboards.yaml`
   and confirm it once ("record as written" / "change something").
5. **Prepare fixtures and rehearse unrecorded.** Processing takes minutes; the demo
   should open on a finished state, and every click should already have landed
   once before the recorder is running.
6. **Record a beat at a time**: set the screen and highlight the part the line is
   about while paused, then `mark --say`, then `resume` (see Recording).
7. **Render, check a still from every beat and the click table, re-take if
   needed.**
8. **Hand over**: the mp4, the docs entry draft, and the saved storyboard.

Only steps 3 and 4 block on the user. Everything else runs to completion.

---

## Setup

Identical to the UX review — the debug Chrome with its own profile, the
chrome-devtools MCP server, a signed-in tab, `make ux-record-deps`. Follow the
Setup section of `.claude/skills/ux-test/SKILL.md` and its gotchas (Chrome ≥136 ignores
the debug port on the default profile; never start a second Chrome on a held port;
the recorded tab must stay visible and unresized). Nothing there is different for a
demo. Also as there: **a disposable dev stack, never one someone works in** — a demo
creates test sets, processes documents and deletes fixtures.

```bash
AWS_PROFILE=default ./scripts/ux_test_session.py url <STACK> --region <region>
```

Sign in as yourself. Demos are recorded as the Admin persona unless the story is
about another role; when it is, create that user with `ux_test_session.py setup
--group <Group>` and **run the teardown it prints**.

---

## Where the material comes from

Look in `scripts/demo_storyboards.yaml` first. If a storyboard already covers the
request, offer to re-record it (updated for the current version) as one of the
three proposals — a demo that exists for the previous release is the one most worth
refreshing.

### A changelog section

Read `CHANGELOG.md` — `## [Unreleased]` by default, or the `## [X.Y.Z]` section the
user names. Every entry links the doc that explains it; read those links, that is
where the user-visible behaviour is described. Then sort the entries:

- **Shows in the browser** — a new page, control, column, state or message.
  Demoable as-is.
- **Shows only in artifacts** — a `result.json` field, a Processing Report line, an
  Athena column, a CLI flag. Demoable through the page that displays the artifact
  (View Data, the Processing Report, the cost table), or not at all.
- **Invisible** — IAM scoping, a Lambda's memory, a retry window. Not demoable.
  Say so in the proposal rather than silently dropping it; the user may want a
  slide instead of a video.

### A PR or MR

Fetch it the way `.claude/skills/pr-review/SKILL.md` Step 1 does — `gh pr view`,
`gh pr diff`, or `glab mr view` / `glab mr diff` — but stop there. You are learning
*what changed and why*, not producing the six-question review. Read the PR
description, the CHANGELOG hunk if there is one, and the changed files under
`src/ui/` and `docs/`. A PR with no `src/ui/` or `docs/` change is usually in the
"artifacts" or "invisible" bucket above.

A PR's change is on the stack only if the stack was deployed from that branch or a
release that includes it. Compare the branch and version shown at the bottom of the
side navigation with the PR's head; if they do not match, report **blocked — not
deployed** and stop. Deploying is a separate task the user has to ask for.

### A named feature

"Demo the annotation queue", "show how configuration versions work". Read the
feature's page under `docs/` and, if one exists, the entry in
`docs/demo-videos.md` — an existing public video means the new one should show
what changed since, not repeat it.

---

## Proposing three storyboards

Three *different* demos, not three lengths of the same one. Good axes to vary:

- **One feature, deep** — the single most visible change, start to finish.
- **What's new in this version** — a 3–4 minute tour touching several entries,
  one chapter each.
- **A person's job** — a persona getting something done (an annotator working a
  queue, an author shipping a config change) where the new features appear as
  they are needed, not as a list.

For each proposal give: a working title, who it is for, the one-sentence hook, 4–7
chapters as one line each, the fixtures it needs and whether they exist in
`samples/` or a pre-deployed test set, an estimated running time (2–4 minutes is
the target; the published demos run 2–5), and what it deliberately leaves out.

Rules for a proposal to be honest:

- Everything in it is **deployed on the stack** (step 2) and **reachable in the
  browser** by a persona you can sign in as.
- Its fixtures come from `samples/`, the pre-deployed test sets, or synthetic
  generation, unless the user has already agreed otherwise (see Privacy).
- A wait longer than about a minute is either done before recording or covered by
  `pause`. A proposal built around watching a document process is a weak one.

Present them with one `AskUserQuestion`, three options, the outline as each
option's preview. Put your recommendation first and say why in a sentence. The
user may pick, combine, or bring their own; take whatever they say and move on.

---

## Writing the storyboard

Expand the pick into an entry in `scripts/demo_storyboards.yaml` — the header of
that file documents the fields. The parts that matter most:

- **`chapters[].say`** is the narration, one or two sentences each. It is spoken
  before the action lands, so it says what the person is about to do and why it
  matters, in first person plural and present tense: "We remove the two
  documents that no longer belong in this set, without rebuilding it." Name the
  feature the way the docs name it. Never say click, uid, stack, id, or an email.
- **`chapters[].do`** is what you will actually do in the browser, precise enough
  to rehearse from.
- **`takeaways`** are the 3–5 lines that become the end card. Write them as
  claims a viewer takes away, not as a table of contents.
- **`fixtures`** lists what must exist before recording and how you will make it.
- **`not_shown`** is the honest boundary — the entries you left out and why.

Show the storyboard to the user and ask once whether to record it as written. If
they have already said "just go", do not ask again.

A storyboard is the only file under version control a demo run touches. It holds no
document content, account ids or names, so it is safe to commit; commit it with the
change it demonstrates, or on its own if the demo is of a past release.

---

## Fixtures and rehearsal

Do this before `start`, every time:

1. **Create the fixtures.** Upload and fully process the sample documents, create
   the test set, run the test run. Processing is minutes per document; the demo
   opens on the finished result, it does not watch the spinner.
2. **Walk every chapter once, unrecorded.** Take a `take_snapshot` at each step so
   you know the element you will click and what the page does next. This is where
   you find the flash message that shifts the table, the modal that needs a
   scroll, the button that is disabled until something loads.
3. **Clear the state you disturbed.** Do a real page reload, not a hash
   navigation: the app's flash messages ("Successfully deleted 1 test set")
   survive route changes and will otherwise sit in your first chapter. Then
   take a screenshot, not a DOM query, to confirm what is on screen before
   `start` — the side navigation's open state, in particular, is easy to
   misread from the DOM.
4. **Keep the context small.** `take_snapshot` of a long table costs thousands
   of tokens each time. Save it to a file and grep for the uid you need:
   `take_snapshot --filePath scratch/…/snap.txt` then
   `grep 'button "Create"' snap.txt`.

If a step **does not work** during rehearsal, the demo stops here. Report it as
functional breakage in the format `.claude/skills/ux-test/SKILL.md` uses, offer a UX
review of that flow, and do not record around it. A demo that hides a broken step
is worse than no demo.

---

## Privacy — say it once, before recording

A demo is made to be shared, and a recording of a live stack shows real documents,
real file names, the signed-in user's email in the navigation, and whatever else is
on screen. The video does not show the page URL (the screencast is the page, not the
browser chrome), but nothing on the page is redacted.

The session directory holds more than the video. Every click is logged, with a
label, in `events.jsonl` and `timeline.json`, and `render` prints the same labels in
its click table and warnings. The labels are made the way the Privacy section of
`.claude/skills/ux-test/SKILL.md` describes: a click on a field is labelled by the field's
label, never by what was typed in it, and any other click by the page's own text,
which can repeat a value that was typed or chosen. A click made while paused is
logged with no label and left out of the video and the click table. The session
also records the tab's address, in `session.json`, `timeline.json` and
`recorder.log`, and its title, in `session.json`.

Default to shipped samples (`samples/`), the pre-deployed test sets and synthetic
generation. If the storyboard needs anything else — a document already on the
stack, a real test set — tell the user exactly what will be in frame and ask once.
If they confirm, record it and repeat the caveat when you hand over the path.
Everything lands under `scratch/ux-recordings/` (gitignored); **never commit the
session directory, the video included, or attach any of it to a PR**, and do not
paste `render`'s click table or warnings into anything you share. The one
exception is the finished `demo.mp4` the user chooses to publish: the user, not
you, drags it into a GitHub comment box to get its asset URL for
`docs/demo-videos.md` (step 6 under After stop), and nothing else from the session
goes with it.

---

## Recording

```bash
./scripts/ux_recorder.py targets                     # find the tab; MCP page ids are not these ids
./scripts/ux_recorder.py start --kind demo --stack <STACK> \
    --title "Editing test sets in place" --subtitle "Version 0.6.9" \
    --url-contains cloudfront \
    --say "<the hook — one or two sentences>"
./scripts/ux_recorder.py pause

# for EACH beat (see below), while paused:
#   1. MCP clicks, fills and scrolls that put the screen in its state
#   2. evaluate_script: await window.__hl({...}) around what the line is about
./scripts/ux_recorder.py mark "<beat label>" --say "<one or two sentences>"
./scripts/ux_recorder.py resume
sleep <the line's length plus about a second>
./scripts/ux_recorder.py pause

./scripts/ux_recorder.py resume
./scripts/ux_recorder.py stop --say "<the closing line: the takeaway and the page to see>"
```

`--kind demo` is what makes this a demo: no persona on the title card, the
`--title` and `--subtitle` lines instead of the stack name, a **Key takeaways** end
card read from `demo.md`, and `demo.mp4` / `demo.srt` as the outputs. The session
directory is `scratch/ux-recordings/demo-<title>-<timestamp>/`.

### Record a beat at a time, with the screen set before the line starts

Every browser action takes the MCP tools a few seconds, so a narration line started
before the action plays over the previous screen: the viewer hears about the
Blueprint service while still looking at the toggle above it. So each chapter is
recorded as **beats**, one idea and one highlight each, and every beat is set up
while the recorder is paused. In order:

1. **Pause**, then make the screen what the line describes: navigate, open the
   menu or dropdown, scroll, wait for loading to finish. A full reload removes the
   two page scripts below; install them again before going on.
2. **Highlight** the element the line is about (next section), and check the call
   returned `inView: true`.
3. **`mark` while still paused**, then **`resume`**. This order is load-bearing:
   `resume` captures the current screen as a new frame, and a frame belongs to the
   segment of the last mark before it. Resuming first gives that frame — the new
   screen — to the previous beat, and the renderer pads a segment with its last
   frame, so the previous line plays over the next beat's screen. Measured: with
   `mark` before `resume` the new screen appears within 0.2 s of its beat starting.
4. **Hold** for the length of the line plus about a second (a sentence is roughly
   2.5 words a second at the `95%` rate `render` uses), then **pause** again.

Within one beat the screen does not change, so the picture and the voice cannot
drift. A dropdown or menu that the line is about is opened during set-up and is
already open when the line starts; the viewer sees the result of the click rather
than the click. That is the trade for alignment, and it is the right one: a voice
describing a screen the viewer cannot see yet is what makes a demo hard to follow.

Use the MCP `click` for set-up clicks — a programmatic `element.click()` from
`evaluate_script` fires no mousedown, so Cloudscape popovers and dropdowns ignore
it. `take_snapshot` to a file between actions finds the next uid without putting a
screenshot in the transcript. A chapter in the storyboard is usually two to four
beats, and the storyboard lists them in its `do` steps.

### Highlight what each line is about

Every beat highlights the part of the screen its line refers to: the field, the
table rows, the menu item, the cell. A viewer looking at a full page cannot tell
which of forty controls "this setting" is. `scripts/demo_overlay/highlight.js` draws
an orange box, and optionally an arrow, that follows the element as the page
scrolls. Install it with `evaluate_script` (`sourcePath` set to that file) after
every full page load, then call it per beat:

```javascript
// a form field: label, help text and control
async () => await window.__hl({text: 'Blueprint service', exact: true,
                               closest: '.compact-form-field', arrow: 'left'})
// a field with its dropdown open: include the list, or the box cuts across the options
async () => await window.__hl({text: 'Blueprint service', exact: true,
                               closest: '.compact-form-field', withListbox: true,
                               arrow: 'left', noScroll: true})
// two table rows boxed together
async () => await window.__hl({selector: 'tr', text: 'Avg Cost/Page',
                               also: [{selector: 'tr', text: 'Total Cost'}],
                               pad: 4, arrow: 'left'})
```

The file's header lists every option. Rules that came from watching recordings:

- **The box covers the whole thing the line names.** For a field, the field and
  not only its label; for an open picklist, every option (`withListbox`); for a
  set of rows, all of them (`also`). A box that cuts through the item being
  discussed reads as pointing at something else.
- **It is on screen in full.** By default `__hl` scrolls an element that is not
  fully in the viewport to the middle of it. A result with `inView: false` means
  the viewer would be told about something they cannot see; fix the scroll before
  the `mark`.
- **One box per beat.** `__hl` clears the previous box unless `keep: true`. Keep
  is for a second box that belongs to the same line, such as a value and its
  location on the page image.
- **Take a screenshot of a new kind of highlight once while paused** before relying
  on it. A box is a DOM overlay, so nothing in the snapshot tells you it landed in
  the right place.

`scripts/demo_overlay/redact.js` is the other page script: it replaces every email
address the page shows with `user@example.com` and the account id inside an ARN
with `111122223333`, display-only, and keeps doing so as the page re-renders.
Install it after every full page load too, and check a screenshot before resuming.
It does not make other content safe to show; the Privacy section still applies.

**Clicks are drawn where they landed.** `status` counts clicks that hit nothing
interactive; `render` prints the click table. In a demo, a click on the wrong
element is a re-take, not a footnote — re-record the whole demo (it is three
minutes) rather than ship a ring drawn on the page header.

### Narration style

The opening line is the hook: what the viewer will be able to do after watching.
Each chapter says the *why* before the *what*. The closing line states the
takeaway and names the doc to see. No stack names, ids, emails, selectors or the
word "click". No findings and no hedging — a demo shows what the product does; if
something needs a caveat, it goes in `not_shown` and the docs entry, not the voice
track.

Write the narration the way a person would say it aloud. **One idea per sentence,
and an explicit bridge when two ideas share one.** Lines that pack two separate
statements into one sentence with a weak join read as machine-written, because
people don't talk like that. The two common shapes:

- **"And" between unrelated facts.** "It's a prototype, and the customer is made
  up." These are two separate points, so they need two sentences.
- **A bare comma phrase tacked onto a name.** "We start in the review queue, the
  page a reviewer opens before a document is released." The phrase after the
  comma is a second sentence with its verb removed. Either say it as two
  sentences ("We'll start in the review queue. Reviewers open it before a
  document is released.") or give it a real bridge ("We'll start in the review
  queue, which is where a reviewer checks a document before it's released.").

If both ideas matter, give each its own sentence, or join them with a word that
says how they relate ("which", "because", "so", "but"). If one of them doesn't help
the viewer, cut it. "And" is fine when the two halves belong together, such as two
steps in order or two parts of one thing. Spell out who does what in plain words
instead of team or internal shorthand the viewer may not know.

Read each `say` line aloud before recording. Rewrite it if a full stop could
replace the "and" or the comma without changing the meaning, or if you would have
to take a breath and add words to say it naturally.

### Write for the voice, not the page

The narration is spoken by Polly, which reads the text as written. Some words come
out wrong:

- **"Read" before a noun is read as "red"** ("Read more on the Textract Insights
  page"). Use "See" in the closing line: "See the Amazon Textract Insights page of
  the documentation."
- **A name spoken as letters: separate them with spaces, not hyphens.** Measured
  with the generative `Ruth` voice at the render's `95%` rate: "Real K-I-E" puts a
  pause of 0.15 to 0.22 s before each letter, which sounds halting, while "Real K I E"
  says the letters in one run with no internal pause. The caption shows the text as
  written, so write the spaced form in both.
- **Figures read as numbers.** "0.806" is said as "zero point eight oh six"; round
  ("about four cents a page") when the exact digits do not matter.

When a word is new or unusual, synthesize the line alone before recording and
listen to it, or ask the user to; a mispronounced product name is a re-render, not
a re-record (edit `narration.md`, and only that line is re-synthesised).

---

## After stop

1. Fill in `<session>/demo.md` — the skeleton is there: **Storyboard** (chapter
   labels), **Key takeaways** (3–5 indented lines; `render` puts the first five on
   the end card), **Fixtures**, **Not shown**.
2. Optionally edit `<session>/narration.md`; only changed lines are re-synthesised.
3. `AWS_PROFILE=default ./scripts/ux_recorder.py render --voice Ruth --dry-run`
   first. A chapter silent for more than a few seconds, or sitting at the 3× speed
   ceiling, wants a longer narration line or a `pause` next time. The narration
   can still be lengthened now: edit that chapter's line in `narration.md` to
   describe what the footage shows (the video is paced to the voice, so a longer
   line means less speed-up), then re-run the dry run.
4. `AWS_PROFILE=default ./scripts/ux_recorder.py render --voice Ruth`, then watch
   the mp4 length against the target and check the click table.
5. **Check every beat in the video, not only the length.** Take one still about
   1.5 s after each chapter time in `demo.md` (`ffmpeg -ss <t> -i demo.mp4
   -frames:v 1`), tile them, and look: each still must show its own beat's screen
   with its box in place. A still showing the next beat's screen means a `mark`
   came after its `resume`; a still with no box means the highlight was drawn
   after the `mark`. Either is a re-take of that recording's order, since the
   footage itself cannot be fixed by editing narration.
6. Write `<session>/docs-entry.md` — a ready-to-paste section for
   `docs/demo-videos.md` in the shape that page already uses:

   ```markdown
   ### <Title>
   <One paragraph: what it shows and why it matters, in the voice of the existing entries.>

   **Duration**: ~<m> minutes

   <ASSET_URL — upload demo.mp4 by dragging it into a comment on a GitHub PR or issue in this repo, then paste the https://github.com/user-attachments/assets/... URL here>

   **Related Documentation**: [<Doc title>](./<doc>.md#<anchor>)
   ```

   Say which category heading of `docs/demo-videos.md` it belongs under. The
   upload itself is manual: GitHub only mints asset URLs from a comment box, so the
   skill drafts the entry and the user attaches the file.
7. Update the storyboard's `last_recorded` with the date and the version shown in
   the navigation.

---

## Reporting

```
🎬  Demo — <title>, <date>
Source     CHANGELOG [Unreleased]: <entries> | PR #<NN> | <feature>
Stack      version <X.Y.Z> (build <date>), <persona>
Video      scratch/ux-recordings/demo-<...>/demo.mp4   <m:ss>, <N> chapters — not for commit
Captions   demo.srt   Chapters in demo.md
Docs entry scratch/ux-recordings/demo-<...>/docs-entry.md → docs/demo-videos.md, under "<category>"
Storyboard scripts/demo_storyboards.yaml → <id>

Fixtures   <what was created, and that it was cleaned up>
Not shown  <entries left out, and why>
Seen on the way  <anything broken or odd during rehearsal — a UX-review finding, not a demo chapter>
```

Repeat the privacy caveat if the recording shows anything beyond shipped samples.

## Don't

- **Don't record before rehearsing.** The first time a click lands must not be on
  camera.
- **Don't demo around a broken step.** Stop, report, offer a UX review.
- **Don't narrate findings.** The video shows; the docs entry and `not_shown`
  qualify.
- **Don't show what is not deployed.** Blocked is a valid result; invented is not.
- **Don't commit anything under `scratch/`**, and leave uploading the mp4 to the
  user (step 6 under After stop).
- **Don't hide, minimize or resize the recorded tab** while recording, and don't
  record with DevTools or a bearer token in frame.
- **Don't start a line before its screen is ready.** Set up and highlight while
  paused, `mark`, then `resume`; never `mark` and then act.
- **Don't leave a beat unhighlighted**, or highlight only part of what the line
  names.
