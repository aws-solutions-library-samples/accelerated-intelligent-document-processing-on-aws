// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Which config's classes the ground-truth editor offers, and why.
 *
 * Extracted as a function because getting it wrong is silent. The previous
 * inline version fell through to `'default'` whenever a baseline carried no
 * config stamp, and `'default'` resolves to the **built-in preset** — so a test
 * set of hand-uploaded ground truth was offered the lending-package class list
 * regardless of what the deployment actually runs, and the document's real class
 * rendered as "Not defined in this config version" ([#662]).
 *
 * Nothing failed, nothing logged, and the UI hid the fallback: the config badge
 * was suppressed precisely when the version was `'default'`. So the source is
 * returned alongside the version, for a caller that shows where the class list
 * came from. None does today: the editor reads it only to say when the set's own
 * profile is one the caller may not read.
 */

export type ClassConfigSource = 'baseline' | 'testSet' | 'testSetName' | 'active' | 'default';

export interface ClassConfigChoice {
  version: string;
  source: ClassConfigSource;
}

/**
 * Resolve in order of authority.
 *
 * 1. **The baseline's own stamp.** These labels were produced by that config, so
 *    its class list is the one they can legitimately be changed within — even if
 *    the deployment has since moved on.
 * 2. **The test set's declared version.** No stamp means the labels were not
 *    produced by a pipeline run (uploaded or synthetic), so there is no
 *    producing config to defer to; the set's own declaration is the next best
 *    statement of intent.
 * 3. **A profile named after the test set**, when one exists. The stack-managed
 *    test sets (`realkie-fcc-verified`, `fake-w2`, `docsplit`, `ocr-benchmark`)
 *    declare nothing and are paired with the managed profile of the same name;
 *    the Run Test Set form preselects by the same convention. Without this step
 *    their editor fell through to the active profile, on a new stack `default`,
 *    which holds whichever preset the stack was deployed with: the classes and
 *    schemas offered were another profile's (Fake-W2 got the lending preset's
 *    `W2`), or absent altogether (RealKIE-FCC-Verified's `Invoice`, so Add item
 *    and Add field were not offered). Only a name in `availableVersions` counts,
 *    because unlike a declaration it is a guess.
 * 4. **The active config.** What this deployment actually runs.
 * 5. **`'default'`** — the built-in preset. Correct only when the deployment has
 *    no active version at all.
 *
 * The profile chosen is also the one the editor's Re-extract runs on.
 *
 * Blank strings are treated as absent: an empty `config_version` on a baseline
 * is missing data, not a request for a config named "".
 */
export const resolveClassConfigVersion = (
  stampedOnBaseline?: string | null,
  declaredOnTestSet?: string | null,
  activeVersion?: string | null,
  testSetId?: string | null,
  availableVersions?: readonly string[],
): ClassConfigChoice => {
  const stamped = stampedOnBaseline?.trim();
  if (stamped) return { version: stamped, source: 'baseline' };

  const declared = declaredOnTestSet?.trim();
  if (declared) return { version: declared, source: 'testSet' };

  const named = testSetId?.trim();
  if (named && availableVersions?.includes(named)) return { version: named, source: 'testSetName' };

  const active = activeVersion?.trim();
  if (active) return { version: active, source: 'active' };

  return { version: 'default', source: 'default' };
};
