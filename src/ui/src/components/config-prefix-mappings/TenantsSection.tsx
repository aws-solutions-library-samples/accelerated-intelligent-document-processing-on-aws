// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { defineMessages, FormattedMessage, useIntl, type MessageDescriptor, type MessageTag, type NoMessageValues } from 'react-intl';
import {
  Alert,
  AttributeEditor,
  Badge,
  Box,
  Button,
  Container,
  Form,
  FormField,
  Header,
  Input,
  Modal,
  SpaceBetween,
  Table,
  Textarea,
} from '@cloudscape-design/components';

import useTenants, { GRANT_IDP_CLAIM, GRANT_MANUAL, ISOLATION_OFF, ISOLATION_STRICT, Tenant } from '../../hooks/use-tenants';
import { useFormatters } from '../../i18n/format';

/**
 * Tenant declarations, shown above the prefix mappings they constrain.
 *
 * A tenant ties a set of Input-bucket folders to a Configuration Profile name
 * pattern. Once declared, the server refuses any prefix mapping, tenant or user
 * scope that would cross a tenant boundary, and in strict isolation mode it also
 * refuses a document whose folder and profile belong to different tenants. All of
 * those checks are server-side; the hints in this form only catch typing mistakes
 * early, and every server refusal is shown verbatim because it names what to
 * change.
 */

/** Mirrors `TENANT_ID_RE` in `lib/idp_common_pkg/idp_common/config/tenants.py`. */
const TENANT_ID_RE = /^[a-z0-9][a-z0-9-]{0,62}$/;
/** Mirrors `PROFILE_PATTERN_RE` in the same module. */
const PROFILE_PATTERN_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,46}[-_.]\*$/;

