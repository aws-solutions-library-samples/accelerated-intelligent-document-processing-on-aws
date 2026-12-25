---
name: ui-i18n
description: "Use when adding, editing or reviewing web UI text and its French (Canada) and Korean translations, and for the release catch-up."
---

# Web UI translations — GenAI IDP Accelerator

Use this skill when a change adds, edits or removes user-facing text in `src/ui/`,
adds a product term, or is a review of such a change, and before a release is cut.
The web UI ships in English, French (Canada) and Korean. The translated locales are
`fr-CA` and `ko`, each with its own catalog (`fr-CA.json`, `ko.json`) and glossary
(`glossary.fr-CA.csv`, `glossary.ko.csv`) in `src/ui/src/i18n/`. A message's
translations are added, updated or removed in the change that adds or edits its
English, in every translated locale, and the coding agent that edited the screen
writes them, since it knows where the text shows. How a message is declared, the
catalogs and the gates are in [the i18n README](../../../src/ui/src/i18n/README.md);
this skill is the procedure.

## In the change that edits the English

1. Declare the text with react-intl, as
   [Writing a message](../../../src/ui/src/i18n/README.md#writing-a-message) says: an
   explicit dotted `id`, the English as `defaultMessage`, and a `description` that
   says where the text shows and what each argument holds. Run
   `make ui-i18n-extract`.
2. Do steps 3 to 6 once per translated locale, `LOCALE=fr-CA` and then `LOCALE=ko`.
   A stale entry in either catalog fails `make check-ui-i18n-catalog`, so a change that
   edits English and updates only `fr-CA.json` leaves the gate red on `ko.json`.
3. List what to translate:
   `mkdir -p scratch && make ui-i18n-todo LOCALE=<locale> > scratch/todo-<locale>.json`
   (`scratch/` is gitignored). The list holds the entries the catalog lacks and the
   stale ones, whose English changed after they were translated, each with its
   English, its description, the glossary rows it uses and, when stale, its old
   translation.
4. Give each entry its translation as a `"message"`, by the rules below. A long list
   can be written and ingested in parts: an entry needs only its `id` and `message`.
5. Write them: `make ui-i18n-ingest LOCALE=<locale> FILE=scratch/todo-<locale>.json`. A
   message the build's parity check rejects is refused with the reason and its entry
   keeps its text; correct it and run the same command again, which leaves what it
   already wrote as it is. An entry whose English changed after the list was made is
   refused too: list it again with `make ui-i18n-todo`.
6. When a translation cannot be written in this change, delete that catalog's stale
   entries, and any dead ones, instead, so the English shows:
   `make ui-i18n-drop-stale LOCALE=<locale>`. A missing translation never fails a job.
7. `make check-ui-i18n-catalog` passes; `make ui-i18n-coverage` shows what is left in
   each catalog.
8. When the change renames or retranslates a screen, menu or setting label the chat
   agents name (`LABEL_IDS` in `scripts/generate_agent_ui_labels.py`), or an extension's
   catalog name, run `python3 scripts/generate_agent_ui_labels.py` so Quick Start and
   Agent Chat are given the label the screen shows; `scripts/tests/test_agent_ui_labels.py`
   fails until it is run. A renamed English label is renamed in the agent's prompt too.

Never edit `fr-CA.json` or `ko.json` by hand, their `sourceHash` values least of all,
and do not use `make ui-i18n-translate` (Amazon Translate) in this flow: its drafts
lose the context the screen gives you. When a catalog conflicts in a merge because two
changes added entries side by side, keep both sides' entries as they are, which is a
merge and not an edit, then run `make check-ui-i18n-catalog`. If both sides changed the
same entry, keep neither: translate it again from `make ui-i18n-todo`.

## Writing the translations

- **The rules have one source per locale:** `STYLE_RULES` in
  [`scripts/ui_i18n_review.py`](../../../scripts/ui_i18n_review.py) and `REVISE_RULES`
  in [`scripts/ui_i18n_revise.py`](../../../scripts/ui_i18n_revise.py), keyed by locale,
  the rules the Bedrock review and revise tools give their model. Read the locale's
  rules before you write (replace `fr-CA` with `ko` for Korean):

  ```bash
  python3 -c 'import sys; sys.path.insert(0, "scripts"); import ui_i18n_review as r, ui_i18n_revise as v; print("STYLE_RULES:", r.STYLE_RULES["fr-CA"], "REVISE_RULES:", v.REVISE_RULES["fr-CA"], sep="\n")'
  ```

  For French, write ordinary spaces before punctuation: `ui-i18n-ingest` puts in the
  no-break spaces those rules ask for. Korean has no such spacing pass: write its ASCII
  punctuation attached to the word, as its rules say.
- **Each glossary is binding.** [`glossary.fr-CA.csv`](../../../src/ui/src/i18n/glossary.fr-CA.csv)
  (`en,fr-CA,note`) and [`glossary.ko.csv`](../../../src/ui/src/i18n/glossary.ko.csv)
  (`en,ko,note`) give each locale's term for each English term; use them. A product
  term the change introduces gets its row in both glossaries in the same change. The
  files hold names and nouns only, never verbs, as
  [Drafting a translation](../../../src/ui/src/i18n/README.md#drafting-a-translation)
  explains.
- **Keep the ICU.** Every argument, plural, select and rich-text tag of the English
  stays, with its branch keys; only the text around and inside them is translated.
  The exception is a plural's categories: Korean has the one category `other`, so a
  Korean plural carries `other` (and any exact `=0` branch the English has) and no
  `one`. `ui-i18n-ingest` refuses a missing or extra argument or tag, or an argument
  of another kind, in the build's wording. It does not compare plural or select
  branch keys, so keep those yourself.

## Reviewing a change's translations

Read the diff under `src/ui/src/i18n/` beside the English each entry translates, and
flag:

- English added or edited in `en.json` with no matching change in `fr-CA.json` or in
  `ko.json`, and no `make ui-i18n-drop-stale` for that locale;
- a product term with no row in either glossary, or a glossary row that is a verb;
- English left in a translation, apart from what that locale's rules keep English
  (for Korean, `Job`, `Jobs`, `Task` and `Tasks`, and product names);
- a meaning the English does not have, or part of it lost;
- a term other than the glossary's;
- the wrong register or another region's usage, against the locale's rules (in
  French, `tu` or a familiar tone; in Korean, casual endings, `-하십시오`, `당신` or
  `귀하`);
- an argument, select or tag the translation changed, or a plural with branches its
  language does not have;
- text likely to be cut off where the English already fills its place, since French
  runs longer and a short English label can become a longer Korean word;
- an entry whose English changed but whose translation did not (only its
  `sourceHash` moved): check that the translation still says what the new English
  says.
- a changed `LABEL_IDS` label (`scripts/generate_agent_ui_labels.py`) or extension
  catalog name with no regenerated `labels.json`, or a renamed English label still
  spelled the old way in the Quick Start or Agent Chat prompt.

The review is advisory. Only `make check-ui-i18n-catalog` blocks a merge: on a stale
entry, an entry the build rejects (for example a changed argument or tag), or a dead
one, in any catalog. A missing translation never does.

## Before a release

[prepare-changelog.md](../prepare-changelog/SKILL.md) holds the catch-up before the cut,
for `fr-CA` and `ko` alike, and where the coverage figures go, and
[release-validation.md](../release-validation/SKILL.md) and
[ux-test.md](../ux-test/SKILL.md#reviewing-in-french-canada) the run of the release's
flows in French (Canada). The Korean screens are reviewed unattended with
`make ai-ux-translation-review STACK=<the stack> LOCALE=ko`.
