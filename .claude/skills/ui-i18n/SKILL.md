---
name: ui-i18n
description: "Use when adding, editing or reviewing web UI text and its French (Canada) and Korean translations, and for the release catch-up."
---

# Web UI translations — GenAI IDP Accelerator

Use this skill when a change adds, edits or removes user-facing text in `src/ui/`,
adds a product term, or is a review of such a change, and before a release is cut.
The web UI ships in English, French (Canada) and Korean. A message's translations are
added, updated or removed in the change that adds or edits its English, and the
coding agent that edited the screen writes them, since it knows where the text shows.
How a message is declared, the catalogs and the gates are in
[the i18n README](../../../src/ui/src/i18n/README.md); this skill is the procedure.

## In the change that edits the English

1. Declare the text with react-intl, as
   [Writing a message](../../../src/ui/src/i18n/README.md#writing-a-message) says: an
   explicit dotted `id`, the English as `defaultMessage`, and a `description` that
   says where the text shows and what each argument holds. Run
   `make ui-i18n-extract`.
2. List what to translate, once per locale:
   `mkdir -p scratch && make ui-i18n-todo LOCALE=fr-CA > scratch/todo.fr-CA.json`, then
   the same with `LOCALE=ko` (`scratch/` is gitignored). Each list holds the entries
   that catalog lacks and the stale ones, whose English changed after they were
   translated, each with its English, its description, the glossary rows it uses
   and, when stale, its old translation.
3. Give each entry its translation as a `"message"`, by the rules below. A long list
   can be written and ingested in parts: an entry needs only its `id` and `message`.
4. Write them: `make ui-i18n-ingest LOCALE=fr-CA FILE=scratch/todo.fr-CA.json`, and the
   same for `ko`. A message the build's parity check rejects is refused with the
   reason and its entry keeps its text; correct it and run the same command again,
   which leaves what it already wrote as it is. An entry whose English changed after
   the list was made is refused too: list it again with `make ui-i18n-todo`.
5. When a locale's translation cannot be written in this change, delete that
   catalog's stale entries, and any dead ones, instead, so the English shows:
   `make ui-i18n-drop-stale LOCALE=<locale>`. A missing translation never fails a job.
6. `make check-ui-i18n-catalog` passes; `make ui-i18n-coverage` shows what is left,
   per locale.

Never edit `fr-CA.json` or `ko.json` by hand, their `sourceHash` least of all, and do
not use `make ui-i18n-translate` (Amazon Translate) in this flow: its drafts lose the
context the screen gives you. When a catalog conflicts in a merge because two changes
added entries side by side, keep both sides' entries as they are, which is a merge
and not an edit, then run `make check-ui-i18n-catalog`. If both sides changed the
same entry, keep neither: translate it again from `make ui-i18n-todo`.

## Writing the translations

- **The rules have one source:** `STYLE_RULES` in
  [`scripts/ui_i18n_review.py`](../../../scripts/ui_i18n_review.py) and `REVISE_RULES`
  in [`scripts/ui_i18n_revise.py`](../../../scripts/ui_i18n_revise.py), keyed by
  locale, the rules the Bedrock review and revise tools give their model. Read the
  locale's before you write:

  ```bash
  python3 -c 'import sys; sys.path.insert(0, "scripts"); import ui_i18n_review as r, ui_i18n_revise as v; print("STYLE_RULES:", r.STYLE_RULES["fr-CA"], "REVISE_RULES:", v.REVISE_RULES["fr-CA"], sep="\n")'
  python3 -c 'import sys; sys.path.insert(0, "scripts"); import ui_i18n_review as r, ui_i18n_revise as v; print("STYLE_RULES:", r.STYLE_RULES["ko"], "REVISE_RULES:", v.REVISE_RULES["ko"], sep="\n")'
  ```

  In French, write ordinary spaces before punctuation: `ui-i18n-ingest` puts in the
  no-break spaces those rules ask for. Korean has no such pass.
- **The glossary is binding.** [`glossary.fr-CA.csv`](../../../src/ui/src/i18n/glossary.fr-CA.csv)
  and [`glossary.ko.csv`](../../../src/ui/src/i18n/glossary.ko.csv) (`en,<locale>,note`)
  give each locale's term for each English term; use them. A product term the change
  introduces gets its row in both files in the same change. The files hold names and
  nouns only, never verbs, as
  [Drafting a translation](../../../src/ui/src/i18n/README.md#drafting-a-translation)
  explains.
- **Keep the ICU.** Every argument, plural, select and rich-text tag of the English
  stays, with its branch keys; only the text around and inside them is translated.
  `ui-i18n-ingest` refuses a missing or extra argument or tag, or an argument of
  another kind, in the build's wording. It does not compare plural or select branch
  keys, so keep those yourself: French keeps `one` and `other`; Korean has the one
  category `other`, so a Korean plural holds `other` (and any exact `=0` branch the
  English has) and nothing more, with the counter word after the noun (`문서 #개`).
- **Korean, in short.** Polite formal sentences (`-합니다`, `-하세요`) and noun-phrase
  labels with no period; the paired particle after an ICU argument whose value is
  unknown (`{name}을(를)`) and the single particle after fixed Hangul; a parenthesis
  attached to the word before it (`종료 시간(UTC)`); product names, `Job`/`Jobs`/`Task`/
  `Tasks` and identifiers stay English; and a control named in running text reads as the
  screen shows it, Korean once the control is translated (`<b>저장</b>`) and English while
  the control itself is not. These are decisions, not gaps, and the rules above state them.

## Reviewing a change's translations

Read the diff under `src/ui/src/i18n/` beside the English each entry translates, and
flag:

- English added or edited in `en.json` with no matching change in `fr-CA.json` or in
  `ko.json` and no `make ui-i18n-drop-stale` for that locale;
- a product term with no glossary row in either file, or a glossary row that is a verb;
- English left in the translation, other than what the locale keeps in English on
  purpose (product names and identifiers in both; in Korean also `Job`/`Task` and the
  name of a control that is itself still English);
- in Korean, a control named other than as it reads on the screen: an English name for
  a translated control, or a Korean name for one that is still English;
- a meaning the English does not have, or part of it lost;
- a term other than the glossary's;
- the wrong register (`tu`, a familiar tone, or `-하십시오`/`당신` in Korean) or another
  region's usage, against the rules above;
- an argument, plural, select or tag the translation changed; in Korean, a `one`
  branch, or a paired particle after fixed text;
- text likely to be cut off where the English already fills its place, since French
  runs longer; Korean is about as wide, but a two-letter English label can become a
  three-syllable word;
- an entry whose English changed but whose translation did not (only its `sourceHash`
  moved): check that it still says what the new English says.

The review is advisory. Only `make check-ui-i18n-catalog` blocks a merge: on a stale
entry, an entry the build rejects (for example a changed argument or tag), or a dead
one. A missing translation never does.

## Before a release

[prepare-changelog.md](../prepare-changelog/SKILL.md) holds the catch-up before the cut and
where the coverage figures go, and [release-validation.md](../release-validation/SKILL.md)
and [ux-test.md](../ux-test/SKILL.md#reviewing-in-another-language) the run of the release's
flows in French (Canada) and in Korean.
