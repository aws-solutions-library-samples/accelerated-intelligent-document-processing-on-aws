// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React from 'react';
import { Alert, Button } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, type NoMessageValues } from 'react-intl';

const messages = defineMessages<{ body: NoMessageValues; restart: NoMessageValues }>({
  body: {
    id: 'common.listRestartAlert.body',
    defaultMessage:
      'The rest of this list can no longer be loaded, because your place in it has expired. The items shown are unchanged. Loading the list from the start replaces them with its first page.',
    description:
      'Warning above a list whose next page was refused (its continuation token was issued before an upgrade, more than an hour ago, or for another list). The items already shown stay.',
  },
  restart: {
    id: 'common.listRestartAlert.restart',
    defaultMessage: 'Load from the start',
    description: 'Button on that warning: clears the list and loads its first page again.',
  },
});

interface ListRestartAlertProps {
  /** Clears the list and loads its first page again. */
  onRestart: () => void;
  /** True while that first page is loading. */
  restarting?: boolean;
}

/**
 * Says that the rest of a list can no longer be loaded, and offers to load it again.
 *
 * Shown when the server refuses a list's page token (`BAD_CURSOR`, see
 * `isRefusedPageToken`): tokens are sealed, bound to the caller and the list, and
 * expire, so a token from before an upgrade or from an hour ago is refused rather
 * than silently restarting the list. The items already loaded stay on screen.
 */
const ListRestartAlert = ({ onRestart, restarting = false }: ListRestartAlertProps): React.JSX.Element => (
  <Alert
    type="warning"
    action={
      <Button loading={restarting} onClick={onRestart}>
        <FormattedMessage {...messages.restart} />
      </Button>
    }
  >
    <FormattedMessage {...messages.body} />
  </Alert>
);

export default ListRestartAlert;