const messages = defineMessages<{
  title: NoMessageValues;
  description: NoMessageValues;
  isolationBadge: { readonly mode: string };
  isolationStrict: NoMessageValues;
  isolationOff: NoMessageValues;
  refreshAria: NoMessageValues;
  create: NoMessageValues;
  grantedByIdpHeader: NoMessageValues;
  grantedByApiHeader: NoMessageValues;
  grantedByIdpBody: NoMessageValues;
  grantedByApiBody: NoMessageValues;
  strictHeader: NoMessageValues;
  strictBody: NoMessageValues;
  offHeader: NoMessageValues;
  offBody: NoMessageValues;
  loading: NoMessageValues;
  emptyTitle: NoMessageValues;
  emptyStrict: NoMessageValues;
  emptyOff: NoMessageValues;
  colTenant: NoMessageValues;
  colPrefixes: NoMessageValues;
  colPattern: NoMessageValues;
  colGrantedBy: NoMessageValues;
  colDescription: NoMessageValues;
  colUpdated: NoMessageValues;
  colActions: NoMessageValues;
  edit: NoMessageValues;
  delete: NoMessageValues;
  editAria: { readonly tenantId: string };
  deleteAria: { readonly tenantId: string };
  editTitle: { readonly tenantId: string };
  cancel: NoMessageValues;
  save: NoMessageValues;
  tenantIdLabel: NoMessageValues;
  tenantIdDescription: NoMessageValues;
  tenantIdPlaceholder: NoMessageValues;
  prefixesDescription: NoMessageValues;
  addPrefix: NoMessageValues;
  removePrefix: NoMessageValues;
  prefixLabel: NoMessageValues;
  prefixAria: { readonly number: number };
  noPrefixes: NoMessageValues;
  patternDescription: NoMessageValues;
  patternPlaceholder: NoMessageValues;
  grantedByDescription: NoMessageValues;
  descriptionHint: NoMessageValues;
  tenantIdRule: NoMessageValues;
  prefixLeadingSlash: NoMessageValues;
  prefixTrailingSlash: NoMessageValues;
  patternRule: NoMessageValues;
  deleteTitle: NoMessageValues;
  deleteBody: { readonly tenantId: string; readonly strong: MessageTag };
  deleteNoteMany: NoMessageValues;
  deleteNoteLast: NoMessageValues;
}>({
  title: {
    id: 'configPrefixMappings.tenants.title',
    defaultMessage: 'Tenants',
    description:
      'Header of the Tenants section at the top of the Prefix Mappings page. A tenant is a customer or team with its own folders and profiles.',
  },
  description: {
    id: 'configPrefixMappings.tenants.description',
    defaultMessage:
      'A tenant owns a set of Input-bucket folders and the Configuration Profiles whose names match its pattern. Mappings, tenants and user scopes that would cross a tenant boundary are refused when saved.',
    description: 'Explanation under the Tenants header on the Prefix Mappings page.',
  },
  isolationBadge: {
    id: 'configPrefixMappings.tenants.isolationBadge',
    defaultMessage: 'Isolation: {mode}',
    description:
      'Badge next to the Tenants header showing the stack’s tenant isolation mode. {mode} is the label of the mode: Strict or Off (or the stored value for an unknown mode). Short.',
  },
  isolationStrict: {
    id: 'configPrefixMappings.tenants.isolation.strict',
    defaultMessage: 'Strict',
    description:
      'Label of the stored tenant isolation value Strict, in the Isolation badge. English shows the stored value; a translation may spell it out. Short.',
  },
  isolationOff: {
    id: 'configPrefixMappings.tenants.isolation.off',
    defaultMessage: 'Off',
    description:
      'Label of the stored tenant isolation value Off, in the Isolation badge. English shows the stored value; a translation may spell it out. Short.',
  },
  refreshAria: {
    id: 'configPrefixMappings.tenants.refreshAria',
    defaultMessage: 'Refresh tenants',
    description: 'Screen-reader name of the icon-only button that reloads the tenant list.',
  },
  create: {
    id: 'configPrefixMappings.tenants.create',
    defaultMessage: 'Create tenant',
    description: 'Button, and title of the dialog it opens, that creates a tenant. Also the button in the empty tenant table. Short.',
  },
  grantedByIdpHeader: {
    id: 'configPrefixMappings.tenants.grantedByIdp.header',
    defaultMessage: 'Tenants are granted by the identity provider',
    description:
      'Header of an information box in the Tenants section, shown when the stack grants tenants from the identity provider’s claims.',
  },
  grantedByApiHeader: {
    id: 'configPrefixMappings.tenants.grantedByApi.header',
    defaultMessage: 'Tenants are granted by an entitlement system',
    description:
      'Header of an information box in the Tenants section, shown when the stack grants tenants through an entitlement system’s API.',
  },
  grantedByIdpBody: {
    id: 'configPrefixMappings.tenants.grantedByIdp.body',
    defaultMessage:
      "Users are granted a tenant at each sign-in from the identity provider's group or role claim, matched against each tenant's Granted by values. A user granted more than one tenant is granted none. Admins cannot edit scopes in User Management. This is set by the stack's TenantGrantSource parameter.",
    description:
      'Body of an information box in the Tenants section. Granted by is the name of a column of the tenant table and User Management a page name: translate them as those are. TenantGrantSource is a stack parameter: keep it.',
  },
  grantedByApiBody: {
    id: 'configPrefixMappings.tenants.grantedByApi.body',
    defaultMessage:
      "Users are granted a tenant by an entitlement system through setUserTenant or 'idp-cli tenancy set-user-tenant', using each tenant's ID. A user granted more than one tenant is granted none. Admins cannot edit scopes in User Management. This is set by the stack's TenantGrantSource parameter.",
    description:
      'Body of an information box in the Tenants section. setUserTenant and the quoted command are names to keep as they are. User Management is a page name. TenantGrantSource is a stack parameter: keep it.',
  },
  strictHeader: {
    id: 'configPrefixMappings.tenants.strict.header',
    defaultMessage: 'Strict tenant isolation is on',
    description: 'Header of an information box in the Tenants section, shown when the stack’s tenant isolation mode is Strict.',
  },
  strictBody: {
    id: 'configPrefixMappings.tenants.strict.body',
    defaultMessage:
      "Non-admin users with no configuration scope see no documents, and a document is processed only when its folder and its Configuration Profile belong to the same tenant. This is set by the stack's TenantIsolationMode parameter.",
    description: 'Body of the Strict isolation information box. TenantIsolationMode is a stack parameter name: keep it as it is.',
  },
  offHeader: {
    id: 'configPrefixMappings.tenants.off.header',
    defaultMessage: 'Tenant isolation mode is Off',
    description:
      'Header of an information box in the Tenants section, shown when the stack’s tenant isolation mode is Off. Off is the stored value, also shown in the Isolation badge.',
  },
  offBody: {
    id: 'configPrefixMappings.tenants.off.body',
    defaultMessage:
      'Tenant boundaries are checked when mappings, tenants and user scopes are saved, but uploads are not checked at ingest and users with no configuration scope still see every document. Update the stack with TenantIsolationMode set to Strict to enforce both.',
    description:
      'Body of the Off isolation information box. TenantIsolationMode is a stack parameter name and Strict one of its values: keep both as they are.',
  },
  loading: {
    id: 'configPrefixMappings.tenants.loading',
    defaultMessage: 'Loading tenants...',
    description: 'Shown in the tenant table while the list loads.',
  },
  emptyTitle: {
    id: 'configPrefixMappings.tenants.empty.title',
    defaultMessage: 'No tenants',
    description: 'Bold title shown in the tenant table when no tenant is declared.',
  },
  emptyStrict: {
    id: 'configPrefixMappings.tenants.empty.strict',
    defaultMessage:
      "No tenant boundary is checked yet, so uploads are processed as before, while users with no configuration scope see no documents. Once the first tenant is declared, every upload outside every tenant's prefixes is refused at ingest, so declare all of them before relying on it.",
    description: 'Explanation in the empty tenant table when the stack’s tenant isolation mode is Strict.',
  },
  emptyOff: {
    id: 'configPrefixMappings.tenants.empty.off',
    defaultMessage: 'Without tenants, prefix mappings and user scopes are not checked against any boundary.',
    description: 'Explanation in the empty tenant table when the stack’s tenant isolation mode is not Strict.',
  },
  colTenant: {
    id: 'configPrefixMappings.tenants.col.tenant',
    defaultMessage: 'Tenant',
    description: 'Column header of the tenant table: the tenant’s ID. Short.',
  },
  colPrefixes: {
    id: 'configPrefixMappings.tenants.col.prefixes',
    defaultMessage: 'Input prefixes',
    description:
      'Column header of the tenant table, and label of the prefixes field of the tenant form: the Input-bucket folders the tenant owns.',
  },
  colPattern: {
    id: 'configPrefixMappings.tenants.col.pattern',
    defaultMessage: 'Profile pattern',
    description:
      'Column header of the tenant table, and label of the pattern field of the tenant form: the name pattern of the Configuration Profiles the tenant owns.',
  },
  colGrantedBy: {
    id: 'configPrefixMappings.tenants.col.grantedBy',
    defaultMessage: 'Granted by',
    description:
      'Column header of the tenant table, and label of the field of the tenant form: the identity provider claim or entitlement values that grant the tenant to a user.',
  },
  colDescription: {
    id: 'configPrefixMappings.tenants.col.description',
    defaultMessage: 'Description',
    description: 'Column header of the tenant table, and label of the description field of the tenant form. Short.',
  },
  colUpdated: {
    id: 'configPrefixMappings.tenants.col.updated',
    defaultMessage: 'Last changed',
    description: 'Column header of the tenant table: when, and by whom, the tenant was last changed.',
  },
  colActions: {
    id: 'configPrefixMappings.tenants.col.actions',
    defaultMessage: 'Actions',
    description: 'Column header of the tenant table: the Edit and Delete links of each row. Short.',
  },
  edit: {
    id: 'configPrefixMappings.tenants.edit',
    defaultMessage: 'Edit',
    description: 'Link in a tenant row that opens the edit dialog. Short.',
  },
  delete: {
    id: 'configPrefixMappings.tenants.delete',
    defaultMessage: 'Delete',
    description: 'Link in a tenant row that opens the delete confirmation. Short.',
  },
  editAria: {
    id: 'configPrefixMappings.tenants.editAria',
    defaultMessage: 'Edit tenant {tenantId}',
    description: 'Screen-reader name of the Edit link in a tenant row. {tenantId} is the tenant’s ID, such as acme.',
  },
  deleteAria: {
    id: 'configPrefixMappings.tenants.deleteAria',
    defaultMessage: 'Delete tenant {tenantId}',
    description: 'Screen-reader name of the Delete link in a tenant row. {tenantId} is the tenant’s ID, such as acme.',
  },
  editTitle: {
    id: 'configPrefixMappings.tenants.editTitle',
    defaultMessage: 'Edit tenant {tenantId}',
    description: 'Title of the dialog that edits a tenant. {tenantId} is the tenant’s ID, such as acme.',
  },
  cancel: {
    id: 'configPrefixMappings.tenants.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the tenant form or the delete confirmation without saving. Short.',
  },
  save: {
    id: 'configPrefixMappings.tenants.save',
    defaultMessage: 'Save tenant',
    description: 'Button that saves the tenant form. Short.',
  },
  tenantIdLabel: {
    id: 'configPrefixMappings.tenants.form.tenantIdLabel',
    defaultMessage: 'Tenant ID',
    description: 'Label of the tenant ID field of the tenant form. Short.',
  },
  tenantIdDescription: {
    id: 'configPrefixMappings.tenants.form.tenantIdDescription',
    defaultMessage: 'An identifier rather than a display name. It cannot be changed after the tenant is created.',
    description: 'Help text under the Tenant ID field of the tenant form.',
  },
  tenantIdPlaceholder: {
    id: 'configPrefixMappings.tenants.form.tenantIdPlaceholder',
    defaultMessage: 'acme',
    description:
      'Example shown in the empty Tenant ID field: a tenant identifier (lowercase letters, digits and hyphens). Keep it as it is, or give an example of the same shape.',
  },
  prefixesDescription: {
    id: 'configPrefixMappings.tenants.form.prefixesDescription',
    defaultMessage:
      "Folders in the Input bucket that belong to this tenant, each ending in '/'. They must not overlap another tenant's folders.",
    description: 'Help text under the Input prefixes field of the tenant form. Keep the quoted slash as it is.',
  },
  addPrefix: {
    id: 'configPrefixMappings.tenants.form.addPrefix',
    defaultMessage: 'Add prefix',
    description: 'Button in the tenant form that adds a row for one more prefix. Short.',
  },
  removePrefix: {
    id: 'configPrefixMappings.tenants.form.removePrefix',
    defaultMessage: 'Remove',
    description: 'Button in the tenant form that removes one prefix row. Short.',
  },
  prefixLabel: {
    id: 'configPrefixMappings.tenants.form.prefix',
    defaultMessage: 'Prefix',
    description: 'Label of one prefix input row in the tenant form. Short.',
  },
  prefixAria: {
    id: 'configPrefixMappings.tenants.form.prefixAria',
    defaultMessage: 'Prefix {number}',
    description: 'Screen-reader name of a prefix input in the tenant form. {number} is its position in the list, starting at 1.',
  },
  noPrefixes: {
    id: 'configPrefixMappings.tenants.form.noPrefixes',
    defaultMessage: 'No prefixes',
    description: 'Shown in the tenant form when the list of prefixes is empty.',
  },
  patternDescription: {
    id: 'configPrefixMappings.tenants.form.patternDescription',
    defaultMessage:
      "Configuration Profiles whose names match this pattern belong to the tenant. Prefix mappings inside the tenant's folders must name one of them, and a user scoped to them is confined to this tenant.",
    description: 'Help text under the Profile pattern field of the tenant form.',
  },
  patternPlaceholder: {
    id: 'configPrefixMappings.tenants.form.patternPlaceholder',
    defaultMessage: 'acme-*',
    description:
      'Example shown in the empty Profile pattern field of the tenant form: a configuration profile name pattern (letters, digits, dots, hyphens or underscores, ending in -*, _* or .*). Keep it as it is, or give an example of the same shape.',
  },
  grantedByDescription: {
    id: 'configPrefixMappings.tenants.form.grantedByDescription',
    defaultMessage:
      "Optional, comma-separated. Values of the identity provider's group or role claim (for example an Entra app-role value such as tenant.acme) or entitlement names that grant this tenant when the stack's TenantGrantSource is IdpClaim or Api. A value may grant only one tenant.",
    description:
      'Help text under the Granted by field of the tenant form. TenantGrantSource is a stack parameter, IdpClaim and Api are its values, and tenant.acme is an example value: keep them as they are.',
  },
  descriptionHint: {
    id: 'configPrefixMappings.tenants.form.descriptionHint',
    defaultMessage: 'Optional.',
    description: 'Help text under the Description field of the tenant form: the field may stay empty. Short.',
  },
  tenantIdRule: {
    id: 'configPrefixMappings.tenants.rule.tenantId',
    defaultMessage: 'Lowercase letters, digits and hyphens only, starting with a letter or digit (at most 63).',
    description: 'Error under the Tenant ID field of the tenant form when the ID breaks the allowed format.',
  },
  prefixLeadingSlash: {
    id: 'configPrefixMappings.tenants.rule.prefixLeadingSlash',
    defaultMessage: "A prefix must not start with '/'. S3 keys do not.",
    description: 'Error under a prefix input of the tenant form when the prefix starts with a slash. Keep the quoted slash as it is.',
  },
  prefixTrailingSlash: {
    id: 'configPrefixMappings.tenants.rule.prefixTrailingSlash',
    defaultMessage: "A tenant prefix is a folder, so it must end in '/' — otherwise 'acme' would also cover 'acmecorp/'.",
    description:
      'Error under a prefix input of the tenant form when the prefix does not end with a slash. Keep the quoted slash and the example folder names as they are.',
  },
  patternRule: {
    id: 'configPrefixMappings.tenants.rule.pattern',
    defaultMessage:
      "Use a literal stem ending in '-', '_' or '.', then '*' — for example acme-*. 'acme*' would also match 'acmecorp-invoices'.",
    description:
      'Error under the Profile pattern field of the tenant form when the pattern breaks the allowed format. Keep the quoted characters and the example patterns as they are.',
  },
  deleteTitle: {
    id: 'configPrefixMappings.tenants.delete.title',
    defaultMessage: 'Delete tenant',
    description: 'Title of the dialog that confirms deleting a tenant, and the label of its confirm button. Short.',
  },
  deleteBody: {
    id: 'configPrefixMappings.tenants.delete.body',
    defaultMessage:
      'Tenant <strong>{tenantId}</strong> will no longer constrain the mappings and user scopes for its folders and profiles.',
    description: 'First paragraph of the delete tenant confirmation. {tenantId} is the tenant’s ID, such as acme.',
  },
  deleteNoteMany: {
    id: 'configPrefixMappings.tenants.delete.noteMany',
    defaultMessage:
      "Documents, prefix mappings and profiles are not changed. In strict isolation mode, new uploads under this tenant's folders are refused until they belong to a tenant again.",
    description: 'Second paragraph of the delete tenant confirmation, shown when other tenants remain.',
  },
  deleteNoteLast: {
    id: 'configPrefixMappings.tenants.delete.noteLast',
    defaultMessage:
      'Documents, prefix mappings and profiles are not changed. This is the last tenant, so once it is deleted no tenant boundary is checked at ingest at all.',
    description: 'Second paragraph of the delete tenant confirmation, shown when this is the only tenant left.',
  },
});

