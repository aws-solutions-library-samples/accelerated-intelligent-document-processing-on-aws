// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React from 'react';
import { HelpPanel, Icon } from '@cloudscape-design/components';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';

const DOCS_BASE_URL = 'https://aws-solutions-library-samples.github.io/accelerated-intelligent-document-processing-on-aws';

const messages = defineMessages<{
  header: NoMessageValues;
  learnMore: NoMessageValues;
  costCalculator: NoMessageValues;
  intro: NoMessageValues;
  featuresHeader: NoMessageValues;
  featureView: NoMessageValues;
  featureEdit: NoMessageValues;
  featureEditor: NoMessageValues;
  featureCostCalculator: NoMessageValues;
}>({
  header: {
    id: 'pricing.toolsPanel.header',
    defaultMessage: 'Pricing',
    description: 'Title of the help panel of the Pricing page.',
  },
  learnMore: {
    id: 'pricing.toolsPanel.learnMore',
    defaultMessage: 'Learn more',
    description: 'Heading of the list of documentation links at the bottom of the Pricing help panel. An external-link icon follows it.',
  },
  costCalculator: {
    id: 'pricing.toolsPanel.costCalculator',
    defaultMessage: 'Cost Calculator',
    description: 'Link text, in the Pricing help panel, to the documentation page of the cost calculator.',
  },
  intro: {
    id: 'pricing.toolsPanel.intro',
    defaultMessage: 'View and manage service pricing used for document processing cost calculations.',
    description: 'First paragraph of the Pricing help panel.',
  },
  featuresHeader: {
    id: 'pricing.toolsPanel.featuresHeader',
    defaultMessage: 'Features',
    description: 'Heading of the list of what the Pricing page does, in its help panel.',
  },
  featureView: {
    id: 'pricing.toolsPanel.featureView',
    defaultMessage: 'View current unit prices for AWS services used in document processing',
    description: 'Bullet in the Features list of the Pricing help panel.',
  },
  featureEdit: {
    id: 'pricing.toolsPanel.featureEdit',
    defaultMessage: 'Edit pricing entries to reflect your account-specific pricing or negotiated rates',
    description: 'Bullet in the Features list of the Pricing help panel.',
  },
  featureEditor: {
    id: 'pricing.toolsPanel.featureEditor',
    defaultMessage: 'Edit pricing configuration in YAML or JSON using the built-in code editor',
    description: 'Bullet in the Features list of the Pricing help panel. YAML and JSON are file formats.',
  },
  featureCostCalculator: {
    id: 'pricing.toolsPanel.featureCostCalculator',
    defaultMessage: 'Pricing data is used by the cost calculator to estimate per-document processing costs',
    description: 'Bullet in the Features list of the Pricing help panel.',
  },
});

const ToolsPanel = (): React.JSX.Element => {
  const intl = useIntl();
  return (
    <HelpPanel
      header={<h2>{intl.formatMessage(messages.header)}</h2>}
      footer={
        <div>
          <h3>
            {intl.formatMessage(messages.learnMore)} <Icon name="external" />
          </h3>
          <ul>
            <li>
              <a href={`${DOCS_BASE_URL}/cost-calculator/`} target="_blank" rel="noopener noreferrer">
                {intl.formatMessage(messages.costCalculator)}
              </a>
            </li>
          </ul>
        </div>
      }
    >
      <div>
        <p>{intl.formatMessage(messages.intro)}</p>
        <h3>{intl.formatMessage(messages.featuresHeader)}</h3>
        <ul>
          <li>{intl.formatMessage(messages.featureView)}</li>
          <li>{intl.formatMessage(messages.featureEdit)}</li>
          <li>{intl.formatMessage(messages.featureEditor)}</li>
          <li>{intl.formatMessage(messages.featureCostCalculator)}</li>
        </ul>
      </div>
    </HelpPanel>
  );
};

export default ToolsPanel;
