// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import {
  defineMessages,
  FormattedMessage,
  useIntl,
  type IntlShape,
  type MessageDescriptor,
  type MessageTag,
  type NoMessageValues,
} from 'react-intl';
import {
  Alert,
  Badge,
  Box,
  Button,
  Container,
  ExpandableSection,
  Form,
  FormField,
  Header,
  Input,
  Modal,
  RadioGroup,
  Select,
  SelectProps,
  SpaceBetween,
  StatusIndicator,
  Table,
  Textarea,
  Toggle,
} from '@cloudscape-design/components';

import useUserRole from '../../hooks/use-user-role';
import useConfigurationVersions from '../../hooks/use-configuration-versions';
import useConfigPrefixMappings, {
  ConfigAssignmentPreview,
  ConfigPrefixMapping,
  MetadataPrecedence,
} from '../../hooks/use-config-prefix-mappings';
import ConfigRevisionSelector from '../common/ConfigRevisionSelector';
import TenantsSection from './TenantsSection';
import AttributeMappingsSection from './AttributeMappingsSection';
import MappingHistory, { MappingHistoryLink } from './MappingHistory';
import { prefixError, storedPrefix, type MatchMode } from '../../utils/config-prefix-key';
import { useFormatters } from '../../i18n/format';

/**
 * Admin page for config prefix mappings: an S3 prefix in the Input bucket to a
 * Configuration Profile.
 *
 * Two deliberate choices in how this presents:
 *
 * - **The table is not re-sorted.** The server returns mappings
 *   most-specific-first, which is the order resolution evaluates them in, so the
 *   page reads as the decision procedure. A longest-prefix rule shown in any
 *   other order cannot be read correctly.
 * - **The match mode is asked, not inferred.** A stored prefix ending in `/` is a
 *   folder and one without is an exact object key, so the two modes are one
 *   character apart with a total difference in effect: an exact-key entry governs
 *   nothing beneath it, and uploads land at `<prefix>/<filename>`. Leaving that to
 *   punctuation the admin types means a folder name saved without its slash
 *   matches no document, reports nothing, and makes the conflict mode look broken
 *   when it was never reached. So the form carries an explicit mode control and
 *   `storedPrefix` derives the stored value from it, shown before saving. Both
 *   modes stay expressible, which is the reason the slash follows a deliberate
 *   choice rather than simply always being appended.
 */

/**
 * Mirrors `_MAX_DESCRIPTION_LEN` in
 * `lib/idp_common_pkg/idp_common/config/prefix_mappings.py`. Shown as a constraint
 * rather than enforced here: the server refuses an over-length description with a
 * message naming the limit, and a client-side `maxLength` counts characters while
 * the server counts bytes, so enforcing it here would disagree on multibyte text.
 */
const DESCRIPTION_LIMIT_BYTES = 500;

/** The two match kinds the server derives, and the stored conflict modes, named once. */
const KIND_PREFIX = 'prefix';
const KIND_EXACT = 'exact';
const PRECEDENCE_REJECT: MetadataPrecedence = 'reject';

type Tags = { readonly strong: MessageTag; readonly code: MessageTag };
type Strong = { readonly strong: MessageTag };

