// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The **Test set version** picker's options, as a function of the versions a set has.
 *
 * Extracted from `TestRunner.tsx` so the rule below can be tested against real inputs. It
 * is a rule about data, not about rendering: the previous source-level assertion on the
 * component would have passed with the branches inverted. The options' text is worded with the
 * caller's `intl`, in the UI's language.
 */

import type { SelectProps } from '@cloudscape-design/components';
import { defineMessages, type IntlShape, type NoMessageValues } from 'react-intl';

/** The fields of a published version this picker reads. */
export interface TestSetVersionOption {
  version: number;
  label?: string | null;
  /**
   * Whether the version has labels stored under `versions/{n}/baseline/`. Supplied by the
   * resolver, which probes the prefix; `null`/`undefined` means the answer is not known
   * (an older backend, or a failed read), in which case nothing is claimed.
   */
  hasStoredLabels?: boolean | null;
  /**
   * How many objects publishing copied. Provenance only — **not** a substitute for
   * `hasStoredLabels`, which is why it is declared here and read nowhere below: a version
   * published before publishing copied anything has no count and yet does have labels once
   * annotation backfilled them, and one published from a set with no labels yet has a count
   * of `0` and nothing stored at all.
   */
  snapshotObjectCount?: number | null;
}

export const CURRENT_LABELS = '__current__';

const messages = defineMessages<{
  currentLabels: NoMessageValues;
  currentLabelsDescription: NoMessageValues;
  version: { readonly version: number };
  noStoredLabels: NoMessageValues;
}>({
  currentLabels: {
    id: 'testStudio.runner.version.currentLabels',
    defaultMessage: 'Current labels',
    description: 'First option of the Test set version field of the Run Test Set form, the default: score the set’s current labels.',
  },
  currentLabelsDescription: {
    id: 'testStudio.runner.version.currentLabelsDescription',
    defaultMessage: 'Including any annotation in progress',
    description: 'Second line of the Current labels option of the Test set version field.',
  },
  version: {
    id: 'testStudio.runner.version.option',
    defaultMessage: 'v{version}',
    description:
      'An option of the Test set version field of the Run Test Set form: a published version of the set, such as v3. {version} is the version number. Very short.',
  },
  noStoredLabels: {
    id: 'testStudio.runner.version.noStoredLabels',
    defaultMessage: 'No stored labels — a run pinned here scores the current labels',
    description:
      'Warning on an option of the Test set version field for a published version that has no labels stored, so a run pinned to it scores the set’s current labels instead.',
  },
});

/**
 * What to warn about a version with no stored labels: a run pinned to it is staged from the
 * set's **current** labels instead, because the file copier falls back when the prefix is
 * empty. So pinning does not do what pinning is for, and this is the moment the choice is
 * made — otherwise the fallback appears only in the copier's log, after the run.
 *
 * Deliberately keyed on `hasStoredLabels === false` and not on the object count. The two
 * disagree in both directions: a version published before publishing copied anything has no
 * count and yet does have labels once annotation backfilled them, and a version published
 * from a set with no labels yet has a count of `0` and no stored labels at all.
 */
export const testSetVersionOptions = (versions: readonly TestSetVersionOption[], intl: IntlShape): SelectProps.Option[] => [
  {
    value: CURRENT_LABELS,
    label: intl.formatMessage(messages.currentLabels),
    description: intl.formatMessage(messages.currentLabelsDescription),
  },
  ...versions.map((version) => ({
    value: String(version.version),
    label: intl.formatMessage(messages.version, { version: version.version }),
    description:
      version.hasStoredLabels === false
        ? [version.label, intl.formatMessage(messages.noStoredLabels)].filter(Boolean).join(' · ')
        : (version.label ?? undefined),
  })),
];
