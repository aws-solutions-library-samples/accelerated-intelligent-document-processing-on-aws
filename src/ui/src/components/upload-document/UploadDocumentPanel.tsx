// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

// src/components/upload-document/UploadDocumentPanel.jsx
import { ConsoleLogger } from 'aws-amplify/utils';
import React, { useState, useEffect } from 'react';
import { defineMessages, FormattedMessage, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';
import {
  Button,
  Container,
  Header,
  SpaceBetween,
  FormField,
  StatusIndicator,
  Alert,
  Input,
  FileUpload,
  Select,
  SegmentedControl,
  Checkbox,
  Box,
  Textarea,
  Link,
} from '@cloudscape-design/components';
import type { SelectProps } from '@cloudscape-design/components';
import yaml from 'js-yaml';
import { generateClient } from '../../api/client-shim';

import { uploadDocument } from '../../graphql/generated';

import useConfigurationVersions from '../../hooks/use-configuration-versions';
import ConfigRevisionSelector from '../common/ConfigRevisionSelector';
import useUserRole from '../../hooks/use-user-role';
import { mayWriteProfile } from '../discovery/writableProfiles';
import useSampleDocuments, { type SampleDocument } from '../../hooks/use-sample-documents';
import useConfigurationLibrary from '../../hooks/use-configuration-library';
import useConfigPrefixMappings, { type ConfigAssignmentPreview } from '../../hooks/use-config-prefix-mappings';
import { canonicalKey, sanitizeFileName } from '../../utils/config-prefix-key';

const logger = new ConsoleLogger('UploadDocumentPanel');

import useSettingsContext from '../../contexts/settings';
import { SUPPORTED_UPLOAD_EXTENSIONS } from '../common/constants';
import { ATTRIBUTES_EXAMPLE, attributesArgument } from './attributes-argument';
import { documentDetailHref } from '../../routes/constants';
import useFileTokenFormatters from '../common/useFileTokenFormatters';
import { extractGraphQLErrorMessage } from '../../hooks/utils/graphql-error';

const client = generateClient();

interface UploadStatusItem {
  file: string;
  status: 'success' | 'error';
  objectKey?: string;
  error?: string;
}

type UploadSource = 'local' | 'sample';

// Derive the config_library/unified pattern directory the sample's config lives
// under. Samples currently only ship for the unified architecture, so this is
// always 'unified'; kept as a helper to mirror ConfigurationLayout's mapping.
const SAMPLE_CONFIG_PATTERN_DIR = 'unified';

const messages = defineMessages<{
  title: NoMessageValues;
  noInputBucket: NoMessageValues;
  errorNoFiles: NoMessageValues;
  errorNoSample: NoMessageValues;
  uploadFailed: { readonly error: string };
  importFailed: { readonly error: string };
  outOfScope: NoMessageValues;
  refused: NoMessageValues;
  refusedAdvice: NoMessageValues;
  mappingWins: NoMessageValues;
  selectionWins: NoMessageValues;
  sourceLabel: NoMessageValues;
  sourceLocal: NoMessageValues;
  sourceSample: NoMessageValues;
  prefixLabel: NoMessageValues;
  prefixPlaceholder: NoMessageValues;
  profileLabel: NoMessageValues;
  profileDescription: NoMessageValues;
  profileLoading: NoMessageValues;
  profilePlaceholder: NoMessageValues;
  filesLabel: NoMessageValues;
  filesConstraint: NoMessageValues;
  chooseMultiple: NoMessageValues;
  chooseSingle: NoMessageValues;
  dropMultiple: NoMessageValues;
  dropSingle: NoMessageValues;
  removeFile: { readonly index: number };
  errorIcon: NoMessageValues;
  warningIcon: NoMessageValues;
  sampleLabel: NoMessageValues;
  sampleDescription: NoMessageValues;
  sampleLoading: NoMessageValues;
  sampleEmpty: NoMessageValues;
  sampleFileCount: { readonly count: number };
  autoImportLabel: { readonly configId: string };
  autoImportHint: { readonly configId: string };
  autoImportAlreadyImported: { readonly configId: string };
  autoImportUnavailable: { readonly configId: string };
  resultsTitle: NoMessageValues;
  resultsSuccess: NoMessageValues;
  resultsFailed: { readonly error: string };
  resultsLine: { readonly file: string; readonly result: string };
  importedProfileDescription: NoMessageValues;
  invalidConfigFormat: { readonly configId: string };
  configImportFailed: { readonly configId: string };
  putMethodUnsupported: NoMessageValues;
  httpError: { readonly status: number };
  resultsObjectKey: { readonly key: string; readonly link: MessageTag };
  attributesLabel: NoMessageValues;
  attributesDescription: { readonly example: string };
  attributesInvalid: { readonly example: string };
}>({
  title: {
    id: 'documents.upload.title',
    defaultMessage: 'Upload Documents',
    description: 'Heading of the Upload Documents page.',
  },
  noInputBucket: {
    id: 'documents.upload.noInputBucket',
    defaultMessage: 'Input bucket not configured',
    description: 'Error on the Upload Documents page when the stack has no input bucket to upload to.',
  },
  errorNoFiles: {
    id: 'documents.upload.errorNoFiles',
    defaultMessage: 'Please select at least one file to upload',
    description: 'Error on the Upload Documents page when Upload is pressed with no file chosen.',
  },
  errorNoSample: {
    id: 'documents.upload.errorNoSample',
    defaultMessage: 'Please select a sample document to upload',
    description: 'Error on the Upload Documents page when Process sample is pressed with no sample chosen.',
  },
  uploadFailed: {
    id: 'documents.upload.uploadFailed',
    defaultMessage: 'Upload process failed: {error}',
    description: 'Error on the Upload Documents page when the upload as a whole fails. {error} is the error message.',
  },
  importFailed: {
    id: 'documents.upload.importFailed',
    defaultMessage: 'Configuration import failed: {error}',
    description:
      'Error on the Upload Documents page when the library configuration of a sample could not be imported. {error} is the error message.',
  },
  outOfScope: {
    id: 'documents.upload.outOfScope',
    defaultMessage: 'You cannot upload to this folder',
    description:
      'Heading of the error alert when the user may not upload under the folder prefix entered. The reason from the server follows.',
  },
  refused: {
    id: 'documents.upload.refused',
    defaultMessage: 'This upload would be refused',
    description:
      'Heading of the error alert when the server would refuse an upload under the folder prefix entered. The reason from the server follows.',
  },
  refusedAdvice: {
    id: 'documents.upload.refusedAdvice',
    defaultMessage: 'Choose that profile, or upload somewhere else.',
    description: 'Advice after the reason in the refusal alert, when a prefix mapping requires the configuration profile the reason names.',
  },
  mappingWins: {
    id: 'documents.upload.mappingWins',
    defaultMessage: 'Your profile selection will be ignored',
    description:
      'Heading of the warning when a prefix mapping processes the upload under another configuration profile than the one selected.',
  },
  selectionWins: {
    id: 'documents.upload.selectionWins',
    defaultMessage: 'Your selection overrides the mapping',
    description: 'Heading of the warning when the selected configuration profile takes precedence over the prefix mapping of the folder.',
  },
  sourceLabel: {
    id: 'documents.upload.source.label',
    defaultMessage: 'Document source',
    description: 'Label of the control that chooses where the documents to upload come from.',
  },
  sourceLocal: {
    id: 'documents.upload.source.local',
    defaultMessage: 'From my computer',
    description: 'Option of the document source control: upload files from the computer.',
  },
  sourceSample: {
    id: 'documents.upload.source.sample',
    defaultMessage: 'Sample documents',
    description: 'Option of the document source control: process one of the bundled sample documents.',
  },
  prefixLabel: {
    id: 'documents.upload.prefix.label',
    defaultMessage: 'Optional folder prefix (e.g., invoices/2024)',
    description: 'Label of the text field for the folder prefix the documents are uploaded under. "invoices/2024" is an example prefix.',
  },
  prefixPlaceholder: {
    id: 'documents.upload.prefix.placeholder',
    defaultMessage: 'Leave empty for root folder',
    description: 'Placeholder of the folder prefix field: with no prefix the documents go to the root folder.',
  },
  profileLabel: {
    id: 'documents.upload.profile.label',
    defaultMessage: 'Configuration Profile',
    description: 'Label of the selector of the configuration profile the documents are processed with.',
  },
  profileDescription: {
    id: 'documents.upload.profile.description',
    defaultMessage: 'Select which configuration profile to use for processing these documents',
    description: 'Help text under the Configuration Profile label on the Upload Documents page.',
  },
  profileLoading: {
    id: 'documents.upload.profile.loading',
    defaultMessage: 'Loading profiles...',
    description: 'Placeholder and loading text of the configuration profile selector while the profiles load.',
  },
  profilePlaceholder: {
    id: 'documents.upload.profile.placeholder',
    defaultMessage: 'Select configuration profile',
    description: 'Placeholder of the configuration profile selector when no profile is selected.',
  },
  filesLabel: {
    id: 'documents.upload.files.label',
    defaultMessage: 'Select files to upload',
    description: 'Label of the file picker on the Upload Documents page.',
  },
  filesConstraint: {
    id: 'documents.upload.files.constraint',
    defaultMessage: 'Multiple files allowed. Spreadsheet, Word, and text files are converted on the backend.',
    description: 'Hint under the file picker: several files can be chosen, and some file types are converted by the server.',
  },
  chooseMultiple: {
    id: 'documents.upload.files.chooseMultiple',
    defaultMessage: 'Choose files',
    description: 'Button of the file picker that opens the file chooser, when several files can be chosen.',
  },
  chooseSingle: {
    id: 'documents.upload.files.chooseSingle',
    defaultMessage: 'Choose file',
    description: 'Button of the file picker that opens the file chooser, when one file can be chosen.',
  },
  dropMultiple: {
    id: 'documents.upload.files.dropMultiple',
    defaultMessage: 'Drop files to upload',
    description: 'Text of the drop zone shown while files are dragged over the page, when several files can be dropped.',
  },
  dropSingle: {
    id: 'documents.upload.files.dropSingle',
    defaultMessage: 'Drop file to upload',
    description: 'Text of the drop zone shown while a file is dragged over the page, when one file can be dropped.',
  },
  removeFile: {
    id: 'documents.upload.files.removeFile',
    defaultMessage: 'Remove file {index, number}',
    description: 'Screen-reader label of the button that removes a chosen file. {index} is the position of the file in the list, from 1.',
  },
  errorIcon: {
    id: 'documents.upload.files.errorIcon',
    defaultMessage: 'Error',
    description: 'Screen-reader label of the error icon next to a chosen file.',
  },
  warningIcon: {
    id: 'documents.upload.files.warningIcon',
    defaultMessage: 'Warning',
    description: 'Screen-reader label of the warning icon next to a chosen file.',
  },
  sampleLabel: {
    id: 'documents.upload.sample.label',
    defaultMessage: 'Select a sample document',
    description: 'Label of the sample document selector, and its placeholder when no sample is selected.',
  },
  sampleDescription: {
    id: 'documents.upload.sample.description',
    defaultMessage: 'Bundled sample documents you can process without downloading them first',
    description: 'Help text under the sample document selector.',
  },
  sampleLoading: {
    id: 'documents.upload.sample.loading',
    defaultMessage: 'Loading samples...',
    description: 'Placeholder and loading text of the sample document selector while the samples load.',
  },
  sampleEmpty: {
    id: 'documents.upload.sample.empty',
    defaultMessage: 'No sample documents available',
    description: 'Shown in the sample document selector when there is no sample document.',
  },
  sampleFileCount: {
    id: 'documents.upload.sample.fileCount',
    defaultMessage: '{count, plural, one {# file} other {# files}}',
    description: 'Tag next to a sample that is a batch of files, in the sample document selector. {count} is the number of files.',
  },
  autoImportLabel: {
    id: 'documents.upload.autoImport.label',
    defaultMessage: 'Also import and use its configuration ({configId})',
    description:
      'Checkbox label: also import the library configuration the selected sample is tuned for, and process the sample with it. {configId} is the name of that configuration.',
  },
  autoImportHint: {
    id: 'documents.upload.autoImport.hint',
    defaultMessage:
      'This sample is tuned for the “{configId}” library configuration, which is not yet imported. It will be saved as a new configuration profile and selected for processing.',
    description: 'Text under the import checkbox. {configId} is the name of the library configuration the sample is tuned for.',
  },
  autoImportAlreadyImported: {
    id: 'documents.upload.autoImport.alreadyImported',
    defaultMessage:
      'This sample is tuned for the “{configId}” configuration profile, which has been pre-selected above. You can choose a different version if you prefer.',
    description:
      'Shown when the configuration profile the selected sample is tuned for exists, whether the stack deployed it or it was imported earlier. {configId} is the name of that profile.',
  },
  autoImportUnavailable: {
    id: 'documents.upload.autoImport.unavailable',
    defaultMessage:
      'The “{configId}” configuration could not be loaded from the configuration library. If it is a stack-managed profile your access does not include, there is nothing to import: clear “Also import and use its configuration” and choose a configuration version you can use.',
    description:
      "Error when the configuration a sample is tuned for could not be read from the configuration library. The commonest cause is a stack-managed profile outside the user's configuration scope, which has no library copy. {configId} is the profile name; the quoted phrase is the checkbox label above it.",
  },
  resultsTitle: {
    id: 'documents.upload.results.title',
    defaultMessage: 'Upload Results:',
    description: 'Heading of the upload results, one line per file.',
  },
  resultsSuccess: {
    id: 'documents.upload.results.success',
    defaultMessage: 'Uploaded successfully',
    description: 'Result of one file in the upload results, after the file name and a colon: the upload succeeded.',
  },
  resultsFailed: {
    id: 'documents.upload.results.failed',
    defaultMessage: 'Failed - {error}',
    description:
      'Result of one file in the upload results, after the file name and a colon: the upload failed. {error} is the error message.',
  },
  resultsLine: {
    id: 'documents.upload.results.line',
    defaultMessage: '{file}: {result}',
    description:
      "One line of the upload results: {file} is the file name and {result} is how its upload went (documents.upload.results.success or documents.upload.results.failed). Put the language's spacing before the colon.",
  },
  importedProfileDescription: {
    id: 'documents.upload.autoImport.profileDescription',
    defaultMessage: 'Imported from configuration library for sample document',
    description:
      'Description saved with the new configuration profile that is created when a sample document is uploaded with its library configuration. Shown in the configuration profile list.',
  },
  invalidConfigFormat: {
    id: 'documents.upload.autoImport.invalidFormat',
    defaultMessage: "Invalid configuration format for ''{configId}''",
    description:
      'Error when the library configuration of a sample document is not a valid configuration file. {configId} is the name of the configuration; it is shown between single quotes.',
  },
  configImportFailed: {
    id: 'documents.upload.autoImport.failed',
    defaultMessage: "Failed to import configuration ''{configId}''",
    description:
      'Error when saving the library configuration of a sample document as a new profile failed without a reason from the server. {configId} is the name of the configuration; it is shown between single quotes.',
  },
  putMethodUnsupported: {
    id: 'documents.upload.putMethodUnsupported',
    defaultMessage: 'Server returned PUT method which is not supported. Please update your backend code.',
    description:
      'Error shown on the upload page when the server asks for an upload method (PUT) that this page does not support. The user is expected to report it to whoever manages the deployment. PUT is an HTTP method name.',
  },
  httpError: {
    id: 'documents.upload.httpError',
    defaultMessage: 'HTTP error! status: {status}',
    description:
      'Error shown on the upload page when storing the file failed. {status} is the HTTP status code of the response, a number such as 403.',
  },
  resultsObjectKey: {
    id: 'documents.upload.results.objectKey',
    defaultMessage: 'Object Key: <link>{key}</link>',
    description:
      "Line under a successful upload result. {key} is the S3 object key the file was stored under; <link> makes it a link to the document's page.",
  },
  attributesLabel: {
    id: 'documents.upload.attributes.label',
    defaultMessage: 'Document attributes (optional)',
    description:
      'Label of the optional field on the Upload Documents page where the user types caller-supplied document attributes, as a JSON object, to attach to every uploaded file.',
  },
  attributesDescription: {
    id: 'documents.upload.attributes.description',
    defaultMessage:
      'A JSON object of key to value stored with each document and returned with its results, for example {example}. Keys use lower-case letters, digits, _ and -.',
    description:
      'Help text under the document attributes field on the Upload Documents page. {example} is a sample JSON object, shown as plain text; leave it as it is.',
  },
  attributesInvalid: {
    id: 'documents.upload.attributes.invalid',
    defaultMessage: 'Document attributes must be a JSON object, such as {example}.',
    description:
      'Error on the Upload Documents page when the document attributes field is not a JSON object. {example} is a sample JSON object; leave it as it is.',
  },
});

/** The submit button's two labels, by source mode; exported for the locale test of the upload plural. */
export const submitMessages = defineMessages<{ sample: NoMessageValues; upload: { readonly count: number } }>({
  sample: {
    id: 'documents.upload.submit.sample',
    defaultMessage: 'Process sample',
    description: 'Button that processes the selected sample document.',
  },
  upload: {
    id: 'documents.upload.submit.upload',
    defaultMessage: '{count, plural, =0 {Upload} one {Upload (# file)} other {Upload (# files)}}',
    description: 'Button that uploads the chosen files. {count} is the number of files chosen; with none, it reads only the verb.',
  },
});

const UploadDocumentPanel = (): React.JSX.Element => {
  const intl = useIntl();
  const fileTokenFormatters = useFileTokenFormatters();
  const { settings } = useSettingsContext();
  const { versions, getVersionOptions, saveAsNewVersion } = useConfigurationVersions();
  const { isAdmin } = useUserRole();
  const { listSamples, uploadSample } = useSampleDocuments();
  const { getFile } = useConfigurationLibrary();
  const { previewAssignment } = useConfigPrefixMappings();

  const [uploadSourceType, setUploadSourceType] = useState<UploadSource>('local');
  const [selectedFiles, setSelectedFiles] = useState<File[]>([]);
  const [isUploading, setIsUploading] = useState(false);
  const [uploadStatus, setUploadStatus] = useState<UploadStatusItem[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [prefix, setPrefix] = useState('');
  const [attributesText, setAttributesText] = useState('');
  // The chosen profile's name: the option shown is built from the current list on each render, so its
  // label (« {name} (Active) ») follows a language switch.
  const [selectedVersionName, setSelectedVersionName] = useState<string | null>(null);
  // null = the profile's current configuration.
  const [selectedRevision, setSelectedRevision] = useState<number | null>(null);
  // What a config prefix mapping would do to an upload at this prefix. null when
  // nothing matched, which is the common case and shows no UI at all.
  const [assignment, setAssignment] = useState<ConfigAssignmentPreview | null>(null);

  // Sample-browser state
  const [samples, setSamples] = useState<SampleDocument[]>([]);
  const [samplesLoading, setSamplesLoading] = useState(false);
  const [selectedSample, setSelectedSample] = useState<SelectProps.Option | null>(null);
  const [autoImportConfig, setAutoImportConfig] = useState(true);

  const versionOptions = getVersionOptions();
  const selectedVersion: SelectProps.Option | null = selectedVersionName
    ? (versionOptions.find((option) => option.value === selectedVersionName) ?? { value: selectedVersionName, label: selectedVersionName })
    : null;

  // Set default to active version (or first scoped version) when versions are loaded
  useEffect(() => {
    if (versions.length > 0 && !selectedVersionName) {
      const options = getVersionOptions();
      const activeVersion = versions.find((v) => v.isActive);
      if (activeVersion) {
        const activeVersionOption = options.find((option) => option.value === activeVersion.versionName);
        if (activeVersionOption?.value) {
          setSelectedVersionName(activeVersionOption.value);
          return;
        }
      }
      // Fallback: select first available (scoped) version
      if (options.length > 0 && options[0].value) {
        setSelectedVersionName(options[0].value);
      }
    }
  }, [versions, selectedVersionName, getVersionOptions]);

  /**
   * The key the preview asks about — built exactly the way `upload_resolver`
   * builds the real one.
   *
   * When a file is chosen this is that file's **actual** destination key, which
   * is what makes the `exact` half of the feature previewable at all: an exact
   * mapping names one object key, and the literal `__probe__` placeholder can
   * never equal one — so probing the placeholder leaves an exact mapping,
   * including one in `reject` mode, with no pre-flight warning at all. The
   * placeholder is therefore only the
   * fallback for "no file selected yet", where a prefix mapping still resolves
   * the same way for any filename.
   *
   * The first file stands for the batch. A second file under the same prefix
   * resolves the same prefix mapping; only an exact mapping could differ between
   * them, and one object's worth of warning is better than none.
   */
  const probePrefix = canonicalKey(prefix).replace(/\/+$/, '');
  // In SAMPLE mode the real destination filename is known before anything is
  // chosen on disk: `uploadSampleDocument` copies to `<prefix>/<basename(s3Key)>`,
  // and it does NOT sanitize that name the way the file-upload path does -- so the
  // probe must not either, or an exact mapping written against the real key is
  // previewed against a different one. A batch sample expands server-side from an
  // S3 listing the browser does not have, so it keeps the placeholder; a prefix
  // mapping resolves the same for every filename under it, which leaves only an
  // exact mapping unpreviewable there.
  const sampleBaseName =
    uploadSourceType === 'sample' && selectedSample
      ? samples
          .find((s) => s.id === selectedSample.value && s.kind !== 'batch')
          ?.s3Key?.split('/')
          .pop()
      : undefined;
  const probeFileName = sampleBaseName ?? sanitizeFileName(selectedFiles[0]?.name ?? '__probe__');
  const probeKey = probePrefix ? `${probePrefix}/${probeFileName}` : probeFileName;

  /**
   * Preview what a config prefix mapping would do to this upload.
   *
   * Debounced because it fires on every keystroke in the prefix field. The
   * declared profile is passed through, because whether this is a CONFLICT
   * depends on it — a mapping that agrees with the selection is not one.
   */
  useEffect(() => {
    // Clear the old verdict NOW, not when the new one arrives. Held across the
    // debounce window it is an answer about a key that is no longer the one
    // being uploaded: correcting a prefix away from a `reject` mapping would keep
    // the error and the disabled button for up to a second, and typing *into* one
    // would leave the button enabled — so a click in that window starts an upload
    // the server is always going to refuse.
    setAssignment(null);
    let cancelled = false;
    const timer = setTimeout(async () => {
      // The attributes the upload will carry, so the preview applies the
      // attribute mappings ingest will apply (#1851). Text that is not a JSON
      // object is previewed as no attributes; the upload refuses it anyway.
      const attributesJson = attributesArgument(attributesText);
      const attributes = attributesJson ? (JSON.parse(attributesJson) as Record<string, unknown>) : null;
      const result = await previewAssignment(probeKey, selectedVersion?.value, selectedRevision, attributes);
      if (!cancelled) setAssignment(result);
    }, 400);
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [probeKey, selectedVersion?.value, selectedRevision, attributesText, previewAssignment]);

  // Load the bundled sample manifest the first time the user switches to it.
  useEffect(() => {
    if (uploadSourceType === 'sample' && samples.length === 0 && !samplesLoading) {
      setSamplesLoading(true);
      listSamples()
        .then((items) => setSamples(items))
        .finally(() => setSamplesLoading(false));
    }
  }, [uploadSourceType]);

  if (!(settings as Record<string, unknown>).InputBucket) {
    return (
      <Container
        header={
          <Header variant="h2">
            <FormattedMessage {...messages.title} />
          </Header>
        }
      >
        <Alert type="error">
          <FormattedMessage {...messages.noInputBucket} />
        </Alert>
      </Container>
    );
  }

  const handleFileChange = (files: File[]): void => {
    setSelectedFiles(files);
    setUploadStatus([]);
    setError(null);
  };

  const handlePrefixChange = ({ detail }: { detail: { value: string } }): void => {
    setPrefix(detail.value);
  };

  // The selected sample's manifest entry (or undefined).
  const activeSample = selectedSample ? samples.find((s) => s.id === selectedSample.value) : undefined;

  // Whether the sample's associated config is already present as a version.
  const configAlreadyImported = !!activeSample?.configId && versions.some((v) => v.versionName === activeSample.configId);

  // Show the auto-import checkbox only when there is an association that is not
  // yet imported.
  const showAutoImport = !!activeSample?.configId && !configAlreadyImported;

  const sampleOptions: SelectProps.Option[] = samples.map((s) => ({
    value: s.id,
    label: s.name,
    description: s.description ?? undefined,
    labelTag:
      s.kind === 'batch' && typeof s.fileCount === 'number'
        ? intl.formatMessage(messages.sampleFileCount, { count: s.fileCount })
        : undefined,
  }));

  // When a sample with an already-imported config is selected, preselect that
  // version so the document processes with the matching config.
  const handleSampleChange = (option: SelectProps.Option | null): void => {
    setSelectedSample(option);
    setUploadStatus([]);
    setError(null);
    setAutoImportConfig(true);
    if (option) {
      const sample = samples.find((s) => s.id === option.value);
      if (sample?.configId && versions.some((v) => v.versionName === sample.configId)) {
        const opt = getVersionOptions().find((o) => o.value === sample.configId);
        if (opt?.value) setSelectedVersionName(opt.value);
      }
    }
  };

  // Fetch + parse a library preset (config.yaml, falling back to config.json)
  // and save it as a new, non-active configuration profile named after the
  // config folder. Returns the version name to use for processing.
  const importConfigVersion = async (configId: string): Promise<string> => {
    let file = await getFile(SAMPLE_CONFIG_PATTERN_DIR, configId, 'config.yaml');
    let isJson = false;
    if (!file) {
      file = await getFile(SAMPLE_CONFIG_PATTERN_DIR, configId, 'config.json');
      isJson = true;
    }
    if (!file) {
      // Most often a stack-managed profile outside the user's scope, which has no
      // library copy; getFile also returns null on a failed request.
      throw new Error(intl.formatMessage(messages.autoImportUnavailable, { configId }));
    }
    const parsed = isJson ? JSON.parse(file.content) : yaml.load(file.content);
    if (!parsed || typeof parsed !== 'object') {
      throw new Error(intl.formatMessage(messages.invalidConfigFormat, { configId }));
    }
    const result = await saveAsNewVersion(
      parsed as Record<string, unknown>,
      configId,
      intl.formatMessage(messages.importedProfileDescription),
    );
    if (!result.success) {
      throw new Error(result.error || intl.formatMessage(messages.configImportFailed, { configId }));
    }
    return configId;
  };

  const uploadLocalFiles = async () => {
    if (selectedFiles.length === 0) {
      setError(intl.formatMessage(messages.errorNoFiles));
      return;
    }
    const attributes = attributesArgument(attributesText);
    if (attributes === null) {
      setError(intl.formatMessage(messages.attributesInvalid, { example: ATTRIBUTES_EXAMPLE }));
      return;
    }

    setIsUploading(true);
    setUploadStatus([]);
    setError(null);

    const newUploadStatus: UploadStatusItem[] = [];
    // The files that reached the bucket. They leave the selection afterwards, so a
    // second click on Upload does not upload them again; a file that failed stays
    // selected, to be tried again.
    const uploadedFiles: File[] = [];

    try {
      // Use array reduce to process files sequentially
      await selectedFiles.reduce(async (previousPromise: Promise<void>, file: File) => {
        // Wait for the previous file to finish
        await previousPromise;

        try {
          // Step 1: Get presigned URL data
          logger.debug(`Getting upload credentials for ${file.name}, prefix: ${prefix || 'none'}`);

          const response = await client.graphql({
            query: uploadDocument,
            variables: {
              fileName: file.name,
              contentType: file.type,
              prefix: prefix || '', // Use the user-provided prefix or empty string
              bucket: (settings as Record<string, unknown>).InputBucket as string, // Explicitly pass the input bucket
              version: selectedVersion?.value, // Pass selected version (optional)
              revision: selectedRevision ?? undefined, // Pin a revision (optional)
              attributes, // Document attributes as JSON text (optional)
            },
          });

          const { presignedUrl, objectKey, usePostMethod } = response.data.uploadDocument;
          const usePost = usePostMethod?.toLowerCase() === 'true';

          if (!usePost) {
            throw new Error(intl.formatMessage(messages.putMethodUnsupported));
          }

          logger.debug('Received presigned POST data for:', objectKey);

          // Parse the presigned post data
          const presignedPostData = JSON.parse(presignedUrl);
          logger.debug('Parsed presigned POST data for:', objectKey);

          // Step 2: Upload file using FormData and POST
          logger.debug(`Uploading ${file.name} to S3 using POST method...`);

          const formData = new FormData();

          // Add all the fields from the presigned POST data to the form
          Object.entries(presignedPostData.fields).forEach(([key, value]) => {
            formData.append(key, value as string);
          });

          // Append the file last
          formData.append('file', file);

          // Post the form to S3
          const uploadResponse = await fetch(presignedPostData.url, {
            method: 'POST',
            body: formData,
          });

          logger.debug(`Upload response status: ${uploadResponse.status}`);

          if (!uploadResponse.ok) {
            console.error(`Upload failed with status: ${uploadResponse.status}`);
            // Try to get more error details. Written to the console only, never shown, so it stays English.
            const errorText = await uploadResponse.text().catch(() => 'Could not read error response');
            console.error(`Error details: ${errorText}`);
            throw new Error(intl.formatMessage(messages.httpError, { status: uploadResponse.status }));
          }

          logger.info(`Successfully uploaded ${file.name}`);
          uploadedFiles.push(file);
          newUploadStatus.push({
            file: file.name,
            status: 'success',
            objectKey,
          });
        } catch (err) {
          console.error(`Error uploading ${file.name}:`, err);
          newUploadStatus.push({
            file: file.name,
            status: 'error',
            error: extractGraphQLErrorMessage(err, intl),
          });
        }

        // Update status after each file
        setUploadStatus([...newUploadStatus]);
      }, Promise.resolve() as Promise<void>);
    } catch (err) {
      console.error('Error in overall upload process:', err);
      setError(intl.formatMessage(messages.uploadFailed, { error: extractGraphQLErrorMessage(err, intl) }));
    } finally {
      if (uploadedFiles.length > 0) setSelectedFiles((files) => files.filter((f) => !uploadedFiles.includes(f)));
      setIsUploading(false);
    }
  };

  const uploadSelectedSample = async () => {
    if (!activeSample) {
      setError(intl.formatMessage(messages.errorNoSample));
      return;
    }

    setIsUploading(true);
    setUploadStatus([]);
    setError(null);

    try {
      // Default to the version selected in the dropdown. When the sample has an
      // already-imported config, handleSampleChange pre-selects it, but the user
      // can override that choice — so we honor whatever is currently selected.
      let versionToUse = selectedVersion?.value;
      // Only when the sample's associated config is not yet imported and the user
      // opted into auto-import do we import it and use it for processing.
      if (activeSample.configId && autoImportConfig && !configAlreadyImported) {
        try {
          versionToUse = await importConfigVersion(activeSample.configId);
        } catch (importErr) {
          setError(intl.formatMessage(messages.importFailed, { error: extractGraphQLErrorMessage(importErr, intl) }));
          setIsUploading(false);
          return;
        }
      }

      const result = await uploadSample(activeSample.id, prefix || '', versionToUse);

      if (result.success) {
        setUploadStatus(result.objectKeys.map((key) => ({ file: key, status: 'success' as const, objectKey: key })));
        // As with local files: once uploaded, the sample is no longer selected.
        setSelectedSample(null);
      } else {
        setUploadStatus([{ file: activeSample.name, status: 'error', error: result.error }]);
      }
    } catch (err) {
      setError(intl.formatMessage(messages.uploadFailed, { error: extractGraphQLErrorMessage(err, intl) }));
    } finally {
      setIsUploading(false);
    }
  };

  const isSampleMode = uploadSourceType === 'sample';

  /**
   * What the mapping will do, stated before the upload rather than discovered
   * after it. This is the difference between a feature that surprises people and
   * one that explains itself, and it costs one read-only call.
   *
   * Nothing is rendered when no mapping matched — the common case must stay free
   * of new noise.
   */
  const prefixMappingNotice = (() => {
    if (!assignment) return null;

    // Checked BEFORE `mappingPrefix`, deliberately. An out-of-scope answer
    // always carries `mappingPrefix: null` — the API names neither the mapping
    // nor the profile to a caller not entitled to see them, because that would
    // enumerate profile names — so that is the *normal* shape of this refusal
    // rather than an edge case. `uploadWouldBeRefused` reads `outOfScope`
    // regardless and disables the button, so gating the notice on
    // `mappingPrefix` would leave a dead-end form: no explanation, no way
    // forward. The `reason` names nothing privileged.
    if (assignment.outOfScope) {
      return (
        <Alert type="error" header={intl.formatMessage(messages.outOfScope)}>
          {assignment.reason}
        </Alert>
      );
    }

    // Also checked BEFORE `mappingPrefix`, for the same reason. Strict tenant
    // isolation refuses a destination outside every tenant, or one whose tenant
    // does not own the resolved profile, and that refusal matched no mapping, so
    // it too carries `mappingPrefix: null`. `uploadWouldBeRefused` disables the
    // button on `rejected`, so returning before this line left the form with a
    // disabled button and no reason. Only a `reject` mapping has a profile to
    // choose, so only that one gets the "Choose that profile" advice.
    if (assignment.rejected) {
      return (
        <Alert type="error" header={intl.formatMessage(messages.refused)}>
          {assignment.reason}
          {assignment.mappingPrefix ? (
            <>
              {' '}
              <FormattedMessage {...messages.refusedAdvice} />
            </>
          ) : (
            ''
          )}
        </Alert>
      );
    }

    // Everything below this point describes a mapping, so there has to be one: a
    // prefix mapping, or an attribute mapping that decided with no prefix mapping.
    if (!assignment.mappingPrefix && assignment.source !== 'attribute-mapping') return null;
    if (assignment.conflict) {
      const mappingWins = assignment.source === 'prefix-mapping';
      return (
        <Alert type="warning" header={intl.formatMessage(mappingWins ? messages.mappingWins : messages.selectionWins)}>
          {assignment.reason}
        </Alert>
      );
    }
    return <Alert type="info">{assignment.reason}</Alert>;
  })();

  /**
   * A `reject` mapping, or a destination outside the caller's scope, fails
   * server-side anyway — so disabling the button here is not the control, it just
   * stops someone wasting an upload on it. The scope and reject checks are both
   * enforced in `upload_resolver` before any URL is minted.
   */
  const uploadWouldBeRefused = !!assignment && (!!assignment.rejected || !!assignment.outOfScope);

  return (
    <Container
      header={
        <Header variant="h2">
          <FormattedMessage {...messages.title} />
        </Header>
      }
    >
      {error && (
        <Alert type="error" dismissible onDismiss={() => setError(null)}>
          {error}
        </Alert>
      )}

      <SpaceBetween size="l">
        <FormField label={intl.formatMessage(messages.sourceLabel)}>
          <SegmentedControl
            selectedId={uploadSourceType}
            onChange={({ detail }) => {
              setUploadSourceType(detail.selectedId as UploadSource);
              setUploadStatus([]);
              setError(null);
            }}
            options={[
              { id: 'local', text: intl.formatMessage(messages.sourceLocal) },
              { id: 'sample', text: intl.formatMessage(messages.sourceSample) },
            ]}
          />
        </FormField>

        <FormField label={intl.formatMessage(messages.prefixLabel)}>
          <Input
            value={prefix}
            onChange={handlePrefixChange}
            placeholder={intl.formatMessage(messages.prefixPlaceholder)}
            disabled={isUploading}
          />
        </FormField>

        <FormField label={intl.formatMessage(messages.profileLabel)} description={intl.formatMessage(messages.profileDescription)}>
          <Select
            selectedOption={selectedVersion}
            onChange={({ detail }) => setSelectedVersionName(detail.selectedOption.value ?? null)}
            options={versionOptions}
            placeholder={intl.formatMessage(versions.length === 0 ? messages.profileLoading : messages.profilePlaceholder)}
            disabled={isUploading || versions.length === 0 || (isSampleMode && showAutoImport && autoImportConfig)}
            loadingText={intl.formatMessage(messages.profileLoading)}
          />
        </FormField>

        <ConfigRevisionSelector
          profileName={selectedVersion?.value}
          value={selectedRevision}
          onChange={setSelectedRevision}
          disabled={isUploading}
          currentOnly={
            !mayWriteProfile(
              versions.find((v) => v.versionName === selectedVersion?.value),
              isAdmin,
            )
          }
        />

        {prefixMappingNotice}

        {!isSampleMode && (
          <FormField label={intl.formatMessage(messages.filesLabel)} constraintText={intl.formatMessage(messages.filesConstraint)}>
            <FileUpload
              onChange={({ detail }) => handleFileChange(detail.value)}
              value={selectedFiles}
              i18nStrings={{
                ...fileTokenFormatters,
                uploadButtonText: (multiple: boolean) => intl.formatMessage(multiple ? messages.chooseMultiple : messages.chooseSingle),
                dropzoneText: (multiple: boolean) => intl.formatMessage(multiple ? messages.dropMultiple : messages.dropSingle),
                removeFileAriaLabel: (fileIndex: number) => intl.formatMessage(messages.removeFile, { index: fileIndex + 1 }),
                errorIconAriaLabel: intl.formatMessage(messages.errorIcon),
                warningIconAriaLabel: intl.formatMessage(messages.warningIcon),
              }}
              accept={SUPPORTED_UPLOAD_EXTENSIONS}
              multiple
              showFileSize
              showFileLastModified
              {...({ showFileThumbnail: true, tokenLimit: 10, disabled: isUploading } as Record<string, unknown>)}
            />
          </FormField>
        )}

        {!isSampleMode && (
          <FormField
            label={intl.formatMessage(messages.attributesLabel)}
            description={intl.formatMessage(messages.attributesDescription, { example: ATTRIBUTES_EXAMPLE })}
          >
            <Textarea
              value={attributesText}
              onChange={({ detail }) => setAttributesText(detail.value)}
              placeholder={ATTRIBUTES_EXAMPLE}
              disabled={isUploading}
              rows={3}
              ariaLabel={intl.formatMessage(messages.attributesLabel)}
            />
          </FormField>
        )}

        {isSampleMode && (
          <FormField label={intl.formatMessage(messages.sampleLabel)} description={intl.formatMessage(messages.sampleDescription)}>
            <Select
              selectedOption={selectedSample}
              onChange={({ detail }) => handleSampleChange(detail.selectedOption)}
              options={sampleOptions}
              placeholder={intl.formatMessage(samplesLoading ? messages.sampleLoading : messages.sampleLabel)}
              disabled={isUploading || samplesLoading}
              loadingText={intl.formatMessage(messages.sampleLoading)}
              statusType={samplesLoading ? 'loading' : 'finished'}
              filteringType="auto"
              empty={intl.formatMessage(messages.sampleEmpty)}
            />
          </FormField>
        )}

        {isSampleMode && showAutoImport && (
          <Checkbox checked={autoImportConfig} onChange={({ detail }) => setAutoImportConfig(detail.checked)} disabled={isUploading}>
            <FormattedMessage {...messages.autoImportLabel} values={{ configId: activeSample?.configId ?? '' }} />
            <Box variant="small" color="text-body-secondary">
              <FormattedMessage {...messages.autoImportHint} values={{ configId: activeSample?.configId ?? '' }} />
            </Box>
          </Checkbox>
        )}

        {isSampleMode && activeSample?.configId && configAlreadyImported && (
          <Alert type="info">
            <FormattedMessage {...messages.autoImportAlreadyImported} values={{ configId: activeSample.configId }} />
          </Alert>
        )}

        <Button
          variant="primary"
          onClick={isSampleMode ? uploadSelectedSample : uploadLocalFiles}
          loading={isUploading}
          disabled={isUploading || uploadWouldBeRefused || (isSampleMode ? !selectedSample : selectedFiles.length === 0)}
        >
          {isSampleMode ? (
            <FormattedMessage {...submitMessages.sample} />
          ) : (
            <FormattedMessage {...submitMessages.upload} values={{ count: selectedFiles.length }} />
          )}
        </Button>

        {uploadStatus.length > 0 && (
          <div>
            <h3>
              <FormattedMessage {...messages.resultsTitle} />
            </h3>
            <SpaceBetween size="s">
              {uploadStatus.map((item, index) => (
                // eslint-disable-next-line react/no-array-index-key
                <div key={index}>
                  <StatusIndicator type={item.status === 'success' ? 'success' : 'error'}>
                    <FormattedMessage
                      {...messages.resultsLine}
                      values={{
                        file: item.file,
                        result:
                          item.status === 'success'
                            ? intl.formatMessage(messages.resultsSuccess)
                            : intl.formatMessage(messages.resultsFailed, { error: String(item.error) }),
                      }}
                    />
                    {item.status === 'success' && item.objectKey && (
                      <div>
                        <small>
                          <FormattedMessage
                            {...messages.resultsObjectKey}
                            values={{
                              key: item.objectKey,
                              // The document's page, as the Documents list links it.
                              link: (chunks) => <Link href={documentDetailHref(item.objectKey as string)}>{chunks}</Link>,
                            }}
                          />
                        </small>
                      </div>
                    )}
                  </StatusIndicator>
                </div>
              ))}
            </SpaceBetween>
          </div>
        )}
      </SpaceBetween>
    </Container>
  );
};

export default UploadDocumentPanel;
