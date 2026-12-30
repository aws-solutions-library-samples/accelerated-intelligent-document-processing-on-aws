import React, { useState, useEffect, useRef, useMemo } from 'react';
import {
  Container,
  SpaceBetween,
  Header,
  Button,
  ButtonDropdown,
  Box,
  Alert,
  ColumnLayout,
  Modal,
  FormField,
  Input,
  Select,
  Textarea,
} from '@cloudscape-design/components';
import type { InputProps } from '@cloudscape-design/components';
import { useSchemaDesigner } from '../../hooks/useSchemaDesigner';
import { useSchemaValidation } from '../../hooks/useSchemaValidation';
import { describeServerText } from '../../hooks/utils/graphql-error';
import { useDebounce } from '../../hooks/useDebounce';
import { FormattedMessage, defineMessages, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';
import {
  localizeOptions,
  TYPE_OPTIONS,
  X_AWS_IDP_DOCUMENT_TYPE,
  X_AWS_IDP_RULE_ID,
  X_AWS_IDP_SPECIFICITY_REVIEWED,
} from '../../constants/schemaConstants';
import SchemaCanvas from './SchemaCanvas';
import SchemaInspector from './SchemaInspector';
import SchemaPreviewTabs from './SchemaPreviewTabs';
import StandardClassCatalog from './StandardClassCatalog';
import { formatTypeBadge, DocumentTypeBadge } from './utils/badgeHelpers';
import { refAttributeUpdates, refNode } from './utils/schemaHelpers';
import { findingFor, specificityFlag, specificityMessages, type PolicyRuleFindings } from './utils/specificity';
import { SchemaBuilderReadOnlyContext } from '../../contexts/schema-builder-read-only';
import {
  colorBackgroundContainerContent,
  colorBackgroundItemSelected,
  colorBorderDividerSecondary,
  colorBorderItemSelected,
} from '@cloudscape-design/design-tokens';

const messages = defineMessages<{
  classNameInvalid: NoMessageValues;
  selectClassFirst: NoMessageValues;
  unknownClass: NoMessageValues;
  clearSelection: NoMessageValues;
  deselectAttribute: NoMessageValues;
  deselectClass: NoMessageValues;
  validationErrorsHeader: NoMessageValues;
  validationError: { readonly path: string; readonly message: string };
  addPolicyClass: NoMessageValues;
  addClass: NoMessageValues;
  addRule: NoMessageValues;
  addAttribute: NoMessageValues;
  hidePreview: NoMessageValues;
  showPreview: NoMessageValues;
  exportAll: NoMessageValues;
  exportSelected: { readonly name: string };
  exportSelectedNone: NoMessageValues;
  exportOnlyDocTypes: NoMessageValues;
  exportSelectType: { readonly kind: string };
  export: NoMessageValues;
  wipeAll: NoMessageValues;
  headerDescription: NoMessageValues;
  title: NoMessageValues;
  classesHeader: { readonly kind: string; readonly count: number };
  noTypesHeader: { readonly kind: string };
  noTypesBody: { readonly kind: string };
  documentTypes: NoMessageValues;
  noTypesYet: { readonly kind: string };
  editClass: { readonly name: string };
  deleteClass: { readonly name: string };
  typeClassCount: { readonly kind: string; readonly count: number };
  sharedClasses: NoMessageValues;
  noSharedClasses: NoMessageValues;
  sharedClassCount: { readonly count: number };
  importStandardClass: NoMessageValues;
  addCustomClass: NoMessageValues;
  back: NoMessageValues;
  cancel: NoMessageValues;
  howToCreate: NoMessageValues;
  customClass: NoMessageValues;
  customClassBody: NoMessageValues;
  standardClass: NoMessageValues;
  standardClassBody: NoMessageValues;
  policyClassName: NoMessageValues;
  className: NoMessageValues;
  classNameDescriptionRule: NoMessageValues;
  classNameDescriptionExtraction: NoMessageValues;
  policyClassPlaceholder: NoMessageValues;
  classPlaceholder: NoMessageValues;
  descriptionOptional: NoMessageValues;
  classDescriptionHelp: NoMessageValues;
  classDescriptionPlaceholder: NoMessageValues;
  addAnother: NoMessageValues;
  ruleName: NoMessageValues;
  attributeName: NoMessageValues;
  ruleNameHelp: NoMessageValues;
  attributeNameHelp: NoMessageValues;
  rulePlaceholder: NoMessageValues;
  attributePlaceholder: NoMessageValues;
  ruleType: NoMessageValues;
  attributeType: NoMessageValues;
  ruleTypeHelp: NoMessageValues;
  attributeTypeHelp: NoMessageValues;
  attributeDescriptionHelp: NoMessageValues;
  attributeDescriptionPlaceholder: NoMessageValues;
  objectType: NoMessageValues;
  arrayItemType: NoMessageValues;
  objectTypeHelp: NoMessageValues;
  arrayItemTypeHelp: NoMessageValues;
  arrayItemTypeInfo: NoMessageValues;
  inlineProperties: NoMessageValues;
  simpleValues: NoMessageValues;
  inlinePropertiesHelp: NoMessageValues;
  simpleValuesHelp: NoMessageValues;
  referenceClass: { readonly name: string };
  referencePlaceholderArray: NoMessageValues;
  referencePlaceholderObject: NoMessageValues;
  editClassTitle: NoMessageValues;
  saveChanges: NoMessageValues;
  deleteClassTitle: NoMessageValues;
  delete: NoMessageValues;
  deleteConfirm: { readonly name: string; readonly strong: MessageTag };
  deleteAttributes: { readonly count: number };
  wipeTitle: { readonly kind: string };
  wipeConfirm: { readonly kind: string; readonly count: number; readonly strong: MessageTag };
  wipeBodyPolicy: NoMessageValues;
  wipeBodyDocument: NoMessageValues;
}>({
  classNameInvalid: {
    id: 'schemaBuilder.builder.classNameInvalid',
    defaultMessage: 'Class name can only contain letters, numbers, hyphens, and underscores',
    description:
      'Error under the class name field of the Add Class and Edit Class dialogs of the schema builder when the name has a character that is not allowed.',
  },
  selectClassFirst: {
    id: 'schemaBuilder.builder.selectClassFirst',
    defaultMessage: 'Please select a class first',
    description: 'Browser alert shown when Add Attribute or Add Rule is used with no class selected in the schema builder.',
  },
  unknownClass: {
    id: 'schemaBuilder.builder.unknownClass',
    defaultMessage: 'Unknown Class',
    description:
      'Shown in the selection bar at the top of the schema builder in place of the class name when the selected class has no name.',
  },
  clearSelection: {
    id: 'schemaBuilder.builder.clearSelection',
    defaultMessage: 'Clear selection',
    description: 'Screen reader label of the button that clears the selection in the selection bar of the schema builder.',
  },
  deselectAttribute: {
    id: 'schemaBuilder.builder.deselectAttribute',
    defaultMessage: 'Deselect attribute',
    description: 'Button in the selection bar of the schema builder that deselects the selected attribute or rule.',
  },
  deselectClass: {
    id: 'schemaBuilder.builder.deselectClass',
    defaultMessage: 'Deselect class',
    description: 'Button in the selection bar of the schema builder that deselects the selected class.',
  },
  validationErrorsHeader: {
    id: 'schemaBuilder.builder.validationErrorsHeader',
    defaultMessage: 'Schema Validation Errors',
    description: 'Header of the red alert at the top of the schema builder that lists why the schema cannot be saved.',
  },
  validationError: {
    id: 'schemaBuilder.builder.validationError',
    defaultMessage: '{path}: {message}',
    description:
      'One line of the Schema Validation Errors alert, after the class name in bold. {path} is where the problem is in the class, shown as stored (a JSON pointer such as /attributes/properties/lines); {message} says what is wrong.',
  },
  addPolicyClass: {
    id: 'schemaBuilder.builder.addPolicyClass',
    defaultMessage: 'Add Policy Class',
    description: 'Button, dialog title and dialog button that add a class on the Policy Schema tab of the schema builder.',
  },
  addClass: {
    id: 'schemaBuilder.builder.addClass',
    defaultMessage: 'Add Class',
    description: 'Button, dialog title and dialog button that add a class on the Document Schema tab of the schema builder.',
  },
  addRule: {
    id: 'schemaBuilder.builder.addRule',
    defaultMessage: 'Add Rule',
    description:
      'Button, dialog title and dialog button that add a rule to the selected class on the Policy Schema tab of the schema builder.',
  },
  addAttribute: {
    id: 'schemaBuilder.builder.addAttribute',
    defaultMessage: 'Add Attribute',
    description:
      'Button, dialog title and dialog button that add an attribute to the selected class on the Document Schema tab of the schema builder.',
  },
  hidePreview: {
    id: 'schemaBuilder.builder.hidePreview',
    defaultMessage: 'Hide Preview',
    description: 'Button of the schema builder that hides the preview (diagram, JSON Schema, statistics) beside the editor.',
  },
  showPreview: {
    id: 'schemaBuilder.builder.showPreview',
    defaultMessage: 'Show Preview',
    description: 'Button of the schema builder that shows the preview (diagram, JSON Schema, statistics) beside the editor.',
  },
  exportAll: {
    id: 'schemaBuilder.builder.exportAll',
    defaultMessage: 'Export all',
    description: 'Item of the Export menu of the schema builder that downloads the whole schema as a JSON file.',
  },
  exportSelected: {
    id: 'schemaBuilder.builder.exportSelected',
    defaultMessage: 'Export "{name}"',
    description:
      'Item of the Export menu of the schema builder that downloads the selected class as a JSON file. {name} is the class name, shown as stored.',
  },
  exportSelectedNone: {
    id: 'schemaBuilder.builder.exportSelectedNone',
    defaultMessage: 'Export selected',
    description: 'Item of the Export menu of the schema builder that downloads the selected class, when no class is selected.',
  },
  exportOnlyDocTypes: {
    id: 'schemaBuilder.builder.exportOnlyDocTypes',
    defaultMessage:
      'Only document types export as a standalone schema. Select a document type (shared classes are included via the document types that reference them).',
    description:
      'Reason shown beside the disabled Export selected item of the schema builder when the selected class is a shared class and not a document type.',
  },
  exportSelectType: {
    id: 'schemaBuilder.builder.exportSelectType',
    defaultMessage:
      '{kind, select, policy {Select a policy type to export it on its own.} other {Select a document type to export it on its own.}}',
    description:
      'Reason shown beside the disabled Export selected item of the schema builder when no class is selected. kind is policy on the Policy Schema tab and document on the Document Schema tab.',
  },
  export: {
    id: 'schemaBuilder.builder.export',
    defaultMessage: 'Export',
    description: 'Label of the menu button of the schema builder that downloads the schema as a JSON file.',
  },
  wipeAll: {
    id: 'schemaBuilder.builder.wipeAll',
    defaultMessage: 'Wipe All',
    description: 'Button of the schema builder that deletes every class, and button of its confirmation dialog.',
  },
  headerDescription: {
    id: 'schemaBuilder.builder.headerDescription',
    defaultMessage: 'Build JSON Schema Draft 2020-12 compliant extraction schemas with advanced features',
    description: 'Description under the Schema Builder title of the Document Schema and Policy Schema editors.',
  },
  title: {
    id: 'schemaBuilder.builder.title',
    defaultMessage: 'Schema Builder',
    description: 'Title of the Document Schema and Policy Schema editors.',
  },
  classesHeader: {
    id: 'schemaBuilder.builder.classesHeader',
    defaultMessage:
      '{kind, select, policy {Policy Classes ({count, plural, one {# policy type} other {# policy types}})} other {Classes ({count, plural, one {# document type} other {# document types}})}}',
    description:
      'Heading of the class list of the schema builder. kind is policy on the Policy Schema tab and document on the Document Schema tab; {count} is how many classes are marked as document or policy types.',
  },
  noTypesHeader: {
    id: 'schemaBuilder.builder.noTypesHeader',
    defaultMessage: '{kind, select, policy {No Rule Types} other {No Document Types}}',
    description:
      'Header of the warning shown in the class list of the schema builder when no class is marked as a document or policy type. kind is policy on the Policy Schema tab and document on the Document Schema tab.',
  },
  noTypesBody: {
    id: 'schemaBuilder.builder.noTypesBody',
    defaultMessage:
      '{kind, select, policy {No classes are marked as policy types. Mark at least one class as a policy type to generate policy schemas.} other {No classes are marked as document types. Mark at least one class as a document type to generate document schemas.}}',
    description:
      'Body of the warning shown in the class list of the schema builder when no class is marked as a document or policy type. kind is policy on the Policy Schema tab and document on the Document Schema tab.',
  },
  documentTypes: {
    id: 'schemaBuilder.builder.documentTypes',
    defaultMessage: 'Document Types',
    description: 'Sub-heading of the list of the classes that are document types, on the Document Schema tab of the schema builder.',
  },
  noTypesYet: {
    id: 'schemaBuilder.builder.noTypesYet',
    defaultMessage:
      '{kind, select, policy {No policy types yet. Add a class and mark it as a policy type.} other {No document types yet. Add a class and mark it as a document type.}}',
    description:
      'Shown in the class list of the schema builder when no class is marked as a document or policy type. kind is policy on the Policy Schema tab and document on the Document Schema tab.',
  },
  editClass: {
    id: 'schemaBuilder.builder.editClass',
    defaultMessage: 'Edit {name}',
    description:
      'Screen reader label of the edit button of a class in the class list of the schema builder. {name} is the class name, shown as stored.',
  },
  deleteClass: {
    id: 'schemaBuilder.builder.deleteClass',
    defaultMessage: 'Delete {name}',
    description:
      'Screen reader label of the delete button of a class in the class list of the schema builder. {name} is the class name, shown as stored.',
  },
  typeClassCount: {
    id: 'schemaBuilder.builder.typeClassCount',
    defaultMessage:
      '{kind, select, policy {{count, plural, one {# rule} other {# rules}}} other {{count, plural, one {# attribute} other {# attributes}}}}',
    description:
      'Line under a document type or policy type in the class list of the schema builder: how many attributes (or rules, on the Policy Schema tab) the class has. kind is policy on the Policy Schema tab and document on the Document Schema tab; {count} is that number.',
  },
  sharedClasses: {
    id: 'schemaBuilder.builder.sharedClasses',
    defaultMessage: 'Shared Classes',
    description:
      'Sub-heading of the list of the classes that are not document types and that other classes can refer to, on the Document Schema tab of the schema builder.',
  },
  noSharedClasses: {
    id: 'schemaBuilder.builder.noSharedClasses',
    defaultMessage: 'No shared classes. Shared classes can be referenced by document types via $ref.',
    description:
      'Shown in the Shared Classes list of the schema builder when there is none. $ref is the JSON Schema keyword for a reference and stays as it is.',
  },
  sharedClassCount: {
    id: 'schemaBuilder.builder.sharedClassCount',
    defaultMessage: '{count, plural, one {# attribute} other {# attributes}}',
    description: 'Line under a shared class in the class list of the schema builder: how many attributes the class has.',
  },
  importStandardClass: {
    id: 'schemaBuilder.builder.importStandardClass',
    defaultMessage: 'Import Standard Class',
    description: 'Title of the Add Class dialog of the schema builder when it lists the standard classes.',
  },
  addCustomClass: {
    id: 'schemaBuilder.builder.addCustomClass',
    defaultMessage: 'Add Custom Class',
    description: 'Title of the Add Class dialog of the schema builder when the user defines a class of their own.',
  },
  back: {
    id: 'schemaBuilder.builder.back',
    defaultMessage: 'Back',
    description: 'Button of the Add Class dialog of the schema builder that goes back to the choice of how to create a class.',
  },
  cancel: {
    id: 'schemaBuilder.builder.cancel',
    defaultMessage: 'Cancel',
    description:
      'Button that closes a dialog of the schema builder without making the change (Add Class, Add Attribute, Edit Class, Delete Class, Wipe All).',
  },
  howToCreate: {
    id: 'schemaBuilder.builder.howToCreate',
    defaultMessage: 'How would you like to create your class?',
    description: 'Question in the first step of the Add Class dialog of the schema builder.',
  },
  customClass: {
    id: 'schemaBuilder.builder.customClass',
    defaultMessage: 'Custom Class',
    description: 'Title of the card of the Add Class dialog of the schema builder that lets the user define a class of their own.',
  },
  customClassBody: {
    id: 'schemaBuilder.builder.customClassBody',
    defaultMessage: 'Define your own class with custom fields and attributes',
    description: 'Text of the Custom Class card of the Add Class dialog of the schema builder.',
  },
  standardClass: {
    id: 'schemaBuilder.builder.standardClass',
    defaultMessage: 'Standard Class',
    description: 'Title of the card of the Add Class dialog of the schema builder that lets the user pick pre-built classes.',
  },
  standardClassBody: {
    id: 'schemaBuilder.builder.standardClassBody',
    defaultMessage: 'Choose from pre-built classes for common document types (Invoice, Receipt, etc.)',
    description: 'Text of the Standard Class card of the Add Class dialog of the schema builder.',
  },
  policyClassName: {
    id: 'schemaBuilder.builder.policyClassName',
    defaultMessage: 'Policy Class Name',
    description: 'Label of the name field of the Add Class dialog on the Policy Schema tab of the schema builder.',
  },
  className: {
    id: 'schemaBuilder.builder.className',
    defaultMessage: 'Class Name',
    description:
      'Label of the name field of the Add Class dialog (Document Schema tab) and of the Edit Class dialog of the schema builder.',
  },
  classNameDescriptionRule: {
    id: 'schemaBuilder.builder.classNameDescriptionRule',
    defaultMessage: 'A unique name for this rule class',
    description: 'Description under the name field of the Add Class dialog on the Policy Schema tab of the schema builder.',
  },
  classNameDescriptionExtraction: {
    id: 'schemaBuilder.builder.classNameDescriptionExtraction',
    defaultMessage: 'A unique name for this extraction class',
    description:
      'Description under the name field of the Add Class dialog (Document Schema tab) and of the Edit Class dialog of the schema builder.',
  },
  policyClassPlaceholder: {
    id: 'schemaBuilder.builder.policyClassPlaceholder',
    defaultMessage: 'e.g., ComplianceRules, SafetyChecks',
    description:
      'Placeholder of the name field of the Add Class dialog on the Policy Schema tab of the schema builder: two example class names.',
  },
  classPlaceholder: {
    id: 'schemaBuilder.builder.classPlaceholder',
    defaultMessage: 'e.g., Invoice, Customer, Address',
    description:
      'Placeholder of the name field of the Add Class dialog (Document Schema tab) and of the Edit Class dialog of the schema builder: three example class names.',
  },
  descriptionOptional: {
    id: 'schemaBuilder.builder.descriptionOptional',
    defaultMessage: 'Description (Optional)',
    description: 'Label of the description field of the Add Class, Edit Class and Add Attribute dialogs of the schema builder.',
  },
  classDescriptionHelp: {
    id: 'schemaBuilder.builder.classDescriptionHelp',
    defaultMessage: 'Describe what this class represents',
    description: 'Description under the description field of the Add Class and Edit Class dialogs of the schema builder.',
  },
  classDescriptionPlaceholder: {
    id: 'schemaBuilder.builder.classDescriptionPlaceholder',
    defaultMessage: 'e.g., Invoice document with line items',
    description:
      'Placeholder of the description field of the Add Class and Edit Class dialogs of the schema builder: an example description.',
  },
  addAnother: {
    id: 'schemaBuilder.builder.addAnother',
    defaultMessage: 'Add another',
    description:
      'Button of the Add Attribute dialog of the schema builder that adds the attribute and keeps the dialog open for the next one.',
  },
  ruleName: {
    id: 'schemaBuilder.builder.ruleName',
    defaultMessage: 'Rule Name',
    description: 'Label of the name field of the Add Rule dialog of the schema builder (Policy Schema tab).',
  },
  attributeName: {
    id: 'schemaBuilder.builder.attributeName',
    defaultMessage: 'Attribute Name',
    description: 'Label of the name field of the Add Attribute dialog of the schema builder (Document Schema tab).',
  },
  ruleNameHelp: {
    id: 'schemaBuilder.builder.ruleNameHelp',
    defaultMessage: 'The rule name',
    description: 'Description under the name field of the Add Rule dialog of the schema builder.',
  },
  attributeNameHelp: {
    id: 'schemaBuilder.builder.attributeNameHelp',
    defaultMessage: 'The field name to extract from documents',
    description: 'Description under the name field of the Add Attribute dialog of the schema builder.',
  },
  rulePlaceholder: {
    id: 'schemaBuilder.builder.rulePlaceholder',
    defaultMessage: 'e.g., checkCompliance, validateSafety',
    description: 'Placeholder of the name field of the Add Rule dialog of the schema builder: two example rule names.',
  },
  attributePlaceholder: {
    id: 'schemaBuilder.builder.attributePlaceholder',
    defaultMessage: 'e.g., invoiceNumber, customerName, total',
    description: 'Placeholder of the name field of the Add Attribute dialog of the schema builder: three example attribute names.',
  },
  ruleType: {
    id: 'schemaBuilder.builder.ruleType',
    defaultMessage: 'Rule Output Data Type',
    description: 'Label of the type field of the Add Rule dialog of the schema builder.',
  },
  attributeType: {
    id: 'schemaBuilder.builder.attributeType',
    defaultMessage: 'Attribute Type',
    description: 'Label of the type field of the Add Attribute dialog of the schema builder.',
  },
  ruleTypeHelp: {
    id: 'schemaBuilder.builder.ruleTypeHelp',
    defaultMessage: 'The type of data this rule validates',
    description: 'Description under the type field of the Add Rule dialog of the schema builder.',
  },
  attributeTypeHelp: {
    id: 'schemaBuilder.builder.attributeTypeHelp',
    defaultMessage: 'The type of data this field contains',
    description: 'Description under the type field of the Add Attribute dialog of the schema builder.',
  },
  attributeDescriptionHelp: {
    id: 'schemaBuilder.builder.attributeDescriptionHelp',
    defaultMessage: 'Describe what this field contains',
    description: 'Description under the description field of the Add Attribute dialog of the schema builder.',
  },
  attributeDescriptionPlaceholder: {
    id: 'schemaBuilder.builder.attributeDescriptionPlaceholder',
    defaultMessage: 'e.g., The unique invoice number for this document',
    description: 'Placeholder of the description field of the Add Attribute dialog of the schema builder: an example description.',
  },
  objectType: {
    id: 'schemaBuilder.builder.objectType',
    defaultMessage: 'Object Type',
    description: 'Label of the field of the Add Attribute dialog of the schema builder that sets the structure of an object attribute.',
  },
  arrayItemType: {
    id: 'schemaBuilder.builder.arrayItemType',
    defaultMessage: 'Array Item Type',
    description: 'Label of the field of the Add Attribute dialog of the schema builder that sets what a list attribute holds.',
  },
  objectTypeHelp: {
    id: 'schemaBuilder.builder.objectTypeHelp',
    defaultMessage: 'Define the structure: reference an existing class or create inline properties',
    description: 'Description under the Object Type field of the Add Attribute dialog of the schema builder.',
  },
  arrayItemTypeHelp: {
    id: 'schemaBuilder.builder.arrayItemTypeHelp',
    defaultMessage:
      'What type of items will this array contain? Reference a class to create a list of complex objects (e.g., list of persons)',
    description: 'Description under the Array Item Type field of the Add Attribute dialog of the schema builder.',
  },
  arrayItemTypeInfo: {
    id: 'schemaBuilder.builder.arrayItemTypeInfo',
    defaultMessage: 'Example: If you have a "person" class, select it here to create an array of person objects',
    description:
      'Example shown beside the Array Item Type field of the Add Attribute dialog of the schema builder. The word person in quotes is an example class name.',
  },
  inlineProperties: {
    id: 'schemaBuilder.builder.inlineProperties',
    defaultMessage: '⚙️ Inline properties',
    description:
      'Option of the Object Type drop-down of the Add Attribute dialog of the schema builder: the properties are defined inside the object. The gear emoji stays.',
  },
  simpleValues: {
    id: 'schemaBuilder.builder.simpleValues',
    defaultMessage: '📝 Simple values (string)',
    description:
      'Option of the Array Item Type drop-down of the Add Attribute dialog of the schema builder: the list holds plain text values. The note emoji stays.',
  },
  inlinePropertiesHelp: {
    id: 'schemaBuilder.builder.inlinePropertiesHelp',
    defaultMessage: 'Define properties directly in this object',
    description:
      'Description of the Inline properties option of the Object Type drop-down of the Add Attribute dialog of the schema builder.',
  },
  simpleValuesHelp: {
    id: 'schemaBuilder.builder.simpleValuesHelp',
    defaultMessage: 'Array of simple strings',
    description:
      'Description of the Simple values option of the Array Item Type drop-down of the Add Attribute dialog of the schema builder.',
  },
  referenceClass: {
    id: 'schemaBuilder.builder.referenceClass',
    defaultMessage: 'Reference the {name} class',
    description:
      'Description of a class option of the type drop-down of the Add Attribute dialog of the schema builder, when the class has no description of its own. {name} is the class name, shown as stored.',
  },
  referencePlaceholderArray: {
    id: 'schemaBuilder.builder.referencePlaceholderArray',
    defaultMessage: 'e.g., select "person" to create list of persons',
    description:
      'Placeholder of the Array Item Type drop-down of the Add Attribute dialog of the schema builder. The word person in quotes is an example class name.',
  },
  referencePlaceholderObject: {
    id: 'schemaBuilder.builder.referencePlaceholderObject',
    defaultMessage: 'Select a class or define inline',
    description: 'Placeholder of the Object Type drop-down of the Add Attribute dialog of the schema builder.',
  },
  editClassTitle: {
    id: 'schemaBuilder.builder.editClassTitle',
    defaultMessage: 'Edit Class',
    description: 'Title of the dialog of the schema builder that renames a class and changes its description.',
  },
  saveChanges: {
    id: 'schemaBuilder.builder.saveChanges',
    defaultMessage: 'Save Changes',
    description: 'Button of the Edit Class dialog of the schema builder that applies the changes.',
  },
  deleteClassTitle: {
    id: 'schemaBuilder.builder.deleteClassTitle',
    defaultMessage: 'Delete Class',
    description: 'Title of the dialog of the schema builder that asks to confirm deleting a class.',
  },
  delete: {
    id: 'schemaBuilder.builder.delete',
    defaultMessage: 'Delete',
    description: 'Button of the Delete Class dialog of the schema builder that deletes the class.',
  },
  deleteConfirm: {
    id: 'schemaBuilder.builder.deleteConfirm',
    defaultMessage: 'Are you sure you want to delete the class <strong>{name}</strong>? This action cannot be undone.',
    description: 'Warning in the Delete Class dialog of the schema builder. {name} is the class name, shown as stored, in bold.',
  },
  deleteAttributes: {
    id: 'schemaBuilder.builder.deleteAttributes',
    defaultMessage:
      '{count, plural, one {This class has # attribute that will also be deleted.} other {This class has # attributes that will also be deleted.}}',
    description: 'Notice in the Delete Class dialog of the schema builder when the class has attributes. {count} is how many.',
  },
  wipeTitle: {
    id: 'schemaBuilder.builder.wipeTitle',
    defaultMessage: '{kind, select, policy {Wipe All Rule Classes} other {Wipe All Document Classes}}',
    description:
      'Title of the dialog of the schema builder that asks to confirm deleting every class. kind is policy on the Policy Schema tab and document on the Document Schema tab.',
  },
  wipeConfirm: {
    id: 'schemaBuilder.builder.wipeConfirm',
    defaultMessage:
      '{kind, select, policy {Are you sure you want to delete {count, plural, =1 {<strong>the only policy class</strong>} other {<strong>all # policy classes</strong>}}? This action cannot be undone.} other {Are you sure you want to delete {count, plural, =1 {<strong>the only document class</strong>} other {<strong>all # document classes</strong>}}? This action cannot be undone.}}',
    description:
      'Warning in the Wipe All dialog of the schema builder. kind is policy on the Policy Schema tab and document on the Document Schema tab; {count} is how many classes there are (at least 1); the phrase in bold names the classes that will be deleted.',
  },
  wipeBodyPolicy: {
    id: 'schemaBuilder.builder.wipeBodyPolicy',
    defaultMessage: 'All policy classes and their attributes will be permanently removed.',
    description: 'Text in the Wipe All dialog of the Policy Schema tab of the schema builder.',
  },
  wipeBodyDocument: {
    id: 'schemaBuilder.builder.wipeBodyDocument',
    defaultMessage:
      'All document classes and their attributes will be permanently removed. You will need to recreate them or use the discovery feature to regenerate your schema.',
    description: 'Text in the Wipe All dialog of the Document Schema tab of the schema builder.',
  },
});

const bold = (chunks: React.ReactNode[]): React.JSX.Element => <strong>{chunks}</strong>;

interface SchemaClass {
  id: string;
  name: string;
  description?: string;
  attributes?: {
    properties?: Record<string, Record<string, unknown>>;
    required?: string[];
  };
  [key: string]: unknown;
}

interface ValidationError {
  path: string;
  message: string;
  keyword?: string;
  className?: string;
}

interface SchemaBuilderProps {
  initialSchema?: SchemaClass[] | Record<string, unknown> | null;
  onChange?: ((schema: unknown, isDirty: boolean) => void) | null;
  onValidate?: ((isValid: boolean, errors: ValidationError[]) => void) | null;
  isRuleSchema?: boolean;
  /** The server's document-specific findings; read only on the Policy Schema tab. */
  policyRuleFindings?: PolicyRuleFindings | null;
  /**
   * Show the classes without letting them change: every input is read-only, the controls
   * that add, edit, remove, reorder or wipe classes and attributes are not offered, and a
   * change that reaches the builder anyway is dropped. Selecting, expanding, previewing
   * and exporting still work. For a profile that cannot be saved, whose page says why.
   */
  readOnly?: boolean;
}

const SchemaBuilder = ({
  initialSchema = null,
  onChange = null,
  onValidate = null,
  isRuleSchema = false,
  highlightClassName = null,
  policyRuleFindings = null,
  readOnly = false,
}: SchemaBuilderProps & { highlightClassName?: string | null }): React.JSX.Element => {
  const {
    classes,
    selectedClassId,
    setSelectedClassId,
    selectedAttributeId,
    setSelectedAttributeId,
    isDirty,
    addClass: designerAddClass,
    addStandardClasses: designerAddStandardClasses,
    updateClass: designerUpdateClass,
    removeClass: designerRemoveClass,
    addAttribute: designerAddAttribute,
    updateAttribute: designerUpdateAttribute,
    renameAttribute: designerRenameAttribute,
    removeAttribute: designerRemoveAttribute,
    reorderAttributes: designerReorderAttributes,
    exportSchema,
    getSelectedClass,
    getSelectedAttribute,
    clearAllClasses: designerClearAllClasses,
  } = useSchemaDesigner(initialSchema || [], isRuleSchema);

  // A read-only builder drops every change, so an input that still reports one (an
  // onBlur that re-parses, the inspector's engine fix-up) cannot alter the classes. The
  // add actions are dropped here as well as at their call sites, so a control that
  // reaches one while read-only adds nothing either.
  const addClass = (name: string, description?: string): void => {
    if (!readOnly) designerAddClass(name, description);
  };
  const addStandardClasses: typeof designerAddStandardClasses = readOnly ? () => {} : designerAddStandardClasses;
  const addAttribute = (classId: string, attributeName: string, attributeType: string): void => {
    if (!readOnly) designerAddAttribute(classId, attributeName, attributeType);
  };
  const updateClass: typeof designerUpdateClass = readOnly ? () => {} : designerUpdateClass;
  const removeClass: typeof designerRemoveClass = readOnly ? () => {} : designerRemoveClass;
  const updateAttribute: typeof designerUpdateAttribute = readOnly ? () => {} : designerUpdateAttribute;
  const renameAttribute: typeof designerRenameAttribute = readOnly ? () => false : designerRenameAttribute;
  const removeAttribute: typeof designerRemoveAttribute = readOnly ? () => {} : designerRemoveAttribute;
  const reorderAttributes: typeof designerReorderAttributes = readOnly ? () => {} : designerReorderAttributes;
  const clearAllClasses: typeof designerClearAllClasses = readOnly ? () => {} : designerClearAllClasses;

  const { validateSchema } = useSchemaValidation();
  const intl = useIntl();
  const kind = isRuleSchema ? 'policy' : 'document';

  const [showPreview, setShowPreview] = useState(false);
  const [showAddClassModal, setShowAddClassModal] = useState(false);
  const [addClassMode, setAddClassMode] = useState<'choose' | 'custom' | 'standard'>('choose');
  const [showAddAttributeModal, setShowAddAttributeModal] = useState(false);
  const [newClassName, setNewClassName] = useState('');
  const [newClassDescription, setNewClassDescription] = useState('');
  const [newAttributeName, setNewAttributeName] = useState('');
  // Only the value is kept; the selected option is read from the type options at render, so its label follows the language.
  const [newAttributeType, setNewAttributeType] = useState('string');
  const [newAttributeDescription, setNewAttributeDescription] = useState('');
  // Only the value of the chosen reference class ('' is the inline / simple values choice), so its label follows the language.
  const [newAttributeReferenceClass, setNewAttributeReferenceClass] = useState<string | null>(null);
  const [showEditClassModal, setShowEditClassModal] = useState(false);
  const [editingClass, setEditingClass] = useState<SchemaClass | null>(null);
  const [showDeleteConfirmModal, setShowDeleteConfirmModal] = useState(false);
  const [classToDelete, setClassToDelete] = useState<SchemaClass | null>(null);
  const [showWipeAllModal, setShowWipeAllModal] = useState(false);
  const [aggregatedValidationErrors, setAggregatedValidationErrors] = useState<ValidationError[]>([]);

  const CLASS_NAME_PATTERN = /^[a-zA-Z0-9\-_]+$/;
  const isClassNameValid = (name: string): boolean => name.trim().length > 0 && CLASS_NAME_PATTERN.test(name.trim());
  const classNameErrorText =
    newClassName.trim() && !CLASS_NAME_PATTERN.test(newClassName.trim()) ? intl.formatMessage(messages.classNameInvalid) : '';

  const lastExportedSchemaRef = useRef<string | null>(null);
  const lastValidationResultRef = useRef<string | null>(null);

  // Debounce classes changes to reduce validation frequency
  const debouncedClasses = useDebounce(classes, 300);

  // Memoize the exported schema to avoid recalculating on every render
  const currentSchema = useMemo(() => exportSchema(), [exportSchema]);

  // Policy rules still flagged as they are now edited: a rule reworded or marked
  // as reviewed drops out before the profile is saved.
  const flaggedRuleCount = useMemo(() => {
    if (!isRuleSchema || !policyRuleFindings?.findings.length) return 0;
    return classes.reduce(
      (count, cls) =>
        count +
        Object.entries((cls.attributes?.properties || {}) as Record<string, Record<string, unknown>>).filter(
          ([name, rule]) =>
            specificityFlag(
              findingFor(policyRuleFindings, cls.name, name),
              name,
              rule?.description as string | undefined,
              rule?.[X_AWS_IDP_SPECIFICITY_REVIEWED],
            ) === 'flagged',
        ).length,
      0,
    );
  }, [classes, isRuleSchema, policyRuleFindings]);

  useEffect(() => {
    if (onChange) {
      const schemaString = JSON.stringify(currentSchema);
      if (schemaString !== lastExportedSchemaRef.current) {
        lastExportedSchemaRef.current = schemaString;
        onChange(currentSchema, isDirty);
      }
    }
  }, [currentSchema, isDirty, onChange]);

  // When the caller passes a highlightClassName (e.g. from the Policy Discovery
  // job's "View in Configuration" link), auto-select the matching class and
  // scroll its card into view so the user lands on the newly extracted rules.
  const highlightAppliedRef = useRef<string | null>(null);
  useEffect(() => {
    if (!highlightClassName || classes.length === 0) return;
    if (highlightAppliedRef.current === highlightClassName) return;
    const match = classes.find((c) => c.name === highlightClassName);
    if (!match) return;
    setSelectedClassId(match.id);
    highlightAppliedRef.current = highlightClassName;
    // Defer scroll until after DOM paints the selection outline
    setTimeout(() => {
      const el = document.querySelector(`[data-schema-class-id="${match.id}"]`);
      if (el instanceof HTMLElement) {
        el.scrollIntoView({ behavior: 'smooth', block: 'center' });
      }
    }, 100);
  }, [highlightClassName, classes, setSelectedClassId]);

  useEffect(() => {
    if (onValidate && debouncedClasses.length > 0) {
      const allErrors: ValidationError[] = [];
      let allValid = true;

      debouncedClasses.forEach((cls) => {
        const result = validateSchema(cls, debouncedClasses);
        if (!result.valid) {
          allValid = false;
          allErrors.push(...result.errors.map((err: ValidationError) => ({ ...err, className: cls.name })));
        }
      });

      const validationResult = JSON.stringify({ allValid, allErrors });
      if (validationResult !== lastValidationResultRef.current) {
        lastValidationResultRef.current = validationResult;
        setAggregatedValidationErrors(allErrors);
        onValidate(allValid, allErrors);
      }
    } else if (onValidate && debouncedClasses.length === 0) {
      if (lastValidationResultRef.current !== null) {
        lastValidationResultRef.current = null;
        setAggregatedValidationErrors([]);
        onValidate(true, []);
      }
    }
  }, [debouncedClasses, onValidate, validateSchema]);

  const handleAddClass = (): void => {
    if (readOnly) return;
    setAddClassMode(isRuleSchema ? 'custom' : 'choose');
    setShowAddClassModal(true);
  };

  const handleAddAttribute = (): void => {
    if (readOnly) return;
    if (!selectedClassId) {
      alert(intl.formatMessage(messages.selectClassFirst));
      return;
    }
    setShowAddAttributeModal(true);
  };

  const handleConfirmAddClass = (): void => {
    if (!readOnly && newClassName.trim()) {
      addClass(newClassName.trim(), newClassDescription.trim() || undefined);
      setNewClassName('');
      setNewClassDescription('');
      setShowAddClassModal(false);
    }
  };

  // Ref to the Add Attribute name input so "Add another" can refocus it.
  const addAttributeNameRef = useRef<InputProps.Ref>(null);

  // Add the attribute currently described in the modal. When `keepOpen` is true,
  // the modal stays open with the form reset and focus returned to the name field
  // ("Save and Add Another") so multiple attributes can be added in a row.
  const handleConfirmAddAttribute = (keepOpen = false): void => {
    if (!readOnly && newAttributeName.trim() && selectedClassId) {
      const attrName = newAttributeName.trim();
      addAttribute(selectedClassId, attrName, newAttributeType);

      const updates: Record<string, unknown> = {};
      if (newAttributeDescription.trim()) {
        updates.description = newAttributeDescription.trim();
      }

      // Auto-generate rule_id for rule schemas from the attribute name
      if (isRuleSchema) {
        let ruleId = attrName
          .toLowerCase()
          .replace(/[^a-z0-9]+/g, '_')
          .replace(/^_|_$/g, '');
        // Fallback if slug is empty (e.g. all-punctuation name)
        if (!ruleId) {
          ruleId = `rule_${Date.now()}`;
        }
        // Ensure uniqueness within the class
        const selectedClass = classes.find((c) => c.id === selectedClassId);
        if (selectedClass) {
          const existingIds = new Set(
            Object.values(selectedClass.attributes?.properties || {}).map((p: Record<string, unknown>) => p[X_AWS_IDP_RULE_ID] as string),
          );
          let suffix = 2;
          const baseId = ruleId;
          while (existingIds.has(ruleId)) {
            ruleId = `${baseId}_${suffix}`;
            suffix++;
          }
        }
        updates[X_AWS_IDP_RULE_ID] = ruleId;
      }

      // If object or array and a reference class is selected, add $ref
      if (newAttributeReferenceClass) {
        if (newAttributeType === 'object') {
          // Same shape the inspector's "Reference Existing Class" picker writes, so
          // the two routes to a reference cannot drift apart again (#957).
          Object.assign(updates, refAttributeUpdates(`#/$defs/${newAttributeReferenceClass}`));
        } else if (newAttributeType === 'array') {
          updates.items = refNode(newAttributeReferenceClass);
        }
      }

      if (Object.keys(updates).length > 0 && selectedClassId) {
        updateAttribute(selectedClassId, attrName, updates);
      }

      // Reset the form for the next entry.
      setNewAttributeName('');
      setNewAttributeType('string');
      setNewAttributeDescription('');
      setNewAttributeReferenceClass(null);

      if (keepOpen) {
        // Keep the modal open and return focus to the name field for fast entry.
        setTimeout(() => addAttributeNameRef.current?.focus(), 0);
      } else {
        setShowAddAttributeModal(false);
      }
    }
  };

  // Use TYPE_OPTIONS from constants, filtering to commonly used types
  const attributeTypeOptions = localizeOptions(
    intl,
    TYPE_OPTIONS.filter((opt) => ['string', 'number', 'boolean', 'object', 'array'].includes(opt.value)),
  );

  // The choices of the Object Type / Array Item Type drop-down, worded at render; the state keeps only the value.
  const referenceClassOptions = [
    {
      label: intl.formatMessage(newAttributeType === 'object' ? messages.inlineProperties : messages.simpleValues),
      value: '',
      description: intl.formatMessage(newAttributeType === 'object' ? messages.inlinePropertiesHelp : messages.simpleValuesHelp),
    },
    ...classes
      .filter((cls) => cls.id !== selectedClassId)
      .map((cls) => ({
        label: `🔗 ${cls.name}`,
        value: cls.name,
        description: cls.description || intl.formatMessage(messages.referenceClass, { name: cls.name }),
      })),
  ];

  const handleEditClass = (cls: SchemaClass): void => {
    if (readOnly) return;
    setEditingClass(cls);
    setNewClassName(cls.name);
    setNewClassDescription(cls.description || '');
    setShowEditClassModal(true);
  };

  const handleConfirmEditClass = (): void => {
    if (editingClass && newClassName.trim()) {
      updateClass(editingClass.id, {
        name: newClassName.trim(),
        description: newClassDescription.trim() || undefined,
      });
      setEditingClass(null);
      setNewClassName('');
      setNewClassDescription('');
      setShowEditClassModal(false);
    }
  };

  // Download a schema array as a pretty-printed JSON file.
  const downloadSchemaJson = (schema: unknown, filename: string): void => {
    const blob = new Blob([JSON.stringify(schema, null, 2)], { type: 'application/json' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    a.click();
    URL.revokeObjectURL(url);
  };

  // Export all document types (current behavior).
  const handleExportAll = (): void => {
    const schema = exportSchema();
    if (schema) {
      downloadSchemaJson(schema, `schema-${Date.now()}.json`);
    }
  };

  // Export only the currently-selected document type (plus its referenced shared
  // classes). Selected class must be a document type to be an exportable unit.
  const handleExportSelected = (): void => {
    const cls = getSelectedClass();
    if (!cls) return;
    const schema = exportSchema([cls.name as string]);
    if (schema) {
      const safeName = String(cls.name).replace(/[^a-zA-Z0-9._-]/g, '_');
      downloadSchemaJson(schema, `schema-${safeName}-${Date.now()}.json`);
    }
  };

  // Whether the current selection is a document type (only doc types export cleanly
  // as a standalone schema; shared classes are exported via the doc types that use them).
  const selectedClassForExport = getSelectedClass();
  const selectedIsDocType = Boolean(selectedClassForExport && selectedClassForExport[X_AWS_IDP_DOCUMENT_TYPE]);

  const handleWipeAll = (): void => {
    if (readOnly) return;
    setShowWipeAllModal(true);
  };

  const handleConfirmWipeAll = (): void => {
    clearAllClasses();
    setShowWipeAllModal(false);
  };

  const docTypeCount = classes.filter((c) => c[X_AWS_IDP_DOCUMENT_TYPE]).length;
  const _sharedCount = classes.filter((c) => !c[X_AWS_IDP_DOCUMENT_TYPE]).length;

  return (
    <SchemaBuilderReadOnlyContext.Provider value={readOnly}>
      {/* Floating breadcrumb bar showing current selection - fixed to viewport */}
      {(selectedClassId || selectedAttributeId) && (
        <div
          style={{
            position: 'sticky',
            top: 0,
            zIndex: 1000,
            backgroundColor: colorBackgroundContainerContent,
            borderBottom: `2px solid ${colorBorderItemSelected}`,
            padding: '12px 20px',
            boxShadow: '0 2px 4px rgba(0,0,0,0.1)',
            marginBottom: '16px',
          }}
        >
          <SpaceBetween direction="horizontal" size="xs" alignItems="center">
            {selectedClassId && (
              <>
                <Box fontSize="body-m" fontWeight="bold">
                  {getSelectedClass()?.name || intl.formatMessage(messages.unknownClass)}
                </Box>
                {getSelectedClass()?.[X_AWS_IDP_DOCUMENT_TYPE] && <DocumentTypeBadge isRuleSchema={isRuleSchema} />}
              </>
            )}
            {selectedAttributeId && (
              <>
                <Box fontSize="body-s" color="text-body-secondary">
                  ›
                </Box>
                <Box fontSize="body-m" color="text-label">
                  {selectedAttributeId}
                </Box>
                {getSelectedAttribute() && formatTypeBadge(getSelectedAttribute(), intl)}
              </>
            )}
            <Box {...({ flex: '1' } as Record<string, unknown>)} />
            <Button
              variant="inline-link"
              iconName="close"
              onClick={() => {
                setSelectedAttributeId(null);
                if (!selectedAttributeId) {
                  setSelectedClassId(null);
                }
              }}
              ariaLabel={intl.formatMessage(messages.clearSelection)}
            >
              {intl.formatMessage(selectedAttributeId ? messages.deselectAttribute : messages.deselectClass)}
            </Button>
          </SpaceBetween>
        </div>
      )}

      <SpaceBetween size="l">
        {isRuleSchema && policyRuleFindings?.error && <Alert type="error">{intl.formatMessage(specificityMessages.checkFailed)}</Alert>}
        {isRuleSchema && flaggedRuleCount > 0 && (
          <Alert type="warning" header={intl.formatMessage(specificityMessages.summary, { count: flaggedRuleCount })}>
            {intl.formatMessage(specificityMessages.summaryBody)}
          </Alert>
        )}
        {aggregatedValidationErrors.length > 0 && (
          <Alert
            type="error"
            dismissible
            onDismiss={() => setAggregatedValidationErrors([])}
            header={intl.formatMessage(messages.validationErrorsHeader)}
          >
            <ul>
              {aggregatedValidationErrors.map((error) => (
                <li key={`${error.className || 'unknown'}-${error.path}-${error.message}-${error.keyword || ''}`}>
                  {error.className && <strong>{error.className}</strong>}{' '}
                  {intl.formatMessage(messages.validationError, { path: error.path, message: describeServerText(error.message, intl) })}
                </li>
              ))}
            </ul>
          </Alert>
        )}

        <div style={{ maxHeight: 'calc(100vh - 200px)', overflow: 'auto' }}>
          <Container
            header={
              <Header
                variant="h2"
                actions={
                  <Box>
                    <SpaceBetween direction="horizontal" size="xs">
                      {!readOnly && (
                        <Button onClick={handleAddClass} iconName="add-plus">
                          {intl.formatMessage(isRuleSchema ? messages.addPolicyClass : messages.addClass)}
                        </Button>
                      )}
                      {!readOnly && (
                        <Button onClick={handleAddAttribute} disabled={!selectedClassId} iconName="add-plus">
                          {intl.formatMessage(isRuleSchema ? messages.addRule : messages.addAttribute)}
                        </Button>
                      )}
                      <Button onClick={() => setShowPreview(!showPreview)} iconName={showPreview ? 'view-vertical' : 'view-horizontal'}>
                        {intl.formatMessage(showPreview ? messages.hidePreview : messages.showPreview)}
                      </Button>
                      <ButtonDropdown
                        items={[
                          { id: 'export-all', text: intl.formatMessage(messages.exportAll), iconName: 'download' },
                          {
                            id: 'export-selected',
                            text: selectedClassForExport
                              ? intl.formatMessage(messages.exportSelected, { name: String(selectedClassForExport.name) })
                              : intl.formatMessage(messages.exportSelectedNone),
                            iconName: 'download',
                            disabled: !selectedIsDocType,
                            disabledReason: selectedClassForExport
                              ? intl.formatMessage(messages.exportOnlyDocTypes)
                              : intl.formatMessage(messages.exportSelectType, { kind }),
                          },
                        ]}
                        onItemClick={({ detail }) => {
                          if (detail.id === 'export-all') handleExportAll();
                          else if (detail.id === 'export-selected') handleExportSelected();
                        }}
                        disabled={classes.length === 0}
                      >
                        {intl.formatMessage(messages.export)}
                      </ButtonDropdown>
                      {!readOnly && (
                        <Button onClick={handleWipeAll} iconName="remove" disabled={classes.length === 0}>
                          {intl.formatMessage(messages.wipeAll)}
                        </Button>
                      )}
                    </SpaceBetween>
                  </Box>
                }
                description={intl.formatMessage(messages.headerDescription)}
              >
                {intl.formatMessage(messages.title)}
              </Header>
            }
          >
            <ColumnLayout columns={showPreview ? 2 : 3} variant="text-grid" minColumnWidth={300}>
              <Box>
                <SpaceBetween size="m">
                  <Header variant="h3">{intl.formatMessage(messages.classesHeader, { kind, count: docTypeCount })}</Header>

                  {classes.filter((c) => c[X_AWS_IDP_DOCUMENT_TYPE]).length === 0 && (
                    <Alert type="warning" header={intl.formatMessage(messages.noTypesHeader, { kind })}>
                      {intl.formatMessage(messages.noTypesBody, { kind })}
                    </Alert>
                  )}

                  <Box>
                    {!isRuleSchema && (
                      <Header {...({ variant: 'h4' } as Record<string, unknown>)}>{intl.formatMessage(messages.documentTypes)}</Header>
                    )}
                    <SpaceBetween size="s">
                      {classes.filter((c) => c[X_AWS_IDP_DOCUMENT_TYPE]).length === 0 && (
                        <Box fontSize="body-s" color="text-body-secondary" padding="s">
                          {intl.formatMessage(messages.noTypesYet, { kind })}
                        </Box>
                      )}
                      {classes
                        .filter((cls) => cls[X_AWS_IDP_DOCUMENT_TYPE])
                        .map((cls) => (
                          <Container key={cls.id} disableContentPaddings={false}>
                            <div
                              data-schema-class-id={cls.id}
                              role="button"
                              tabIndex={0}
                              onClick={() => setSelectedClassId(cls.id)}
                              onKeyDown={(e) => {
                                if (e.key === 'Enter' || e.key === ' ') {
                                  setSelectedClassId(cls.id);
                                }
                              }}
                              style={{
                                cursor: 'pointer',
                                padding: '12px',
                                borderRadius: '8px',
                                border: selectedClassId === cls.id ? `2px solid ${colorBorderItemSelected}` : '2px solid transparent',
                                backgroundColor: selectedClassId === cls.id ? colorBackgroundItemSelected : 'transparent',
                                transition: 'all 0.2s ease',
                              }}
                            >
                              <SpaceBetween size="xs">
                                <Box>
                                  <SpaceBetween direction="horizontal" size="s" alignItems="center">
                                    <DocumentTypeBadge isRuleSchema={isRuleSchema} />
                                    <Box fontWeight="bold">{cls.name}</Box>
                                    {!readOnly && (
                                      <Box float="right">
                                        <SpaceBetween direction="horizontal" size="xs">
                                          <Button
                                            variant="icon"
                                            iconName="edit"
                                            onClick={(e) => {
                                              e.stopPropagation();
                                              handleEditClass(cls);
                                            }}
                                            ariaLabel={intl.formatMessage(messages.editClass, { name: cls.name })}
                                          />
                                          <Button
                                            variant="icon"
                                            iconName="close"
                                            onClick={(e) => {
                                              e.stopPropagation();
                                              setClassToDelete(cls);
                                              setShowDeleteConfirmModal(true);
                                            }}
                                            ariaLabel={intl.formatMessage(messages.deleteClass, { name: cls.name })}
                                          />
                                        </SpaceBetween>
                                      </Box>
                                    )}
                                  </SpaceBetween>
                                </Box>
                                {cls.description && (
                                  <Box fontSize="body-s" color="text-body-secondary">
                                    {cls.description}
                                  </Box>
                                )}
                                <Box fontSize="body-s" color="text-body-secondary">
                                  {intl.formatMessage(messages.typeClassCount, {
                                    kind,
                                    count: Object.keys(cls.attributes?.properties || {}).length,
                                  })}
                                </Box>
                              </SpaceBetween>
                            </div>
                          </Container>
                        ))}
                    </SpaceBetween>
                  </Box>

                  {!isRuleSchema && (
                    <Box>
                      <Header {...({ variant: 'h4' } as Record<string, unknown>)}>{intl.formatMessage(messages.sharedClasses)}</Header>
                      <SpaceBetween size="s">
                        {classes.filter((c) => !c[X_AWS_IDP_DOCUMENT_TYPE]).length === 0 && (
                          <Box fontSize="body-s" color="text-body-secondary" padding="s">
                            {intl.formatMessage(messages.noSharedClasses)}
                          </Box>
                        )}
                        {classes
                          .filter((cls) => !cls[X_AWS_IDP_DOCUMENT_TYPE])
                          .map((cls) => (
                            <Container key={cls.id} disableContentPaddings={false}>
                              <div
                                data-schema-class-id={cls.id}
                                role="button"
                                tabIndex={0}
                                onClick={() => setSelectedClassId(cls.id)}
                                onKeyDown={(e) => {
                                  if (e.key === 'Enter' || e.key === ' ') {
                                    setSelectedClassId(cls.id);
                                  }
                                }}
                                style={{
                                  cursor: 'pointer',
                                  padding: '12px',
                                  borderRadius: '8px',
                                  border: selectedClassId === cls.id ? `2px solid ${colorBorderItemSelected}` : '2px solid transparent',
                                  backgroundColor: selectedClassId === cls.id ? colorBackgroundItemSelected : 'transparent',
                                  transition: 'all 0.2s ease',
                                }}
                              >
                                <SpaceBetween size="xs">
                                  <Box>
                                    <SpaceBetween direction="horizontal" size="s" alignItems="center">
                                      <Box fontWeight="bold">{cls.name}</Box>
                                      {!readOnly && (
                                        <Box float="right">
                                          <SpaceBetween direction="horizontal" size="xs">
                                            <Button
                                              variant="icon"
                                              iconName="edit"
                                              onClick={(e) => {
                                                e.stopPropagation();
                                                handleEditClass(cls);
                                              }}
                                              ariaLabel={intl.formatMessage(messages.editClass, { name: cls.name })}
                                            />
                                            <Button
                                              variant="icon"
                                              iconName="close"
                                              onClick={(e) => {
                                                e.stopPropagation();
                                                setClassToDelete(cls);
                                                setShowDeleteConfirmModal(true);
                                              }}
                                              ariaLabel={intl.formatMessage(messages.deleteClass, { name: cls.name })}
                                            />
                                          </SpaceBetween>
                                        </Box>
                                      )}
                                    </SpaceBetween>
                                  </Box>
                                  {cls.description && (
                                    <Box fontSize="body-s" color="text-body-secondary">
                                      {cls.description}
                                    </Box>
                                  )}
                                  <Box fontSize="body-s" color="text-body-secondary">
                                    {intl.formatMessage(messages.sharedClassCount, {
                                      count: Object.keys(cls.attributes?.properties || {}).length,
                                    })}
                                  </Box>
                                </SpaceBetween>
                              </div>
                            </Container>
                          ))}
                      </SpaceBetween>
                    </Box>
                  )}
                </SpaceBetween>
              </Box>

              {!showPreview && (
                <>
                  <SchemaCanvas
                    selectedClass={getSelectedClass()}
                    selectedAttributeId={selectedAttributeId}
                    onSelectAttribute={setSelectedAttributeId}
                    onUpdateAttribute={(name, updates) => {
                      if (selectedClassId) updateAttribute(selectedClassId, name, updates);
                    }}
                    onRemoveAttribute={(name) => {
                      if (selectedClassId) removeAttribute(selectedClassId, name);
                    }}
                    onReorder={(oldIndex, newIndex) => {
                      if (selectedClassId) reorderAttributes(selectedClassId, oldIndex, newIndex);
                    }}
                    onNavigateToClass={(classId) => {
                      setSelectedClassId(classId);
                      setSelectedAttributeId(null);
                    }}
                    onNavigateToAttribute={(classId, attributeName) => {
                      setSelectedClassId(classId);
                      setSelectedAttributeId(attributeName);
                    }}
                    onAddAttribute={readOnly ? null : handleAddAttribute}
                    availableClasses={classes}
                    isRuleSchema={isRuleSchema}
                    specificityFindings={isRuleSchema ? policyRuleFindings : null}
                  />

                  <SchemaInspector
                    selectedClass={getSelectedClass()}
                    selectedAttribute={getSelectedAttribute()}
                    selectedAttributeName={selectedAttributeId}
                    onUpdate={(updates) => {
                      if (selectedClassId && selectedAttributeId) updateAttribute(selectedClassId, selectedAttributeId, updates);
                    }}
                    onUpdateClass={(updates) => {
                      if (selectedClassId) updateClass(selectedClassId, updates);
                    }}
                    onRenameAttribute={(newName) => {
                      if (selectedClassId && selectedAttributeId) return renameAttribute(selectedClassId, selectedAttributeId, newName);
                      return false;
                    }}
                    availableClasses={classes}
                    isRequired={
                      (selectedAttributeId ? getSelectedClass()?.attributes?.required?.includes(selectedAttributeId) : false) || false
                    }
                    isRuleSchema={isRuleSchema}
                    specificityFinding={isRuleSchema ? findingFor(policyRuleFindings, getSelectedClass()?.name, selectedAttributeId) : null}
                    onToggleRequired={(checked) => {
                      const selectedClass = getSelectedClass();
                      if (!selectedClass || !selectedClass.attributes) return;

                      const currentRequired = selectedClass.attributes.required || [];
                      let newRequired: string[];

                      if (!selectedAttributeId || !selectedClassId) return;
                      if (checked) {
                        if (!currentRequired.includes(selectedAttributeId)) {
                          newRequired = [...currentRequired, selectedAttributeId];
                        } else {
                          return; // Already required
                        }
                      } else {
                        newRequired = currentRequired.filter((name) => name !== selectedAttributeId);
                      }

                      // Only update the required field, not the entire attributes object
                      // This ensures immer properly tracks the change and creates new references
                      updateClass(selectedClassId, {
                        attributes: {
                          required: newRequired,
                        },
                      });
                    }}
                    onNavigateToClass={(classId) => {
                      setSelectedClassId(classId);
                      setSelectedAttributeId(null);
                    }}
                    onNavigateToAttribute={(classId, attributeName) => {
                      setSelectedClassId(classId);
                      setSelectedAttributeId(attributeName);
                    }}
                  />
                </>
              )}

              {showPreview && (
                <SchemaPreviewTabs
                  classes={classes}
                  selectedClassId={selectedClassId}
                  exportedSchemas={currentSchema}
                  onSelectClass={(classId) => {
                    setSelectedClassId(classId);
                    setSelectedAttributeId(null);
                  }}
                />
              )}
            </ColumnLayout>
          </Container>
        </div>

        {/* The dialogs only change the classes, so a read-only builder has none. */}
        {!readOnly && (
          <>
            <Modal
              visible={showAddClassModal}
              onDismiss={() => {
                setShowAddClassModal(false);
                setAddClassMode('choose');
                setNewClassName('');
                setNewClassDescription('');
              }}
              size={addClassMode === 'standard' ? 'large' : 'medium'}
              header={
                addClassMode === 'choose'
                  ? intl.formatMessage(messages.addClass)
                  : addClassMode === 'standard'
                    ? intl.formatMessage(messages.importStandardClass)
                    : isRuleSchema
                      ? intl.formatMessage(messages.addPolicyClass)
                      : intl.formatMessage(messages.addCustomClass)
              }
              footer={
                addClassMode === 'custom' ? (
                  <Box float="right">
                    <SpaceBetween direction="horizontal" size="xs">
                      <Button
                        variant="link"
                        onClick={() => {
                          if (!isRuleSchema) {
                            setAddClassMode('choose');
                            setNewClassName('');
                            setNewClassDescription('');
                          } else {
                            setShowAddClassModal(false);
                            setNewClassName('');
                            setNewClassDescription('');
                          }
                        }}
                      >
                        {intl.formatMessage(isRuleSchema ? messages.cancel : messages.back)}
                      </Button>
                      <Button variant="primary" onClick={handleConfirmAddClass} disabled={!isClassNameValid(newClassName)}>
                        {intl.formatMessage(isRuleSchema ? messages.addPolicyClass : messages.addClass)}
                      </Button>
                    </SpaceBetween>
                  </Box>
                ) : addClassMode === 'choose' ? (
                  <Box float="right">
                    <Button
                      variant="link"
                      onClick={() => {
                        setShowAddClassModal(false);
                        setAddClassMode('choose');
                      }}
                    >
                      {intl.formatMessage(messages.cancel)}
                    </Button>
                  </Box>
                ) : undefined /* standard mode has its own footer via StandardClassCatalog */
              }
            >
              {addClassMode === 'choose' && (
                <SpaceBetween size="l">
                  <Box variant="p">{intl.formatMessage(messages.howToCreate)}</Box>
                  <ColumnLayout columns={2}>
                    <div
                      role="button"
                      tabIndex={0}
                      onClick={() => setAddClassMode('custom')}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') setAddClassMode('custom');
                      }}
                      style={{
                        padding: '20px',
                        border: `2px solid ${colorBorderDividerSecondary}`,
                        borderRadius: '12px',
                        cursor: 'pointer',
                        textAlign: 'center',
                        transition: 'all 0.2s ease',
                      }}
                      onMouseEnter={(e) => {
                        e.currentTarget.style.borderColor = colorBorderItemSelected;
                        e.currentTarget.style.backgroundColor = colorBackgroundItemSelected;
                      }}
                      onMouseLeave={(e) => {
                        e.currentTarget.style.borderColor = colorBorderDividerSecondary;
                        e.currentTarget.style.backgroundColor = 'transparent';
                      }}
                    >
                      <SpaceBetween size="s">
                        <Box fontSize="heading-m">📝</Box>
                        <Box fontWeight="bold" fontSize="body-m">
                          {intl.formatMessage(messages.customClass)}
                        </Box>
                        <Box fontSize="body-s" color="text-body-secondary">
                          {intl.formatMessage(messages.customClassBody)}
                        </Box>
                      </SpaceBetween>
                    </div>
                    <div
                      role="button"
                      tabIndex={0}
                      onClick={() => setAddClassMode('standard')}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter' || e.key === ' ') setAddClassMode('standard');
                      }}
                      style={{
                        padding: '20px',
                        border: `2px solid ${colorBorderDividerSecondary}`,
                        borderRadius: '12px',
                        cursor: 'pointer',
                        textAlign: 'center',
                        transition: 'all 0.2s ease',
                      }}
                      onMouseEnter={(e) => {
                        e.currentTarget.style.borderColor = colorBorderItemSelected;
                        e.currentTarget.style.backgroundColor = colorBackgroundItemSelected;
                      }}
                      onMouseLeave={(e) => {
                        e.currentTarget.style.borderColor = colorBorderDividerSecondary;
                        e.currentTarget.style.backgroundColor = 'transparent';
                      }}
                    >
                      <SpaceBetween size="s">
                        <Box fontSize="heading-m">📦</Box>
                        <Box fontWeight="bold" fontSize="body-m">
                          {intl.formatMessage(messages.standardClass)}
                        </Box>
                        <Box fontSize="body-s" color="text-body-secondary">
                          {intl.formatMessage(messages.standardClassBody)}
                        </Box>
                      </SpaceBetween>
                    </div>
                  </ColumnLayout>
                </SpaceBetween>
              )}

              {addClassMode === 'custom' && (
                <SpaceBetween size="m">
                  <FormField
                    label={intl.formatMessage(isRuleSchema ? messages.policyClassName : messages.className)}
                    description={intl.formatMessage(
                      isRuleSchema ? messages.classNameDescriptionRule : messages.classNameDescriptionExtraction,
                    )}
                    errorText={classNameErrorText}
                  >
                    <Input
                      value={newClassName}
                      onChange={({ detail }) => setNewClassName(detail.value)}
                      placeholder={intl.formatMessage(isRuleSchema ? messages.policyClassPlaceholder : messages.classPlaceholder)}
                    />
                  </FormField>
                  <FormField
                    label={intl.formatMessage(messages.descriptionOptional)}
                    description={intl.formatMessage(messages.classDescriptionHelp)}
                  >
                    <Textarea
                      value={newClassDescription}
                      onChange={({ detail }) => setNewClassDescription(detail.value)}
                      placeholder={intl.formatMessage(messages.classDescriptionPlaceholder)}
                      rows={3}
                    />
                  </FormField>
                </SpaceBetween>
              )}

              {addClassMode === 'standard' && (
                <StandardClassCatalog
                  onImport={(schemas) => {
                    addStandardClasses(schemas as Record<string, unknown>[]);
                    setShowAddClassModal(false);
                    setAddClassMode('choose');
                  }}
                  existingClassNames={classes.map((c) => c.name)}
                  onCancel={() => {
                    setAddClassMode('choose');
                  }}
                />
              )}
            </Modal>

            <Modal
              visible={showAddAttributeModal}
              onDismiss={() => {
                setShowAddAttributeModal(false);
                setNewAttributeName('');
                setNewAttributeType('string');
                setNewAttributeDescription('');
                setNewAttributeReferenceClass(null);
              }}
              header={intl.formatMessage(isRuleSchema ? messages.addRule : messages.addAttribute)}
              footer={
                <Box float="right">
                  <SpaceBetween direction="horizontal" size="xs">
                    <Button
                      variant="link"
                      onClick={() => {
                        setShowAddAttributeModal(false);
                        setNewAttributeName('');
                        setNewAttributeType('string');
                        setNewAttributeDescription('');
                        setNewAttributeReferenceClass(null);
                      }}
                    >
                      {intl.formatMessage(messages.cancel)}
                    </Button>
                    <Button variant="normal" onClick={() => handleConfirmAddAttribute(true)} disabled={!newAttributeName.trim()}>
                      {intl.formatMessage(messages.addAnother)}
                    </Button>
                    <Button variant="primary" onClick={() => handleConfirmAddAttribute(false)} disabled={!newAttributeName.trim()}>
                      {intl.formatMessage(isRuleSchema ? messages.addRule : messages.addAttribute)}
                    </Button>
                  </SpaceBetween>
                </Box>
              }
            >
              <SpaceBetween size="m">
                <FormField
                  label={intl.formatMessage(isRuleSchema ? messages.ruleName : messages.attributeName)}
                  description={intl.formatMessage(isRuleSchema ? messages.ruleNameHelp : messages.attributeNameHelp)}
                >
                  <Input
                    ref={addAttributeNameRef}
                    value={newAttributeName}
                    onChange={({ detail }) => setNewAttributeName(detail.value)}
                    placeholder={intl.formatMessage(isRuleSchema ? messages.rulePlaceholder : messages.attributePlaceholder)}
                  />
                </FormField>
                <FormField
                  label={intl.formatMessage(isRuleSchema ? messages.ruleType : messages.attributeType)}
                  description={intl.formatMessage(isRuleSchema ? messages.ruleTypeHelp : messages.attributeTypeHelp)}
                >
                  <Select
                    selectedOption={attributeTypeOptions.find((option) => option.value === newAttributeType) ?? null}
                    onChange={({ detail }) => setNewAttributeType(detail.selectedOption.value as string)}
                    options={attributeTypeOptions}
                  />
                </FormField>
                <FormField
                  label={intl.formatMessage(messages.descriptionOptional)}
                  description={intl.formatMessage(messages.attributeDescriptionHelp)}
                >
                  <Textarea
                    value={newAttributeDescription}
                    onChange={({ detail }) => setNewAttributeDescription(detail.value)}
                    placeholder={intl.formatMessage(messages.attributeDescriptionPlaceholder)}
                    rows={3}
                  />
                </FormField>

                {(newAttributeType === 'object' || newAttributeType === 'array') && classes.length > 1 && (
                  <FormField
                    label={intl.formatMessage(newAttributeType === 'object' ? messages.objectType : messages.arrayItemType)}
                    description={
                      newAttributeType === 'object'
                        ? intl.formatMessage(messages.objectTypeHelp)
                        : intl.formatMessage(messages.arrayItemTypeHelp)
                    }
                    info={newAttributeType === 'array' ? <Box>{intl.formatMessage(messages.arrayItemTypeInfo)}</Box> : undefined}
                  >
                    <Select
                      selectedOption={
                        newAttributeReferenceClass === null
                          ? null
                          : (referenceClassOptions.find((option) => option.value === newAttributeReferenceClass) ?? null)
                      }
                      onChange={({ detail }) => setNewAttributeReferenceClass(detail.selectedOption.value ?? '')}
                      options={referenceClassOptions}
                      placeholder={intl.formatMessage(
                        newAttributeType === 'array' ? messages.referencePlaceholderArray : messages.referencePlaceholderObject,
                      )}
                    />
                  </FormField>
                )}
              </SpaceBetween>
            </Modal>

            <Modal
              visible={showEditClassModal}
              onDismiss={() => {
                setShowEditClassModal(false);
                setEditingClass(null);
                setNewClassName('');
                setNewClassDescription('');
              }}
              header={intl.formatMessage(messages.editClassTitle)}
              footer={
                <Box float="right">
                  <SpaceBetween direction="horizontal" size="xs">
                    <Button
                      variant="link"
                      onClick={() => {
                        setShowEditClassModal(false);
                        setEditingClass(null);
                        setNewClassName('');
                        setNewClassDescription('');
                      }}
                    >
                      {intl.formatMessage(messages.cancel)}
                    </Button>
                    <Button variant="primary" onClick={handleConfirmEditClass} disabled={!isClassNameValid(newClassName)}>
                      {intl.formatMessage(messages.saveChanges)}
                    </Button>
                  </SpaceBetween>
                </Box>
              }
            >
              <SpaceBetween size="m">
                <FormField
                  label={intl.formatMessage(messages.className)}
                  description={intl.formatMessage(messages.classNameDescriptionExtraction)}
                  errorText={classNameErrorText}
                >
                  <Input
                    value={newClassName}
                    onChange={({ detail }) => setNewClassName(detail.value)}
                    placeholder={intl.formatMessage(messages.classPlaceholder)}
                  />
                </FormField>
                <FormField
                  label={intl.formatMessage(messages.descriptionOptional)}
                  description={intl.formatMessage(messages.classDescriptionHelp)}
                >
                  <Textarea
                    value={newClassDescription}
                    onChange={({ detail }) => setNewClassDescription(detail.value)}
                    placeholder={intl.formatMessage(messages.classDescriptionPlaceholder)}
                    rows={3}
                  />
                </FormField>
              </SpaceBetween>
            </Modal>

            <Modal
              visible={showDeleteConfirmModal}
              onDismiss={() => {
                setShowDeleteConfirmModal(false);
                setClassToDelete(null);
              }}
              header={intl.formatMessage(messages.deleteClassTitle)}
              footer={
                <Box float="right">
                  <SpaceBetween direction="horizontal" size="xs">
                    <Button
                      variant="link"
                      onClick={() => {
                        setShowDeleteConfirmModal(false);
                        setClassToDelete(null);
                      }}
                    >
                      {intl.formatMessage(messages.cancel)}
                    </Button>
                    <Button
                      variant="primary"
                      onClick={() => {
                        if (classToDelete) {
                          removeClass(classToDelete.id);
                        }
                        setShowDeleteConfirmModal(false);
                        setClassToDelete(null);
                      }}
                    >
                      {intl.formatMessage(messages.delete)}
                    </Button>
                  </SpaceBetween>
                </Box>
              }
            >
              <SpaceBetween size="m">
                <Alert type="warning">
                  <FormattedMessage {...messages.deleteConfirm} values={{ name: classToDelete?.name ?? '', strong: bold }} />
                </Alert>
                {classToDelete && Object.keys(classToDelete.attributes?.properties || {}).length > 0 && (
                  <Alert type="info">
                    {intl.formatMessage(messages.deleteAttributes, { count: Object.keys(classToDelete.attributes!.properties!).length })}
                  </Alert>
                )}
              </SpaceBetween>
            </Modal>

            <Modal
              visible={showWipeAllModal}
              onDismiss={() => setShowWipeAllModal(false)}
              header={intl.formatMessage(messages.wipeTitle, { kind })}
              footer={
                <Box float="right">
                  <SpaceBetween direction="horizontal" size="xs">
                    <Button variant="link" onClick={() => setShowWipeAllModal(false)}>
                      {intl.formatMessage(messages.cancel)}
                    </Button>
                    <Button variant="primary" onClick={handleConfirmWipeAll}>
                      {intl.formatMessage(messages.wipeAll)}
                    </Button>
                  </SpaceBetween>
                </Box>
              }
            >
              <SpaceBetween size="m">
                <Alert type="error">
                  <FormattedMessage {...messages.wipeConfirm} values={{ kind, count: classes.length, strong: bold }} />
                </Alert>
                <Box variant="p">{intl.formatMessage(isRuleSchema ? messages.wipeBodyPolicy : messages.wipeBodyDocument)}</Box>
              </SpaceBetween>
            </Modal>
          </>
        )}
      </SpaceBetween>
    </SchemaBuilderReadOnlyContext.Provider>
  );
};

export default SchemaBuilder;