const strong = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;

interface FormState {
  tenantId: string;
  prefixes: string[];
  profilePattern: string;
  // Comma-separated in the form; stored as a list.
  grantedBy: string;
  description: string;
}

const EMPTY_FORM: FormState = { tenantId: '', prefixes: [''], profilePattern: '', grantedBy: '', description: '' };

const splitGrants = (value: string): string[] =>
  value
    .split(',')
    .map((v) => v.trim())
    .filter(Boolean);

/** The label of a stored isolation value; an unknown value shows as the server sent it. */
const isolationLabels: Record<string, MessageDescriptor> = {
  [ISOLATION_STRICT]: messages.isolationStrict,
  [ISOLATION_OFF]: messages.isolationOff,
};

// The rules return the message to show, not text: the page formats it for the current language.
const tenantIdError = (value: string): MessageDescriptor | null => (!value || TENANT_ID_RE.test(value) ? null : messages.tenantIdRule);

const prefixHint = (value: string): MessageDescriptor | null => {
  if (!value) return null;
  if (value.startsWith('/')) return messages.prefixLeadingSlash;
  if (!value.endsWith('/')) return messages.prefixTrailingSlash;
  return null;
};

const patternError = (value: string): MessageDescriptor | null => (!value || PROFILE_PATTERN_RE.test(value) ? null : messages.patternRule);

