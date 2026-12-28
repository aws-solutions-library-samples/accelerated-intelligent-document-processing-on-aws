// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React, { useState, useEffect, useCallback, useMemo } from 'react';
import { generateClient } from '../../api/client-shim';
import {
  Container,
  Header,
  SpaceBetween,
  Box,
  Button,
  Table,
  Alert,
  Badge,
  Flashbar,
  Modal,
  FormField,
  Input,
  Select,
  Link,
  Pagination,
} from '@cloudscape-design/components';
import { defineMessages, FormattedMessage, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';
import { useFormatters } from '../../i18n/format';
import { compareByShownText } from '../../i18n/collate';
import useLocaleCollection from '../../hooks/use-locale-collection';
import { getErrorMessage } from '../../utils/errorUtils';
import { jobStatusLabel } from './job-status';

// Types
interface FinetuningJob {
  jobId: string;
  jobName: string;
  status: string;
  baseModelId: string;
  customModelName: string;
  customModelArn?: string;
  customModelDeploymentArn?: string;
  testSetId: string;
  testSetName: string;
  createdAt: string;
  updatedAt?: string;
  completedAt?: string;
  errorMessage?: string;
  trainingMetrics?: string;
}

interface TestSet {
  id: string;
  name: string;
  fileCount: number;
}

interface Notification {
  id: string;
  type: 'success' | 'error' | 'warning' | 'info';
  content: React.ReactNode;
  header?: React.ReactNode;
  dismissible: boolean;
  onDismiss: () => void;
}

interface SelectOption {
  label: string;
  value: string;
  description?: string;
}

const messages = defineMessages<{
  baseModelProLabel: NoMessageValues;
  baseModelProDescription: NoMessageValues;
  baseModelLiteLabel: NoMessageValues;
  baseModelLiteDescription: NoMessageValues;
  partialListHeader: NoMessageValues;
  partialListContent: { readonly count: number };
  errorHeader: NoMessageValues;
  fetchJobsFailed: NoMessageValues;
  fetchTestSetsFailed: NoMessageValues;
  validationErrorHeader: NoMessageValues;
  fillRequiredFields: NoMessageValues;
  jobCreatedHeader: NoMessageValues;
  jobCreatedContent: { readonly jobName: string };
  createJobFailed: NoMessageValues;
  jobDeletedHeader: NoMessageValues;
  jobDeletedContent: NoMessageValues;
  deleteJobFailed: NoMessageValues;
  pageDescription: NoMessageValues;
  refresh: NoMessageValues;
  createJob: NoMessageValues;
  title: NoMessageValues;
  previewBadge: NoMessageValues;
  infoAlert: { readonly strong: MessageTag };
  learnMore: NoMessageValues;
  colJobName: NoMessageValues;
  colStatus: NoMessageValues;
  colBaseModel: NoMessageValues;
  colDeployment: NoMessageValues;
  colTrainingData: NoMessageValues;
  colCreated: NoMessageValues;
  colActions: NoMessageValues;
  deployed: NoMessageValues;
  deploying: NoMessageValues;
  pending: NoMessageValues;
  deleteJobAria: NoMessageValues;
  loadingJobs: NoMessageValues;
  emptyTitle: NoMessageValues;
  emptyBody: NoMessageValues;
  deleteSelected: NoMessageValues;
  tableHeader: NoMessageValues;
  deleteTitle: { readonly count: number };
  cancel: NoMessageValues;
  delete: NoMessageValues;
  deleteConfirm: { readonly count: number; readonly jobName: string };
  deleteWarning: NoMessageValues;
  createJobSubmit: NoMessageValues;
  jobNameLabel: NoMessageValues;
  jobNameDescription: NoMessageValues;
  jobNamePlaceholder: NoMessageValues;
  baseModelLabel: NoMessageValues;
  baseModelDescription: NoMessageValues;
  baseModelPlaceholder: NoMessageValues;
  testSetLabel: NoMessageValues;
  testSetDescription: NoMessageValues;
  testSetOptionDescription: { readonly count: number };
  testSetPlaceholder: NoMessageValues;
  testSetsLoading: NoMessageValues;
  testSetsEmpty: NoMessageValues;
  requirementsTitle: NoMessageValues;
  requirement1: NoMessageValues;
  requirement2: NoMessageValues;
  requirement3: NoMessageValues;
  requirement4: NoMessageValues;
}>({
  baseModelProLabel: {
    id: 'customModels.layout.baseModelProLabel',
    defaultMessage: 'Amazon Nova 2 Pro',
    description:
      'Name of a base model in the Base Model drop-down of the Create Fine-tuning Job dialog and in the Base Model column of the jobs table. A product name: keep it as it is.',
  },
  baseModelProDescription: {
    id: 'customModels.layout.baseModelProDescription',
    defaultMessage: 'High-performance model for complex tasks',
    description: 'Description under the "Amazon Nova 2 Pro" option of the Base Model drop-down in the Create Fine-tuning Job dialog.',
  },
  baseModelLiteLabel: {
    id: 'customModels.layout.baseModelLiteLabel',
    defaultMessage: 'Amazon Nova 2 Lite',
    description:
      'Name of a base model in the Base Model drop-down of the Create Fine-tuning Job dialog and in the Base Model column of the jobs table. A product name: keep it as it is.',
  },
  baseModelLiteDescription: {
    id: 'customModels.layout.baseModelLiteDescription',
    defaultMessage: 'Balanced performance and cost',
    description: 'Description under the "Amazon Nova 2 Lite" option of the Base Model drop-down in the Create Fine-tuning Job dialog.',
  },
  partialListHeader: {
    id: 'customModels.layout.partialListHeader',
    defaultMessage: 'Partial list',
    description: 'Header of a warning notification on the Custom Models page: the list of fine-tuning jobs is incomplete.',
  },
  partialListContent: {
    id: 'customModels.layout.partialListContent',
    defaultMessage:
      '{count, plural, one {Showing the first # fine-tuning job. There are more than this page can load.} other {Showing the first # fine-tuning jobs. There are more than this page can load.}}',
    description:
      'Body of a warning notification on the Custom Models page. {count} is how many fine-tuning jobs are shown, for example 1000.',
  },
  errorHeader: {
    id: 'customModels.layout.errorHeader',
    defaultMessage: 'Error',
    description: 'Header of an error notification on the Custom Models page.',
  },
  fetchJobsFailed: {
    id: 'customModels.layout.fetchJobsFailed',
    defaultMessage: 'Failed to fetch fine-tuning jobs. Please try again.',
    description: 'Error notification on the Custom Models page when the list of fine-tuning jobs could not be loaded.',
  },
  fetchTestSetsFailed: {
    id: 'customModels.layout.fetchTestSetsFailed',
    defaultMessage: 'Failed to fetch test sets.',
    description: 'Error notification in the Create Fine-tuning Job dialog when the list of test sets could not be loaded.',
  },
  validationErrorHeader: {
    id: 'customModels.layout.validationErrorHeader',
    defaultMessage: 'Validation Error',
    description: 'Header of a warning notification when the Create Fine-tuning Job dialog is submitted incomplete.',
  },
  fillRequiredFields: {
    id: 'customModels.layout.fillRequiredFields',
    defaultMessage: 'Please fill in all required fields.',
    description: 'Warning notification when the Create Fine-tuning Job dialog is submitted with a required field empty.',
  },
  jobCreatedHeader: {
    id: 'customModels.layout.jobCreatedHeader',
    defaultMessage: 'Job Created',
    description: 'Header of the success notification after a fine-tuning job is created.',
  },
  jobCreatedContent: {
    id: 'customModels.layout.jobCreatedContent',
    defaultMessage: 'Fine-tuning job "{jobName}" created successfully.',
    description:
      'Body of the success notification after a fine-tuning job is created. {jobName} is the name the user typed, for example invoice-extraction-v1.',
  },
  createJobFailed: {
    id: 'customModels.layout.createJobFailed',
    defaultMessage: 'Failed to create fine-tuning job. Please try again.',
    description: 'Error notification when creating a fine-tuning job failed.',
  },
  jobDeletedHeader: {
    id: 'customModels.layout.jobDeletedHeader',
    defaultMessage: 'Job Deleted',
    description: 'Header of the success notification after a fine-tuning job is deleted.',
  },
  jobDeletedContent: {
    id: 'customModels.layout.jobDeletedContent',
    defaultMessage: 'Fine-tuning job deleted successfully.',
    description: 'Body of the success notification after a fine-tuning job is deleted.',
  },
  deleteJobFailed: {
    id: 'customModels.layout.deleteJobFailed',
    defaultMessage: 'Failed to delete fine-tuning job.',
    description: 'Error notification when deleting a fine-tuning job failed and the server gave no reason.',
  },
  pageDescription: {
    id: 'customModels.layout.pageDescription',
    defaultMessage: 'Fine-tune Amazon Nova models using your validated document data from Test Studio',
    description: 'Description under the page heading of the Custom Models page. Amazon Nova and Test Studio are product names.',
  },
  refresh: {
    id: 'customModels.layout.refresh',
    defaultMessage: 'Refresh',
    description: 'Button on the Custom Models page that reloads the list of fine-tuning jobs.',
  },
  createJob: {
    id: 'customModels.layout.createJob',
    defaultMessage: 'Create Fine-tuning Job',
    description:
      "Button on the Custom Models page that opens the Create Fine-tuning Job dialog, also the empty-table button and the dialog's title.",
  },
  title: {
    id: 'customModels.layout.title',
    defaultMessage: 'Custom Models',
    description: 'Heading of the Custom Models page, followed by a Preview badge.',
  },
  previewBadge: {
    id: 'customModels.layout.previewBadge',
    defaultMessage: 'Preview',
    description: 'Badge next to the Custom Models page heading. Short.',
  },
  infoAlert: {
    id: 'customModels.layout.infoAlert',
    defaultMessage:
      '<strong>Custom Model Fine-tuning:</strong> Create fine-tuned versions of Amazon Nova models using your validated document extraction data from Test Studio. Fine-tuned models can improve extraction accuracy for your specific document types. Once training completes, the custom model is automatically deployed and available for on-demand inference (pay-per-token).',
    description:
      'Information alert at the top of the Custom Models page. The strong tag wraps the bold lead-in. Amazon Nova and Test Studio are product names.',
  },
  learnMore: {
    id: 'customModels.layout.learnMore',
    defaultMessage: 'Learn more about custom model fine-tuning',
    description: 'Link at the end of the information alert on the Custom Models page; opens the custom model fine-tuning documentation.',
  },
  colJobName: {
    id: 'customModels.layout.colJobName',
    defaultMessage: 'Job Name',
    description: 'Column header of the fine-tuning jobs table. Short.',
  },
  colStatus: {
    id: 'customModels.layout.colStatus',
    defaultMessage: 'Status',
    description: "Column header of the fine-tuning jobs table: the job's status. Short.",
  },
  colBaseModel: {
    id: 'customModels.layout.colBaseModel',
    defaultMessage: 'Base Model',
    description: 'Column header of the fine-tuning jobs table: the model that was fine-tuned. Short.',
  },
  colDeployment: {
    id: 'customModels.layout.colDeployment',
    defaultMessage: 'On-Demand Deployment',
    description: 'Column header of the fine-tuning jobs table: whether the custom model is deployed for on-demand inference.',
  },
  colTrainingData: {
    id: 'customModels.layout.colTrainingData',
    defaultMessage: 'Training Data',
    description: 'Column header of the fine-tuning jobs table: the test set used to train. Short.',
  },
  colCreated: {
    id: 'customModels.layout.colCreated',
    defaultMessage: 'Created',
    description: 'Column header of the fine-tuning jobs table: when the job was created. Short.',
  },
  colActions: {
    id: 'customModels.layout.colActions',
    defaultMessage: 'Actions',
    description: 'Column header of the fine-tuning jobs table: the row buttons. Short.',
  },
  deployed: {
    id: 'customModels.layout.deployed',
    defaultMessage: 'Deployed',
    description: 'Badge in the On-Demand Deployment column: the custom model is deployed. Short.',
  },
  deploying: {
    id: 'customModels.layout.deploying',
    defaultMessage: 'Deploying...',
    description: 'Badge in the On-Demand Deployment column: the deployment is in progress. Short.',
  },
  pending: {
    id: 'customModels.layout.pending',
    defaultMessage: 'Pending',
    description: 'Badge in the On-Demand Deployment column: the training finished and the deployment has not started. Short.',
  },
  deleteJobAria: {
    id: 'customModels.layout.deleteJobAria',
    defaultMessage: 'Delete job',
    description: 'Accessible name of the remove icon button on a fine-tuning job row.',
  },
  loadingJobs: {
    id: 'customModels.layout.loadingJobs',
    defaultMessage: 'Loading fine-tuning jobs...',
    description: 'Text shown in the fine-tuning jobs table while it loads.',
  },
  emptyTitle: {
    id: 'customModels.layout.emptyTitle',
    defaultMessage: 'No fine-tuning jobs',
    description: 'Heading of the empty fine-tuning jobs table.',
  },
  emptyBody: {
    id: 'customModels.layout.emptyBody',
    defaultMessage: 'Create a fine-tuning job to get started with custom models.',
    description: 'Text under the heading of the empty fine-tuning jobs table.',
  },
  deleteSelected: {
    id: 'customModels.layout.deleteSelected',
    defaultMessage: 'Delete Selected',
    description: 'Button above the fine-tuning jobs table, shown when rows are selected; deletes them.',
  },
  tableHeader: {
    id: 'customModels.layout.tableHeader',
    defaultMessage: 'Fine-tuning Jobs',
    description: 'Heading of the fine-tuning jobs table.',
  },
  deleteTitle: {
    id: 'customModels.layout.deleteTitle',
    defaultMessage: '{count, plural, one {Delete Fine-tuning Job} other {Delete Fine-tuning Jobs}}',
    description: 'Title of the delete confirmation dialog. {count} is how many jobs are selected, one or more.',
  },
  cancel: {
    id: 'customModels.layout.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes a dialog on the Custom Models page without acting. Short.',
  },
  delete: {
    id: 'customModels.layout.delete',
    defaultMessage: 'Delete',
    description: 'Button in the delete confirmation dialog that deletes the job or jobs. Short.',
  },
  deleteConfirm: {
    id: 'customModels.layout.deleteConfirm',
    defaultMessage: 'Are you sure you want to delete {count, plural, one {the fine-tuning job "{jobName}"} other {# fine-tuning jobs}}?',
    description:
      'Question in the delete confirmation dialog. {count} is how many jobs will be deleted; {jobName} is the name of the job when there is one, for example invoice-extraction-v1.',
  },
  deleteWarning: {
    id: 'customModels.layout.deleteWarning',
    defaultMessage:
      'This action cannot be undone. Any associated custom model deployments will also be deleted. Fine-tuning jobs can take hours and incur costs — please confirm this is intentional.',
    description: 'Warning in the delete confirmation dialog.',
  },
  createJobSubmit: {
    id: 'customModels.layout.createJobSubmit',
    defaultMessage: 'Create Job',
    description: 'Button in the Create Fine-tuning Job dialog that creates the job. Short.',
  },
  jobNameLabel: {
    id: 'customModels.layout.jobNameLabel',
    defaultMessage: 'Job Name',
    description: 'Field label in the Create Fine-tuning Job dialog. Short.',
  },
  jobNameDescription: {
    id: 'customModels.layout.jobNameDescription',
    defaultMessage: 'A unique name for this fine-tuning job',
    description: 'Help text under the Job Name field.',
  },
  jobNamePlaceholder: {
    id: 'customModels.layout.jobNamePlaceholder',
    defaultMessage: 'e.g., invoice-extraction-v1',
    description: 'Example shown inside the empty Job Name field. The name itself is an example identifier.',
  },
  baseModelLabel: {
    id: 'customModels.layout.baseModelLabel',
    defaultMessage: 'Base Model',
    description: 'Field label in the Create Fine-tuning Job dialog. Short.',
  },
  baseModelDescription: {
    id: 'customModels.layout.baseModelDescription',
    defaultMessage: 'The Amazon Nova model to fine-tune',
    description: 'Help text under the Base Model field. Amazon Nova is a product name.',
  },
  baseModelPlaceholder: {
    id: 'customModels.layout.baseModelPlaceholder',
    defaultMessage: 'Select a base model',
    description: 'Placeholder of the Base Model drop-down.',
  },
  testSetLabel: {
    id: 'customModels.layout.testSetLabel',
    defaultMessage: 'Training Data (Test Set)',
    description: 'Field label in the Create Fine-tuning Job dialog.',
  },
  testSetDescription: {
    id: 'customModels.layout.testSetDescription',
    defaultMessage: 'Select a test set with validated extraction results to use as training data',
    description: 'Help text under the Training Data field.',
  },
  testSetOptionDescription: {
    id: 'customModels.layout.testSetOptionDescription',
    defaultMessage: '{count, plural, one {# document} other {# documents}}',
    description:
      'Description under a test set option in the Training Data drop-down. {count} is the number of documents in the test set, for example 120.',
  },
  testSetPlaceholder: {
    id: 'customModels.layout.testSetPlaceholder',
    defaultMessage: 'Select a test set',
    description: 'Placeholder of the Training Data drop-down.',
  },
  testSetsLoading: {
    id: 'customModels.layout.testSetsLoading',
    defaultMessage: 'Loading test sets...',
    description: 'Text shown in the Training Data drop-down while the test sets load.',
  },
  testSetsEmpty: {
    id: 'customModels.layout.testSetsEmpty',
    defaultMessage: 'No test sets available',
    description: 'Text shown in the Training Data drop-down when there are no test sets.',
  },
  requirementsTitle: {
    id: 'customModels.layout.requirementsTitle',
    defaultMessage: 'Training Data Requirements:',
    description: 'Bold heading of the information alert at the bottom of the Create Fine-tuning Job dialog.',
  },
  requirement1: {
    id: 'customModels.layout.requirement1',
    defaultMessage: 'Minimum 100 validated documents recommended',
    description: 'First item of the training data requirements list in the Create Fine-tuning Job dialog.',
  },
  requirement2: {
    id: 'customModels.layout.requirement2',
    defaultMessage: 'Documents should have human-reviewed extraction results',
    description: 'Second item of the training data requirements list.',
  },
  requirement3: {
    id: 'customModels.layout.requirement3',
    defaultMessage: 'Training typically takes 2-4 hours depending on data size',
    description: 'Third item of the training data requirements list.',
  },
  requirement4: {
    id: 'customModels.layout.requirement4',
    defaultMessage: 'Once complete, the model is available for on-demand inference',
    description: 'Fourth item of the training data requirements list.',
  },
});

// Base models that support fine-tuning (Nova 2.x recommended). Their names (product names) and
// descriptions are messages, read at render time.
const SUPPORTED_BASE_MODELS = [
  { label: messages.baseModelProLabel, value: 'us.amazon.nova-2-pro-v1:0', description: messages.baseModelProDescription },
  { label: messages.baseModelLiteLabel, value: 'us.amazon.nova-2-lite-v1:0', description: messages.baseModelLiteDescription },
];

// Status badge colors
const getStatusBadgeColor = (status: string): 'blue' | 'green' | 'red' | 'grey' => {
  switch (status?.toUpperCase()) {
    case 'COMPLETED':
      return 'green';
    case 'IN_PROGRESS':
    case 'TRAINING':
    case 'CREATING':
      return 'blue';
    case 'FAILED':
    case 'ERROR':
      return 'red';
    default:
      return 'grey';
  }
};

const CustomModelsLayout = (): React.JSX.Element => {
  const intl = useIntl();
  const { locale } = intl;
  const { formatDateTime, formatNumber } = useFormatters();
  const [jobs, setJobs] = useState<FinetuningJob[]>([]);
  const [loading, setLoading] = useState(true);
  const [selectedJobs, setSelectedJobs] = useState<FinetuningJob[]>([]);
  const [notifications, setNotifications] = useState<Notification[]>([]);

  // Create job modal state
  const [showCreateModal, setShowCreateModal] = useState(false);
  const [createLoading, setCreateLoading] = useState(false);
  const [newJobName, setNewJobName] = useState('');
  const [selectedBaseModel, setSelectedBaseModel] = useState<SelectOption | null>(null);
  const [selectedTestSet, setSelectedTestSet] = useState<SelectOption | null>(null);
  const [testSets, setTestSets] = useState<TestSet[]>([]);
  const [testSetsLoading, setTestSetsLoading] = useState(false);

  // Delete confirmation modal state
  const [showDeleteModal, setShowDeleteModal] = useState(false);
  const [jobsToDelete, setJobsToDelete] = useState<FinetuningJob[]>([]);

  // Sorted by the column clicked, in the UI's language, then paginated, so a sort orders every
  // job rather than only the page shown.
  const {
    items: paginatedJobs,
    collectionProps,
    paginationProps,
  } = useLocaleCollection(jobs, {
    sorting: {},
    pagination: { pageSize: 10 },
  });

  // The Status column sorts by the label it shows. One function per language, so the table finds
  // the sorted column again after a re-render.
  const compareStatus = useMemo(
    () =>
      compareByShownText(
        (item: FinetuningJob) => jobStatusLabel(intl, item.status),
        intl.locale,
        (item: FinetuningJob) => item.status ?? '',
      ),
    [intl],
  );

  // Helper function to add notifications
  // Content and header are elements, formatted when rendered, so a notification raised by the
  // mount-time fetch follows the language chosen after it.
  const addNotification = useCallback(
    (type: 'success' | 'error' | 'warning' | 'info', content: React.ReactNode, header?: React.ReactNode) => {
      const id = Date.now().toString();
      const notification: Notification = {
        id,
        type,
        content,
        dismissible: true,
        onDismiss: () => setNotifications((prev) => prev.filter((n) => n.id !== id)),
        ...(header ? { header } : {}),
      };
      setNotifications((prev) => [...prev, notification]);

      // Auto-dismiss success/info notifications after 5 seconds
      if (type === 'success' || type === 'info') {
        setTimeout(() => {
          setNotifications((prev) => prev.filter((n) => n.id !== id));
        }, 5000);
      }
    },
    [],
  );

  /**
   * How many pages of fine-tuning jobs to follow before giving up and saying so.
   *
   * The resolver bounds each call by read capacity, so a deployment with a long document
   * history needs several round trips. A ceiling here keeps a pathological table from
   * turning one page load into an unbounded request loop; reaching it surfaces a
   * "Partial list" notice rather than silently showing a truncated table.
   */
  const MAX_JOB_PAGES = 10;

  // Fetch fine-tuning jobs.
  //
  // Paged rather than fetched once. `listFinetuningJobs` scans a table that holds a
  // row per document in the deployment, so the resolver stops on a read-capacity
  // budget and returns a `nextToken` plus `complete: false`. Asking for the token and
  // discarding it would show a partial list with no error and no indication — so the
  // token is followed, and if the pages run out before the answer does the partial
  // state is surfaced rather than hidden.
  const fetchJobs = useCallback(async () => {
    setLoading(true);
    try {
      const client = generateClient();
      const collected: FinetuningJob[] = [];
      let token: string | null = null;
      let pages = 0;
      let complete = true;
      do {
        const response = (await client.graphql({
          query: `
          query ListFinetuningJobs($limit: Int, $nextToken: String) {
            listFinetuningJobs(limit: $limit, nextToken: $nextToken) {
              items {
                jobId
                jobName
                status
                baseModelId
                customModelName
                customModelArn
                customModelDeploymentArn
                testSetId
                testSetName
                createdAt
                updatedAt
                completedAt
                errorMessage
                trainingMetrics
              }
              nextToken
              complete
            }
          }
        `,
          variables: { limit: 100, nextToken: token },
        })) as {
          data: {
            listFinetuningJobs?: { items: FinetuningJob[]; nextToken?: string | null; complete?: boolean | null };
          };
        };

        const page = response.data?.listFinetuningJobs;
        if (page?.items) {
          collected.push(...page.items);
        }
        token = page?.nextToken ?? null;
        complete = page?.complete ?? true;
        pages += 1;
      } while (token && pages < MAX_JOB_PAGES);

      setJobs(collected);
      // Only when the server still had more AND we stopped asking. A server-reported
      // partial page whose token we followed to the end is a complete answer.
      if (token && !complete) {
        addNotification(
          'warning',
          <FormattedMessage {...messages.partialListContent} values={{ count: collected.length }} />,
          <FormattedMessage {...messages.partialListHeader} />,
        );
      }
    } catch (error) {
      console.error('Error fetching fine-tuning jobs:', error);
      addNotification('error', <FormattedMessage {...messages.fetchJobsFailed} />, <FormattedMessage {...messages.errorHeader} />);
    } finally {
      setLoading(false);
    }
  }, [addNotification]);

  // Fetch test sets for the create modal
  const fetchTestSets = useCallback(async () => {
    setTestSetsLoading(true);
    try {
      const client = generateClient();
      const response = (await client.graphql({
        query: `
          query GetTestSets {
            getTestSets {
              id
              name
              fileCount
            }
          }
        `,
      })) as { data: { getTestSets?: TestSet[] } };

      const data = response.data;
      if (data?.getTestSets) {
        setTestSets(data.getTestSets);
      }
    } catch (error) {
      console.error('Error fetching test sets:', error);
      addNotification('error', <FormattedMessage {...messages.fetchTestSetsFailed} />, <FormattedMessage {...messages.errorHeader} />);
    } finally {
      setTestSetsLoading(false);
    }
  }, [addNotification]);

  // Create fine-tuning job
  const handleCreateJob = async () => {
    if (!newJobName || !selectedBaseModel || !selectedTestSet) {
      addNotification(
        'warning',
        <FormattedMessage {...messages.fillRequiredFields} />,
        <FormattedMessage {...messages.validationErrorHeader} />,
      );
      return;
    }

    setCreateLoading(true);
    try {
      const client = generateClient();
      await client.graphql({
        query: `
          mutation CreateFinetuningJob($input: CreateFinetuningJobInput!) {
            createFinetuningJob(input: $input) {
              jobId
              jobName
              status
            }
          }
        `,
        variables: {
          input: {
            jobName: newJobName,
            baseModel: selectedBaseModel.value,
            testSetId: selectedTestSet.value,
          },
        },
      });

      addNotification(
        'success',
        <FormattedMessage {...messages.jobCreatedContent} values={{ jobName: newJobName }} />,
        <FormattedMessage {...messages.jobCreatedHeader} />,
      );
      setShowCreateModal(false);
      setNewJobName('');
      setSelectedBaseModel(null);
      setSelectedTestSet(null);
      fetchJobs();
    } catch (error) {
      console.error('Error creating fine-tuning job:', error);
      addNotification('error', <FormattedMessage {...messages.createJobFailed} />, <FormattedMessage {...messages.errorHeader} />);
    } finally {
      setCreateLoading(false);
    }
  };

  // Delete fine-tuning job
  const handleDeleteJob = async (jobId: string) => {
    try {
      const client = generateClient();
      await client.graphql({
        query: `
          mutation DeleteFinetuningJob($jobId: ID!) {
            deleteFinetuningJob(jobId: $jobId)
          }
        `,
        variables: { jobId },
      });

      addNotification('success', <FormattedMessage {...messages.jobDeletedContent} />, <FormattedMessage {...messages.jobDeletedHeader} />);
      fetchJobs();
    } catch (error) {
      console.error('Error deleting fine-tuning job:', error);
      // The server's reason, such as a job another user started, which an Author
      // may not delete; the generic text only when there is none.
      addNotification(
        'error',
        getErrorMessage(error, intl) || <FormattedMessage {...messages.deleteJobFailed} />,
        <FormattedMessage {...messages.errorHeader} />,
      );
    }
  };

  // Initial fetch
  useEffect(() => {
    fetchJobs();
  }, [fetchJobs]);

  // Fetch test sets when create modal opens
  useEffect(() => {
    if (showCreateModal) {
      fetchTestSets();
    }
  }, [showCreateModal, fetchTestSets]);

  // Format date
  const formatDate = (dateString?: string) => {
    if (!dateString) return '-';
    return formatDateTime(new Date(dateString));
  };

  // Get model display name
  const getModelDisplayName = (modelId: string) => {
    const model = SUPPORTED_BASE_MODELS.find((m) => m.value === modelId);
    return model ? intl.formatMessage(model.label) : modelId;
  };

  return (
    <SpaceBetween size="l">
      {/* Notifications */}
      {notifications.length > 0 && (
        <Flashbar items={notifications as unknown as React.ComponentProps<typeof Flashbar>['items']} stackItems />
      )}

      {/* Header */}
      <Header
        variant="h1"
        description={intl.formatMessage(messages.pageDescription)}
        actions={
          <SpaceBetween direction="horizontal" size="s">
            <Button iconName="refresh" onClick={fetchJobs} loading={loading}>
              {intl.formatMessage(messages.refresh)}
            </Button>
            <Button variant="primary" iconName="add-plus" onClick={() => setShowCreateModal(true)}>
              {intl.formatMessage(messages.createJob)}
            </Button>
          </SpaceBetween>
        }
      >
        {intl.formatMessage(messages.title)} <Badge color="blue">{intl.formatMessage(messages.previewBadge)}</Badge>
      </Header>

      {/* Info Alert */}
      <Alert type="info">
        <FormattedMessage {...messages.infoAlert} values={{ strong: (chunks) => <strong>{chunks}</strong> }} />
        <Box margin={{ top: 'xs' }}>
          <Link href="/docs/custom-model-finetuning.md" external>
            {intl.formatMessage(messages.learnMore)}
          </Link>
        </Box>
      </Alert>

      {/* Jobs Table */}
      <Container>
        <Table
          {...collectionProps}
          columnDefinitions={[
            {
              id: 'jobName',
              header: intl.formatMessage(messages.colJobName),
              cell: (item) => <Link href={`#/documents/custom-models/${item.jobId}`}>{item.jobName}</Link>,
              sortingField: 'jobName',
            },
            {
              id: 'status',
              header: intl.formatMessage(messages.colStatus),
              cell: (item) => <Badge color={getStatusBadgeColor(item.status)}>{jobStatusLabel(intl, item.status)}</Badge>,
              sortingField: 'status',
              sortingComparator: compareStatus,
            },
            {
              id: 'baseModel',
              header: intl.formatMessage(messages.colBaseModel),
              cell: (item) => getModelDisplayName(item.baseModelId),
              sortingField: 'baseModelId',
              sortingComparator: compareByShownText((item: FinetuningJob) => getModelDisplayName(item.baseModelId), locale),
            },
            {
              id: 'deployment',
              header: intl.formatMessage(messages.colDeployment),
              cell: (item) => {
                if (item.customModelDeploymentArn) {
                  return (
                    <SpaceBetween direction="vertical" size="xxxs">
                      <Badge color="green">{intl.formatMessage(messages.deployed)}</Badge>
                      <code style={{ fontSize: '0.75em', wordBreak: 'break-all' }}>{item.customModelDeploymentArn}</code>
                    </SpaceBetween>
                  );
                }
                if (item.status === 'DEPLOYING') {
                  return <Badge color="blue">{intl.formatMessage(messages.deploying)}</Badge>;
                }
                if (item.status === 'COMPLETED' && !item.customModelDeploymentArn) {
                  return <Badge color="grey">{intl.formatMessage(messages.pending)}</Badge>;
                }
                return '-';
              },
            },
            {
              id: 'testSet',
              header: intl.formatMessage(messages.colTrainingData),
              cell: (item) => item.testSetName || item.testSetId,
              sortingField: 'testSetName',
              sortingComparator: compareByShownText((item: FinetuningJob) => item.testSetName || item.testSetId || '', locale),
            },
            {
              id: 'createdAt',
              header: intl.formatMessage(messages.colCreated),
              cell: (item) => formatDate(item.createdAt),
              sortingField: 'createdAt',
            },
            {
              id: 'actions',
              header: intl.formatMessage(messages.colActions),
              cell: (item) => (
                <SpaceBetween direction="horizontal" size="xs">
                  <Button
                    variant="icon"
                    iconName="remove"
                    onClick={() => {
                      setJobsToDelete([item]);
                      setShowDeleteModal(true);
                    }}
                    disabled={item.status === 'IN_PROGRESS' || item.status === 'TRAINING'}
                    ariaLabel={intl.formatMessage(messages.deleteJobAria)}
                  />
                </SpaceBetween>
              ),
            },
          ]}
          items={paginatedJobs}
          loading={loading}
          loadingText={intl.formatMessage(messages.loadingJobs)}
          selectionType="multi"
          selectedItems={selectedJobs}
          onSelectionChange={({ detail }) => setSelectedJobs(detail.selectedItems)}
          empty={
            <Box textAlign="center" color="inherit">
              <SpaceBetween size="m">
                <b>{intl.formatMessage(messages.emptyTitle)}</b>
                <Box variant="p" color="inherit">
                  {intl.formatMessage(messages.emptyBody)}
                </Box>
                <Button variant="primary" onClick={() => setShowCreateModal(true)}>
                  {intl.formatMessage(messages.createJob)}
                </Button>
              </SpaceBetween>
            </Box>
          }
          header={
            <Header
              counter={`(${formatNumber(jobs.length)})`}
              actions={
                selectedJobs.length > 0 && (
                  <Button
                    variant="normal"
                    onClick={() => {
                      setJobsToDelete(selectedJobs);
                      setShowDeleteModal(true);
                    }}
                  >
                    {intl.formatMessage(messages.deleteSelected)}
                  </Button>
                )
              }
            >
              {intl.formatMessage(messages.tableHeader)}
            </Header>
          }
          pagination={paginationProps.pagesCount > 1 && <Pagination {...paginationProps} />}
        />
      </Container>

      {/* Delete Confirmation Modal */}
      <Modal
        visible={showDeleteModal}
        onDismiss={() => setShowDeleteModal(false)}
        header={intl.formatMessage(messages.deleteTitle, { count: jobsToDelete.length })}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setShowDeleteModal(false)}>
                {intl.formatMessage(messages.cancel)}
              </Button>
              <Button
                variant="primary"
                onClick={async () => {
                  for (const job of jobsToDelete) {
                    await handleDeleteJob(job.jobId);
                  }
                  setShowDeleteModal(false);
                  // The list stays until the next open sets it, so the dialog keeps its title and
                  // question while it closes (emptied, they read "0 jobs" and a blank name).
                  setSelectedJobs([]);
                }}
              >
                {intl.formatMessage(messages.delete)}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="m">
          <Box>
            <FormattedMessage
              {...messages.deleteConfirm}
              values={{ count: jobsToDelete.length, jobName: jobsToDelete[0]?.jobName ?? '' }}
            />
          </Box>
          <Alert type="warning">{intl.formatMessage(messages.deleteWarning)}</Alert>
        </SpaceBetween>
      </Modal>

      {/* Create Job Modal */}
      <Modal
        visible={showCreateModal}
        onDismiss={() => setShowCreateModal(false)}
        header={intl.formatMessage(messages.createJob)}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button variant="link" onClick={() => setShowCreateModal(false)}>
                {intl.formatMessage(messages.cancel)}
              </Button>
              <Button
                variant="primary"
                onClick={handleCreateJob}
                loading={createLoading}
                disabled={!newJobName || !selectedBaseModel || !selectedTestSet}
              >
                {intl.formatMessage(messages.createJobSubmit)}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="l">
          <FormField label={intl.formatMessage(messages.jobNameLabel)} description={intl.formatMessage(messages.jobNameDescription)}>
            <Input
              value={newJobName}
              onChange={({ detail }) => setNewJobName(detail.value)}
              placeholder={intl.formatMessage(messages.jobNamePlaceholder)}
            />
          </FormField>

          <FormField label={intl.formatMessage(messages.baseModelLabel)} description={intl.formatMessage(messages.baseModelDescription)}>
            <Select
              selectedOption={selectedBaseModel}
              onChange={({ detail }) => setSelectedBaseModel(detail.selectedOption as SelectOption)}
              options={SUPPORTED_BASE_MODELS.map((model) => ({
                label: intl.formatMessage(model.label),
                value: model.value,
                description: intl.formatMessage(model.description),
              }))}
              placeholder={intl.formatMessage(messages.baseModelPlaceholder)}
            />
          </FormField>

          <FormField label={intl.formatMessage(messages.testSetLabel)} description={intl.formatMessage(messages.testSetDescription)}>
            <Select
              selectedOption={selectedTestSet}
              onChange={({ detail }) => setSelectedTestSet(detail.selectedOption as SelectOption)}
              options={testSets.map((ts) => ({
                label: ts.name,
                value: ts.id,
                description: intl.formatMessage(messages.testSetOptionDescription, { count: ts.fileCount || 0 }),
              }))}
              placeholder={intl.formatMessage(messages.testSetPlaceholder)}
              loadingText={intl.formatMessage(messages.testSetsLoading)}
              statusType={testSetsLoading ? 'loading' : 'finished'}
              empty={intl.formatMessage(messages.testSetsEmpty)}
            />
          </FormField>

          <Alert type="info">
            <strong>{intl.formatMessage(messages.requirementsTitle)}</strong>
            <ul style={{ margin: '8px 0 0 0', paddingLeft: '20px' }}>
              <li>{intl.formatMessage(messages.requirement1)}</li>
              <li>{intl.formatMessage(messages.requirement2)}</li>
              <li>{intl.formatMessage(messages.requirement3)}</li>
              <li>{intl.formatMessage(messages.requirement4)}</li>
            </ul>
          </Alert>
        </SpaceBetween>
      </Modal>
    </SpaceBetween>
  );
};

export default CustomModelsLayout;
