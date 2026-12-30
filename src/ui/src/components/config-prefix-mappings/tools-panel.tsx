// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
import React from 'react';
import { HelpPanel, Icon } from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type MessageDescriptor, type MessageTag, type NoMessageValues } from 'react-intl';

type Tags = { readonly code: MessageTag; readonly strong: MessageTag };
type CodeTag = { readonly code: MessageTag };

/** Renders a `<code>...</code>` element value: a setting name, a value or a command named inside a sentence. */
const code = (chunks: React.ReactNode[]): React.JSX.Element => <code>{chunks}</code>;
/** Renders a `<strong>...</strong>` element value: a label or a value named inside a sentence. */
const strong = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;

const messages = defineMessages<{
  title: NoMessageValues;
  learnMore: NoMessageValues;
  linkPrefixMappings: NoMessageValues;
  linkMultiTenancy: NoMessageValues;
  linkStrictIsolation: NoMessageValues;
  linkWhoGrants: NoMessageValues;
  linkRbac: NoMessageValues;
  mappingsHeading: NoMessageValues;
  mappingsIntro: NoMessageValues;
  mappingsMostSpecific: NoMessageValues;
  mappingsExactKey: NoMessageValues;
  mappingsCaseSensitive: NoMessageValues;
  mappingsAdminOnly: NoMessageValues;
  tenantsHeading: NoMessageValues;
  tenantsIntro: CodeTag;
  tenantsGrantedBy: Tags;
  isolationHeading: NoMessageValues;
  isolationBody: Tags;
  checkHeading: NoMessageValues;
  checkBody: CodeTag;
}>({
  title: {
    id: 'configPrefixMappings.toolsPanel.title',
    defaultMessage: 'Prefix Mappings and Tenants',
    description: 'Title of the info panel (help panel) of the Prefix Mappings page.',
  },
  learnMore: {
    id: 'configPrefixMappings.toolsPanel.learnMore',
    defaultMessage: 'Learn more',
    description: 'Heading of the footer of the Prefix Mappings info panel, above a list of links into the product documentation. Short.',
  },
  linkPrefixMappings: {
    id: 'configPrefixMappings.toolsPanel.linkPrefixMappings',
    defaultMessage: 'Prefix Mappings',
    description: 'Label of a "Learn more" link, in the Prefix Mappings info panel, to the documentation page on prefix mappings.',
  },
  linkMultiTenancy: {
    id: 'configPrefixMappings.toolsPanel.linkMultiTenancy',
    defaultMessage: 'Multi-tenancy',
    description: 'Label of a "Learn more" link, in the Prefix Mappings info panel, to the documentation page on multi-tenancy.',
  },
  linkStrictIsolation: {
    id: 'configPrefixMappings.toolsPanel.linkStrictIsolation',
    defaultMessage: 'Strict tenant isolation',
    description:
      'Label of a "Learn more" link, in the Prefix Mappings info panel, to the documentation section on strict tenant isolation.',
  },
  linkWhoGrants: {
    id: 'configPrefixMappings.toolsPanel.linkWhoGrants',
    defaultMessage: 'Who grants a tenant',
    description:
      'Label of a "Learn more" link, in the Prefix Mappings info panel, to the documentation section on who grants a tenant to a user.',
  },
  linkRbac: {
    id: 'configPrefixMappings.toolsPanel.linkRbac',
    defaultMessage: 'Role-Based Access Control (RBAC)',
    description: 'Label of a "Learn more" link, in the Prefix Mappings info panel, to the documentation page on role-based access control.',
  },
  mappingsHeading: {
    id: 'configPrefixMappings.toolsPanel.mappingsHeading',
    defaultMessage: 'Prefix mappings',
    description: 'Heading of the first section of the Prefix Mappings info panel.',
  },
  mappingsIntro: {
    id: 'configPrefixMappings.toolsPanel.mappingsIntro',
    defaultMessage:
      'A prefix mapping assigns a Configuration Profile to every document that lands under an Input-bucket prefix, so the folder a document arrives in decides how it is processed, whoever wrote it there.',
    description: 'Paragraph in the Prefix Mappings info panel that explains what a prefix mapping does.',
  },
  mappingsMostSpecific: {
    id: 'configPrefixMappings.toolsPanel.mappingsMostSpecific',
    defaultMessage: 'The most specific match wins: a sub-folder mapping beats the parent it sits under.',
    description: 'Bullet in the Prefix Mappings info panel about which mapping applies when several match.',
  },
  mappingsExactKey: {
    id: 'configPrefixMappings.toolsPanel.mappingsExactKey',
    defaultMessage: 'An exact object key outranks any prefix.',
    description: 'Bullet in the Prefix Mappings info panel: a mapping for one exact object key beats any folder mapping.',
  },
  mappingsCaseSensitive: {
    id: 'configPrefixMappings.toolsPanel.mappingsCaseSensitive',
    defaultMessage: 'Matching is case-sensitive, a disabled mapping never matches, and the bucket root cannot be mapped.',
    description: 'Bullet in the Prefix Mappings info panel listing three matching rules.',
  },
  mappingsAdminOnly: {
    id: 'configPrefixMappings.toolsPanel.mappingsAdminOnly',
    defaultMessage:
      "This page is Admin-only because a document's profile decides which scoped users can see it: whoever writes a mapping decides who sees the documents under that prefix.",
    description:
      'Paragraph in the Prefix Mappings info panel explaining why only administrators may open the page. Admin is the role name.',
  },
  tenantsHeading: {
    id: 'configPrefixMappings.toolsPanel.tenantsHeading',
    defaultMessage: 'Tenants',
    description: 'Heading of the second section of the Prefix Mappings info panel, about tenant declarations.',
  },
  tenantsIntro: {
    id: 'configPrefixMappings.toolsPanel.tenantsIntro',
    defaultMessage:
      "A tenant declaration names the prefixes a tenant owns and a profile name pattern, for example <code>clients/acme/</code> and <code>acme-*</code>. Declarations may not overlap. Once tenants are declared, a mapping that sends one tenant's prefix to another tenant's profile is refused, and so is a user scope that spans two tenants.",
    description:
      'Paragraph in the Prefix Mappings info panel about tenant declarations. The two <code> parts are example values: keep them as they are.',
  },
  tenantsGrantedBy: {
    id: 'configPrefixMappings.toolsPanel.tenantsGrantedBy',
    defaultMessage:
      "<strong>Granted by</strong> lists the claim or entitlement values (for example an Entra app role) that grant the tenant when the stack's <code>TenantGrantSource</code> is <code>IdpClaim</code> or <code>Api</code>. Under <code>Manual</code> an Admin sets each user's scope in User Management instead.",
    description:
      'Paragraph in the Prefix Mappings info panel. Granted by is the name of a column in the Tenants table (translate it as that column is). Keep the <code> parts as they are: TenantGrantSource is a stack parameter, IdpClaim, Api and Manual are its values. User Management is a page name.',
  },
  isolationHeading: {
    id: 'configPrefixMappings.toolsPanel.isolationHeading',
    defaultMessage: 'Isolation mode',
    description: 'Heading of the third section of the Prefix Mappings info panel, about tenant isolation mode.',
  },
  isolationBody: {
    id: 'configPrefixMappings.toolsPanel.isolationBody',
    defaultMessage:
      'With <code>TenantIsolationMode</code> <strong>Off</strong>, declarations prevent misconfiguration but a non-admin user with no scope still sees every document. <strong>Strict</strong> makes isolation fail closed: an unscoped user sees nothing, ingest refuses a document whose key and profile belong to different tenants, and features that read across tenants are limited to Admins.',
    description:
      'Paragraph in the Prefix Mappings info panel. TenantIsolationMode is a stack parameter name: keep it as it is. Off and Strict are its two values, shown as the same words in the Isolation badge of the Tenants section.',
  },
  checkHeading: {
    id: 'configPrefixMappings.toolsPanel.checkHeading',
    defaultMessage: 'Check a deployment',
    description: 'Heading of the last section of the Prefix Mappings info panel, about command-line checks.',
  },
  checkBody: {
    id: 'configPrefixMappings.toolsPanel.checkBody',
    defaultMessage:
      '<code>idp-cli tenancy audit</code> reports boundary-crossing mappings, unscoped or multi-tenant users and mismatched documents. <code>idp-cli tenancy verify</code> runs a live cross-tenant test and cleans up after itself.',
    description: 'Paragraph in the Prefix Mappings info panel. The two <code> parts are command-line commands: keep them as they are.',
  },
});