const messages = defineMessages<{
  loading: NoMessageValues;
  sessionHeader: NoMessageValues;
  sessionRetry: NoMessageValues;
  sessionBody: NoMessageValues;
  accessDenied: NoMessageValues;
  title: NoMessageValues;
  pageDescription: NoMessageValues;
  refreshAria: NoMessageValues;
  create: NoMessageValues;
  howHeader: NoMessageValues;
  howBody: Tags;
  mappingsTitle: NoMessageValues;
  mappingsDescription: NoMessageValues;
  tableLoading: NoMessageValues;
  emptyTitle: NoMessageValues;
  emptyBody: NoMessageValues;
  colPrefix: NoMessageValues;
  colProfile: NoMessageValues;
  colPrecedence: NoMessageValues;
  colDescription: NoMessageValues;
  colUpdated: NoMessageValues;
  colActions: NoMessageValues;
  kindPrefix: NoMessageValues;
  kindExact: NoMessageValues;
  disabledBadge: NoMessageValues;
  shadowed: { readonly prefixes: MessageTag };
  revisionPinned: { readonly revision: string };
  revisionPublished: NoMessageValues;
  precedenceBadgeMapping: NoMessageValues;
  precedenceBadgeMetadata: NoMessageValues;
  precedenceBadgeReject: NoMessageValues;
  edit: NoMessageValues;
  delete: NoMessageValues;
  testTitle: NoMessageValues;
  testIntro: { readonly code: MessageTag };
  objectKey: NoMessageValues;
  testKeyPlaceholder: NoMessageValues;
  resolve: NoMessageValues;
  testFailed: NoMessageValues;
  testProfile: { readonly profile: string; readonly source: string; readonly strong: MessageTag };
  testProfileRevision: { readonly profile: string; readonly revision: string; readonly source: string; readonly strong: MessageTag };
  formCreateTitle: NoMessageValues;
  formEditTitle: { readonly prefix: string };
  cancel: NoMessageValues;
  save: NoMessageValues;
  modeLabel: NoMessageValues;
  modeDescription: NoMessageValues;
  modeFolder: NoMessageValues;
  modeFolderDescription: NoMessageValues;
  modeExact: NoMessageValues;
  modeExactDescription: NoMessageValues;
  folderPath: NoMessageValues;
  folderDescription: NoMessageValues;
  exactDescription: NoMessageValues;
  folderPlaceholder: NoMessageValues;
  exactPlaceholder: NoMessageValues;
  savedAsFolder: { readonly stored: string; readonly strong: MessageTag };
  savedAsExact: { readonly stored: string; readonly strong: MessageTag };
  alreadyExists: { readonly stored: string };
  profileLabel: NoMessageValues;
  profileDescription: NoMessageValues;
  profilesLoading: NoMessageValues;
  profilesEmpty: NoMessageValues;
  profilePlaceholder: NoMessageValues;
  revisionLabel: NoMessageValues;
  revisionDescription: NoMessageValues;
  conflictLabel: NoMessageValues;
  conflictDescription: NoMessageValues;
  precedenceMappingLabel: NoMessageValues;
  precedenceMappingDescription: NoMessageValues;
  precedenceMetadataLabel: NoMessageValues;
  precedenceMetadataDescription: NoMessageValues;
  precedenceRejectLabel: NoMessageValues;
  precedenceRejectDescription: NoMessageValues;
  rejectWarning: Strong;
  enabledLabel: NoMessageValues;
  enabledDescription: NoMessageValues;
  toggleActive: NoMessageValues;
  toggleDisabled: NoMessageValues;
  descriptionLabel: NoMessageValues;
  descriptionHint: NoMessageValues;
  descriptionLimit: { readonly limit: string };
  deleteTitle: NoMessageValues;
  deleteBody: { readonly prefix: string; readonly profile: string; readonly code: MessageTag; readonly strong: MessageTag };
  deleteNote: NoMessageValues;
}>({
  loading: {
    id: 'configPrefixMappings.layout.loading',
    defaultMessage: 'Loading configuration prefix mappings...',
    description: 'Shown with a spinner while the Prefix Mappings page checks the signed-in user’s role.',
  },
  sessionHeader: {
    id: 'configPrefixMappings.layout.sessionHeader',
    defaultMessage: 'Could not read your session',
    description: 'Header of the error box on the Prefix Mappings page when the user’s group membership could not be read.',
  },
  sessionRetry: {
    id: 'configPrefixMappings.layout.sessionRetry',
    defaultMessage: 'Retry',
    description: 'Button in the session error box that tries to read the user’s session again. Short.',
  },
  sessionBody: {
    id: 'configPrefixMappings.layout.sessionBody',
    defaultMessage:
      'Your group membership could not be read, so this page cannot tell whether you may manage configuration prefix mappings. This is usually transient.',
    description: 'Body of the session error box on the Prefix Mappings page.',
  },
  accessDenied: {
    id: 'configPrefixMappings.layout.accessDenied',
    defaultMessage:
      'Access Denied: You must be an administrator to manage configuration prefix mappings. A mapping decides which Configuration Profile documents are processed under, and therefore which users can see them.',
    description: 'Error shown on the Prefix Mappings page to a user who is not an administrator.',
  },
  title: {
    id: 'configPrefixMappings.layout.title',
    defaultMessage: 'Configuration Prefix Mappings',
    description: 'Main heading of the Prefix Mappings page.',
  },
  pageDescription: {
    id: 'configPrefixMappings.layout.description',
    defaultMessage:
      'Assign a Configuration Profile to everything uploaded under an S3 prefix, so the destination decides the configuration instead of each uploader having to specify one.',
    description: 'Explanation under the main heading of the Prefix Mappings page.',
  },
  refreshAria: {
    id: 'configPrefixMappings.layout.refreshAria',
    defaultMessage: 'Refresh mappings',
    description: 'Screen-reader name of the icon-only button that reloads the mapping list.',
  },
  create: {
    id: 'configPrefixMappings.layout.create',
    defaultMessage: 'Create mapping',
    description: 'Button that opens the dialog that creates a prefix mapping, in the page header and in the empty table. Short.',
  },
  howHeader: {
    id: 'configPrefixMappings.layout.how.header',
    defaultMessage: 'How a mapping is chosen',
    description: 'Header of the information box at the top of the Prefix Mappings page that explains which mapping applies.',
  },
  howBody: {
    id: 'configPrefixMappings.layout.how.body',
    defaultMessage:
      'The <strong>longest matching prefix wins</strong>, and an exact-key mapping outranks every prefix mapping. Matching is <strong>case-sensitive</strong>, because S3 keys are — <code>Invoices/</code> and <code>invoices/</code> are different folders. Mappings do not apply to documents this deployment submits itself (Test Studio runs, PII-redacted copies), which pin their own configuration.',
    description:
      'Body of the “How a mapping is chosen” information box. The two <code> parts are example folder names: keep them as they are. Test Studio is a product feature name.',
  },
  mappingsTitle: {
    id: 'configPrefixMappings.layout.mappings.title',
    defaultMessage: 'Mappings',
    description: 'Header of the table of prefix mappings. A count in parentheses follows it.',
  },
  mappingsDescription: {
    id: 'configPrefixMappings.layout.mappings.description',
    defaultMessage: 'Ordered the way resolution evaluates them: most specific first.',
    description: 'Explanation under the Mappings table header.',
  },
  tableLoading: {
    id: 'configPrefixMappings.layout.mappings.loading',
    defaultMessage: 'Loading mappings...',
    description: 'Shown in the mappings table while the list loads.',
  },
  emptyTitle: {
    id: 'configPrefixMappings.layout.mappings.emptyTitle',
    defaultMessage: 'No prefix mappings',
    description: 'Bold title shown in the mappings table when no mapping exists.',
  },
  emptyBody: {
    id: 'configPrefixMappings.layout.mappings.emptyBody',
    defaultMessage: 'Uploads are processed under the profile the uploader chooses, or under the active profile.',
    description: 'Explanation in the empty mappings table.',
  },
  colPrefix: {
    id: 'configPrefixMappings.layout.col.prefix',
    defaultMessage: 'S3 prefix',
    description: 'Column header of the mappings table: the S3 key prefix, or the exact key, that the mapping covers. Short.',
  },
  colProfile: {
    id: 'configPrefixMappings.layout.col.profile',
    defaultMessage: 'Configuration Profile',
    description: 'Column header of the mappings table: the Configuration Profile the mapping assigns. Short.',
  },
  colPrecedence: {
    id: 'configPrefixMappings.layout.col.precedence',
    defaultMessage: 'On conflict',
    description: 'Column header of the mappings table: what happens when an upload names a different profile than the mapping. Short.',
  },
  colDescription: {
    id: 'configPrefixMappings.layout.col.description',
    defaultMessage: 'Description',
    description: 'Column header of the mappings table: the free-text description of the mapping. Short.',
  },
  colUpdated: {
    id: 'configPrefixMappings.layout.col.updated',
    defaultMessage: 'Last changed',
    description: 'Column header of the mappings table: when, and by whom, the mapping was last changed. Short.',
  },
  colActions: {
    id: 'configPrefixMappings.layout.col.actions',
    defaultMessage: 'Actions',
    description: 'Column header of the mappings table: the Edit, Delete and history links of each row. Short.',
  },
  kindPrefix: {
    id: 'configPrefixMappings.layout.kind.prefix',
    defaultMessage: 'prefix',
    description:
      'Badge in the mappings table for a mapping that matches a folder and everything under it. English shows the stored value; a translation may spell it out. Short.',
  },
  kindExact: {
    id: 'configPrefixMappings.layout.kind.exact',
    defaultMessage: 'exact',
    description:
      'Badge in the mappings table for a mapping that matches one exact object key. English shows the stored value; a translation may spell it out. Short.',
  },
  disabledBadge: {
    id: 'configPrefixMappings.layout.disabledBadge',
    defaultMessage: 'disabled',
    description: 'Badge in the mappings table for a mapping that is turned off and never matches. Short.',
  },
  shadowed: {
    id: 'configPrefixMappings.layout.shadowed',
    defaultMessage: 'Does not apply under <prefixes></prefixes> — a longer match wins there.',
    description:
      'Warning under a mapping in the mappings table. The empty <prefixes></prefixes> tag is replaced by the list of longer prefixes, each shown as code, such as acme/invoices/: keep the tag as it is, empty.',
  },
  revisionPinned: {
    id: 'configPrefixMappings.layout.revisionPinned',
    defaultMessage: 'r{revision} (pinned)',
    description:
      'In the mappings table: the mapping is pinned to one configuration revision. {revision} is its number, such as 7, after “r” for revision.',
  },
  revisionPublished: {
    id: 'configPrefixMappings.layout.revisionPublished',
    defaultMessage: 'Published revision (follows promotions)',
    description:
      'In the mappings table: the mapping uses whichever revision of the profile is currently published, so it follows promotions.',
  },
  precedenceBadgeMapping: {
    id: 'configPrefixMappings.layout.precedenceBadge.mapping',
    defaultMessage: 'Mapping wins',
    description: 'Badge in the On conflict column: the mapping’s profile wins over a profile named by the upload. Short.',
  },
  precedenceBadgeMetadata: {
    id: 'configPrefixMappings.layout.precedenceBadge.metadata',
    defaultMessage: 'Upload wins',
    description: 'Badge in the On conflict column: a profile named by the upload wins over the mapping’s profile. Short.',
  },
  precedenceBadgeReject: {
    id: 'configPrefixMappings.layout.precedenceBadge.reject',
    defaultMessage: 'Refuse conflict',
    description: 'Badge in the On conflict column: a document naming a different profile is refused. Short.',
  },
  edit: {
    id: 'configPrefixMappings.layout.edit',
    defaultMessage: 'Edit',
    description: 'Link in a mapping row that opens the edit dialog. Short.',
  },
  delete: {
    id: 'configPrefixMappings.layout.delete',
    defaultMessage: 'Delete',
    description: 'Link in a mapping row that opens the delete confirmation, and the confirm button of that dialog. Short.',
  },
  testTitle: {
    id: 'configPrefixMappings.layout.test.title',
    defaultMessage: 'Test a key',
    description: 'Header of the collapsible section where an administrator checks which mapping an object key would resolve to.',
  },
  testIntro: {
    id: 'configPrefixMappings.layout.test.intro',
    defaultMessage:
      'Check what an object would be processed under before anything is uploaded. Useful for prefixes a client generates, which often do not look the way you expect — a batch uploaded by the SDK lands under <code>my-batch-20260101-120000/</code>, not <code>my-batch/</code>.',
    description: 'Explanation at the top of the Test a key section. The two <code> parts are example folder names: keep them as they are.',
  },
  objectKey: {
    id: 'configPrefixMappings.layout.objectKey',
    defaultMessage: 'Object key',
    description:
      'Label of the field where the administrator types an S3 object key to test, and of the exact-key field of the mapping form.',
  },
  testKeyPlaceholder: {
    id: 'configPrefixMappings.layout.test.keyPlaceholder',
    defaultMessage: 'acme/invoices/january.pdf',
    description:
      'Example shown in the empty Object key field of the Test a key section: an S3 object key (lowercase, slashes, no spaces). Keep it as it is, or give an example of the same shape.',
  },
  resolve: {
    id: 'configPrefixMappings.layout.test.resolve',
    defaultMessage: 'Resolve',
    description: 'Button that looks up which mapping and profile an object key would resolve to. Short.',
  },
  testFailed: {
    id: 'configPrefixMappings.layout.test.failed',
    defaultMessage: 'Could not resolve that key — the request failed. Check that you are still signed in, then try again.',
    description: 'Error shown in the Test a key section when the lookup request failed.',
  },
  testProfile: {
    id: 'configPrefixMappings.layout.test.profile',
    defaultMessage: 'Profile <strong>{profile}</strong> ({source})',
    description:
      'Result line in the Test a key section. {profile} is a Configuration Profile name. {source} is a code saying where the profile came from, such as mapping: keep it as it is.',
  },
  testProfileRevision: {
    id: 'configPrefixMappings.layout.test.profileRevision',
    defaultMessage: 'Profile <strong>{profile}</strong> r{revision} ({source})',
    description:
      'Result line in the Test a key section when a revision is pinned. {profile} is a Configuration Profile name, {revision} a revision number such as 7 after “r” for revision, and {source} a code saying where the profile came from: keep it as it is.',
  },
  formCreateTitle: {
    id: 'configPrefixMappings.layout.form.createTitle',
    defaultMessage: 'Create prefix mapping',
    description: 'Title of the dialog that creates a prefix mapping.',
  },
  formEditTitle: {
    id: 'configPrefixMappings.layout.form.editTitle',
    defaultMessage: 'Edit mapping for {prefix}',
    description: 'Title of the dialog that edits a prefix mapping. {prefix} is the mapping’s S3 prefix, such as acme/invoices/.',
  },
  cancel: {
    id: 'configPrefixMappings.layout.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the mapping form or the delete confirmation without saving. Short.',
  },
  save: {
    id: 'configPrefixMappings.layout.save',
    defaultMessage: 'Save',
    description: 'Button that saves the mapping form. Short.',
  },
  modeLabel: {
    id: 'configPrefixMappings.layout.mode.label',
    defaultMessage: 'What this mapping matches',
    description: 'Label of the choice, in the mapping form, between a folder and one exact object key.',
  },
  modeDescription: {
    id: 'configPrefixMappings.layout.mode.description',
    defaultMessage:
      'Documents arrive under a folder, so that is almost always the right choice. Exact object key exists for pinning one specific object.',
    description: 'Help text under the match mode choice of the mapping form.',
  },
  modeFolder: {
    id: 'configPrefixMappings.layout.mode.folder',
    defaultMessage: 'A folder, and everything under it',
    description: 'Option of the match mode choice: the mapping covers a folder and its sub-folders.',
  },
  modeFolderDescription: {
    id: 'configPrefixMappings.layout.mode.folderDescription',
    defaultMessage: 'Every document uploaded to this folder or any sub-folder.',
    description: 'Description under the folder option of the match mode choice.',
  },
  modeExact: {
    id: 'configPrefixMappings.layout.mode.exact',
    defaultMessage: 'One exact object key',
    description: 'Option of the match mode choice: the mapping covers one object only.',
  },
  modeExactDescription: {
    id: 'configPrefixMappings.layout.mode.exactDescription',
    defaultMessage: 'Only the single object whose key matches exactly. Does not match documents inside a folder of the same name.',
    description: 'Description under the exact key option of the match mode choice.',
  },
  folderPath: {
    id: 'configPrefixMappings.layout.form.folderPath',
    defaultMessage: 'Folder path',
    description: 'Label of the prefix field of the mapping form when the mapping matches a folder.',
  },
  folderDescription: {
    id: 'configPrefixMappings.layout.form.folderDescription',
    defaultMessage:
      "Relative to the Input bucket root; the trailing '/' is added for you. The most specific mapping wins, so a mapping on a sub-folder overrides one on its parent — with bob/ and bob/a/, a document at bob/a/x.pdf is governed by bob/a/, and bob/c/x.pdf falls back to bob/. Nesting is not limited to one level, and siblings never affect each other.",
    description:
      'Help text under the Folder path field of the mapping form. Keep the quoted slash and the example paths (bob/, bob/a/, bob/a/x.pdf, bob/c/x.pdf) as they are.',
  },
  exactDescription: {
    id: 'configPrefixMappings.layout.form.exactDescription',
    defaultMessage:
      "Relative to the Input bucket root; a trailing '/' is removed for you. Matches this one object only — documents inside a folder of the same name are not covered.",
    description: 'Help text under the Object key field of the mapping form. Keep the quoted slash as it is.',
  },
  folderPlaceholder: {
    id: 'configPrefixMappings.layout.form.folderPlaceholder',
    defaultMessage: 'acme/invoices',
    description:
      'Example shown in the empty Folder path field of the mapping form: an S3 folder prefix (lowercase, slashes, no spaces). Keep it as it is, or give an example of the same shape.',
  },
  exactPlaceholder: {
    id: 'configPrefixMappings.layout.form.exactPlaceholder',
    defaultMessage: 'acme/invoices/2026-01-statement.pdf',
    description:
      'Example shown in the empty Object key field of the mapping form: an S3 object key (lowercase, slashes, no spaces). Keep it as it is, or give an example of the same shape.',
  },
  savedAsFolder: {
    id: 'configPrefixMappings.layout.savedAs.folder',
    defaultMessage: 'Saved as <strong>{stored}</strong> — every object whose key starts with that, including documents in sub-folders.',
    description:
      'Live note under the prefix field of the mapping form, for a folder mapping. {stored} is the prefix that will be saved, such as acme/invoices/.',
  },
  savedAsExact: {
    id: 'configPrefixMappings.layout.savedAs.exact',
    defaultMessage: 'Saved as <strong>{stored}</strong> — only the single object with exactly that key, and nothing beneath it.',
    description: 'Live note under the prefix field of the mapping form, for an exact key mapping. {stored} is the key that will be saved.',
  },
  alreadyExists: {
    id: 'configPrefixMappings.layout.alreadyExists',
    defaultMessage:
      "A mapping for ''{stored}'' already exists. Use Edit on that row to change it — saving here would replace its profile, pinned revision and conflict mode.",
    description:
      'Error under the prefix field of the mapping form when the prefix already has a mapping. {stored} is the prefix, shown between straight quotes, such as acme/invoices/. Edit is the name of the row link.',
  },
  profileLabel: {
    id: 'configPrefixMappings.layout.form.profile',
    defaultMessage: 'Configuration Profile',
    description: 'Label of the profile selector of the mapping form.',
  },
  profileDescription: {
    id: 'configPrefixMappings.layout.form.profileDescription',
    defaultMessage: 'Documents landing here are processed under this profile.',
    description: 'Help text under the profile selector of the mapping form.',
  },
  profilesLoading: {
    id: 'configPrefixMappings.layout.form.profilesLoading',
    defaultMessage: 'Loading configuration profiles...',
    description: 'Shown in the profile selector while the profile list loads.',
  },
  profilesEmpty: {
    id: 'configPrefixMappings.layout.form.profilesEmpty',
    defaultMessage: 'No configuration profiles',
    description: 'Shown in the profile selector when there is no profile to choose.',
  },
  profilePlaceholder: {
    id: 'configPrefixMappings.layout.form.profilePlaceholder',
    defaultMessage: 'Choose a profile',
    description: 'Placeholder of the profile selector of the mapping form. Short.',
  },
  revisionLabel: {
    id: 'configPrefixMappings.layout.form.revision',
    defaultMessage: 'Revision',
    description: 'Label of the revision selector of the mapping form. Short.',
  },
  revisionDescription: {
    id: 'configPrefixMappings.layout.form.revisionDescription',
    defaultMessage:
      'Leave as the published revision so the mapping follows promotions, the way the active profile does. Pinning a revision protects it from retention, and it will not change until you change the mapping.',
    description: 'Help text under the revision selector of the mapping form.',
  },
  conflictLabel: {
    id: 'configPrefixMappings.layout.form.conflict',
    defaultMessage: 'If the upload also specifies a profile',
    description: 'Label of the conflict mode choice of the mapping form.',
  },
  conflictDescription: {
    id: 'configPrefixMappings.layout.form.conflictDescription',
    defaultMessage:
      'Uploads can carry a profile in their S3 metadata — from the UI, the CLI or the SDK. This decides what happens when that disagrees with the mapping.',
    description: 'Help text under the conflict mode choice of the mapping form.',
  },
  precedenceMappingLabel: {
    id: 'configPrefixMappings.layout.precedence.mappingLabel',
    defaultMessage: 'Mapping wins (default)',
    description: 'Option of the conflict mode choice: the mapping decides.',
  },
  precedenceMappingDescription: {
    id: 'configPrefixMappings.layout.precedence.mappingDescription',
    defaultMessage:
      'The mapping decides. If the upload also names a profile, that choice is ignored and the override is recorded on the document.',
    description: 'Description under the Mapping wins option.',
  },
  precedenceMetadataLabel: {
    id: 'configPrefixMappings.layout.precedence.metadataLabel',
    defaultMessage: 'Upload metadata wins',
    description: 'Option of the conflict mode choice: a profile named by the upload takes precedence.',
  },
  precedenceMetadataDescription: {
    id: 'configPrefixMappings.layout.precedence.metadataDescription',
    defaultMessage: 'A profile named by the uploader takes precedence; the mapping applies only when none was named.',
    description: 'Description under the Upload metadata wins option.',
  },
  precedenceRejectLabel: {
    id: 'configPrefixMappings.layout.precedence.rejectLabel',
    defaultMessage: 'Refuse the conflict',
    description: 'Option of the conflict mode choice: a document that names a different profile is refused.',
  },
  precedenceRejectDescription: {
    id: 'configPrefixMappings.layout.precedence.rejectDescription',
    defaultMessage:
      'A document that names a different profile is refused at ingest rather than processed under a guess. For prefixes where running under the wrong configuration is worse than not running.',
    description: 'Description under the Refuse the conflict option.',
  },
  rejectWarning: {
    id: 'configPrefixMappings.layout.rejectWarning',
    defaultMessage:
      'Documents uploaded here that name a different profile will be <strong>refused</strong> and recorded as failed, with the reason shown on the document. An upload that names the same profile is not a conflict and still processes.',
    description: 'Warning box in the mapping form, shown when the Refuse the conflict option is selected.',
  },
  enabledLabel: {
    id: 'configPrefixMappings.layout.enabled.label',
    defaultMessage: 'Enabled',
    description: 'Label of the enabled switch of the mapping form. Short.',
  },
  enabledDescription: {
    id: 'configPrefixMappings.layout.enabled.description',
    defaultMessage: 'A disabled mapping never matches, but is kept so you can turn it back on without losing who created it.',
    description: 'Help text under the enabled switch of the mapping form.',
  },
  toggleActive: {
    id: 'configPrefixMappings.layout.enabled.active',
    defaultMessage: 'Active',
    description: 'Text beside the enabled switch of the mapping form when the mapping is on. Short.',
  },
  toggleDisabled: {
    id: 'configPrefixMappings.layout.enabled.disabled',
    defaultMessage: 'Disabled',
    description: 'Text beside the enabled switch of the mapping form when the mapping is off. Short.',
  },
  descriptionLabel: {
    id: 'configPrefixMappings.layout.form.descriptionLabel',
    defaultMessage: 'Description',
    description: 'Label of the description field of the mapping form. Short.',
  },
  descriptionHint: {
    id: 'configPrefixMappings.layout.form.descriptionHint',
    defaultMessage: 'Optional. Why this mapping exists.',
    description: 'Help text under the Description field of the mapping form.',
  },
  descriptionLimit: {
    id: 'configPrefixMappings.layout.form.descriptionLimit',
    defaultMessage: 'At most {limit} bytes — fewer characters if it uses accented or non-Latin text.',
    description: 'Constraint under the Description field of the mapping form. {limit} is the largest allowed size in bytes, such as 500.',
  },
  deleteTitle: {
    id: 'configPrefixMappings.layout.delete.title',
    defaultMessage: 'Delete prefix mapping',
    description: 'Title of the dialog that confirms deleting a prefix mapping.',
  },
  deleteBody: {
    id: 'configPrefixMappings.layout.delete.body',
    defaultMessage:
      'Documents uploaded to <code>{prefix}</code> will no longer be assigned <strong>{profile}</strong>. Future uploads there fall back to the profile the uploader chooses, or to the active profile.',
    description:
      'First paragraph of the delete confirmation. {prefix} is the mapping’s S3 prefix, such as acme/invoices/, and {profile} the Configuration Profile name.',
  },
  deleteNote: {
    id: 'configPrefixMappings.layout.delete.note',
    defaultMessage:
      'Documents already processed are unaffected. If this mapping pinned a revision, that revision stays protected from retention — deleting the mapping does not release it, because a test run may depend on the same one.',
    description: 'Second paragraph of the delete confirmation.',
  },
});

