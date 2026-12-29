// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React from 'react';
import { HelpPanel, Icon } from '@cloudscape-design/components';
import { FormattedMessage, defineMessages, type NoMessageValues } from 'react-intl';

const DOCS_BASE_URL = 'https://aws-solutions-library-samples.github.io/accelerated-intelligent-document-processing-on-aws';

const messages = defineMessages<{
  header: NoMessageValues;
  learnMore: NoMessageValues;
  linkDiscovery: NoMessageValues;
  intro: NoMessageValues;
  detailsHeading: NoMessageValues;
  detailTypes: NoMessageValues;
  detailFields: NoMessageValues;
  detailSuggestions: NoMessageValues;
  detailApply: NoMessageValues;
}>({
  header: {
    id: 'discovery.jobToolsPanel.header',
    defaultMessage: 'Discovery Job Details',
    description: 'Heading of the help panel (right-hand side panel) of the Discovery job page.',
  },
  learnMore: {
    id: 'discovery.jobToolsPanel.learnMore',
    defaultMessage: 'Learn more',
    description:
      'Heading of the list of documentation links at the foot of the Discovery job help panel. An external-link icon follows it.',
  },
  linkDiscovery: {
    id: 'discovery.jobToolsPanel.linkDiscovery',
    defaultMessage: 'Discovery',
    description: 'Text of the documentation link in the Discovery job help panel: the documentation page of the Discovery feature.',
  },
  intro: {
    id: 'discovery.jobToolsPanel.intro',
    defaultMessage: 'View detailed results from a discovery job run.',
    description: 'Introduction paragraph of the help panel of the Discovery job page.',
  },
  detailsHeading: {
    id: 'discovery.jobToolsPanel.detailsHeading',
    defaultMessage: 'Details',
    description: 'Heading above the list of what the Discovery job page shows, in its help panel.',
  },
  detailTypes: {
    id: 'discovery.jobToolsPanel.detailTypes',
    defaultMessage: 'View detected document types and their characteristics',
    description: 'Item of the list of what the Discovery job page shows, in its help panel.',
  },
  detailFields: {
    id: 'discovery.jobToolsPanel.detailFields',
    defaultMessage: 'Inspect discovered fields, layouts, and structural patterns',
    description: 'Item of the list of what the Discovery job page shows, in its help panel.',
  },
  detailSuggestions: {
    id: 'discovery.jobToolsPanel.detailSuggestions',
    defaultMessage: 'Review generated classification and extraction configuration suggestions',
    description: 'Item of the list of what the Discovery job page shows, in its help panel.',
  },
  detailApply: {
    id: 'discovery.jobToolsPanel.detailApply',
    defaultMessage: 'Apply discovery results to your IDP configuration',
    description: 'Item of the list of what the Discovery job page shows, in its help panel.',
  },
});

const JobToolsPanel = (): React.JSX.Element => (
  <HelpPanel
    header={
      <h2>
        <FormattedMessage {...messages.header} />
      </h2>
    }
    footer={
      <div>
        <h3>
          <FormattedMessage {...messages.learnMore} /> <Icon name="external" />
        </h3>
        <ul>
          <li>
            <a href={`${DOCS_BASE_URL}/discovery/`} target="_blank" rel="noopener noreferrer">
              <FormattedMessage {...messages.linkDiscovery} />
            </a>
          </li>
        </ul>
      </div>
    }
  >
    <div>
      <p>
        <FormattedMessage {...messages.intro} />
      </p>
      <h3>
        <FormattedMessage {...messages.detailsHeading} />
      </h3>
      <ul>
        <li>
          <FormattedMessage {...messages.detailTypes} />
        </li>
        <li>
          <FormattedMessage {...messages.detailFields} />
        </li>
        <li>
          <FormattedMessage {...messages.detailSuggestions} />
        </li>
        <li>
          <FormattedMessage {...messages.detailApply} />
        </li>
      </ul>
    </div>
  </HelpPanel>
);

export default JobToolsPanel;