const DOCS_BASE_URL = 'https://aws-solutions-library-samples.github.io/accelerated-intelligent-document-processing-on-aws';

// Each label is a message descriptor, formatted when the panel renders.
// `scripts/tests/test_ui_help_panel_doc_links.py` reads these `${DOCS_BASE_URL}/...` hrefs from this file.
export const PREFIX_MAPPINGS_HELP_LINKS: { href: string; label: MessageDescriptor }[] = [
  {
    href: `${DOCS_BASE_URL}/configuration-profiles/#prefix-mappings-assigning-a-profile-by-where-a-document-lands`,
    label: messages.linkPrefixMappings,
  },
  { href: `${DOCS_BASE_URL}/multi-tenancy/`, label: messages.linkMultiTenancy },
  { href: `${DOCS_BASE_URL}/multi-tenancy/#strict-mode`, label: messages.linkStrictIsolation },
  { href: `${DOCS_BASE_URL}/multi-tenancy/#who-grants-a-tenant`, label: messages.linkWhoGrants },
  { href: `${DOCS_BASE_URL}/rbac/`, label: messages.linkRbac },
];

const ToolsPanel = (): React.JSX.Element => {
  const intl = useIntl();
  return (
    <HelpPanel
      header={<h2>{intl.formatMessage(messages.title)}</h2>}
      footer={
        <div>
          <h3>
            <FormattedMessage {...messages.learnMore} /> <Icon name="external" />
          </h3>
          <ul>
            {PREFIX_MAPPINGS_HELP_LINKS.map(({ href, label }) => (
              <li key={href}>
                <a href={href} target="_blank" rel="noopener noreferrer">
                  {intl.formatMessage(label)}
                </a>
              </li>
            ))}
          </ul>
        </div>
      }
    >
      <div>
        <h3>
          <FormattedMessage {...messages.mappingsHeading} />
        </h3>
        <p>
          <FormattedMessage {...messages.mappingsIntro} />
        </p>
        <ul>
          <li>
            <FormattedMessage {...messages.mappingsMostSpecific} />
          </li>
          <li>
            <FormattedMessage {...messages.mappingsExactKey} />
          </li>
          <li>
            <FormattedMessage {...messages.mappingsCaseSensitive} />
          </li>
        </ul>
        <p>
          <FormattedMessage {...messages.mappingsAdminOnly} />
        </p>

        <h3>
          <FormattedMessage {...messages.tenantsHeading} />
        </h3>
        <p>
          <FormattedMessage {...messages.tenantsIntro} values={{ code }} />
        </p>
        <p>
          <FormattedMessage {...messages.tenantsGrantedBy} values={{ code, strong }} />
        </p>

        <h3>
          <FormattedMessage {...messages.isolationHeading} />
        </h3>
        <p>
          <FormattedMessage {...messages.isolationBody} values={{ code, strong }} />
        </p>

        <h3>
          <FormattedMessage {...messages.checkHeading} />
        </h3>
        <p>
          <FormattedMessage {...messages.checkBody} values={{ code }} />
        </p>
      </div>
    </HelpPanel>
  );
};

export default ToolsPanel;