const strong = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;
const code = (chunks: React.ReactNode[]): React.JSX.Element => <code>{chunks}</code>;

/** The conflict choices of the form, in the order they are offered. Descriptors, formatted when rendered. */
const PRECEDENCE_OPTIONS: { value: MetadataPrecedence; label: MessageDescriptor; description: MessageDescriptor }[] = [
  { value: 'mapping', label: messages.precedenceMappingLabel, description: messages.precedenceMappingDescription },
  { value: 'metadata', label: messages.precedenceMetadataLabel, description: messages.precedenceMetadataDescription },
  { value: PRECEDENCE_REJECT, label: messages.precedenceRejectLabel, description: messages.precedenceRejectDescription },
];

/** The short label of a stored conflict mode, for the table badge. An unknown mode shows as stored. */
const PRECEDENCE_LABELS: Record<string, MessageDescriptor> = {
  mapping: messages.precedenceBadgeMapping,
  metadata: messages.precedenceBadgeMetadata,
  reject: messages.precedenceBadgeReject,
};

/** The label of a stored match kind. An unknown kind shows as stored. */
const KIND_LABELS: Record<string, MessageDescriptor> = {
  [KIND_PREFIX]: messages.kindPrefix,
  [KIND_EXACT]: messages.kindExact,
};

