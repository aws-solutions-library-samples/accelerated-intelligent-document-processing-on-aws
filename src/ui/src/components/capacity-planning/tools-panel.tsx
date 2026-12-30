// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React from 'react';
import { defineMessages, useIntl, type NoMessageValues } from 'react-intl';
import { HelpPanel, Icon } from '@cloudscape-design/components';

const DOCS_BASE_URL = 'https://aws-solutions-library-samples.github.io/accelerated-intelligent-document-processing-on-aws';

const messages = defineMessages<{
  header: NoMessageValues;
  learnMore: NoMessageValues;
  linkCapacityPlanning: NoMessageValues;
  linkMonitoring: NoMessageValues;
  linkServiceTiers: NoMessageValues;
  intro: NoMessageValues;
  featuresHeading: NoMessageValues;
  featureThroughput: NoMessageValues;
  featureQuotas: NoMessageValues;
  featureAlerts: NoMessageValues;
  featurePlan: NoMessageValues;
  featureTiers: NoMessageValues;
}>({
  header: {
    id: 'capacityPlanning.toolsPanel.header',
    defaultMessage: 'Capacity Planning',
    description: 'Heading of the help panel opened from the Capacity Planning page. Also the name of the page.',
  },
  learnMore: {
    id: 'capacityPlanning.toolsPanel.learnMore',
    defaultMessage: 'Learn more',
    description: 'Heading above the list of documentation links in the Capacity Planning help panel. An external-link icon follows it.',
  },
  linkCapacityPlanning: {
    id: 'capacityPlanning.toolsPanel.linkCapacityPlanning',
    defaultMessage: 'Capacity Planning',
    description: 'Link text to the Capacity Planning documentation page, in the help panel. Opens in a new tab.',
  },
  linkMonitoring: {
    id: 'capacityPlanning.toolsPanel.linkMonitoring',
    defaultMessage: 'Monitoring',
    description: 'Link text to the Monitoring documentation page, in the Capacity Planning help panel. Opens in a new tab.',
  },
  linkServiceTiers: {
    id: 'capacityPlanning.toolsPanel.linkServiceTiers',
    defaultMessage: 'Service Tiers',
    description: 'Link text to the Service Tiers documentation page, in the Capacity Planning help panel. Opens in a new tab.',
  },
  intro: {
    id: 'capacityPlanning.toolsPanel.intro',
    defaultMessage: 'Monitor and plan document processing capacity to ensure your system can handle current and projected workloads.',
    description: 'Opening paragraph of the Capacity Planning help panel.',
  },
  featuresHeading: {
    id: 'capacityPlanning.toolsPanel.featuresHeading',
    defaultMessage: 'Features',
    description: 'Heading above the list of features in the Capacity Planning help panel.',
  },
  featureThroughput: {
    id: 'capacityPlanning.toolsPanel.featureThroughput',
    defaultMessage: 'View current processing throughput and utilization metrics',
    description: 'First item of the feature list in the Capacity Planning help panel.',
  },
  featureQuotas: {
    id: 'capacityPlanning.toolsPanel.featureQuotas',
    defaultMessage: 'Monitor AWS service quotas and usage against limits',
    description: 'Second item of the feature list in the Capacity Planning help panel.',
  },
  featureAlerts: {
    id: 'capacityPlanning.toolsPanel.featureAlerts',
    defaultMessage: 'Set alerts for capacity thresholds to proactively manage scaling',
    description: 'Third item of the feature list in the Capacity Planning help panel.',
  },
  featurePlan: {
    id: 'capacityPlanning.toolsPanel.featurePlan',
    defaultMessage: 'Plan capacity for anticipated workload increases',
    description: 'Fourth item of the feature list in the Capacity Planning help panel.',
  },
  featureTiers: {
    id: 'capacityPlanning.toolsPanel.featureTiers',
    defaultMessage: 'Review service tier configurations and their impact on throughput',
    description: 'Fifth item of the feature list in the Capacity Planning help panel.',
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
              <a href={`${DOCS_BASE_URL}/capacity-planning/`} target="_blank" rel="noopener noreferrer">
                {intl.formatMessage(messages.linkCapacityPlanning)}
              </a>
            </li>
            <li>
              <a href={`${DOCS_BASE_URL}/monitoring/`} target="_blank" rel="noopener noreferrer">
                {intl.formatMessage(messages.linkMonitoring)}
              </a>
            </li>
            <li>
              <a href={`${DOCS_BASE_URL}/service-tiers/`} target="_blank" rel="noopener noreferrer">
                {intl.formatMessage(messages.linkServiceTiers)}
              </a>
            </li>
          </ul>
        </div>
      }
    >
      <div>
        <p>{intl.formatMessage(messages.intro)}</p>
        <h3>{intl.formatMessage(messages.featuresHeading)}</h3>
        <ul>
          <li>{intl.formatMessage(messages.featureThroughput)}</li>
          <li>{intl.formatMessage(messages.featureQuotas)}</li>
          <li>{intl.formatMessage(messages.featureAlerts)}</li>
          <li>{intl.formatMessage(messages.featurePlan)}</li>
          <li>{intl.formatMessage(messages.featureTiers)}</li>
        </ul>
      </div>
    </HelpPanel>
  );
};

export default ToolsPanel;