const TenantsSection = (): React.JSX.Element => {
  const intl = useIntl();
  const { tenants, isolationMode, grantSource, loading, error, setError, loadTenants, saveTenant, removeTenant } = useTenants();
  const { formatDateTime, formatNumber } = useFormatters();

  const [showForm, setShowForm] = useState(false);
  const [editingId, setEditingId] = useState<string | null>(null);
  const [form, setForm] = useState<FormState>(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  // The tenant the dialog names, and whether it is the last one, are kept after the dialog closes, until the next
  // open sets them: read from the list or emptied, the question blanks its name and its note turns from "others
  // remain" to "last tenant" once the reload shrinks the list, while the dialog still fades.
  const [deleting, setDeleting] = useState<Tenant | null>(null);
  const [deleteIsLast, setDeleteIsLast] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [deleteInFlight, setDeleteInFlight] = useState(false);

  useEffect(() => {
    loadTenants();
  }, [loadTenants]);

  const cleanedPrefixes = useMemo(() => form.prefixes.map((p) => p.trim()).filter(Boolean), [form.prefixes]);

  const formInvalid = useMemo(
    () =>
      !form.tenantId ||
      !!tenantIdError(form.tenantId) ||
      cleanedPrefixes.length === 0 ||
      cleanedPrefixes.some((p) => !!prefixHint(p)) ||
      !form.profilePattern ||
      !!patternError(form.profilePattern),
    [form, cleanedPrefixes],
  );

  const openCreate = useCallback(() => {
    setError(null);
    setForm(EMPTY_FORM);
    setEditingId(null);
    setShowForm(true);
  }, [setError]);

  const openEdit = useCallback(
    (tenant: Tenant) => {
      setError(null);
      setForm({
        tenantId: tenant.tenantId,
        prefixes: tenant.prefixes.length ? [...tenant.prefixes] : [''],
        profilePattern: tenant.profilePattern,
        grantedBy: (tenant.grantedBy ?? []).join(', '),
        description: tenant.description ?? '',
      });
      setEditingId(tenant.tenantId);
      setShowForm(true);
    },
    [setError],
  );

  const submit = useCallback(async () => {
    setSaving(true);
    const ok = await saveTenant({
      tenantId: form.tenantId,
      prefixes: cleanedPrefixes,
      profilePattern: form.profilePattern,
      grantedBy: splitGrants(form.grantedBy),
      description: form.description,
    });
    setSaving(false);
    if (!ok) return;
    setShowForm(false);
    await loadTenants();
  }, [form, cleanedPrefixes, saveTenant, loadTenants]);

  // Guarded for the reason the mapping delete is: a second click sends a second
  // delete, which the server answers "not found", so a delete that worked would
  // report as a failure.
  const confirmDelete = useCallback(async () => {
    if (!deleting || deleteInFlight) return;
    setDeleteInFlight(true);
    const ok = await removeTenant(deleting.tenantId);
    setDeleteInFlight(false);
    setDeleteOpen(false);
    if (ok) await loadTenants();
  }, [deleting, deleteInFlight, removeTenant, loadTenants]);

  const isolationLabel = (mode: string): string => {
    const descriptor = isolationLabels[mode];
    return descriptor ? intl.formatMessage(descriptor) : mode;
  };

  const columnDefinitions = [
    {
      id: 'tenantId',
      header: intl.formatMessage(messages.colTenant),
      cell: (t: Tenant) => <Box fontWeight="bold">{t.tenantId}</Box>,
    },
    {
      id: 'prefixes',
      header: intl.formatMessage(messages.colPrefixes),
      cell: (t: Tenant) => (
        <SpaceBetween size="xxs">
          {t.prefixes.map((p) => (
            <code key={p}>{p}</code>
          ))}
        </SpaceBetween>
      ),
    },
    {
      id: 'profilePattern',
      header: intl.formatMessage(messages.colPattern),
      cell: (t: Tenant) => <code>{t.profilePattern}</code>,
    },
    {
      id: 'grantedBy',
      header: intl.formatMessage(messages.colGrantedBy),
      cell: (t: Tenant) =>
        t.grantedBy && t.grantedBy.length ? (
          <SpaceBetween size="xxs">
            {t.grantedBy.map((g) => (
              <code key={g}>{g}</code>
            ))}
          </SpaceBetween>
        ) : (
          <Box color="text-body-secondary">—</Box>
        ),
    },
    {
      id: 'description',
      header: intl.formatMessage(messages.colDescription),
      cell: (t: Tenant) => t.description || <Box color="text-body-secondary">—</Box>,
    },
    {
      id: 'updated',
      header: intl.formatMessage(messages.colUpdated),
      cell: (t: Tenant) => (
        <SpaceBetween size="xxs">
          <Box fontSize="body-s">{t.updatedAt ? formatDateTime(new Date(t.updatedAt)) : '—'}</Box>
          <Box fontSize="body-s" color="text-body-secondary">
            {t.updatedBy ?? ''}
          </Box>
        </SpaceBetween>
      ),
    },
    {
      id: 'actions',
      header: intl.formatMessage(messages.colActions),
      cell: (t: Tenant) => (
        <SpaceBetween direction="horizontal" size="xs">
          <Button
            variant="inline-link"
            ariaLabel={intl.formatMessage(messages.editAria, { tenantId: t.tenantId })}
            onClick={() => openEdit(t)}
          >
            <FormattedMessage {...messages.edit} />
          </Button>
          <Button
            variant="inline-link"
            ariaLabel={intl.formatMessage(messages.deleteAria, { tenantId: t.tenantId })}
            onClick={() => {
              setDeleting(t);
              setDeleteIsLast(tenants.length <= 1);
              setDeleteOpen(true);
            }}
          >
            <FormattedMessage {...messages.delete} />
          </Button>
        </SpaceBetween>
      ),
    },
  ];

  const tenantIdProblem = tenantIdError(form.tenantId);
  const patternProblem = patternError(form.profilePattern);

  return (
    <>
      <Container
        header={
          <Header
            variant="h2"
            counter={`(${formatNumber(tenants.length)})`}
            description={intl.formatMessage(messages.description)}
            info={
              isolationMode ? (
                <Badge color={isolationMode === ISOLATION_STRICT ? 'green' : 'grey'}>
                  <FormattedMessage {...messages.isolationBadge} values={{ mode: isolationLabel(isolationMode) }} />
                </Badge>
              ) : undefined
            }
            actions={
              <SpaceBetween direction="horizontal" size="xs">
                <Button
                  iconName="refresh"
                  ariaLabel={intl.formatMessage(messages.refreshAria)}
                  onClick={() => loadTenants()}
                  loading={loading}
                />
                <Button onClick={openCreate}>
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
          {error && !showForm && (
            <Alert type="error" dismissible onDismiss={() => setError(null)}>
              {error}
            </Alert>
          )}

          {grantSource && grantSource !== GRANT_MANUAL && (
            <Alert
              type="info"
              header={intl.formatMessage(grantSource === GRANT_IDP_CLAIM ? messages.grantedByIdpHeader : messages.grantedByApiHeader)}
            >
              <FormattedMessage {...(grantSource === GRANT_IDP_CLAIM ? messages.grantedByIdpBody : messages.grantedByApiBody)} />
            </Alert>
          )}
          {isolationMode === ISOLATION_STRICT && (
            <Alert type="info" header={intl.formatMessage(messages.strictHeader)}>
              <FormattedMessage {...messages.strictBody} />
            </Alert>
          )}
          {isolationMode === ISOLATION_OFF && (
            <Alert type="info" header={intl.formatMessage(messages.offHeader)}>
              <FormattedMessage {...messages.offBody} />
            </Alert>
          )}

          <Table
            columnDefinitions={columnDefinitions}
            items={tenants}
            loading={loading}
            loadingText={intl.formatMessage(messages.loading)}
            variant="embedded"
            empty={
              <Box textAlign="center" padding="l">
                <SpaceBetween size="s">
                  <b>
                    <FormattedMessage {...messages.emptyTitle} />
                  </b>
                  <Box color="text-body-secondary">
                    <FormattedMessage {...(isolationMode === ISOLATION_STRICT ? messages.emptyStrict : messages.emptyOff)} />
                  </Box>
                  <Button onClick={openCreate}>
                    <FormattedMessage {...messages.create} />
                  </Button>
                </SpaceBetween>
              </Box>
            }
          />
        </SpaceBetween>
      </Container>

      <Modal
        visible={showForm}
        onDismiss={() => setShowForm(false)}
        header={editingId ? intl.formatMessage(messages.editTitle, { tenantId: editingId }) : intl.formatMessage(messages.create)}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setShowForm(false)}>
                <FormattedMessage {...messages.cancel} />
              </Button>
              <Button variant="primary" onClick={submit} loading={saving} disabled={formInvalid}>
                <FormattedMessage {...messages.save} />
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <Form>
          <SpaceBetween size="m">
            {error && showForm && <Alert type="error">{error}</Alert>}

            <FormField
              label={intl.formatMessage(messages.tenantIdLabel)}
              description={intl.formatMessage(messages.tenantIdDescription)}
              errorText={tenantIdProblem ? intl.formatMessage(tenantIdProblem) : undefined}
            >
              <Input
                value={form.tenantId}
                disabled={!!editingId}
                onChange={({ detail }) => setForm((f) => ({ ...f, tenantId: detail.value }))}
                placeholder={intl.formatMessage(messages.tenantIdPlaceholder)}
              />
            </FormField>

            <FormField label={intl.formatMessage(messages.colPrefixes)} description={intl.formatMessage(messages.prefixesDescription)}>
              <AttributeEditor
                items={form.prefixes.map((value) => ({ value }))}
                addButtonText={intl.formatMessage(messages.addPrefix)}
                removeButtonText={intl.formatMessage(messages.removePrefix)}
                onAddButtonClick={() => setForm((f) => ({ ...f, prefixes: [...f.prefixes, ''] }))}
                onRemoveButtonClick={({ detail }) =>
                  setForm((f) => ({ ...f, prefixes: f.prefixes.filter((_, i) => i !== detail.itemIndex) }))
                }
                definition={[
                  {
                    label: intl.formatMessage(messages.prefixLabel),
                    control: (item, index) => (
                      <Input
                        value={item.value}
                        ariaLabel={intl.formatMessage(messages.prefixAria, { number: index + 1 })}
                        placeholder="clients/acme/"
                        onChange={({ detail }) =>
                          setForm((f) => ({ ...f, prefixes: f.prefixes.map((p, i) => (i === index ? detail.value : p)) }))
                        }
                      />
                    ),
                    errorText: (item) => {
                      const hint = prefixHint(item.value.trim());
                      return hint ? intl.formatMessage(hint) : undefined;
                    },
                  },
                ]}
                empty={intl.formatMessage(messages.noPrefixes)}
              />
            </FormField>

            <FormField
              label={intl.formatMessage(messages.colPattern)}
              description={intl.formatMessage(messages.patternDescription)}
              errorText={patternProblem ? intl.formatMessage(patternProblem) : undefined}
            >
              <Input
                value={form.profilePattern}
                onChange={({ detail }) => setForm((f) => ({ ...f, profilePattern: detail.value }))}
                placeholder={intl.formatMessage(messages.patternPlaceholder)}
              />
            </FormField>

            <FormField label={intl.formatMessage(messages.colGrantedBy)} description={intl.formatMessage(messages.grantedByDescription)}>
              <Input
                value={form.grantedBy}
                onChange={({ detail }) => setForm((f) => ({ ...f, grantedBy: detail.value }))}
                placeholder="tenant.acme"
              />
            </FormField>

            <FormField label={intl.formatMessage(messages.colDescription)} description={intl.formatMessage(messages.descriptionHint)}>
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
                <FormattedMessage {...messages.deleteTitle} />
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="s">
          <Box>
            <FormattedMessage {...messages.deleteBody} values={{ tenantId: deleting?.tenantId ?? '', strong }} />
          </Box>
          <Box color="text-body-secondary">
            <FormattedMessage {...(deleteIsLast ? messages.deleteNoteLast : messages.deleteNoteMany)} />
          </Box>
        </SpaceBetween>
      </Modal>
    </>
  );
};

export default TenantsSection;