interface FormState {
  prefix: string;
  matchMode: MatchMode;
  configProfile: string;
  configRevision: number | null;
  metadataPrecedence: MetadataPrecedence;
  enabled: boolean;
  description: string;
}

const EMPTY_FORM: FormState = {
  prefix: '',
  // Folder by default: it is what an administrator almost always wants, and it is
  // the only one of the two that governs uploaded documents at all.
  matchMode: 'prefix',
  configProfile: '',
  configRevision: null,
  metadataPrecedence: 'mapping',
  enabled: true,
  description: '',
};

/**
 * What will be saved, and what it will govern. Shown live, because the stored
 * value is derived (see `storedPrefix`) and an administrator must not have to
 * infer it.
 */
const describePrefix = (prefix: string, mode: MatchMode): React.ReactNode => {
  const stored = storedPrefix(prefix, mode);
  if (!stored || prefixError(stored)) return null;
  return (
    <Box color="text-body-secondary">
      <FormattedMessage {...(mode === 'prefix' ? messages.savedAsFolder : messages.savedAsExact)} values={{ stored, strong }} />
    </Box>
  );
};

/**
 * Which longer prefixes shadow this one. Shadowing is the one thing a
 * longest-prefix rule makes genuinely hard to eyeball, and the consequence —
 * "I added `acme/` and nothing under `acme/invoices/` changed" — reads as a bug.
 */
