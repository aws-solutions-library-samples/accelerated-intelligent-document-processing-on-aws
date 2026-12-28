// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The runs selected in the Test Studio run list, shown under its filter.
 *
 * A selection outlives filter and page changes, so a selected run is often not on screen;
 * without this strip the user could not see what they were about to compare. One token per
 * run in the order they were selected, a dismiss on each to deselect it, and a toggle that
 * narrows the table to the selection. A run selected in another date range than the one
 * loaded stays selected, and its token says so.
 */

import React from 'react';
import { Box, SpaceBetween, Toggle, TokenGroup } from '@cloudscape-design/components';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';

import { usePropertyFilterI18nStrings } from '../common/property-filter';

const messages = defineMessages<{
  region: NoMessageValues;
  count: { readonly count: number };
  showOnlySelected: NoMessageValues;
  deselect: { readonly runId: string };
  outsideRange: { readonly count: number };
  notInRange: NoMessageValues;
}>({
  region: {
    id: 'testStudio.selectedRuns.region',
    defaultMessage: 'Selected test runs',
    description: 'Screen-reader name of the strip under the Test Studio run list filter that lists the selected runs.',
  },
  count: {
    id: 'testStudio.selectedRuns.count',
    defaultMessage: '{count, plural, one {# selected} other {# selected}}',
    description: 'Start of the strip of selected test runs, under the Test Studio run list filter. {count} is how many runs are selected.',
  },
  showOnlySelected: {
    id: 'testStudio.selectedRuns.showOnlySelected',
    defaultMessage: 'Show only selected',
    description: 'Toggle in the strip of selected test runs: when on, the table lists only the selected runs and the filter is paused.',
  },
  outsideRange: {
    id: 'testStudio.selectedRuns.outsideRange',
    defaultMessage:
      '{count, plural, one {# selected run is outside the current date range} other {# selected runs are outside the current date range}}',
    description:
      'Hint in the strip of selected test runs: runs selected while another date range was loaded stay selected. {count} is how many are outside the loaded range.',
  },
  notInRange: {
    id: 'testStudio.selectedRuns.notInRange',
    defaultMessage: 'Not in the current date range',
    description: 'Under the token of a selected test run that the loaded date range does not hold. The run stays selected.',
  },
  deselect: {
    id: 'testStudio.selectedRuns.deselect',
    defaultMessage: 'Deselect {runId}',
    description: 'Screen-reader label of the button on a selected run’s token that deselects it. {runId} is the test run ID.',
  },
});

/** Run ids longer than this are shortened in their token, keeping both ends. */
const MAX_LABEL_LENGTH = 40;

/**
 * `runId` shortened to fit a token: its start and its end, which for a run is the
 * `-YYYYMMDD-HHMMSS` that tells two runs of one set apart.
 */
export const shortRunId = (runId: string): string =>
  runId.length <= MAX_LABEL_LENGTH ? runId : `${runId.slice(0, 18)}…${runId.slice(-(MAX_LABEL_LENGTH - 19))}`;

interface SelectedRunsStripProps {
  /** The selected runs, in the order they were selected, each with whether the loaded range holds it. */
  runs: readonly { runId: string; inRange: boolean }[];
  onDeselect: (index: number) => void;
  showOnlySelected: boolean;
  onShowOnlySelectedChange: (showOnlySelected: boolean) => void;
}

const SelectedRunsStrip = ({ runs, onDeselect, showOnlySelected, onShowOnlySelectedChange }: SelectedRunsStripProps): React.JSX.Element => {
  const intl = useIntl();
  const { tokenLimitShowMore, tokenLimitShowFewer } = usePropertyFilterI18nStrings();
  const outsideRange = runs.filter((run) => !run.inRange).length;
  const notInRange = intl.formatMessage(messages.notInRange);
  return (
    <div role="region" aria-label={intl.formatMessage(messages.region)}>
      <SpaceBetween size="xxs">
        <SpaceBetween direction="horizontal" size="l" alignItems="center">
          <Box fontWeight="bold">{intl.formatMessage(messages.count, { count: runs.length })}</Box>
          <Toggle checked={showOnlySelected} onChange={({ detail }) => onShowOnlySelectedChange(detail.checked)}>
            {intl.formatMessage(messages.showOnlySelected)}
          </Toggle>
          {outsideRange > 0 && (
            <Box variant="small" color="text-body-secondary">
              {intl.formatMessage(messages.outsideRange, { count: outsideRange })}
            </Box>
          )}
        </SpaceBetween>
        <TokenGroup
          items={runs.map(({ runId, inRange }) => {
            const label = shortRunId(runId);
            return {
              label,
              // The whole id, when the token had to shorten it.
              description: label === runId ? undefined : runId,
              ...(inRange ? {} : { iconName: 'calendar' as const, iconAlt: notInRange, tags: [notInRange] }),
              dismissLabel: intl.formatMessage(messages.deselect, { runId }),
            };
          })}
          onDismiss={({ detail }) => onDeselect(detail.itemIndex)}
          limit={10}
          i18nStrings={{ limitShowMore: tokenLimitShowMore, limitShowFewer: tokenLimitShowFewer }}
          disableOuterPadding
        />
      </SpaceBetween>
    </div>
  );
};

export default SelectedRunsStrip;
