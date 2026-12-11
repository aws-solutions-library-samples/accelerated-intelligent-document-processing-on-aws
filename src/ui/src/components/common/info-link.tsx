// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React from 'react';
import type { LinkProps } from '@cloudscape-design/components';
import { Link } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, type NoMessageValues } from 'react-intl';

const messages = defineMessages<{ info: NoMessageValues }>({
  info: {
    id: 'common.infoLink.info',
    defaultMessage: 'Info',
    description: "Link beside the Documents table's title that opens the help panel.",
  },
});

interface InfoLinkProps {
  id?: string;
  onFollow?: LinkProps['onFollow'];
}

// `id` is spread only when it is set. Cloudscape copies an `id` key over the link's own
// generated id even when its value is `undefined`, and the info variant builds its accessible
// name from that id (`aria-labelledby="<link id> <':' id> <heading id>"`), so passing
// `id={undefined}` leaves the first reference dangling and the name loses "Info".
export const InfoLink = ({ id, onFollow }: InfoLinkProps): React.JSX.Element => (
  <Link variant="info" {...(id ? { id } : {})} onFollow={onFollow}>
    <FormattedMessage {...messages.info} />
  </Link>
);

export default InfoLink;
