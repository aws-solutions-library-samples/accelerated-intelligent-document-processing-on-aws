// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { defineMessages, FormattedMessage, useIntl, type NoMessageValues } from 'react-intl';
import {
  Alert,
  Badge,
  Box,
  Button,
  Container,
  Form,
  FormField,
  Header,
  Input,
  Modal,
  Select,
  SpaceBetween,
  Table,
  Toggle,
} from '@cloudscape-design/components';

import useConfigAttributeMappings, { AttributeValue, ConfigAttributeMapping } from '../../hooks/use-config-attribute-mappings';

/**
 * Configuration attribute mappings (#1851), shown beside the prefix mappings.
 *
 * A document whose caller-supplied attribute holds the mapped value claims the
 * mapped profile, the way upload metadata naming a profile would. A prefix mapping
 * governing the document weighs that claim by its conflict mode, and the resolved
 * profile is scope-checked, all server-side. Attribute values are shown as text.
 */

/** Mirrors `KEY_PATTERN` in `lib/idp_common_pkg/idp_common/document_attributes.py`. */
const KEY_RE = /^[a-z0-9][a-z0-9_-]{0,62}$/;

type ValueType = 'string' | 'number' | 'boolean';

const messages = defineMessages<{
  title: NoMessageValues;
  intro: NoMessageValues;
  add: NoMessageValues;
  empty: NoMessageValues;
  columnKey: NoMessageValues;
  columnValue: NoMessageValues;
  columnProfile: NoMessageValues;
  columnStatus: NoMessageValues;
  enabled: NoMessageValues;
  disabled: NoMessageValues;
  remove: NoMessageValues;
  formTitle: NoMessageValues;
  keyLabel: NoMessageValues;
  keyInvalid: NoMessageValues;
  valueLabel: NoMessageValues;
  valueHint: NoMessageValues;
  valueInvalid: NoMessageValues;
  typeLabel: NoMessageValues;
  typeString: NoMessageValues;
  typeNumber: NoMessageValues;
  typeBoolean: NoMessageValues;
  profileLabel: NoMessageValues;
  descriptionLabel: NoMessageValues;
  save: NoMessageValues;
  cancel: NoMessageValues;
  deleteTitle: NoMessageValues;
  deleteBody: { readonly key: string; readonly profile: string };
  failed: NoMessageValues;
}>({
  title: {
    id: 'configMappings.attributes.title',
    defaultMessage: 'Attribute mappings',
    description: 'Header of the section listing configuration attribute mappings on the configuration mappings page.',
  },
  intro: {
    id: 'configMappings.attributes.intro',
    defaultMessage:
      "A document whose attribute holds the value processes under the mapping's profile, as if its upload had named that profile. A prefix mapping that governs the document decides between them by its conflict mode. Upload metadata that names a profile is used instead.",
    description:
      'Description under the attribute mappings header, explaining how an attribute mapping is weighed against prefix mappings and upload metadata.',
  },
  add: {
    id: 'configMappings.attributes.add',
    defaultMessage: 'Add attribute mapping',
    description: 'Button that opens the form to create a configuration attribute mapping.',
  },
  empty: {
    id: 'configMappings.attributes.empty',
    defaultMessage: 'No attribute mappings',
    description: 'Shown in the attribute mappings table when there are none.',
  },
  columnKey: {
    id: 'configMappings.attributes.column.key',
    defaultMessage: 'Attribute',
    description: 'Column header: the document attribute key a mapping matches.',
  },
  columnValue: {
    id: 'configMappings.attributes.column.value',
    defaultMessage: 'Value',
    description: 'Column header: the attribute value a mapping matches.',
  },
  columnProfile: {
    id: 'configMappings.attributes.column.profile',
    defaultMessage: 'Configuration profile',
    description: 'Column header: the configuration profile a matching document processes under.',
  },
  columnStatus: {
    id: 'configMappings.attributes.column.status',
    defaultMessage: 'Status',
    description: 'Column header: whether the attribute mapping is enabled.',
  },
  enabled: {
    id: 'configMappings.attributes.enabled',
    defaultMessage: 'Enabled',
    description: 'Badge for an enabled attribute mapping, and the label of the enabled toggle in its form.',
  },
  disabled: {
    id: 'configMappings.attributes.disabled',
    defaultMessage: 'Disabled',
    description: 'Badge for a disabled attribute mapping.',
  },
  remove: {
    id: 'configMappings.attributes.remove',
    defaultMessage: 'Delete',
    description: 'Button in an attribute mapping row that deletes it.',
  },
  formTitle: {
    id: 'configMappings.attributes.form.title',
    defaultMessage: 'Attribute mapping',
    description: 'Title of the dialog that creates or replaces an attribute mapping.',
  },
  keyLabel: {
    id: 'configMappings.attributes.form.key',
    defaultMessage: 'Attribute key',
    description: 'Label of the attribute key field in the attribute mapping form.',
  },
  keyInvalid: {
    id: 'configMappings.attributes.form.keyInvalid',
    defaultMessage: 'Lower-case letters, digits, _ and -, starting with a letter or digit (at most 63).',
    description: 'Error under the attribute key field when the key breaks the attribute key rule.',
  },
  valueLabel: {
    id: 'configMappings.attributes.form.value',
    defaultMessage: 'Value',
    description: 'Label of the attribute value field in the attribute mapping form.',
  },
  valueHint: {
    id: 'configMappings.attributes.form.valueHint',
    defaultMessage: 'Matched exactly, including case. A list attribute matches when any of its items is this value.',
    description: 'Help text under the attribute value field in the attribute mapping form.',
  },
  valueInvalid: {
    id: 'configMappings.attributes.form.valueInvalid',
    defaultMessage: 'Enter a number, or true or false, to match the selected type.',
    description: 'Error under the attribute value field when the text does not fit the chosen value type.',
  },
  typeLabel: {
    id: 'configMappings.attributes.form.type',
    defaultMessage: 'Value type',
    description: 'Label of the value type selector in the attribute mapping form. Values are typed, so the text 1 and the number 1 differ.',
  },
  typeString: {
    id: 'configMappings.attributes.form.type.string',
    defaultMessage: 'Text',
    description: 'Value type option: the attribute value is text.',
  },
  typeNumber: {
    id: 'configMappings.attributes.form.type.number',
    defaultMessage: 'Number',
    description: 'Value type option: the attribute value is a number.',
  },
  typeBoolean: {
    id: 'configMappings.attributes.form.type.boolean',
    defaultMessage: 'True or false',
    description: 'Value type option: the attribute value is a boolean.',
  },
  profileLabel: {
    id: 'configMappings.attributes.form.profile',
    defaultMessage: 'Configuration profile',
    description: 'Label of the configuration profile name field in the attribute mapping form.',
  },
  descriptionLabel: {
    id: 'configMappings.attributes.form.description',
    defaultMessage: 'Description (optional)',
    description: 'Label of the optional description field in the attribute mapping form.',
  },
  save: {
    id: 'configMappings.attributes.form.save',
    defaultMessage: 'Save',
    description: 'Button that saves the attribute mapping form.',
  },
  cancel: {
    id: 'configMappings.attributes.form.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the attribute mapping form or the delete confirmation without saving.',
  },
  deleteTitle: {
    id: 'configMappings.attributes.delete.title',
    defaultMessage: 'Delete attribute mapping',
    description: 'Title of the dialog confirming deletion of an attribute mapping.',
  },
  deleteBody: {
    id: 'configMappings.attributes.delete.body',
    defaultMessage: 'Documents uploaded from now on with attribute {key} set to this value no longer claim profile {profile}.',
    description: 'Body of the delete confirmation. {key} is the attribute key and {profile} the configuration profile name.',
  },
  failed: {
    id: 'configMappings.attributes.failed',
    defaultMessage: 'The attribute mapping operation failed.',
    description: 'Error shown when an attribute mapping request fails and the server gave no message of its own.',
  },
});

