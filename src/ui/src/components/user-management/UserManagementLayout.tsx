// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React, { useState, useEffect, useCallback, useMemo } from 'react';
import { defineMessages, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';
import {
  Container,
  Header,
  SpaceBetween,
  Box,
  Button,
  Alert,
  Table,
  Modal,
  Form,
  FormField,
  Input,
  Select,
  Multiselect,
  StatusIndicator,
  Badge,
} from '@cloudscape-design/components';
import { generateClient } from '../../api/client-shim';
import { ConsoleLogger } from 'aws-amplify/utils';

import useUserRole from '../../hooks/use-user-role';
import useAppContext from '../../contexts/app';
import useSettingsContext from '../../contexts/settings';
import useConfigurationVersions from '../../hooks/use-configuration-versions';
import useTenants, {
  GRANT_API,
  GRANT_IDP_CLAIM,
  GRANT_MANUAL,
  ISOLATION_OFF,
  ISOLATION_STRICT,
  NO_TENANT_GRANTED,
} from '../../hooks/use-tenants';
import {
  listUsers,
  createUser as createUserMutation,
  deleteUser as deleteUserMutation,
  updateUser as updateUserMutation,
  getTestSets,
} from '../../graphql/generated';
import { getErrorMessage } from '../../utils/errorUtils';
import { useFormatters } from '../../i18n/format';
import { compareByShownText } from '../../i18n/collate';
import useLocaleCollection from '../../hooks/use-locale-collection';
import { testSetScopeApplies } from './testSetScope';

const logger = new ConsoleLogger('UserManagementLayout');

// Cognito group names: the values the backend stores, never text a person reads.
const GROUP_ADMIN = 'Admin';
const GROUP_AUTHOR = 'Author';
const GROUP_REVIEWER = 'Reviewer';
const GROUP_ANNOTATOR = 'Annotator';
const GROUP_VIEWER = 'Viewer';

const messages = defineMessages<{
  testSetsLabel: NoMessageValues;
  testSetsLabelOptional: { readonly em: MessageTag };
  testSetsCreateDescription: NoMessageValues;
  testSetsEditDescription: NoMessageValues;
  testSetsNoneNote: NoMessageValues;
  testSetsPlaceholder: NoMessageValues;
  testSetsEmpty: NoMessageValues;
  testSetsNoneCell: NoMessageValues;
  scopeChoosePlaceholder: NoMessageValues;
  deleteTitle: NoMessageValues;
  deleteBody: { readonly email: string };
  deleteCancel: NoMessageValues;
  deleteConfirm: NoMessageValues;
  deleteRow: NoMessageValues;
  deleteAriaLabel: { readonly email: string };
  removeToken: { readonly name: string };
  actionsColumn: NoMessageValues;
  editScope: NoMessageValues;
  grantedByIdpClaim: NoMessageValues;
  grantedByApi: NoMessageValues;
  grantedByUnreadable: NoMessageValues;
  grantedByChecking: NoMessageValues;
  emptyScopeStrict: NoMessageValues;
  emptyScopeOff: NoMessageValues;
  emptyScopeUnknown: NoMessageValues;
  scopePlaceholderStrict: NoMessageValues;
  scopePlaceholderOff: NoMessageValues;
  scopePlaceholderUnknown: NoMessageValues;
  roleAdmin: NoMessageValues;
  roleAuthor: NoMessageValues;
  roleReviewer: NoMessageValues;
  roleAnnotator: NoMessageValues;
  roleViewer: NoMessageValues;
  roleAdminDescription: NoMessageValues;
  roleAuthorDescription: NoMessageValues;
  roleReviewerDescription: NoMessageValues;
  roleAnnotatorDescription: NoMessageValues;
  roleViewerDescription: NoMessageValues;
  versionActive: { readonly name: string };
  emailInvalid: NoMessageValues;
  emailDomainNotAllowed: { readonly domains: string };
  loadUsersFailed: { readonly error: string };
  emailRequired: NoMessageValues;
  configNotReady: NoMessageValues;
  userCreated: { readonly email: string };
  createFailed: { readonly error: string };
  noTenantOption: NoMessageValues;
  scopeUpdated: { readonly email: string };
  updateScopeFailed: { readonly error: string };
  userDeleted: { readonly email: string };
  deleteFailed: { readonly error: string };
  pageLoading: NoMessageValues;
  accessDenied: NoMessageValues;
  noTenantBadge: NoMessageValues;
  tenantBadge: { readonly tenant: string };
  viaIdentityProvider: NoMessageValues;
  viaEntitlementPush: NoMessageValues;
  allVersions: NoMessageValues;
  emailColumn: NoMessageValues;
  roleColumn: NoMessageValues;
  configScopeColumn: NoMessageValues;
  testSetScopeColumn: NoMessageValues;
  statusColumn: NoMessageValues;
  statusActive: NoMessageValues;
  createdColumn: NoMessageValues;
  notAvailable: NoMessageValues;
  refresh: NoMessageValues;
  createUserButton: NoMessageValues;
  pageTitle: NoMessageValues;
  tableLoading: NoMessageValues;
  tableEmptyTitle: NoMessageValues;
  tableEmptyBody: NoMessageValues;
  tableEmptyCreate: NoMessageValues;
  tableDescription: NoMessageValues;
  tableTitle: NoMessageValues;
  createTitle: NoMessageValues;
  createCancel: NoMessageValues;
  createSubmit: NoMessageValues;
  createEmailLabel: NoMessageValues;
  createAllowedDomains: { readonly domains: string };
  createEmailDescription: NoMessageValues;
  createEmailConstraint: NoMessageValues;
  createRoleLabel: NoMessageValues;
  createRoleDescription: NoMessageValues;
  createScopeLabel: { readonly em: MessageTag };
  createScopeDescription: { readonly emptyScopeMeaning: string };
  editTitle: { readonly email: string };
  editCancel: NoMessageValues;
  editSave: NoMessageValues;
  editScopeLabel: NoMessageValues;
  editScopeDescription: { readonly emptyScopeMeaning: string };
}>({
  testSetsLabel: {
    id: 'userManagement.testSets.label',
    defaultMessage: 'Assigned test sets',
    description: 'Label of the test-set field in the Edit access scope dialog, shown for a user who holds the Annotator role.',
  },
  testSetsLabelOptional: {
    id: 'userManagement.testSets.labelOptional',
    defaultMessage: 'Assigned test sets <em>- optional</em>',
    description:
      'Label of the test-set field in the Create user dialog, shown only when the persona is Annotator. <em> marks the word that says the field may be left empty.',
  },
  testSetsCreateDescription: {
    id: 'userManagement.testSets.createDescription',
    defaultMessage:
      'The test sets this annotator may open and annotate in Test Studio. They will not see any other test set. Leave empty for an annotator who works only Production review queues.',
    description: 'Help text under the test-set field in the Create user dialog, shown only when the persona is Annotator.',
  },
  testSetsEditDescription: {
    id: 'userManagement.testSets.editDescription',
    defaultMessage:
      'Test sets this annotator may open in Test Studio. Clearing this revokes access to every set; it does not grant access to all of them.',
    description: 'Help text under the test-set field in the Edit access scope dialog, shown for a user who holds the Annotator role.',
  },
  testSetsNoneNote: {
    id: 'userManagement.testSets.noneNote',
    defaultMessage:
      'With no test set, this annotator can open no test set and works only the Production review queues that list them in Eligible Annotators.',
    description:
      'Note under the test-set field in the Create user and Edit access scope dialogs, shown for an Annotator while no test set is selected. "Eligible Annotators" is the name of a review queue setting.',
  },
  testSetsPlaceholder: {
    id: 'userManagement.testSets.placeholder',
    defaultMessage: 'Choose test sets',
    description: 'Placeholder of the test-set selector in the Create user and Edit access scope dialogs.',
  },
  testSetsEmpty: {
    id: 'userManagement.testSets.empty',
    defaultMessage: 'No test sets found',
    description: 'Shown inside the test-set selector in the Create user and Edit access scope dialogs when the deployment has no test set.',
  },
  testSetsNoneCell: {
    id: 'userManagement.testSets.noneCell',
    defaultMessage: 'None (Production queues only)',
    description:
      'Test Set Scope column of the users table, for an Annotator with no test set: they open no test set and work only the Production review queues that list them.',
  },
  scopeChoosePlaceholder: {
    id: 'userManagement.scope.choosePlaceholder',
    defaultMessage: 'Choose more profiles',
    description:
      'Placeholder of the configuration profile scope field in the Create user and Edit access scope dialogs once at least one profile is chosen; the chosen profiles are shown under the field.',
  },
  deleteTitle: {
    id: 'userManagement.delete.title',
    defaultMessage: 'Delete user',
    description: 'Title of the dialog that confirms deleting a user in User Management.',
  },
  deleteBody: {
    id: 'userManagement.delete.body',
    defaultMessage: 'Delete the user {email}? They can no longer sign in. This cannot be undone.',
    description: "Body of the dialog that confirms deleting a user. {email} is the user's e-mail address.",
  },
  deleteCancel: {
    id: 'userManagement.delete.cancel',
    defaultMessage: 'Cancel',
    description: 'Button of the Delete user dialog that closes it without deleting.',
  },
  deleteConfirm: {
    id: 'userManagement.delete.confirm',
    defaultMessage: 'Delete',
    description: 'Button of the Delete user dialog that deletes the user.',
  },
  deleteRow: {
    id: 'userManagement.delete.row',
    defaultMessage: 'Delete',
    description: 'Button in a row of the users table that opens the Delete user dialog for that user.',
  },
  deleteAriaLabel: {
    id: 'userManagement.delete.ariaLabel',
    defaultMessage: 'Delete {email}',
    description: "Accessible name of the Delete button in a row of the users table. {email} is that user's e-mail address.",
  },
  removeToken: {
    id: 'userManagement.removeToken',
    defaultMessage: 'Remove {name}',
    description:
      'Accessible name of the button that takes a chosen configuration profile or test set off a field of the Create user and Edit access scope dialogs. {name} is its name.',
  },
  actionsColumn: {
    id: 'userManagement.table.actionsColumn',
    defaultMessage: 'Actions',
    description: 'Header of the users table column that holds the Edit scope and Delete buttons of each user.',
  },
  editScope: {
    id: 'userManagement.table.editScope',
    defaultMessage: 'Edit scope',
    description:
      "Button in a row of the users table that opens the Edit access scope dialog for that user's configuration profiles and test sets.",
  },
  grantedByIdpClaim: {
    id: 'userManagement.grantedBy.idpClaim',
    defaultMessage: "Granted by the identity provider's claim at each sign-in, not editable here.",
    description:
      "Help text of the read-only configuration profile scope field in the Create user and Edit access scope dialogs, when the stack takes each user's tenant from a claim the identity provider sends at sign-in.",
  },
  grantedByApi: {
    id: 'userManagement.grantedBy.api',
    defaultMessage: 'Granted by an entitlement system through setUserTenant, not editable here.',
    description:
      'Help text of the read-only configuration profile scope field in the Create user and Edit access scope dialogs, when an external entitlement system sets each user\'s tenant. "setUserTenant" is an API operation name and stays as it is.',
  },
  grantedByUnreadable: {
    id: 'userManagement.grantedBy.unreadable',
    defaultMessage: 'Who grants tenants on this stack could not be read, so scope is not editable here. Reload to try again.',
    description:
      'Help text of the read-only configuration profile scope field in the Create user and Edit access scope dialogs, when the setting that says who grants tenants could not be read.',
  },
  grantedByChecking: {
    id: 'userManagement.grantedBy.checking',
    defaultMessage: 'Checking who grants tenants on this stack…',
    description:
      'Help text of the configuration profile scope field in the Create user and Edit access scope dialogs while the setting that says who grants tenants is being read.',
  },
  emptyScopeStrict: {
    id: 'userManagement.emptyScope.strict',
    defaultMessage: 'Strict tenant isolation is on, so a non-admin user with no scope sees no documents.',
    description:
      'Sentence that ends the help text of the configuration profile scope field, when strict tenant isolation is on: an empty scope then grants no documents.',
  },
  emptyScopeOff: {
    id: 'userManagement.emptyScope.off',
    defaultMessage: 'Leave empty for unrestricted access to all versions.',
    description:
      'Sentence that ends the help text of the configuration profile scope field, when tenant isolation is off: an empty scope then grants every configuration profile ("versions").',
  },
  emptyScopeUnknown: {
    id: 'userManagement.emptyScope.unknown',
    defaultMessage:
      'The tenant isolation mode could not be read: an empty scope gives a non-admin user no documents under strict isolation, and every document otherwise.',
    description:
      'Sentence that ends the help text of the configuration profile scope field, when the tenant isolation mode could not be read, so both meanings of an empty scope are stated.',
  },
  scopePlaceholderStrict: {
    id: 'userManagement.scopePlaceholder.strict',
    defaultMessage: 'No profiles (no access)',
    description: 'Placeholder of the empty configuration profile scope field when strict tenant isolation is on.',
  },
  scopePlaceholderOff: {
    id: 'userManagement.scopePlaceholder.off',
    defaultMessage: 'All profiles (unrestricted)',
    description: 'Placeholder of the empty configuration profile scope field when tenant isolation is off.',
  },
  scopePlaceholderUnknown: {
    id: 'userManagement.scopePlaceholder.unknown',
    defaultMessage: 'No profiles selected',
    description: 'Placeholder of the empty configuration profile scope field when the tenant isolation mode could not be read.',
  },
  roleAdmin: {
    id: 'userManagement.role.admin',
    defaultMessage: 'Admin',
    description: 'Name of the Admin role, in the Role selector of the Create user dialog and the Role column of the users table.',
  },
  roleAuthor: {
    id: 'userManagement.role.author',
    defaultMessage: 'Author',
    description: 'Name of the Author role, in the Role selector of the Create user dialog and the Role column of the users table.',
  },
  roleReviewer: {
    id: 'userManagement.role.reviewer',
    defaultMessage: 'Reviewer',
    description: 'Name of the Reviewer role, in the Role selector of the Create user dialog and the Role column of the users table.',
  },
  roleAnnotator: {
    id: 'userManagement.role.annotator',
    defaultMessage: 'Annotator',
    description: 'Name of the Annotator role, in the Role selector of the Create user dialog and the Role column of the users table.',
  },
  roleViewer: {
    id: 'userManagement.role.viewer',
    defaultMessage: 'Viewer',
    description:
      'Name of the Viewer role (read-only access), in the Role selector of the Create user dialog and the Role column of the users table.',
  },
  roleAdminDescription: {
    id: 'userManagement.role.adminDescription',
    defaultMessage: 'Full access to all operations including user management',
    description: 'Description of the Admin role under its name in the Role selector of the Create user dialog.',
  },
  roleAuthorDescription: {
    id: 'userManagement.role.authorDescription',
    defaultMessage: 'Read + write access to documents, configuration, tests, discovery',
    description:
      'Description of the Author role under its name in the Role selector of the Create user dialog. "discovery" is the feature that infers document classes from samples.',
  },
  roleReviewerDescription: {
    id: 'userManagement.role.reviewerDescription',
    defaultMessage: 'Works Production review queues, with filtered document visibility. No Test Studio access',
    description:
      'Description of the Reviewer role under its name in the Role selector of the Create user dialog. "Test Studio" is the name of a page.',
  },
  roleAnnotatorDescription: {
    id: 'userManagement.role.annotatorDescription',
    defaultMessage:
      'Labels the Test Studio sets assigned to them and works the Production queues they are eligible for — sees only Home (Inbox, Tasks, Queues)',
    description:
      'Description of the Annotator role under its name in the Role selector of the Create user dialog. "Test Studio", "Home", "Inbox", "Tasks" and "Queues" are names of pages.',
  },
  roleViewerDescription: {
    id: 'userManagement.role.viewerDescription',
    defaultMessage: 'Read-only access to documents, configuration, and agent chat',
    description: 'Description of the Viewer role under its name in the Role selector of the Create user dialog.',
  },
  versionActive: {
    id: 'userManagement.scope.versionActive',
    defaultMessage: '{name} (active)',
    description:
      'Option of the configuration profile scope field for the profile that is currently active. {name} is the profile name, as stored.',
  },
  emailInvalid: {
    id: 'userManagement.email.invalid',
    defaultMessage: 'Invalid email format',
    description: 'Error under the e-mail field of the Create user dialog when the value is not an e-mail address.',
  },
  emailDomainNotAllowed: {
    id: 'userManagement.email.domainNotAllowed',
    defaultMessage: 'Email domain must be one of: {domains}',
    description:
      'Error under the e-mail field of the Create user dialog when its domain is not allowed. {domains} is the comma-separated list of allowed domains.',
  },
  loadUsersFailed: {
    id: 'userManagement.error.loadUsers',
    defaultMessage: 'Failed to load users: {error}',
    description:
      'Error banner of User Management when the user list could not be loaded. {error} is the error text, as the server sent it.',
  },
  emailRequired: {
    id: 'userManagement.error.emailRequired',
    defaultMessage: 'Email is required',
    description: 'Error in the Create user dialog when it is submitted with no e-mail address.',
  },
  configNotReady: {
    id: 'userManagement.error.configNotReady',
    defaultMessage: 'Configuration not ready',
    description: "Error in User Management when an action is tried before the console's connection settings have loaded.",
  },
  userCreated: {
    id: 'userManagement.success.created',
    defaultMessage: 'User {email} created successfully',
    description: "Success banner of User Management after a user is created. {email} is the new user's e-mail address.",
  },
  createFailed: {
    id: 'userManagement.error.create',
    defaultMessage: 'Failed to create user: {error}',
    description: 'Error in User Management when a user could not be created. {error} is the error text, as the server sent it.',
  },
  noTenantOption: {
    id: 'userManagement.scope.noTenantOption',
    defaultMessage: 'No tenant granted',
    description:
      'Chosen entry of the configuration profile scope field in the Edit access scope dialog, standing for the marker that says the user was granted no tenant.',
  },
  scopeUpdated: {
    id: 'userManagement.success.scopeUpdated',
    defaultMessage: 'Scope updated for {email}',
    description: "Success banner of User Management after a user's access scope is saved. {email} is that user's e-mail address.",
  },
  updateScopeFailed: {
    id: 'userManagement.error.updateScope',
    defaultMessage: 'Failed to update scope: {error}',
    description:
      "Error in User Management when a user's access scope could not be saved. {error} is the error text, as the server sent it.",
  },
  userDeleted: {
    id: 'userManagement.success.deleted',
    defaultMessage: 'User {email} deleted successfully',
    description: "Success banner of User Management after a user is deleted. {email} is that user's e-mail address.",
  },
  deleteFailed: {
    id: 'userManagement.error.delete',
    defaultMessage: 'Failed to delete user: {error}',
    description: 'Error in User Management when a user could not be deleted. {error} is the error text, as the server sent it.',
  },
  pageLoading: {
    id: 'userManagement.pageLoading',
    defaultMessage: 'Loading user management...',
    description: 'Shown while the User Management page reads the signed-in role and connection settings.',
  },
  accessDenied: {
    id: 'userManagement.accessDenied',
    defaultMessage: 'Access Denied: You must be an administrator to access User Management.',
    description: 'Error shown instead of the User Management page to a signed-in user who is not an Admin.',
  },
  noTenantBadge: {
    id: 'userManagement.table.noTenantBadge',
    defaultMessage: 'No tenant granted',
    description: 'Red badge in the Config Profile Scope column of the users table for a user who was granted no tenant.',
  },
  tenantBadge: {
    id: 'userManagement.table.tenantBadge',
    defaultMessage: 'Tenant: {tenant}',
    description:
      'Badge in the Config Profile Scope column of the users table for a user whose tenant was granted externally. {tenant} is the tenant name.',
  },
  viaIdentityProvider: {
    id: 'userManagement.table.viaIdentityProvider',
    defaultMessage: 'via identity provider',
    description: 'Small text beside the tenant badge of the users table: the identity provider granted that tenant at sign-in.',
  },
  viaEntitlementPush: {
    id: 'userManagement.table.viaEntitlementPush',
    defaultMessage: 'via entitlement push',
    description: 'Small text beside the tenant badge of the users table: an external entitlement system granted that tenant.',
  },
  allVersions: {
    id: 'userManagement.table.allVersions',
    defaultMessage: 'All versions',
    description: 'Config Profile Scope column of the users table for a user with no scope, who may use every configuration profile.',
  },
  emailColumn: {
    id: 'userManagement.table.emailColumn',
    defaultMessage: 'Email',
    description: "Header of the users table column holding each user's e-mail address.",
  },
  roleColumn: {
    id: 'userManagement.table.roleColumn',
    defaultMessage: 'Role',
    description: "Header of the users table column holding each user's role.",
  },
  configScopeColumn: {
    id: 'userManagement.table.configScopeColumn',
    defaultMessage: 'Config Profile Scope',
    description: 'Header of the users table column listing the configuration profiles each user may use.',
  },
  testSetScopeColumn: {
    id: 'userManagement.table.testSetScopeColumn',
    defaultMessage: 'Test Set Scope',
    description: 'Header of the users table column listing the test sets each Annotator may open.',
  },
  statusColumn: {
    id: 'userManagement.table.statusColumn',
    defaultMessage: 'Status',
    description: "Header of the users table column holding each user's account status.",
  },
  statusActive: {
    id: 'userManagement.table.statusActive',
    defaultMessage: 'active',
    description: 'Status column of the users table for an active user account.',
  },
  createdColumn: {
    id: 'userManagement.table.createdColumn',
    defaultMessage: 'Created',
    description: 'Header of the users table column holding the date each user was created.',
  },
  notAvailable: {
    id: 'userManagement.table.notAvailable',
    defaultMessage: 'N/A',
    description: 'Created column of the users table when the creation date is not known.',
  },
  refresh: {
    id: 'userManagement.refresh',
    defaultMessage: 'Refresh',
    description: 'Button in the header of User Management that reloads the user list.',
  },
  createUserButton: {
    id: 'userManagement.createUser',
    defaultMessage: 'Create User',
    description: 'Button in the header of User Management that opens the Create user dialog.',
  },
  pageTitle: {
    id: 'userManagement.title',
    defaultMessage: 'User Management',
    description: 'Title of the User Management page.',
  },
  tableLoading: {
    id: 'userManagement.table.loading',
    defaultMessage: 'Loading users...',
    description: 'Shown in the users table while the user list loads.',
  },
  tableEmptyTitle: {
    id: 'userManagement.table.emptyTitle',
    defaultMessage: 'No users found',
    description: 'Title shown in the users table when the deployment has no user.',
  },
  tableEmptyBody: {
    id: 'userManagement.table.emptyBody',
    defaultMessage: 'Create your first user to get started.',
    description: 'Text under the title of the empty users table.',
  },
  tableEmptyCreate: {
    id: 'userManagement.table.emptyCreate',
    defaultMessage: 'Create User',
    description: 'Button in the empty users table that opens the Create user dialog.',
  },
  tableDescription: {
    id: 'userManagement.table.description',
    defaultMessage: 'Manage users and their roles in the system',
    description: 'Description under the title of the users table.',
  },
  tableTitle: {
    id: 'userManagement.table.title',
    defaultMessage: 'Users',
    description: 'Title of the users table; the number of users is shown beside it.',
  },
  createTitle: {
    id: 'userManagement.create.title',
    defaultMessage: 'Create New User',
    description: 'Title of the Create user dialog.',
  },
  createCancel: {
    id: 'userManagement.create.cancel',
    defaultMessage: 'Cancel',
    description: 'Button of the Create user dialog that closes it without creating a user.',
  },
  createSubmit: {
    id: 'userManagement.create.submit',
    defaultMessage: 'Create User',
    description: 'Button of the Create user dialog that creates the user.',
  },
  createEmailLabel: {
    id: 'userManagement.create.emailLabel',
    defaultMessage: 'Email Address',
    description: "Label of the new user's e-mail field in the Create user dialog.",
  },
  createAllowedDomains: {
    id: 'userManagement.create.allowedDomains',
    defaultMessage: 'Allowed domains: {domains}',
    description:
      'Help text under the e-mail field of the Create user dialog when sign-up is limited to some domains. {domains} is the comma-separated list of those domains.',
  },
  createEmailDescription: {
    id: 'userManagement.create.emailDescription',
    defaultMessage: 'User will receive an email with temporary password',
    description: 'Help text under the e-mail field of the Create user dialog: the new user is sent a temporary password by e-mail.',
  },
  createEmailConstraint: {
    id: 'userManagement.create.emailConstraint',
    defaultMessage: 'Email must use an allowed domain',
    description: 'Constraint text under the e-mail field of the Create user dialog when sign-up is limited to some domains.',
  },
  createRoleLabel: {
    id: 'userManagement.create.roleLabel',
    defaultMessage: 'Role',
    description: "Label of the new user's role selector in the Create user dialog.",
  },
  createRoleDescription: {
    id: 'userManagement.create.roleDescription',
    defaultMessage: 'Select the role that defines what this user can access and modify',
    description: 'Help text of the role selector in the Create user dialog.',
  },
  createScopeLabel: {
    id: 'userManagement.create.scopeLabel',
    defaultMessage: 'Configuration Profile Scope <em>- optional</em>',
    description:
      'Label of the configuration profile scope field in the Create user dialog. <em> marks the word that says the field may be left empty.',
  },
  createScopeDescription: {
    id: 'userManagement.create.scopeDescription',
    defaultMessage: 'Restrict this user to specific configuration profiles. {emptyScopeMeaning}',
    description:
      'Help text of the configuration profile scope field in the Create user dialog. {emptyScopeMeaning} is a whole sentence, translated separately, saying what an empty scope grants.',
  },
  editTitle: {
    id: 'userManagement.edit.title',
    defaultMessage: 'Edit access scope — {email}',
    description: 'Title of the Edit access scope dialog. {email} is the e-mail address of the user being edited.',
  },
  editCancel: {
    id: 'userManagement.edit.cancel',
    defaultMessage: 'Cancel',
    description: 'Button of the Edit access scope dialog that closes it without saving.',
  },
  editSave: {
    id: 'userManagement.edit.save',
    defaultMessage: 'Save Scope',
    description: "Button of the Edit access scope dialog that saves the user's scope.",
  },
  editScopeLabel: {
    id: 'userManagement.edit.scopeLabel',
    defaultMessage: 'Configuration Profile Scope',
    description: 'Label of the configuration profile scope field in the Edit access scope dialog.',
  },
  editScopeDescription: {
    id: 'userManagement.edit.scopeDescription',
    defaultMessage: 'Select which configuration profiles this user can access. {emptyScopeMeaning}',
    description:
      'Help text of the configuration profile scope field in the Edit access scope dialog. {emptyScopeMeaning} is a whole sentence, translated separately, saying what an empty scope grants.',
  },
});

// Display names of the Cognito groups; the group name itself is what the backend stores.
const ROLE_NAMES: Readonly<Record<string, (typeof messages)['roleAdmin']>> = {
  Admin: messages.roleAdmin,
  Author: messages.roleAuthor,
  Reviewer: messages.roleReviewer,
  Annotator: messages.roleAnnotator,
  Viewer: messages.roleViewer,
};

interface User {
  userId: string;
  email: string;
  persona: string;
  status?: string;
  createdAt?: string;
  allowedConfigVersions?: (string | null)[] | null;
  allowedTestSets?: (string | null)[] | null;
  // Set when an identity provider (idp) or entitlement push (api) granted the scope.
  scopeSource?: string | null;
  scopeTenant?: string | null;
  // Whether the user holds the Annotator role (persona or group membership). Absent when
  // listUsers could not read the group. See testSetScopeApplies.
  isAnnotator?: boolean | null;
}

// A header that wraps when its column is narrower than its text; table headers do not wrap on their own.
const WRAPPING_HEADER: React.CSSProperties = { whiteSpace: 'normal' };

const UserManagementLayout = (): React.JSX.Element => {
  const intl = useIntl();
  const { awsConfig } = useAppContext();
  const { settings } = useSettingsContext();
  const { isAdmin, loading: roleLoading } = useUserRole();
  const { formatDate } = useFormatters();
  // The isolation mode decides what an empty scope means (under Strict it denies
  // everything), and the grant source decides whether the scope is editable here at
  // all; `loaded` separates "not read yet" from "could not be read".
  const { isolationMode, grantSource, loaded: tenancyLoaded, loadTenants } = useTenants();
  // Under TenantGrantSource IdpClaim or Api the identity provider or an entitlement
  // system owns users' configuration scope; the server refuses an Admin edit, so the
  // field is shown read-only rather than offered and then refused.
  // Read-only unless the source is known to be Manual: an unknown source (the read
  // failed, or the field is absent) must not offer an edit the server may refuse.
  const externalGrants = grantSource !== GRANT_MANUAL;
  const grantedByText = intl.formatMessage(
    grantSource === GRANT_IDP_CLAIM
      ? messages.grantedByIdpClaim
      : grantSource === GRANT_API
        ? messages.grantedByApi
        : tenancyLoaded
          ? messages.grantedByUnreadable
          : messages.grantedByChecking,
  );
  // `null` when the mode could not be read (listTenants failed). The empty-scope
  // guidance is then stated for both modes rather than defaulting to Off's, which
  // would tell an Admin on a Strict stack the opposite of what an empty scope does.
  const emptyScopeMeaning = intl.formatMessage(
    isolationMode === ISOLATION_STRICT
      ? messages.emptyScopeStrict
      : isolationMode === ISOLATION_OFF
        ? messages.emptyScopeOff
        : messages.emptyScopeUnknown,
  );
  const scopePlaceholder = intl.formatMessage(
    isolationMode === ISOLATION_STRICT
      ? messages.scopePlaceholderStrict
      : isolationMode === ISOLATION_OFF
        ? messages.scopePlaceholderOff
        : messages.scopePlaceholderUnknown,
  );
  const { versions, fetchVersions } = useConfigurationVersions();
  const [users, setUsers] = useState<User[]>([]);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [showCreateModal, setShowCreateModal] = useState(false);
  const [showEditScopeModal, setShowEditScopeModal] = useState(false);
  // The user the Edit scope dialog shows, and the user the Delete dialog asks about, are kept after their dialog
  // closes, until the next open sets them: emptied on close, the dialogs lost the address and the scope they
  // showed while they still faded. Each dialog shows while its own flag is set.
  const [editingUser, setEditingUser] = useState<User | null>(null);
  const [deletingUser, setDeletingUser] = useState<User | null>(null);
  const [deleteOpen, setDeleteOpen] = useState(false);
  // True while the Delete dialog's own call runs; the dialog cannot be dismissed then.
  const [deleting, setDeleting] = useState(false);
  const [email, setEmail] = useState('');
  const [persona, setPersona] = useState(GROUP_REVIEWER);
  // The chosen profiles' names only: the Multiselects show them as options of the current list
  // (scopeOptions), so their labels follow a language switch.
  const [selectedConfigVersions, setSelectedConfigVersions] = useState<readonly string[]>([]);
  const [editScopeVersions, setEditScopeVersions] = useState<readonly string[]>([]);
  // Test-set scope for Annotators — a separate axis from config-version scope.
  const [selectedTestSets, setSelectedTestSets] = useState<readonly { label: string; value: string }[]>([]);
  const [editScopeTestSets, setEditScopeTestSets] = useState<readonly { label: string; value: string }[]>([]);
  const [testSetOptions, setTestSetOptions] = useState<{ label: string; value: string }[]>([]);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');
  const [emailError, setEmailError] = useState('');
  // Sorted in the browser by the column the admin clicks; no column is sorted until then, so
  // the list keeps the order listUsers returns.
  const { items: sortedUsers, collectionProps } = useLocaleCollection(users, { sorting: {} });

  const allowedDomains = useMemo(() => {
    const domains = ((settings as Record<string, unknown>)?.AllowedSignUpEmailDomains as string) || '';
    return domains
      ? domains
          .split(',')
          .map((d) => d.trim().toLowerCase())
          .filter(Boolean)
      : [];
  }, [settings]);

  // `value` is the Cognito group name the backend stores; only the label and description are shown.
  const personaOptions = [
    { label: intl.formatMessage(messages.roleAdmin), value: GROUP_ADMIN, description: intl.formatMessage(messages.roleAdminDescription) },
    {
      label: intl.formatMessage(messages.roleAuthor),
      value: GROUP_AUTHOR,
      description: intl.formatMessage(messages.roleAuthorDescription),
    },
    {
      label: intl.formatMessage(messages.roleReviewer),
      value: GROUP_REVIEWER,
      description: intl.formatMessage(messages.roleReviewerDescription),
    },
    {
      label: intl.formatMessage(messages.roleAnnotator),
      value: GROUP_ANNOTATOR,
      description: intl.formatMessage(messages.roleAnnotatorDescription),
    },
    {
      label: intl.formatMessage(messages.roleViewer),
      value: GROUP_VIEWER,
      description: intl.formatMessage(messages.roleViewerDescription),
    },
  ];

  const configVersionOptions = useMemo(() => {
    return [...versions]
      .sort((a, b) => a.versionName.localeCompare(b.versionName, intl.locale, { numeric: true, sensitivity: 'base' }))
      .map((v) => ({
        label: v.isActive ? intl.formatMessage(messages.versionActive, { name: v.versionName }) : v.versionName,
        value: v.versionName,
      }));
  }, [versions, intl]);

  // The chosen profiles as options of the current list; a value the list does not hold keeps an
  // option of its own: the no-tenant marker its message (never shown as though it were a profile
  // name), any other value its name.
  const scopeOptions = (values: readonly string[]): readonly { label: string; value: string }[] =>
    values.map(
      (value) =>
        configVersionOptions.find((option) => option.value === value) ?? {
          label: value === NO_TENANT_GRANTED ? intl.formatMessage(messages.noTenantOption) : value,
          value,
        },
    );
  const chosenValues = (options: readonly { value?: string }[]): string[] =>
    options.flatMap((option) => (option.value === undefined ? [] : [option.value]));

  const validateEmail = useCallback(
    (emailValue: string): string => {
      if (!emailValue) {
        return '';
      }
      const emailPattern = /^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$/;
      if (!emailPattern.test(emailValue)) {
        return intl.formatMessage(messages.emailInvalid);
      }
      if (allowedDomains.length > 0) {
        const domain = emailValue.split('@')[1]?.toLowerCase();
        if (!allowedDomains.includes(domain)) {
          return intl.formatMessage(messages.emailDomainNotAllowed, { domains: allowedDomains.join(', ') });
        }
      }
      return '';
    },
    [allowedDomains, intl],
  );

  const handleEmailChange = ({ detail }: { detail: { value: string } }): void => {
    setEmail(detail.value);
    setEmailError(validateEmail(detail.value));
  };

  /**
   * Test sets available to assign as an Annotator's scope. Loaded when the
   * create/edit modal opens rather than on mount, since only the Annotator persona
   * needs it.
   */
  const loadTestSets = useCallback(async () => {
    if (!awsConfig) return;
    try {
      const client = generateClient();
      const result = await client.graphql({ query: getTestSets });
      const sets = (result.data?.getTestSets ?? []) as Array<{ id?: string | null; name?: string | null } | null>;
      setTestSetOptions(
        sets.filter((t): t is { id: string; name?: string | null } => Boolean(t?.id)).map((t) => ({ label: t.name || t.id, value: t.id })),
      );
    } catch (err) {
      logger.warn('Could not load test sets for annotator scope:', err);
    }
  }, [awsConfig]);

  const loadUsers = useCallback(
    async (showRefreshing = false) => {
      if (!awsConfig) {
        logger.debug('AWS config not ready, skipping loadUsers');
        return;
      }

      if (showRefreshing) {
        setRefreshing(true);
      } else {
        setLoading(true);
      }
      setError('');

      try {
        const client = generateClient();
        logger.debug('Loading users...');
        const result = await client.graphql({ query: listUsers });
        const usersList =
          (((result as { data: Record<string, unknown> }).data?.listUsers as Record<string, unknown>)?.users as User[]) || [];
        logger.debug(`Loaded ${usersList.length} users`);
        setUsers(usersList);
      } catch (err) {
        logger.error('Failed to load users:', err);
        setError(intl.formatMessage(messages.loadUsersFailed, { error: getErrorMessage(err, intl) }));
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [awsConfig, intl],
  );

  const createUser = async () => {
    if (!email) {
      setError(intl.formatMessage(messages.emailRequired));
      return;
    }

    const validationError = validateEmail(email);
    if (validationError) {
      setEmailError(validationError);
      return;
    }

    if (!awsConfig) {
      setError(intl.formatMessage(messages.configNotReady));
      return;
    }

    setLoading(true);
    setError('');
    setSuccess('');

    try {
      const client = generateClient();
      const allowedConfigVersions = !externalGrants && selectedConfigVersions.length > 0 ? [...selectedConfigVersions] : undefined;
      const allowedTestSets = selectedTestSets.length > 0 ? selectedTestSets.map((opt) => opt.value) : undefined;
      logger.debug('Creating user:', { email, persona, allowedConfigVersions, allowedTestSets });
      await client.graphql({
        query: createUserMutation,
        variables: { email, persona, allowedConfigVersions, allowedTestSets },
      });

      logger.debug('User created successfully');
      setSuccess(intl.formatMessage(messages.userCreated, { email }));
      setShowCreateModal(false);
      setEmail('');
      setPersona(GROUP_REVIEWER);
      setSelectedConfigVersions([]);
      setSelectedTestSets([]);
      await loadUsers();
    } catch (err) {
      logger.error('Failed to create user:', err);
      setError(intl.formatMessage(messages.createFailed, { error: getErrorMessage(err, intl) }));
    } finally {
      setLoading(false);
    }
  };

  const handleEditScope = (user: User) => {
    setError('');
    setEditingUser(user);
    // Pre-populate with current scope
    const currentScope = user.allowedConfigVersions?.filter((v): v is string => v !== null) || [];
    setEditScopeVersions(currentScope);
    const currentTestSets = user.allowedTestSets?.filter((v): v is string => v !== null) || [];
    setEditScopeTestSets(currentTestSets.map((v) => ({ label: v, value: v })));
    setShowEditScopeModal(true);
    fetchVersions();
    if (testSetScopeApplies(user)) loadTestSets();
  };

  const saveEditScope = async () => {
    if (!editingUser || !awsConfig) return;

    setLoading(true);
    setError('');
    setSuccess('');

    try {
      const client = generateClient();
      const allowedConfigVersions = editScopeVersions.length > 0 ? [...editScopeVersions] : null;
      // Only send the test-set axis when it applies (the user holds Annotator): the resolver treats an
      // argument's *presence* as "change this axis", so sending null for a
      // user it does not apply to would clear a scope that was never shown.
      // The config-profile axis is sent only when an Admin owns it: its presence
      // means "change this axis", which the server refuses under external grants.
      const variables: Record<string, unknown> = externalGrants
        ? { userId: editingUser.userId }
        : { userId: editingUser.userId, allowedConfigVersions };
      if (testSetScopeApplies(editingUser)) {
        variables.allowedTestSets = editScopeTestSets.length > 0 ? editScopeTestSets.map((opt) => opt.value) : null;
      }
      logger.debug('Updating user scope:', variables);
      await client.graphql({
        query: updateUserMutation,
        variables,
      });

      logger.debug('User scope updated successfully');
      setSuccess(intl.formatMessage(messages.scopeUpdated, { email: editingUser.email }));
      setShowEditScopeModal(false);
      await loadUsers();
    } catch (err) {
      logger.error('Failed to update user scope:', err);
      setError(intl.formatMessage(messages.updateScopeFailed, { error: getErrorMessage(err, intl) }));
    } finally {
      setLoading(false);
    }
  };

  const deleteUser = async (userId: string, userEmail: string): Promise<void> => {
    if (!awsConfig) {
      setDeleteOpen(false);
      setError(intl.formatMessage(messages.configNotReady));
      return;
    }

    setLoading(true);
    setDeleting(true);
    setError('');
    setSuccess('');

    try {
      const client = generateClient();
      logger.debug('Deleting user:', userId);
      await client.graphql({
        query: deleteUserMutation,
        variables: { userId },
      });

      logger.debug('User deleted successfully');
      setSuccess(intl.formatMessage(messages.userDeleted, { email: userEmail }));
      await loadUsers();
    } catch (err) {
      logger.error('Failed to delete user:', err);
      setError(intl.formatMessage(messages.deleteFailed, { error: getErrorMessage(err, intl) }));
    } finally {
      setLoading(false);
      setDeleting(false);
      // Closed once the call settles, so its Delete button shows the call running.
      setDeleteOpen(false);
    }
  };

  const handleCreateModalClose = () => {
    setShowCreateModal(false);
    setEmail('');
    setPersona(GROUP_REVIEWER);
    setSelectedConfigVersions([]);
    setError('');
    setEmailError('');
  };

  const handleCreateModalOpen = () => {
    // Cleared on open so that an earlier page-level error is not shown inside the
    // modal as though it were about this form.
    setError('');
    setShowCreateModal(true);
    fetchVersions();
    loadTestSets();
  };

  const handleEditScopeModalClose = () => {
    setError('');
    setShowEditScopeModal(false);
  };

  const handleRefresh = () => {
    loadUsers(true);
  };

  // Load users when awsConfig becomes available and user is admin
  useEffect(() => {
    if (awsConfig && isAdmin && !roleLoading) {
      loadUsers();
      loadTenants();
    }
  }, [awsConfig, isAdmin, roleLoading, loadUsers, loadTenants]);

  // Show loading if AWS config or role is not ready
  if (!awsConfig || roleLoading) {
    return (
      <Container>
        <Box textAlign="center" padding="xxl">
          <StatusIndicator type="loading">{intl.formatMessage(messages.pageLoading)}</StatusIndicator>
        </Box>
      </Container>
    );
  }

  if (!isAdmin) {
    return (
      <Container>
        <Alert type="error">{intl.formatMessage(messages.accessDenied)}</Alert>
      </Container>
    );
  }

  const formatConfigVersions = (userVersions: (string | null)[] | null | undefined, user?: User): React.ReactNode => {
    if (userVersions && userVersions.length === 1 && userVersions[0] === NO_TENANT_GRANTED) {
      return <Badge color="red">{intl.formatMessage(messages.noTenantBadge)}</Badge>;
    }
    // Only while a grant source owns the scope: a row granted before the stack returned
    // to Manual can still carry the tenant, and showing it would hide the real scope.
    if (user?.scopeTenant && externalGrants) {
      return (
        <SpaceBetween direction="horizontal" size="xxs">
          <Badge color="blue">{intl.formatMessage(messages.tenantBadge, { tenant: user.scopeTenant })}</Badge>
          <Box color="text-body-secondary" fontSize="body-s">
            {intl.formatMessage(user.scopeSource === 'idp' ? messages.viaIdentityProvider : messages.viaEntitlementPush)}
          </Box>
        </SpaceBetween>
      );
    }
    if (!userVersions || userVersions.length === 0) {
      return (
        <Box color="text-body-secondary">
          <em>{intl.formatMessage(messages.allVersions)}</em>
        </Box>
      );
    }
    const validVersions = userVersions.filter((v): v is string => v !== null);
    return (
      <SpaceBetween direction="horizontal" size="xxs">
        {validVersions.map((v) => (
          <Badge key={v} color="blue">
            {v}
          </Badge>
        ))}
      </SpaceBetween>
    );
  };

  // The role and the status as their columns show them, so each sorts by its label in the UI's
  // language rather than by the stored Cognito group name or status code.
  const roleLabel = (item: User): string => {
    const roleName = ROLE_NAMES[item.persona];
    return roleName ? intl.formatMessage(roleName) : item.persona;
  };
  const statusLabel = (item: User): string =>
    !item.status || item.status === 'active' ? intl.formatMessage(messages.statusActive) : item.status;

  const columnDefinitions = [
    {
      id: 'email',
      header: intl.formatMessage(messages.emailColumn),
      cell: (item: User) => item.email,
      sortingField: 'email',
    },
    {
      id: 'persona',
      header: intl.formatMessage(messages.roleColumn),
      cell: (item: User) => {
        const colorMap: Record<string, string> = {
          Admin: 'text-status-info',
          Author: 'text-status-success',
          Reviewer: 'text-body-default',
          Annotator: 'text-status-warning',
          Viewer: 'text-body-secondary',
        };
        return <Box {...({ color: colorMap[item.persona] || 'text-body-default' } as Record<string, unknown>)}>{roleLabel(item)}</Box>;
      },
      sortingField: 'persona',
      sortingComparator: compareByShownText(roleLabel, intl.locale, (item) => item.persona),
    },
    {
      id: 'allowedConfigVersions',
      // The two scope headers may wrap. In French (« Périmètre des profils », « Périmètre des jeux de
      // tests ») they made the table 1,436 px wide at 1,600 px with the navigation open, in a 1,191 px
      // box, and pushed the Actions column out of view; the English (1,203 px) fitted but for 12 px.
      header: <span style={WRAPPING_HEADER}>{intl.formatMessage(messages.configScopeColumn)}</span>,
      cell: (item: User) => formatConfigVersions(item.allowedConfigVersions, item),
    },
    {
      id: 'allowedTestSets',
      header: <span style={WRAPPING_HEADER}>{intl.formatMessage(messages.testSetScopeColumn)}</span>,
      cell: (item: User) => {
        // Only meaningful for a user who holds Annotator; for every other role the axis is unused,
        // and rendering "All test sets" would wrongly imply they can annotate.
        if (!testSetScopeApplies(item)) {
          return (
            <Box color="text-body-secondary">
              <em>—</em>
            </Box>
          );
        }
        const sets = (item.allowedTestSets ?? []).filter((v): v is string => v !== null);
        if (sets.length === 0) {
          // Not a warning: an Annotator with no test set works only the Production
          // review queues that list them, which is a supported configuration.
          return <Box color="text-body-secondary">{intl.formatMessage(messages.testSetsNoneCell)}</Box>;
        }
        return (
          <SpaceBetween direction="horizontal" size="xxs">
            {sets.map((t) => (
              <Badge key={t} color="green">
                {t}
              </Badge>
            ))}
          </SpaceBetween>
        );
      },
    },
    {
      id: 'status',
      header: intl.formatMessage(messages.statusColumn),
      // Only 'active' is a known status; any other value is shown as stored.
      cell: (item: User) => <StatusIndicator type={item.status === 'active' ? 'success' : 'stopped'}>{statusLabel(item)}</StatusIndicator>,
      sortingField: 'status',
      sortingComparator: compareByShownText(statusLabel, intl.locale, (item) => item.status ?? ''),
    },
    {
      id: 'createdAt',
      header: intl.formatMessage(messages.createdColumn),
      cell: (item: User) => (item.createdAt ? formatDate(new Date(item.createdAt)) : intl.formatMessage(messages.notAvailable)),
      sortingField: 'createdAt',
    },
    {
      id: 'actions',
      header: intl.formatMessage(messages.actionsColumn),
      // « Modifier le » on one line (75.5 px in the button's font, plus 40 for the button's padding, 40 for the
      // cell's and 4): « Modifier le périmètre » then takes two lines, with « Supprimer » under it. Narrower, the
      // column wrapped its header and buttons one letter per line. At 240, where both English buttons fit on one
      // line, the French table needed 1,215 px for 17 users in its 1,161 px box with the navigation open, and
      // pushed Actions past the edge; at 160 it needs 1,135.
      minWidth: 160,
      cell: (item: User) => (
        <SpaceBetween direction="horizontal" size="xs">
          {item.persona !== GROUP_ADMIN && (
            <Button variant="link" onClick={() => handleEditScope(item)} disabled={loading || refreshing}>
              {intl.formatMessage(messages.editScope)}
            </Button>
          )}
          <Button
            variant="link"
            onClick={() => {
              setDeletingUser(item);
              setDeleteOpen(true);
            }}
            disabled={loading || refreshing}
            ariaLabel={intl.formatMessage(messages.deleteAriaLabel, { email: item.email })}
          >
            {intl.formatMessage(messages.deleteRow)}
          </Button>
        </SpaceBetween>
      ),
    },
  ];

  return (
    <Container
      header={
        <Header
          variant="h1"
          actions={
            <SpaceBetween direction="horizontal" size="xs">
              <Button iconName="refresh" onClick={handleRefresh} loading={refreshing} disabled={loading}>
                {intl.formatMessage(messages.refresh)}
              </Button>
              <Button variant="primary" onClick={handleCreateModalOpen} disabled={loading || refreshing}>
                {intl.formatMessage(messages.createUserButton)}
              </Button>
            </SpaceBetween>
          }
        >
          {intl.formatMessage(messages.pageTitle)}
        </Header>
      }
    >
      <SpaceBetween size="l">
        {error && (
          <Alert type="error" dismissible onDismiss={() => setError('')}>
            {error}
          </Alert>
        )}

        {success && (
          <Alert type="success" dismissible onDismiss={() => setSuccess('')}>
            {success}
          </Alert>
        )}

        <Table
          {...collectionProps}
          columnDefinitions={columnDefinitions}
          items={sortedUsers}
          loading={loading}
          loadingText={intl.formatMessage(messages.tableLoading)}
          sortingDisabled={loading || refreshing}
          empty={
            <Box textAlign="center" color="inherit">
              <Box variant="strong" textAlign="center" color="inherit">
                {intl.formatMessage(messages.tableEmptyTitle)}
              </Box>
              <Box variant="p" padding={{ bottom: 's' }} textAlign="center" color="inherit">
                {intl.formatMessage(messages.tableEmptyBody)}
              </Box>
              <Button onClick={handleCreateModalOpen}>{intl.formatMessage(messages.tableEmptyCreate)}</Button>
            </Box>
          }
          header={
            <Header counter={`(${intl.formatNumber(users.length)})`} description={intl.formatMessage(messages.tableDescription)}>
              {intl.formatMessage(messages.tableTitle)}
            </Header>
          }
        />

        {/* Create User Modal */}
        <Modal
          visible={showCreateModal}
          onDismiss={handleCreateModalClose}
          header={intl.formatMessage(messages.createTitle)}
          footer={
            <Box float="right">
              <SpaceBetween direction="horizontal" size="xs">
                <Button variant="link" onClick={handleCreateModalClose}>
                  {intl.formatMessage(messages.createCancel)}
                </Button>
                <Button variant="primary" onClick={createUser} loading={loading}>
                  {intl.formatMessage(messages.createSubmit)}
                </Button>
              </SpaceBetween>
            </Box>
          }
        >
          <Form>
            <SpaceBetween size="l">
              {/* Repeated inside the modal, because a failed create leaves the modal
                  open over the page-level alert. A server refusal -- for example a
                  scope that spans two tenants -- names what to change, so it has
                  to be visible where the admin is looking. */}
              {error && <Alert type="error">{error}</Alert>}
              <FormField
                label={intl.formatMessage(messages.createEmailLabel)}
                errorText={emailError}
                description={
                  allowedDomains.length > 0
                    ? intl.formatMessage(messages.createAllowedDomains, { domains: allowedDomains.join(', ') })
                    : intl.formatMessage(messages.createEmailDescription)
                }
                constraintText={allowedDomains.length > 0 ? intl.formatMessage(messages.createEmailConstraint) : ''}
              >
                <Input value={email} onChange={handleEmailChange} placeholder="user@example.com" type="email" />
              </FormField>
              <FormField
                label={intl.formatMessage(messages.createRoleLabel)}
                description={intl.formatMessage(messages.createRoleDescription)}
              >
                <Select
                  selectedOption={personaOptions.find((opt) => opt.value === persona) ?? null}
                  onChange={({ detail }) => setPersona(detail.selectedOption.value ?? '')}
                  options={personaOptions}
                />
              </FormField>
              <FormField
                label={<span>{intl.formatMessage(messages.createScopeLabel, { em: (chunks) => <em>{chunks}</em> })}</span>}
                description={externalGrants ? grantedByText : intl.formatMessage(messages.createScopeDescription, { emptyScopeMeaning })}
              >
                <Multiselect
                  disabled={externalGrants}
                  selectedOptions={scopeOptions(selectedConfigVersions)}
                  onChange={({ detail }) => setSelectedConfigVersions(chosenValues(detail.selectedOptions))}
                  options={configVersionOptions}
                  placeholder={selectedConfigVersions.length > 0 ? intl.formatMessage(messages.scopeChoosePlaceholder) : scopePlaceholder}
                  filteringType="auto"
                  tokenLimit={3}
                  deselectAriaLabel={(option) => intl.formatMessage(messages.removeToken, { name: option.label ?? option.value ?? '' })}
                />
              </FormField>
              {/* Optional: an annotator with no test set opens no test set and works
                  only the Production review queues that list them. */}
              {persona === GROUP_ANNOTATOR && (
                <FormField
                  label={<span>{intl.formatMessage(messages.testSetsLabelOptional, { em: (chunks) => <em>{chunks}</em> })}</span>}
                  description={intl.formatMessage(messages.testSetsCreateDescription)}
                  constraintText={selectedTestSets.length === 0 ? intl.formatMessage(messages.testSetsNoneNote) : undefined}
                >
                  <Multiselect
                    selectedOptions={selectedTestSets}
                    onChange={({ detail }) => setSelectedTestSets(detail.selectedOptions as { label: string; value: string }[])}
                    options={testSetOptions}
                    placeholder={intl.formatMessage(messages.testSetsPlaceholder)}
                    filteringType="auto"
                    tokenLimit={3}
                    deselectAriaLabel={(option) => intl.formatMessage(messages.removeToken, { name: option.label ?? option.value ?? '' })}
                    empty={intl.formatMessage(messages.testSetsEmpty)}
                  />
                </FormField>
              )}
            </SpaceBetween>
          </Form>
        </Modal>

        <Modal
          visible={deleteOpen}
          onDismiss={() => {
            if (!deleting) setDeleteOpen(false);
          }}
          header={intl.formatMessage(messages.deleteTitle)}
          footer={
            <Box float="right">
              <SpaceBetween direction="horizontal" size="xs">
                <Button variant="link" disabled={deleting} onClick={() => setDeleteOpen(false)}>
                  {intl.formatMessage(messages.deleteCancel)}
                </Button>
                <Button
                  variant="primary"
                  loading={deleting}
                  onClick={() => deletingUser && void deleteUser(deletingUser.userId, deletingUser.email)}
                >
                  {intl.formatMessage(messages.deleteConfirm)}
                </Button>
              </SpaceBetween>
            </Box>
          }
        >
          {deletingUser && intl.formatMessage(messages.deleteBody, { email: deletingUser.email })}
        </Modal>

        {/* Edit Scope Modal */}
        <Modal
          visible={showEditScopeModal}
          onDismiss={handleEditScopeModalClose}
          header={intl.formatMessage(messages.editTitle, { email: editingUser?.email ?? '' })}
          footer={
            <Box float="right">
              <SpaceBetween direction="horizontal" size="xs">
                <Button variant="link" onClick={handleEditScopeModalClose}>
                  {intl.formatMessage(messages.editCancel)}
                </Button>
                <Button variant="primary" onClick={saveEditScope} loading={loading}>
                  {intl.formatMessage(messages.editSave)}
                </Button>
              </SpaceBetween>
            </Box>
          }
        >
          <Form>
            <SpaceBetween size="l">
              {/* See the create modal: the refusal must be visible over the page. */}
              {error && <Alert type="error">{error}</Alert>}
              <FormField
                label={intl.formatMessage(messages.editScopeLabel)}
                description={externalGrants ? grantedByText : intl.formatMessage(messages.editScopeDescription, { emptyScopeMeaning })}
              >
                <Multiselect
                  disabled={externalGrants}
                  selectedOptions={scopeOptions(editScopeVersions)}
                  onChange={({ detail }) => setEditScopeVersions(chosenValues(detail.selectedOptions))}
                  options={configVersionOptions}
                  placeholder={editScopeVersions.length > 0 ? intl.formatMessage(messages.scopeChoosePlaceholder) : scopePlaceholder}
                  filteringType="auto"
                  tokenLimit={3}
                  deselectAriaLabel={(option) => intl.formatMessage(messages.removeToken, { name: option.label ?? option.value ?? '' })}
                />
              </FormField>
              {/* Shown to anyone holding Annotator; the no-test-set note below stays
                  Annotator-only, because it says the user works only the Production
                  queues that list them, which is not true of a higher role. */}
              {editingUser && testSetScopeApplies(editingUser) && (
                <FormField
                  label={intl.formatMessage(messages.testSetsLabel)}
                  description={intl.formatMessage(messages.testSetsEditDescription)}
                  constraintText={
                    editScopeTestSets.length === 0 && editingUser.persona === GROUP_ANNOTATOR
                      ? intl.formatMessage(messages.testSetsNoneNote)
                      : undefined
                  }
                >
                  <Multiselect
                    selectedOptions={editScopeTestSets}
                    onChange={({ detail }) => setEditScopeTestSets(detail.selectedOptions as { label: string; value: string }[])}
                    options={testSetOptions}
                    placeholder={intl.formatMessage(messages.testSetsPlaceholder)}
                    filteringType="auto"
                    tokenLimit={3}
                    deselectAriaLabel={(option) => intl.formatMessage(messages.removeToken, { name: option.label ?? option.value ?? '' })}
                    empty={intl.formatMessage(messages.testSetsEmpty)}
                  />
                </FormField>
              )}
            </SpaceBetween>
          </Form>
        </Modal>
      </SpaceBetween>
    </Container>
  );
};

export default UserManagementLayout;