const shadowedBy = (mapping: ConfigPrefixMapping, all: ConfigPrefixMapping[]): string[] =>
  all
    .filter(
      (other) =>
        other.prefix !== mapping.prefix &&
        // A DISABLED mapping never matches, so it shadows nothing. Warning about
        // one describes an interception that cannot happen, and the remedy it
        // implies -- reordering or narrowing a prefix -- would be work against a
        // rule that is not in force.
        other.enabled !== false &&
        mapping.prefix.endsWith('/') &&
        other.prefix.startsWith(mapping.prefix),
    )
    .map((other) => other.prefix);

/** A stored code shown through its label map; an unknown code shows as the server sent it. */
const labelOf = (intl: IntlShape, labels: Record<string, MessageDescriptor>, value: string): string => {
  const descriptor = labels[value];
  return descriptor ? intl.formatMessage(descriptor) : value;
};

const ConfigPrefixMappingsLayout = (): React.JSX.Element => {
  const intl = useIntl();
  const { isAdmin, loading: roleLoading, sessionError, retrySession } = useUserRole();
  // `fetchVersions` is deliberately NOT taken from this hook. It is a plain
  // arrow function rather than a `useCallback`, so it has a new identity on
  // every render; calling it from an effect that also depends on it set state,
  // produced a new identity, and re-fired the effect — an unbounded request loop
  // for as long as the page was open, with the table never leaving `loading`.
  // The hook already fetches once on mount, which is what this page needs.
  const { versions, loading: versionsLoading, error: versionsError } = useConfigurationVersions();
  const { mappings, loading, error, setError, loadMappings, saveMapping, removeMapping, previewAssignment } = useConfigPrefixMappings();
  const { formatDateTime, formatNumber } = useFormatters();

  const [showForm, setShowForm] = useState(false);
  const [editingPrefix, setEditingPrefix] = useState<string | null>(null);
  const [form, setForm] = useState<FormState>(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  /**
   * The save landed but its retention pin did not.
   *
   * Kept apart from `error` only to choose the Alert *type*: the mapping exists
   * and the row is in the table, so a red alert over a saved mapping says the
   * opposite of the message, which asks the admin to label the revision or
   * re-save -- a recoverable action, not a failure.
   */
  const [savedWithWarning, setSavedWithWarning] = useState(false);
  // The mapping the dialog names stays after the dialog closes, until the next open sets it: emptied, the
  // question reads a blank profile and prefix for the length of the close transition.
  const [deleting, setDeleting] = useState<ConfigPrefixMapping | null>(null);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleteInFlight, setDeleteInFlight] = useState(false);
  const [testKey, setTestKey] = useState('');
  const [testResult, setTestResult] = useState<ConfigAssignmentPreview | null>(null);
  // Whether the lookup failed, not its text: the sentence is made while rendering, in the current language.
  const [testFailed, setTestFailed] = useState(false);
  const [testing, setTesting] = useState(false);
  // The change log panel: closed until asked for, optionally narrowed to one mapping.
  const [historyOpen, setHistoryOpen] = useState(false);
  const [historyPrefix, setHistoryPrefix] = useState<string | null>(null);

  useEffect(() => {
    if (isAdmin && !roleLoading) loadMappings();
  }, [isAdmin, roleLoading, loadMappings]);

  const profileOptions: SelectProps.Option[] = useMemo(
    () => versions.map((v) => ({ value: v.versionName, label: v.versionName })),
    [versions],
  );

  const openCreate = useCallback(() => {
    setError(null);
    setSavedWithWarning(false);
    setForm(EMPTY_FORM);
    setEditingPrefix(null);
    setShowForm(true);
  }, [setError]);

  const openEdit = useCallback(
    (mapping: ConfigPrefixMapping) => {
      setError(null);
      setSavedWithWarning(false);
      setForm({
        // Derived from the stored value, so an existing mapping opens showing the
        // mode it actually has rather than the default.
        prefix: mapping.prefix.replace(/\/+$/, ''),
        matchMode: mapping.prefix.endsWith('/') ? 'prefix' : 'exact',
        configProfile: mapping.configProfile,
        configRevision: mapping.configRevision ?? null,
        metadataPrecedence: (mapping.metadataPrecedence as MetadataPrecedence) ?? 'mapping',
        enabled: mapping.enabled !== false,
        description: mapping.description ?? '',
      });
      setEditingPrefix(mapping.prefix);
      setShowForm(true);
    },
    [setError],
  );

  /**
   * Why the prefix in the form cannot be saved, or null if it can.
   *
   * Two reasons, and the second is the one that is not obvious.
   * `putConfigPrefixMapping` is a **create-or-replace** on the prefix, so typing
   * a prefix that already has a mapping overwrites its profile, pinned revision,
   * conflict mode and description — under a modal headed "Create prefix
   * mapping", with no indication that anything was replaced. The prefix field is
   * disabled while editing, so this only has to hold for the create path.
   */
  const formPrefixError = useMemo(() => {
    // Validated and compared against the value that will be SAVED, not the value
    // typed: those differ by the derived trailing slash, so checking the typed one
    // would let `acme` through as new while `acme/` already exists.
    const stored = storedPrefix(form.prefix, form.matchMode);
    const invalid = prefixError(stored);
    if (invalid) return intl.formatMessage(invalid.descriptor);
    if (!editingPrefix && stored && mappings.some((m) => m.prefix === stored)) {
      return intl.formatMessage(messages.alreadyExists, { stored });
    }
    return null;
  }, [form.prefix, form.matchMode, editingPrefix, mappings, intl]);

  const submit = useCallback(async () => {
    setSaving(true);
    const outcome = await saveMapping({
      prefix: storedPrefix(form.prefix, form.matchMode),
      configProfile: form.configProfile,
      configRevision: form.configRevision,
      metadataPrecedence: form.metadataPrecedence,
      enabled: form.enabled,
      description: form.description,
    });
    setSaving(false);
    if (outcome === 'failed') return;
    // Reload on BOTH surviving outcomes. On `saved-with-warning` the mapping was
    // written and only its retention pin failed, so the modal stays open with the
    // warning while the table behind it has to show the row that now exists --
    // otherwise the admin reads "was saved, but..." over a table with no such row.
    // `preserveError` keeps that warning on screen across the reload.
    const warned = outcome === 'saved-with-warning';
    setSavedWithWarning(warned);
    if (!warned) setShowForm(false);
    await loadMappings(warned);
  }, [form, saveMapping, loadMappings]);

  // The in-flight guard is not cosmetic: the second of two clicks sends a second
  // delete, which the server answers "No configuration prefix mapping for
  // 'acme/'" — so a delete that worked reports as a failure, and the admin is
  // left unsure whether it happened.
  const confirmDelete = useCallback(async () => {
    if (!deleting || deleteInFlight) return;
    setDeleteInFlight(true);
    const ok = await removeMapping(deleting.prefix);
    setDeleteInFlight(false);
    setDeleteOpen(false);
    if (ok) await loadMappings();
  }, [deleting, deleteInFlight, removeMapping, loadMappings]);

  const runTest = useCallback(async () => {
    setTesting(true);
    setTestFailed(false);
    setTestResult(null);
    const result = await previewAssignment(testKey.trim());
    // `previewAssignment` swallows its own errors and returns null, on purpose:
    // the same function runs on every keystroke behind the upload panel's
    // debounce, where an error banner over a half-filled form is worse than
    // silence. Here the key is non-empty (the button is disabled otherwise), so
    // null can only mean the call failed — and without this branch the spinner
    // just stopped and nothing appeared, which is indistinguishable from a
    // resolution that returned nothing.
    if (result) setTestResult(result);
    else setTestFailed(true);
    setTesting(false);
  }, [testKey, previewAssignment]);

  if (roleLoading) {
    return (
      <Container>
        <Box textAlign="center" padding="xxl">
          <StatusIndicator type="loading">
            <FormattedMessage {...messages.loading} />
          </StatusIndicator>
        </Box>
      </Container>
    );
  }

  // "I could not find out what your groups are" is a different statement from
  // "you have none", and only one of them is the reader's problem to act on.
  // Without this branch a failed session read would fall through to the message
  // below, telling an entitled Admin to go and ask an administrator for access —
  // sending them to someone with nothing to fix, over a condition that usually
  // clears on a retry. `UserManagementLayout` still has that shape, handling only
  // `roleLoading` and `isAdmin`.
  if (sessionError) {
    return (
      <Container>
        <Alert
          type="error"
          header={intl.formatMessage(messages.sessionHeader)}
          action={
            <Button onClick={retrySession}>
              <FormattedMessage {...messages.sessionRetry} />
            </Button>
          }
        >
          <FormattedMessage {...messages.sessionBody} />
        </Alert>
      </Container>
    );
  }

  if (!isAdmin) {
    return (
      <Container>
        <Alert type="error">
          <FormattedMessage {...messages.accessDenied} />
        </Alert>
      </Container>
    );
  }

  const columnDefinitions = [
    {
      id: 'prefix',
      header: intl.formatMessage(messages.colPrefix),
      cell: (m: ConfigPrefixMapping) => {
        const shadows = shadowedBy(m, mappings);
        return (
          <SpaceBetween size="xxs">
            <Box fontWeight="bold">
              <code>{m.prefix}</code>
            </Box>
            <SpaceBetween direction="horizontal" size="xxs">
              <Badge color={m.matchKind === KIND_EXACT ? 'severity-neutral' : 'blue'}>
                {labelOf(intl, KIND_LABELS, m.matchKind ?? KIND_PREFIX)}
              </Badge>
              {m.enabled === false && (
                <Badge color="grey">
                  <FormattedMessage {...messages.disabledBadge} />
                </Badge>
              )}
            </SpaceBetween>
            {shadows.length > 0 && (
              <Box fontSize="body-s" color="text-status-warning">
                <FormattedMessage
                  {...messages.shadowed}
                  values={{
                    // An empty tag: its place in the sentence takes the list of prefixes.
                    prefixes: () => (
                      <>
                        {shadows.map((s) => (
                          <code key={s}>{s} </code>
                        ))}
                      </>
                    ),
                  }}
                />
              </Box>
            )}
          </SpaceBetween>
        );
      },
    },
    {
      id: 'profile',
      header: intl.formatMessage(messages.colProfile),
      cell: (m: ConfigPrefixMapping) => (
        <SpaceBetween size="xxs">
          <Box>{m.configProfile}</Box>
          <Box fontSize="body-s" color="text-body-secondary">
            {m.configRevision != null ? (
              <FormattedMessage {...messages.revisionPinned} values={{ revision: String(m.configRevision) }} />
            ) : (
              <FormattedMessage {...messages.revisionPublished} />
            )}
          </Box>
        </SpaceBetween>
      ),
    },
    {
      id: 'precedence',
      header: intl.formatMessage(messages.colPrecedence),
      cell: (m: ConfigPrefixMapping) => (
        <Badge color={m.metadataPrecedence === PRECEDENCE_REJECT ? 'red' : 'grey'}>
          {labelOf(intl, PRECEDENCE_LABELS, m.metadataPrecedence ?? 'mapping')}
        </Badge>
      ),
    },
    {
      id: 'description',
      header: intl.formatMessage(messages.colDescription),
      cell: (m: ConfigPrefixMapping) => m.description || <Box color="text-body-secondary">—</Box>,
    },
    {
      id: 'updated',
      header: intl.formatMessage(messages.colUpdated),
      cell: (m: ConfigPrefixMapping) => (
        <SpaceBetween size="xxs">
          <Box fontSize="body-s">{m.updatedAt ? formatDateTime(new Date(m.updatedAt)) : '—'}</Box>
          <Box fontSize="body-s" color="text-body-secondary">
            {m.updatedBy ?? ''}
          </Box>
        </SpaceBetween>
      ),
    },
    {
      id: 'actions',
      header: intl.formatMessage(messages.colActions),
      cell: (m: ConfigPrefixMapping) => (
        <SpaceBetween direction="horizontal" size="xs">
          <Button variant="inline-link" onClick={() => openEdit(m)}>
            <FormattedMessage {...messages.edit} />
          </Button>
          <Button
            variant="inline-link"
            onClick={() => {
              setDeleting(m);
              setDeleteOpen(true);
            }}
          >
            <FormattedMessage {...messages.delete} />
          </Button>
          <MappingHistoryLink
            prefix={m.prefix}
            onClick={() => {
              setHistoryPrefix(m.prefix);
              setHistoryOpen(true);
            }}
          />
        </SpaceBetween>
      ),
    },
  ];

  return (
    <SpaceBetween size="l">
      {/* Mounted only past the admin gates above, so a non-admin never asks for
          the tenant list. Tenants come first because they constrain every mapping
          below them. */}
      <TenantsSection />
      <Container
        header={
          <Header
            variant="h1"
            description={intl.formatMessage(messages.pageDescription)}
            actions={
              <SpaceBetween direction="horizontal" size="xs">
                {/* Icon-only, so the label is the only thing a screen reader has to go on. */}
                <Button
                  iconName="refresh"
                  ariaLabel={intl.formatMessage(messages.refreshAria)}
                  onClick={() => loadMappings()}
                  loading={loading}
                />
                <Button variant="primary" onClick={openCreate}>
                  <FormattedMessage {...messages.create} />
                </Button>
              </SpaceBetween>
            }
          >
            <FormattedMessage {...messages.title} />
          </Header>
        }
      >
        <SpaceBetween size="m">
          {error && (
            <Alert type={savedWithWarning ? 'warning' : 'error'} dismissible onDismiss={() => setError(null)}>
              {error}
            </Alert>
          )}

          <Alert type="info" header={intl.formatMessage(messages.howHeader)}>
            <FormattedMessage {...messages.howBody} values={{ strong, code }} />
          </Alert>

          <Table
            columnDefinitions={columnDefinitions}
            items={mappings}
            loading={loading}
            loadingText={intl.formatMessage(messages.tableLoading)}
            variant="embedded"
            empty={
              <Box textAlign="center" padding="l">
                <SpaceBetween size="s">
                  <b>
                    <FormattedMessage {...messages.emptyTitle} />
                  </b>
                  <Box color="text-body-secondary">
                    <FormattedMessage {...messages.emptyBody} />
                  </Box>
                  <Button onClick={openCreate}>
                    <FormattedMessage {...messages.create} />
                  </Button>
                </SpaceBetween>
              </Box>
            }
            header={
              <Header counter={`(${formatNumber(mappings.length)})`} description={intl.formatMessage(messages.mappingsDescription)}>
                <FormattedMessage {...messages.mappingsTitle} />
              </Header>
            }
          />

          <ExpandableSection headerText={intl.formatMessage(messages.testTitle)} variant="footer">
            <SpaceBetween size="s">
              <Box color="text-body-secondary">
                <FormattedMessage {...messages.testIntro} values={{ code }} />
              </Box>
              <FormField label={intl.formatMessage(messages.objectKey)}>
                <Input
                  value={testKey}
                  onChange={({ detail }) => setTestKey(detail.value)}
                  placeholder={intl.formatMessage(messages.testKeyPlaceholder)}
                />
              </FormField>
              <Button onClick={runTest} loading={testing} disabled={!testKey.trim()}>
                <FormattedMessage {...messages.resolve} />
              </Button>
              {testFailed && (
                <Alert type="error">
                  <FormattedMessage {...messages.testFailed} />
                </Alert>
              )}
              {testResult && (
                <Alert type={testResult.rejected ? 'error' : testResult.conflict ? 'warning' : 'success'}>
                  <SpaceBetween size="xxs">
                    <Box>{testResult.reason}</Box>
                    {testResult.configProfile && (
                      <Box fontSize="body-s" color="text-body-secondary">
                        {testResult.configRevision != null ? (
                          <FormattedMessage
                            {...messages.testProfileRevision}
                            values={{
                              profile: testResult.configProfile,
                              revision: String(testResult.configRevision),
                              source: String(testResult.source ?? ''),
                              strong,
                            }}
                          />
                        ) : (
                          <FormattedMessage
                            {...messages.testProfile}
                            values={{ profile: testResult.configProfile, source: String(testResult.source ?? ''), strong }}
                          />
                        )}
                      </Box>
                    )}
                  </SpaceBetween>
                </Alert>
              )}
            </SpaceBetween>
          </ExpandableSection>
        </SpaceBetween>
      </Container>

      <AttributeMappingsSection />

      <MappingHistory
        prefixFilter={historyPrefix}
        onClearFilter={() => setHistoryPrefix(null)}
        expanded={historyOpen}
        onExpandedChange={setHistoryOpen}
        reloadOn={mappings}
      />

      <Modal
        visible={showForm}
        onDismiss={() => setShowForm(false)}
        header={
          editingPrefix
            ? intl.formatMessage(messages.formEditTitle, { prefix: editingPrefix })
            : intl.formatMessage(messages.formCreateTitle)
        }
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setShowForm(false)}>
                <FormattedMessage {...messages.cancel} />
              </Button>
              <Button
                variant="primary"
                onClick={submit}
                loading={saving}
                disabled={!form.prefix.trim() || !form.configProfile || !!formPrefixError}
              >
                <FormattedMessage {...messages.save} />
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <Form>
          <SpaceBetween size="m">
            {error && <Alert type={savedWithWarning ? 'warning' : 'error'}>{error}</Alert>}

            {/* The match mode is its own control rather than a trailing slash the
                administrator is expected to type. See `storedPrefix`: a folder name
                saved without the slash becomes an exact-object-key mapping that can
                never match an uploaded document, and nothing afterwards reports
                that -- the mapping is listed, governs nothing, and every document
                shows its own upload tag. Making the mode explicit is what keeps
                both modes reachable without that trap. */}
            <FormField label={intl.formatMessage(messages.modeLabel)} description={intl.formatMessage(messages.modeDescription)}>
              <RadioGroup
                value={form.matchMode}
                onChange={({ detail }) => setForm((f) => ({ ...f, matchMode: detail.value as MatchMode }))}
                items={[
                  {
                    value: 'prefix',
                    label: intl.formatMessage(messages.modeFolder),
                    description: intl.formatMessage(messages.modeFolderDescription),
                  },
                  {
                    value: 'exact',
                    label: intl.formatMessage(messages.modeExact),
                    description: intl.formatMessage(messages.modeExactDescription),
                  },
                ]}
              />
            </FormField>

            <FormField
              label={intl.formatMessage(form.matchMode === 'prefix' ? messages.folderPath : messages.objectKey)}
              description={
                // Spelled out for a folder because "most specific wins" is the question
                // administrators ask about nested folders, and the table's
                // ordering only shows it to someone who already knows the rule.
                intl.formatMessage(form.matchMode === 'prefix' ? messages.folderDescription : messages.exactDescription)
              }
              constraintText={describePrefix(form.prefix, form.matchMode)}
              errorText={formPrefixError ?? undefined}
            >
              <Input
                value={form.prefix}
                disabled={!!editingPrefix}
                onChange={({ detail }) => setForm((f) => ({ ...f, prefix: detail.value }))}
                placeholder={intl.formatMessage(form.matchMode === 'prefix' ? messages.folderPlaceholder : messages.exactPlaceholder)}
              />
            </FormField>

            {/* The profile list comes from `useConfigurationVersions`, and its
                `loading`/`error` are surfaced rather than dropped: without them a
                failed fetch leaves the dropdown simply empty, with no status and
                no reason, and Save can never enable because no profile can be
                picked. */}
            <FormField
              label={intl.formatMessage(messages.profileLabel)}
              description={intl.formatMessage(messages.profileDescription)}
              errorText={versionsError ?? undefined}
            >
              <Select
                selectedOption={form.configProfile ? { value: form.configProfile, label: form.configProfile } : null}
                options={profileOptions}
                onChange={({ detail }) =>
                  setForm((f) => ({ ...f, configProfile: detail.selectedOption.value ?? '', configRevision: null }))
                }
                statusType={versionsLoading ? 'loading' : versionsError ? 'error' : 'finished'}
                loadingText={intl.formatMessage(messages.profilesLoading)}
                errorText={versionsError ?? undefined}
                empty={intl.formatMessage(messages.profilesEmpty)}
                placeholder={intl.formatMessage(messages.profilePlaceholder)}
              />
            </FormField>

            {/* Mounted only while the form is open, which is what preserves a
                stored revision. Cloudscape's Modal keeps hidden children
                MOUNTED (it toggles a CSS class, it does not unmount), so a
                selector rendered unconditionally here lives for the life of the
                page and sees `openEdit` populating the form as a profile
                *change* — and a profile change legitimately clears the
                revision. Remounting per open means each open starts from that
                mapping's own profile. */}
            {showForm && (
              <ConfigRevisionSelector
                profileName={form.configProfile || null}
                value={form.configRevision}
                onChange={(revision) => setForm((f) => ({ ...f, configRevision: revision }))}
                label={intl.formatMessage(messages.revisionLabel)}
                description={intl.formatMessage(messages.revisionDescription)}
              />
            )}

            <FormField label={intl.formatMessage(messages.conflictLabel)} description={intl.formatMessage(messages.conflictDescription)}>
              <RadioGroup
                value={form.metadataPrecedence}
                onChange={({ detail }) => setForm((f) => ({ ...f, metadataPrecedence: detail.value as MetadataPrecedence }))}
                items={PRECEDENCE_OPTIONS.map((o) => ({
                  value: o.value,
                  label: intl.formatMessage(o.label),
                  description: intl.formatMessage(o.description),
                }))}
              />
            </FormField>

            {form.metadataPrecedence === PRECEDENCE_REJECT && (
              <Alert type="warning">
                <FormattedMessage {...messages.rejectWarning} values={{ strong }} />
              </Alert>
            )}

            <FormField label={intl.formatMessage(messages.enabledLabel)} description={intl.formatMessage(messages.enabledDescription)}>
              <Toggle checked={form.enabled} onChange={({ detail }) => setForm((f) => ({ ...f, enabled: detail.checked }))}>
                <FormattedMessage {...(form.enabled ? messages.toggleActive : messages.toggleDisabled)} />
              </Toggle>
            </FormField>

            {/*
              The limit is stated because the server REFUSES an over-length
              description rather than truncating it, so an admin who pastes a long
              one gets an error on save. It is a byte limit, not a character one
              (the mapping table has to stay inside DynamoDB's item-size limit), so
              the constraint says so rather than implying 500 characters always fit.
            */}
            <FormField
              label={intl.formatMessage(messages.descriptionLabel)}
              description={intl.formatMessage(messages.descriptionHint)}
              constraintText={intl.formatMessage(messages.descriptionLimit, { limit: formatNumber(DESCRIPTION_LIMIT_BYTES) })}
            >
              <Textarea
                value={form.description}
                onChange={({ detail }) => setForm((f) => ({ ...f, description: detail.value }))}
                rows={2}
              />
            </FormField>
          </SpaceBetween>
        </Form>
      </Modal>

      <Modal
        visible={deleteOpen}
        onDismiss={() => {
          if (!deleteInFlight) setDeleteOpen(false);
        }}
        header={intl.formatMessage(messages.deleteTitle)}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setDeleteOpen(false)} disabled={deleteInFlight}>
                <FormattedMessage {...messages.cancel} />
              </Button>
              <Button variant="primary" onClick={confirmDelete} loading={deleteInFlight}>
                <FormattedMessage {...messages.delete} />
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="s">
          <Box>
            <FormattedMessage
              {...messages.deleteBody}
              values={{ prefix: deleting?.prefix ?? '', profile: deleting?.configProfile ?? '', code, strong }}
            />
          </Box>
          <Box color="text-body-secondary">
            <FormattedMessage {...messages.deleteNote} />
          </Box>
        </SpaceBetween>
      </Modal>
    </SpaceBetween>
  );
};

export default ConfigPrefixMappingsLayout;