const parseValue = (text: string, type: ValueType): AttributeValue | null => {
  if (type === 'string') return text;
  if (type === 'boolean') {
    const lowered = text.trim().toLowerCase();
    if (lowered === 'true') return true;
    if (lowered === 'false') return false;
    return null;
  }
  const trimmed = text.trim();
  if (!trimmed) return null;
  const number = Number(trimmed);
  return Number.isFinite(number) ? number : null;
};

/** A row's identity: key, type and value, so "1" and 1 are different rows. */
const rowId = (m: ConfigAttributeMapping): string => [m.attributeKey, typeOf(m.attributeValue), String(m.attributeValue)].join('\u0000');

const typeOf = (value: AttributeValue): ValueType =>
  typeof value === 'number' ? 'number' : typeof value === 'boolean' ? 'boolean' : 'string';

const AttributeMappingsSection = (): React.JSX.Element => {
  const intl = useIntl();
  const { mappings, loading, failed, setFailed, loadMappings, saveMapping, removeMapping } = useConfigAttributeMappings();
  const [showForm, setShowForm] = useState(false);
  const [key, setKey] = useState('');
  const [valueText, setValueText] = useState('');
  const [valueType, setValueType] = useState<ValueType>('string');
  const [profile, setProfile] = useState('');
  const [description, setDescription] = useState('');
  const [enabled, setEnabled] = useState(true);
  const [saving, setSaving] = useState(false);
  const [deleting, setDeleting] = useState<ConfigAttributeMapping | null>(null);

  useEffect(() => {
    loadMappings();
  }, [loadMappings]);

  const typeOptions = useMemo(
    () => [
      { value: 'string', label: intl.formatMessage(messages.typeString) },
      { value: 'number', label: intl.formatMessage(messages.typeNumber) },
      { value: 'boolean', label: intl.formatMessage(messages.typeBoolean) },
    ],
    [intl],
  );

  const parsed = parseValue(valueText, valueType);
  const keyInvalid = key !== '' && !KEY_RE.test(key);
  const valueInvalid = valueText !== '' && parsed === null;
  const formInvalid = !key || keyInvalid || parsed === null || !profile.trim();

  const openCreate = useCallback(() => {
    setFailed(null);
    setKey('');
    setValueText('');
    setValueType('string');
    setProfile('');
    setDescription('');
    setEnabled(true);
    setShowForm(true);
  }, [setFailed]);

  const submit = useCallback(async () => {
    if (parsed === null) return;
    setSaving(true);
    const ok = await saveMapping({ attributeKey: key, attributeValue: parsed, configProfile: profile.trim(), enabled, description });
    setSaving(false);
    if (ok) {
      setShowForm(false);
      loadMappings();
    }
  }, [parsed, key, profile, enabled, description, saveMapping, loadMappings]);

  const confirmDelete = useCallback(async () => {
    if (!deleting) return;
    const ok = await removeMapping(deleting);
    setDeleting(null);
    if (ok) loadMappings();
  }, [deleting, removeMapping, loadMappings]);

  const failure = failed ? failed.message || intl.formatMessage(messages.failed) : null;

  return (
    <Container
      header={
        <Header
          variant="h2"
          counter={`(${mappings.length})`}
          description={intl.formatMessage(messages.intro)}
          actions={
            <Button onClick={openCreate}>
              <FormattedMessage {...messages.add} />
            </Button>
          }
        >
          <FormattedMessage {...messages.title} />
        </Header>
      }
    >
      <SpaceBetween size="m">
        {failure && !showForm && (
          <Alert type="error" dismissible onDismiss={() => setFailed(null)}>
            {failure}
          </Alert>
        )}
        <Table
          variant="embedded"
          loading={loading}
          items={mappings}
          trackBy={rowId}
          empty={
            <Box textAlign="center" color="inherit">
              <FormattedMessage {...messages.empty} />
            </Box>
          }
          columnDefinitions={[
            { id: 'key', header: intl.formatMessage(messages.columnKey), cell: (m) => m.attributeKey },
            {
              id: 'value',
              header: intl.formatMessage(messages.columnValue),
              // Plain text, never markup: the value is document data.
              cell: (m) => (typeof m.attributeValue === 'string' ? m.attributeValue : JSON.stringify(m.attributeValue)),
            },
            { id: 'profile', header: intl.formatMessage(messages.columnProfile), cell: (m) => m.configProfile },
            {
              id: 'status',
              header: intl.formatMessage(messages.columnStatus),
              cell: (m) =>
                m.enabled === false ? (
                  <Badge color="grey">
                    <FormattedMessage {...messages.disabled} />
                  </Badge>
                ) : (
                  <Badge color="green">
                    <FormattedMessage {...messages.enabled} />
                  </Badge>
                ),
            },
            {
              id: 'actions',
              header: '',
              cell: (m) => (
                <Button variant="inline-link" onClick={() => setDeleting(m)}>
                  <FormattedMessage {...messages.remove} />
                </Button>
              ),
            },
          ]}
        />
      </SpaceBetween>

      {showForm && (
        <Modal visible onDismiss={() => setShowForm(false)} header={intl.formatMessage(messages.formTitle)}>
          <Form
            actions={
              <SpaceBetween direction="horizontal" size="xs">
                <Button variant="link" onClick={() => setShowForm(false)}>
                  <FormattedMessage {...messages.cancel} />
                </Button>
                <Button variant="primary" disabled={formInvalid} loading={saving} onClick={submit}>
                  <FormattedMessage {...messages.save} />
                </Button>
              </SpaceBetween>
            }
            errorText={showForm && failure ? failure : undefined}
          >
            <SpaceBetween size="m">
              <FormField
                label={intl.formatMessage(messages.keyLabel)}
                errorText={keyInvalid ? intl.formatMessage(messages.keyInvalid) : undefined}
              >
                <Input value={key} onChange={({ detail }) => setKey(detail.value)} />
              </FormField>
              <FormField label={intl.formatMessage(messages.typeLabel)}>
                <Select
                  selectedOption={typeOptions.find((o) => o.value === valueType) ?? typeOptions[0]}
                  options={typeOptions}
                  onChange={({ detail }) => setValueType((detail.selectedOption.value as ValueType) ?? 'string')}
                />
              </FormField>
              <FormField
                label={intl.formatMessage(messages.valueLabel)}
                description={intl.formatMessage(messages.valueHint)}
                errorText={valueInvalid ? intl.formatMessage(messages.valueInvalid) : undefined}
              >
                <Input value={valueText} onChange={({ detail }) => setValueText(detail.value)} />
              </FormField>
              <FormField label={intl.formatMessage(messages.profileLabel)}>
                <Input value={profile} onChange={({ detail }) => setProfile(detail.value)} />
              </FormField>
              <FormField label={intl.formatMessage(messages.descriptionLabel)}>
                <Input value={description} onChange={({ detail }) => setDescription(detail.value)} />
              </FormField>
              <Toggle checked={enabled} onChange={({ detail }) => setEnabled(detail.checked)}>
                <FormattedMessage {...messages.enabled} />
              </Toggle>
            </SpaceBetween>
          </Form>
        </Modal>
      )}

      {deleting && (
        <Modal
          visible
          onDismiss={() => setDeleting(null)}
          header={intl.formatMessage(messages.deleteTitle)}
          footer={
            <Box float="right">
              <SpaceBetween direction="horizontal" size="xs">
                <Button variant="link" onClick={() => setDeleting(null)}>
                  <FormattedMessage {...messages.cancel} />
                </Button>
                <Button variant="primary" onClick={confirmDelete}>
                  <FormattedMessage {...messages.remove} />
                </Button>
              </SpaceBetween>
            </Box>
          }
        >
          <FormattedMessage {...messages.deleteBody} values={{ key: deleting.attributeKey, profile: deleting.configProfile }} />
        </Modal>
      )}
    </Container>
  );
};

export default AttributeMappingsSection;
