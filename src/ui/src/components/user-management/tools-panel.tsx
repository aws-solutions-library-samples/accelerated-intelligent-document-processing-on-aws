// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React from 'react';
import { HelpPanel, Icon } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, type NoMessageValues } from 'react-intl';

const DOCS_BASE_URL = 'https://aws-solutions-library-samples.github.io/accelerated-intelligent-document-processing-on-aws';

const messages = defineMessages<{
  title: NoMessageValues;
  learnMore: NoMessageValues;
  docsRbac: NoMessageValues;
  docsMultiTenancy: NoMessageValues;
  intro: NoMessageValues;
  features: NoMessageValues;
  featureManage: NoMessageValues;
  featureAssign: NoMessageValues;
  featureEnable: NoMessageValues;
  featureControl: NoMessageValues;
  featureScope: NoMessageValues;
}>({
  title: {
    id: 'userManagement.helpPanel.title',
    defaultMessage: 'User Management',
    description: 'Heading of the help panel of the User Management page.',
  },
  learnMore: {
    id: 'userManagement.helpPanel.learnMore',
    defaultMessage: 'Learn more',
    description: 'Heading of the documentation links at the bottom of the User Management help panel.',
  },
  docsRbac: {
    id: 'userManagement.helpPanel.docsRbac',
    defaultMessage: 'Role-Based Access Control (RBAC)',
    description:
      'Documentation link in the User Management help panel: the page about role-based access control. "RBAC" is its abbreviation.',
  },
  docsMultiTenancy: {
    id: 'userManagement.helpPanel.docsMultiTenancy',
    defaultMessage: 'Multi-tenancy: who grants a tenant',
    description:
      'Documentation link in the User Management help panel: the section of the multi-tenancy page that explains who grants a user their tenant.',
  },
  intro: {
    id: 'userManagement.helpPanel.intro',
    defaultMessage: 'Manage user access and permissions with role-based access control (RBAC).',
    description: 'First sentence of the User Management help panel.',
  },
  features: {
    id: 'userManagement.helpPanel.features',
    defaultMessage: 'Features',
    description: 'Heading above the list of features in the User Management help panel.',
  },
  featureManage: {
    id: 'userManagement.helpPanel.featureManage',
    defaultMessage: 'View and manage registered users and their roles',
    description: 'Item of the features list in the User Management help panel.',
  },
  featureAssign: {
    id: 'userManagement.helpPanel.featureAssign',
    defaultMessage: 'Assign roles such as Admin, Reviewer, or Viewer to control access levels',
    description: 'Item of the features list in the User Management help panel. Admin, Reviewer and Viewer are role names.',
  },
  featureEnable: {
    id: 'userManagement.helpPanel.featureEnable',
    defaultMessage: 'Enable or disable user accounts',
    description: 'Item of the features list in the User Management help panel.',
  },
  featureControl: {
    id: 'userManagement.helpPanel.featureControl',
    defaultMessage: 'Role assignments control access to features like configuration editing, document review, and user management',
    description: 'Item of the features list in the User Management help panel.',
  },
  featureScope: {
    id: 'userManagement.helpPanel.featureScope',
    defaultMessage: "Set each user's configuration-profile scope, which confines them to one tenant's documents once tenants are declared",
    description:
      "Item of the features list in the User Management help panel: a user's configuration profile scope limits them to the documents of one tenant, once the deployment declares tenants.",
  },
});

const ToolsPanel = (): React.JSX.Element => (
  <HelpPanel
    header={
      <h2>
        <FormattedMessage {...messages.title} />
      </h2>
    }
    footer={
      <div>
        <h3>
          <FormattedMessage {...messages.learnMore} /> <Icon name="external" />
        </h3>
        <ul>
          <li>
            <a href={`${DOCS_BASE_URL}/rbac/`} target="_blank" rel="noopener noreferrer">
              <FormattedMessage {...messages.docsRbac} />
            </a>
          </li>
          <li>
            <a href={`${DOCS_BASE_URL}/multi-tenancy/#who-grants-a-tenant`} target="_blank" rel="noopener noreferrer">
              <FormattedMessage {...messages.docsMultiTenancy} />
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
        <FormattedMessage {...messages.features} />
      </h3>
      <ul>
        <li>
          <FormattedMessage {...messages.featureManage} />
        </li>
        <li>
          <FormattedMessage {...messages.featureAssign} />
        </li>
        <li>
          <FormattedMessage {...messages.featureEnable} />
        </li>
        <li>
          <FormattedMessage {...messages.featureControl} />
        </li>
        <li>
          <FormattedMessage {...messages.featureScope} />
        </li>
      </ul>
    </div>
  </HelpPanel>
);

export default ToolsPanel;
