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
import useTenants, { NO_TENANT_GRANTED } from '../../hooks/use-tenants';
import {
  listUsers,
  createUser as createUserMutation,
  deleteUser as deleteUserMutation,
  updateUser as updateUserMutation,
  getTestSets,
} from '../../graphql/generated';
import { getErrorMessage } from '../../utils/errorUtils';
import { useFormatters } from '../../i18n/format';
import { testSetScopeApplies } from './testSetScope';

const logger = new ConsoleLogger('UserManagementLayout');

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
});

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
  const externalGrants = grantSource !== 'Manual';
  const grantedByText =
    grantSource === 'IdpClaim'
      ? "Granted by the identity provider's claim at each sign-in, not editable here."
      : grantSource === 'Api'
        ? 'Granted by an entitlement system through setUserTenant, not editable here.'
        : tenancyLoaded
          ? 'Who grants tenants on this stack could not be read, so scope is not editable here. Reload to try again.'
          : 'Checking who grants tenants on this stack…';
  // `null` when the mode could not be read (listTenants failed). The empty-scope
  // guidance is then stated for both modes rather than defaulting to Off's, which
  // would tell an Admin on a Strict stack the opposite of what an empty scope does.
  const emptyScopeMeaning =
    isolationMode === 'Strict'
      ? 'Strict tenant isolation is on, so a non-admin user with no scope sees no documents.'
      : isolationMode === 'Off'
        ? 'Leave empty for unrestricted access to all versions.'
        : 'The tenant isolation mode could not be read: an empty scope gives a non-admin user no documents under strict isolation, and every document otherwise.';
  const scopePlaceholder =
    isolationMode === 'Strict'
      ? 'No profiles (no access)'
      : isolationMode === 'Off'
        ? 'All profiles (unrestricted)'
        : 'No profiles selected';
  const { versions, fetchVersions } = useConfigurationVersions();
  const [users, setUsers] = useState<User[]>([]);
  const [loading, setLoading] = useState(false);
  const [refreshing, setRefreshing] = useState(false);
  const [showCreateModal, setShowCreateModal] = useState(false);
  const [showEditScopeModal, setShowEditScopeModal] = useState(false);
  const [editingUser, setEditingUser] = useState<User | null>(null);
  // The user the Delete dialog asks about; null while it is closed.
  const [deletingUser, setDeletingUser] = useState<User | null>(null);
  // True while the Delete dialog's own call runs; the dialog cannot be dismissed then.
  const [deleting, setDeleting] = useState(false);
  const [email, setEmail] = useState('');
  const [persona, setPersona] = useState('Reviewer');
  const [selectedConfigVersions, setSelectedConfigVersions] = useState<readonly { label: string; value: string }[]>([]);
  const [editScopeVersions, setEditScopeVersions] = useState<readonly { label: string; value: string }[]>([]);
  // Test-set scope for Annotators — a separate axis from config-version scope.
  const [selectedTestSets, setSelectedTestSets] = useState<readonly { label: string; value: string }[]>([]);
  const [editScopeTestSets, setEditScopeTestSets] = useState<readonly { label: string; value: string }[]>([]);
  const [testSetOptions, setTestSetOptions] = useState<{ label: string; value: string }[]>([]);
  const [error, setError] = useState('');
  const [success, setSuccess] = useState('');
  const [emailError, setEmailError] = useState('');

  const allowedDomains = useMemo(() => {
    const domains = ((settings as Record<string, unknown>)?.AllowedSignUpEmailDomains as string) || '';
    return domains
      ? domains
          .split(',')
          .map((d) => d.trim().toLowerCase())
          .filter(Boolean)
      : [];
  }, [settings]);

  const personaOptions = [
    { label: 'Admin', value: 'Admin', description: 'Full access to all operations including user management' },
    { label: 'Author', value: 'Author', description: 'Read + write access to documents, configuration, tests, discovery' },
    {
      label: 'Reviewer',
      value: 'Reviewer',
      description: 'Works Production review queues, with filtered document visibility. No Test Studio access',
    },
    {
      label: 'Annotator',
      value: 'Annotator',
      description:
        'Labels the Test Studio sets assigned to them and works the Production queues they are eligible for — sees only Home (Inbox, Tasks, Queues)',
    },
    { label: 'Viewer', value: 'Viewer', description: 'Read-only access to documents, configuration, and agent chat' },
  ];

  const configVersionOptions = useMemo(() => {
    return [...versions]
      .sort((a, b) => a.versionName.localeCompare(b.versionName, undefined, { numeric: true, sensitivity: 'base' }))
      .map((v) => ({
        label: v.versionName + (v.isActive ? ' (active)' : ''),
        value: v.versionName,
      }));
  }, [versions]);

  const validateEmail = useCallback(
    (emailValue: string): string => {
      if (!emailValue) {
        return '';
      }
      const emailPattern = /^[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}$/;
      if (!emailPattern.test(emailValue)) {
        return 'Invalid email format';
      }
      if (allowedDomains.length > 0) {
        const domain = emailValue.split('@')[1]?.toLowerCase();
        if (!allowedDomains.includes(domain)) {
          return `Email domain must be one of: ${allowedDomains.join(', ')}`;
        }
      }
      return '';
    },
    [allowedDomains],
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
        setError(`Failed to load users: ${getErrorMessage(err)}`);
      } finally {
        setLoading(false);
        setRefreshing(false);
      }
    },
    [awsConfig],
  );

  const createUser = async () => {
    if (!email) {
      setError('Email is required');
      return;
    }

    const validationError = validateEmail(email);
    if (validationError) {
      setEmailError(validationError);
      return;
    }

    if (!awsConfig) {
      setError('Configuration not ready');
      return;
    }

    setLoading(true);
    setError('');
    setSuccess('');

    try {
      const client = generateClient();
      const allowedConfigVersions =
        !externalGrants && selectedConfigVersions.length > 0 ? selectedConfigVersions.map((opt) => opt.value) : undefined;
      const allowedTestSets = selectedTestSets.length > 0 ? selectedTestSets.map((opt) => opt.value) : undefined;
      logger.debug('Creating user:', { email, persona, allowedConfigVersions, allowedTestSets });
      await client.graphql({
        query: createUserMutation,
        variables: { email, persona, allowedConfigVersions, allowedTestSets },
      });

      logger.debug('User created successfully');
      setSuccess(`User ${email} created successfully`);
      setShowCreateModal(false);
      setEmail('');
      setPersona('Reviewer');
      setSelectedConfigVersions([]);
      setSelectedTestSets([]);
      await loadUsers();
    } catch (err) {
      logger.error('Failed to create user:', err);
      setError(`Failed to create user: ${getErrorMessage(err)}`);
    } finally {
      setLoading(false);
    }
  };

  const handleEditScope = (user: User) => {
    setError('');
    setEditingUser(user);
    // Pre-populate with current scope
    const currentScope = user.allowedConfigVersions?.filter((v): v is string => v !== null) || [];
    setEditScopeVersions(
      currentScope.map((v) => ({
        // The no-tenant marker is never shown as though it were a profile name.
        label: v === NO_TENANT_GRANTED ? 'No tenant granted' : v,
        value: v,
      })),
    );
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
      const allowedConfigVersions = editScopeVersions.length > 0 ? editScopeVersions.map((opt) => opt.value) : null;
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
      setSuccess(`Scope updated for ${editingUser.email}`);
      setShowEditScopeModal(false);
      setEditingUser(null);
      setEditScopeVersions([]);
      setEditScopeTestSets([]);
      await loadUsers();
    } catch (err) {
      logger.error('Failed to update user scope:', err);
      setError(`Failed to update scope: ${getErrorMessage(err)}`);
    } finally {
      setLoading(false);
    }
  };

  const deleteUser = async (userId: string, userEmail: string): Promise<void> => {
    if (!awsConfig) {
      setDeletingUser(null);
      setError('Configuration not ready');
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
      setSuccess(`User ${userEmail} deleted successfully`);
      await loadUsers();
    } catch (err) {
      logger.error('Failed to delete user:', err);
      setError(`Failed to delete user: ${getErrorMessage(err)}`);
    } finally {
      setLoading(false);
      setDeleting(false);
      // Closed once the call settles, so its Delete button shows the call running.
      setDeletingUser(null);
    }
  };

  const handleCreateModalClose = () => {
    setShowCreateModal(false);
    setEmail('');
    setPersona('Reviewer');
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
    setEditingUser(null);
    setEditScopeVersions([]);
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
          <StatusIndicator type="loading">Loading user management...</StatusIndicator>
        </Box>
      </Container>
    );
  }

  if (!isAdmin) {
    return (
      <Container>
        <Alert type="error">Access Denied: You must be an administrator to access User Management.</Alert>
      </Container>
    );
  }

  const formatConfigVersions = (userVersions: (string | null)[] | null | undefined, user?: User): React.ReactNode => {
    if (userVersions && userVersions.length === 1 && userVersions[0] === NO_TENANT_GRANTED) {
      return <Badge color="red">No tenant granted</Badge>;
    }
    // Only while a grant source owns the scope: a row granted before the stack returned
    // to Manual can still carry the tenant, and showing it would hide the real scope.
    if (user?.scopeTenant && externalGrants) {
      return (
        <SpaceBetween direction="horizontal" size="xxs">
          <Badge color="blue">Tenant: {user.scopeTenant}</Badge>
          <Box color="text-body-secondary" fontSize="body-s">
            via {user.scopeSource === 'idp' ? 'identity provider' : 'entitlement push'}
          </Box>
        </SpaceBetween>
      );
    }
    if (!userVersions || userVersions.length === 0) {
      return (
        <Box color="text-body-secondary">
          <em>All versions</em>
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

  const columnDefinitions = [
    {
      id: 'email',
      header: 'Email',
      cell: (item: User) => item.email,
      sortingField: 'email',
    },
    {
      id: 'persona',
      header: 'Role',
      cell: (item: User) => {
        const colorMap: Record<string, string> = {
          Admin: 'text-status-info',
          Author: 'text-status-success',
          Reviewer: 'text-body-default',
          Annotator: 'text-status-warning',
          Viewer: 'text-body-secondary',
        };
        return <Box {...({ color: colorMap[item.persona] || 'text-body-default' } as Record<string, unknown>)}>{item.persona}</Box>;
      },
      sortingField: 'persona',
    },
    {
      id: 'allowedConfigVersions',
      header: 'Config Profile Scope',
      cell: (item: User) => formatConfigVersions(item.allowedConfigVersions, item),
    },
    {
      id: 'allowedTestSets',
      header: 'Test Set Scope',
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
      header: 'Status',
      cell: (item: User) => (
        <StatusIndicator type={item.status === 'active' ? 'success' : 'stopped'}>{item.status || 'active'}</StatusIndicator>
      ),
      sortingField: 'status',
    },
    {
      id: 'createdAt',
      header: 'Created',
      cell: (item: User) => (item.createdAt ? formatDate(new Date(item.createdAt)) : 'N/A'),
      sortingField: 'createdAt',
    },
    {
      id: 'actions',
      header: intl.formatMessage(messages.actionsColumn),
      // Wide enough for both buttons on one line; narrower, the column wrapped its
      // header and buttons one letter per line.
      minWidth: 240,
      cell: (item: User) => (
        <SpaceBetween direction="horizontal" size="xs">
          {item.persona !== 'Admin' && (
            <Button variant="link" onClick={() => handleEditScope(item)} disabled={loading || refreshing}>
              {intl.formatMessage(messages.editScope)}
            </Button>
          )}
          <Button
            variant="link"
            onClick={() => setDeletingUser(item)}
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
                Refresh
              </Button>
              <Button variant="primary" onClick={handleCreateModalOpen} disabled={loading || refreshing}>
                Create User
              </Button>
            </SpaceBetween>
          }
        >
          User Management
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
          columnDefinitions={columnDefinitions}
          items={users}
          loading={loading}
          loadingText="Loading users..."
          sortingDisabled={loading || refreshing}
          empty={
            <Box textAlign="center" color="inherit">
              <Box variant="strong" textAlign="center" color="inherit">
                No users found
              </Box>
              <Box variant="p" padding={{ bottom: 's' }} textAlign="center" color="inherit">
                Create your first user to get started.
              </Box>
              <Button onClick={handleCreateModalOpen}>Create User</Button>
            </Box>
          }
          header={
            <Header counter={`(${users.length})`} description="Manage users and their roles in the system">
              Users
            </Header>
          }
        />

        {/* Create User Modal */}
        <Modal
          visible={showCreateModal}
          onDismiss={handleCreateModalClose}
          header="Create New User"
          footer={
            <Box float="right">
              <SpaceBetween direction="horizontal" size="xs">
                <Button variant="link" onClick={handleCreateModalClose}>
                  Cancel
                </Button>
                <Button variant="primary" onClick={createUser} loading={loading}>
                  Create User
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
                label="Email Address"
                errorText={emailError}
                description={
                  allowedDomains.length > 0
                    ? `Allowed domains: ${allowedDomains.join(', ')}`
                    : 'User will receive an email with temporary password'
                }
                constraintText={allowedDomains.length > 0 ? 'Email must use an allowed domain' : ''}
              >
                <Input value={email} onChange={handleEmailChange} placeholder="user@example.com" type="email" />
              </FormField>
              <FormField label="Role" description="Select the role that defines what this user can access and modify">
                <Select
                  selectedOption={personaOptions.find((opt) => opt.value === persona) ?? null}
                  onChange={({ detail }) => setPersona(detail.selectedOption.value ?? '')}
                  options={personaOptions}
                />
              </FormField>
              <FormField
                label={
                  <span>
                    Configuration Profile Scope <em>- optional</em>
                  </span>
                }
                description={externalGrants ? grantedByText : `Restrict this user to specific configuration profiles. ${emptyScopeMeaning}`}
              >
                <Multiselect
                  disabled={externalGrants}
                  selectedOptions={selectedConfigVersions}
                  onChange={({ detail }) => setSelectedConfigVersions(detail.selectedOptions as { label: string; value: string }[])}
                  options={configVersionOptions}
                  placeholder={selectedConfigVersions.length > 0 ? intl.formatMessage(messages.scopeChoosePlaceholder) : scopePlaceholder}
                  filteringType="auto"
                  tokenLimit={3}
                  deselectAriaLabel={(option) => intl.formatMessage(messages.removeToken, { name: option.label ?? option.value ?? '' })}
                />
              </FormField>
              {/* Optional: an annotator with no test set opens no test set and works
                  only the Production review queues that list them. */}
              {persona === 'Annotator' && (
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
          visible={deletingUser != null}
          onDismiss={() => {
            if (!deleting) setDeletingUser(null);
          }}
          header={intl.formatMessage(messages.deleteTitle)}
          footer={
            <Box float="right">
              <SpaceBetween direction="horizontal" size="xs">
                <Button variant="link" disabled={deleting} onClick={() => setDeletingUser(null)}>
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
          header={`Edit access scope — ${editingUser?.email ?? ''}`}
          footer={
            <Box float="right">
              <SpaceBetween direction="horizontal" size="xs">
                <Button variant="link" onClick={handleEditScopeModalClose}>
                  Cancel
                </Button>
                <Button variant="primary" onClick={saveEditScope} loading={loading}>
                  Save Scope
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
                label="Configuration Profile Scope"
                description={
                  externalGrants ? grantedByText : `Select which configuration profiles this user can access. ${emptyScopeMeaning}`
                }
              >
                <Multiselect
                  disabled={externalGrants}
                  selectedOptions={editScopeVersions}
                  onChange={({ detail }) => setEditScopeVersions(detail.selectedOptions as { label: string; value: string }[])}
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
                    editScopeTestSets.length === 0 && editingUser.persona === 'Annotator'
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
