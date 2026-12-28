// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React, { useState, useEffect, useCallback } from 'react';
import { useParams, useNavigate } from 'react-router';
import { generateClient } from '../../api/client-shim';
import {
  Container,
  Header,
  SpaceBetween,
  Box,
  Button,
  Badge,
  Flashbar,
  ColumnLayout,
  StatusIndicator,
  Spinner,
  Alert,
  KeyValuePairs,
  BreadcrumbGroup,
  ContentLayout,
  Tabs,
  Modal,
} from '@cloudscape-design/components';
import CreateConfigVersionModal from './CreateConfigVersionModal';
import { defineMessages, FormattedMessage, useIntl, type MessageTag, type NoMessageValues } from 'react-intl';
import { useFormatters } from '../../i18n/format';
import { getErrorMessage } from '../../utils/errorUtils';
import { jobStatusLabel } from './job-status';

// Types
interface FinetuningJob {
  jobId: string;
  jobName: string;
  status: string;
  baseModelId: string;
  customModelName?: string;
  customModelArn?: string;
  customModelDeploymentArn?: string;
  testSetId: string;
  testSetName?: string;
  createdAt: string;
  updatedAt?: string;
  completedAt?: string;
  errorMessage?: string;
  trainingMetrics?: string;
  hyperparameters?: string;
  trainingDataConfig?: string;
  validationDataConfig?: string;
  outputDataConfig?: string;
  deploymentId?: string;
  deploymentStatus?: string;
  deploymentEndpoint?: string;
  provisionedModelArn?: string;
}

interface Notification {
  id: string;
  type: 'success' | 'error' | 'warning' | 'info';
  content: React.ReactNode;
  header?: React.ReactNode;
  dismissible: boolean;
  onDismiss: () => void;
}

const messages = defineMessages<{
  jobNotFound: NoMessageValues;
  errorHeader: NoMessageValues;
  fetchFailed: NoMessageValues;
  jobDeletedHeader: NoMessageValues;
  jobDeletedContent: NoMessageValues;
  deleteFailed: NoMessageValues;
  loading: NoMessageValues;
  backToList: NoMessageValues;
  notFoundTitle: NoMessageValues;
  notFoundBody: { readonly jobId: string };
  breadcrumbDocuments: NoMessageValues;
  breadcrumbCustomModels: NoMessageValues;
  refresh: NoMessageValues;
  delete: NoMessageValues;
  jobFailedHeader: NoMessageValues;
  inProgressHeader: NoMessageValues;
  inProgressBody: NoMessageValues;
  tabOverview: NoMessageValues;
  tabConfiguration: NoMessageValues;
  jobDetailsHeader: NoMessageValues;
  jobId: NoMessageValues;
  jobName: NoMessageValues;
  status: NoMessageValues;
  baseModel: NoMessageValues;
  trainingData: NoMessageValues;
  customModelName: NoMessageValues;
  created: NoMessageValues;
  lastUpdated: NoMessageValues;
  completed: NoMessageValues;
  customModelHeader: NoMessageValues;
  customModelArn: NoMessageValues;
  deploymentHeader: NoMessageValues;
  deploymentStatus: NoMessageValues;
  deployed: NoMessageValues;
  deploying: NoMessageValues;
  pending: NoMessageValues;
  deploymentType: NoMessageValues;
  deploymentTypeValue: NoMessageValues;
  deploymentArn: NoMessageValues;
  deploymentName: NoMessageValues;
  usingModel: { readonly strong: MessageTag };
  createConfigProfile: NoMessageValues;
  hyperparametersHeader: NoMessageValues;
  noHyperparameters: NoMessageValues;
  dataConfigHeader: NoMessageValues;
  trainingDataConfig: NoMessageValues;
  validationDataConfig: NoMessageValues;
  outputDataConfig: NoMessageValues;
  deleteTitle: NoMessageValues;
  cancel: NoMessageValues;
  deleteConfirm: { readonly jobName: string };
  deleteWarning: NoMessageValues;
  configCreatedHeader: NoMessageValues;
  configCreatedContent: { readonly versionName: string; readonly strong: MessageTag; readonly link: MessageTag };
}>({
  jobNotFound: {
    id: 'customModels.jobDetail.jobNotFound',
    defaultMessage: 'Fine-tuning job not found.',
    description: 'Error notification on the fine-tuning job page when the server has no job with the requested ID.',
  },
  errorHeader: {
    id: 'customModels.jobDetail.errorHeader',
    defaultMessage: 'Error',
    description: 'Header of an error notification on the fine-tuning job page.',
  },
  fetchFailed: {
    id: 'customModels.jobDetail.fetchFailed',
    defaultMessage: 'Failed to fetch fine-tuning job details.',
    description: "Error notification when the job's details could not be loaded.",
  },
  jobDeletedHeader: {
    id: 'customModels.jobDetail.jobDeletedHeader',
    defaultMessage: 'Job Deleted',
    description: 'Header of the success notification after the job is deleted.',
  },
  jobDeletedContent: {
    id: 'customModels.jobDetail.jobDeletedContent',
    defaultMessage: 'Fine-tuning job deleted successfully.',
    description: 'Body of the success notification after the job is deleted.',
  },
  deleteFailed: {
    id: 'customModels.jobDetail.deleteFailed',
    defaultMessage: 'Failed to delete fine-tuning job.',
    description: 'Error notification when deleting the job failed and the server gave no reason.',
  },
  loading: {
    id: 'customModels.jobDetail.loading',
    defaultMessage: 'Loading fine-tuning job details...',
    description: 'Text shown with a spinner while the fine-tuning job page loads.',
  },
  backToList: {
    id: 'customModels.jobDetail.backToList',
    defaultMessage: 'Back to Custom Models',
    description: 'Button on the not-found page that goes back to the Custom Models page.',
  },
  notFoundTitle: {
    id: 'customModels.jobDetail.notFoundTitle',
    defaultMessage: 'Fine-tuning Job Not Found',
    description: 'Heading of the fine-tuning job page when the job does not exist.',
  },
  notFoundBody: {
    id: 'customModels.jobDetail.notFoundBody',
    defaultMessage: 'The fine-tuning job with ID "{jobId}" was not found. It may have been deleted or the ID is incorrect.',
    description: 'Error alert on the not-found page. {jobId} is the job ID from the address, for example 3f2a9c1e.',
  },
  breadcrumbDocuments: {
    id: 'customModels.jobDetail.breadcrumbDocuments',
    defaultMessage: 'Documents',
    description: 'First item of the breadcrumb trail at the top of the fine-tuning job page.',
  },
  breadcrumbCustomModels: {
    id: 'customModels.jobDetail.breadcrumbCustomModels',
    defaultMessage: 'Custom Models',
    description: 'Second item of the breadcrumb trail; links to the Custom Models page.',
  },
  refresh: {
    id: 'customModels.jobDetail.refresh',
    defaultMessage: 'Refresh',
    description: "Button that reloads the fine-tuning job's details. Short.",
  },
  delete: {
    id: 'customModels.jobDetail.delete',
    defaultMessage: 'Delete',
    description: 'Button that opens the delete confirmation dialog, and the confirm button inside it. Short.',
  },
  jobFailedHeader: {
    id: 'customModels.jobDetail.jobFailedHeader',
    defaultMessage: 'Job Failed',
    description: 'Header of the error alert that shows why the fine-tuning job failed.',
  },
  inProgressHeader: {
    id: 'customModels.jobDetail.inProgressHeader',
    defaultMessage: 'Job In Progress',
    description: 'Header of the information alert shown while the fine-tuning job is running.',
  },
  inProgressBody: {
    id: 'customModels.jobDetail.inProgressBody',
    defaultMessage: 'This fine-tuning job is currently running. The page will automatically refresh every 30 seconds.',
    description: 'Body of the information alert shown while the job is running.',
  },
  tabOverview: {
    id: 'customModels.jobDetail.tabOverview',
    defaultMessage: 'Overview',
    description: 'Label of the first tab of the fine-tuning job page. Short.',
  },
  tabConfiguration: {
    id: 'customModels.jobDetail.tabConfiguration',
    defaultMessage: 'Configuration',
    description: 'Label of the second tab of the fine-tuning job page. Short.',
  },
  jobDetailsHeader: {
    id: 'customModels.jobDetail.jobDetailsHeader',
    defaultMessage: 'Job Details',
    description: 'Heading of the first section of the Overview tab.',
  },
  jobId: {
    id: 'customModels.jobDetail.jobId',
    defaultMessage: 'Job ID',
    description: "Label of a value in the Job Details section: the job's identifier. Short.",
  },
  jobName: {
    id: 'customModels.jobDetail.jobName',
    defaultMessage: 'Job Name',
    description: 'Label of a value in the Job Details section. Short.',
  },
  status: {
    id: 'customModels.jobDetail.status',
    defaultMessage: 'Status',
    description: "Label of a value in the Job Details section: the job's status. Short.",
  },
  baseModel: {
    id: 'customModels.jobDetail.baseModel',
    defaultMessage: 'Base Model',
    description: 'Label of a value in the Job Details section: the model that was fine-tuned. Short.',
  },
  trainingData: {
    id: 'customModels.jobDetail.trainingData',
    defaultMessage: 'Training Data',
    description: 'Label of a value in the Job Details section: the test set used for training. Short.',
  },
  customModelName: {
    id: 'customModels.jobDetail.customModelName',
    defaultMessage: 'Custom Model Name',
    description: 'Label of a value, shown in the Job Details and Custom Model sections: the name of the fine-tuned model.',
  },
  created: {
    id: 'customModels.jobDetail.created',
    defaultMessage: 'Created',
    description: 'Label of a value in the Job Details section: when the job was created. Short.',
  },
  lastUpdated: {
    id: 'customModels.jobDetail.lastUpdated',
    defaultMessage: 'Last Updated',
    description: 'Label of a value in the Job Details section: when the job last changed. Short.',
  },
  completed: {
    id: 'customModels.jobDetail.completed',
    defaultMessage: 'Completed',
    description: 'Label of a value in the Job Details section: when the job finished. Short.',
  },
  customModelHeader: {
    id: 'customModels.jobDetail.customModelHeader',
    defaultMessage: 'Custom Model',
    description: 'Heading of the section about the fine-tuned model.',
  },
  customModelArn: {
    id: 'customModels.jobDetail.customModelArn',
    defaultMessage: 'Custom Model ARN',
    description: "Label of the fine-tuned model's ARN. ARN is the AWS term and stays.",
  },
  deploymentHeader: {
    id: 'customModels.jobDetail.deploymentHeader',
    defaultMessage: 'On-Demand Deployment',
    description: 'Heading of the section about the on-demand deployment of the fine-tuned model.',
  },
  deploymentStatus: {
    id: 'customModels.jobDetail.deploymentStatus',
    defaultMessage: 'Deployment Status',
    description: "Label of the deployment's state in the On-Demand Deployment section.",
  },
  deployed: {
    id: 'customModels.jobDetail.deployed',
    defaultMessage: 'Deployed',
    description: 'Status indicator in the On-Demand Deployment section: the model is deployed. Short.',
  },
  deploying: {
    id: 'customModels.jobDetail.deploying',
    defaultMessage: 'Deploying',
    description: 'Status indicator in the On-Demand Deployment section: the deployment is in progress. Short.',
  },
  pending: {
    id: 'customModels.jobDetail.pending',
    defaultMessage: 'Pending',
    description: 'Status indicator in the On-Demand Deployment section: the deployment has not started. Short.',
  },
  deploymentType: {
    id: 'customModels.jobDetail.deploymentType',
    defaultMessage: 'Deployment Type',
    description: "Label of the deployment's type in the On-Demand Deployment section.",
  },
  deploymentTypeValue: {
    id: 'customModels.jobDetail.deploymentTypeValue',
    defaultMessage: 'On-Demand (pay-per-token)',
    description: 'Value of Deployment Type: the model is billed per token used, with no hourly charge.',
  },
  deploymentArn: {
    id: 'customModels.jobDetail.deploymentArn',
    defaultMessage: 'Custom Model Deployment ARN',
    description: "Label of the deployment's ARN. ARN is the AWS term and stays.",
  },
  deploymentName: {
    id: 'customModels.jobDetail.deploymentName',
    defaultMessage: 'Deployment Name',
    description: "Label of the deployment's name, taken from the end of its ARN.",
  },
  usingModel: {
    id: 'customModels.jobDetail.usingModel',
    defaultMessage:
      '<strong>Using this model:</strong> You can invoke this custom model using the deployment ARN above with the Bedrock InvokeModel API. The model is billed on-demand (pay-per-token) with no hourly charges.',
    description:
      'Information alert in the On-Demand Deployment section. The strong tag wraps the bold lead-in. Bedrock InvokeModel is an AWS API name and stays.',
  },
  createConfigProfile: {
    id: 'customModels.jobDetail.createConfigProfile',
    defaultMessage: 'Create Config Profile',
    description: 'Button that opens the Create Configuration Profile with Custom Model dialog.',
  },
  hyperparametersHeader: {
    id: 'customModels.jobDetail.hyperparametersHeader',
    defaultMessage: 'Hyperparameters',
    description: 'Heading of the section listing the training hyperparameters on the Configuration tab.',
  },
  noHyperparameters: {
    id: 'customModels.jobDetail.noHyperparameters',
    defaultMessage: 'No hyperparameters configured.',
    description: 'Text shown in the Hyperparameters section when the job records none.',
  },
  dataConfigHeader: {
    id: 'customModels.jobDetail.dataConfigHeader',
    defaultMessage: 'Data Configuration',
    description: 'Heading of the section listing the data locations on the Configuration tab.',
  },
  trainingDataConfig: {
    id: 'customModels.jobDetail.trainingDataConfig',
    defaultMessage: 'Training Data Config',
    description: 'Label of the training data configuration value.',
  },
  validationDataConfig: {
    id: 'customModels.jobDetail.validationDataConfig',
    defaultMessage: 'Validation Data Config',
    description: 'Label of the validation data configuration value.',
  },
  outputDataConfig: {
    id: 'customModels.jobDetail.outputDataConfig',
    defaultMessage: 'Output Data Config',
    description: 'Label of the output data configuration value.',
  },
  deleteTitle: {
    id: 'customModels.jobDetail.deleteTitle',
    defaultMessage: 'Delete Fine-tuning Job',
    description: 'Title of the delete confirmation dialog.',
  },
  cancel: {
    id: 'customModels.jobDetail.cancel',
    defaultMessage: 'Cancel',
    description: 'Button that closes the delete confirmation dialog without deleting. Short.',
  },
  deleteConfirm: {
    id: 'customModels.jobDetail.deleteConfirm',
    defaultMessage: 'Are you sure you want to delete the fine-tuning job "{jobName}"?',
    description: "Question in the delete confirmation dialog. {jobName} is the job's name, for example invoice-extraction-v1.",
  },
  deleteWarning: {
    id: 'customModels.jobDetail.deleteWarning',
    defaultMessage:
      'This action cannot be undone. Any associated custom model deployments will also be deleted. Fine-tuning jobs can take hours and incur costs — please confirm this is intentional.',
    description: 'Warning in the delete confirmation dialog.',
  },
  configCreatedHeader: {
    id: 'customModels.jobDetail.configCreatedHeader',
    defaultMessage: 'Config Profile Created',
    description: 'Header of the success notification after a configuration profile is created from the job.',
  },
  configCreatedContent: {
    id: 'customModels.jobDetail.configCreatedContent',
    defaultMessage:
      'Configuration profile <strong>{versionName}</strong> created successfully with the custom model deployment ARN. You can view and edit it in the <link>Configuration</link> page.',
    description:
      "Body of the success notification. {versionName} is the new profile's name, for example my-config-custom. The strong tag makes it bold; the link tag wraps the words that link to the Configuration page.",
  },
});

// Base models that support fine-tuning (Nova 2.x + legacy v1 for display)
const SUPPORTED_BASE_MODELS: Record<string, string> = {
  'us.amazon.nova-2-pro-v1:0': 'Amazon Nova 2 Pro',
  'us.amazon.nova-2-lite-v1:0': 'Amazon Nova 2 Lite',
  'us.amazon.nova-pro-v1:0': 'Amazon Nova Pro (v1)',
  'us.amazon.nova-lite-v1:0': 'Amazon Nova Lite (v1)',
};

// Status badge colors
const getStatusBadgeColor = (status: string): 'blue' | 'green' | 'red' | 'grey' => {
  switch (status?.toUpperCase()) {
    case 'COMPLETED':
    case 'DEPLOYED':
    case 'IN_SERVICE':
      return 'green';
    case 'IN_PROGRESS':
    case 'TRAINING':
    case 'CREATING':
    case 'DEPLOYING':
    case 'GENERATING_DATA':
    case 'VALIDATING':
      return 'blue';
    case 'FAILED':
    case 'ERROR':
      return 'red';
    default:
      return 'grey';
  }
};

const getStatusIndicatorType = (status: string): 'success' | 'error' | 'in-progress' | 'pending' | 'stopped' => {
  switch (status?.toUpperCase()) {
    case 'COMPLETED':
    case 'DEPLOYED':
    case 'IN_SERVICE':
      return 'success';
    case 'IN_PROGRESS':
    case 'TRAINING':
    case 'CREATING':
    case 'DEPLOYING':
    case 'GENERATING_DATA':
    case 'VALIDATING':
      return 'in-progress';
    case 'FAILED':
    case 'ERROR':
      return 'error';
    case 'STOPPED':
    case 'CANCELLED':
      return 'stopped';
    default:
      return 'pending';
  }
};

const FinetuningJobDetail = (): React.JSX.Element => {
  const { jobId } = useParams<{ jobId: string }>();
  const navigate = useNavigate();
  const intl = useIntl();
  const { formatDateTime } = useFormatters();
  const [job, setJob] = useState<FinetuningJob | null>(null);
  const [loading, setLoading] = useState(true);
  const [notifications, setNotifications] = useState<Notification[]>([]);
  const [activeTab, setActiveTab] = useState('overview');
  const [showCreateConfigModal, setShowCreateConfigModal] = useState(false);
  const [showDeleteModal, setShowDeleteModal] = useState(false);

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

  // Fetch job details
  const fetchJobDetails = useCallback(async () => {
    if (!jobId) return;

    setLoading(true);
    try {
      const client = generateClient();
      const response = (await client.graphql({
        query: `
          query GetFinetuningJob($jobId: ID!) {
            getFinetuningJob(jobId: $jobId) {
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
              hyperparameters
              trainingDataConfig
              validationDataConfig
              outputDataConfig
              deploymentId
              deploymentStatus
              deploymentEndpoint
              provisionedModelArn
            }
          }
        `,
        variables: { jobId },
      })) as { data: { getFinetuningJob?: FinetuningJob } };

      const data = response.data;
      if (data?.getFinetuningJob) {
        setJob(data.getFinetuningJob);
      } else {
        addNotification('error', <FormattedMessage {...messages.jobNotFound} />, <FormattedMessage {...messages.errorHeader} />);
      }
    } catch (error) {
      console.error('Error fetching fine-tuning job:', error);
      addNotification('error', <FormattedMessage {...messages.fetchFailed} />, <FormattedMessage {...messages.errorHeader} />);
    } finally {
      setLoading(false);
    }
  }, [jobId, addNotification]);

  // Delete job
  const handleDeleteJob = async () => {
    if (!jobId) return;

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
      navigate('/documents/custom-models');
    } catch (error) {
      console.error('Error deleting fine-tuning job:', error);
      // The server's reason, such as a job another user started, which an Author
      // may not delete; the generic text only when there is none.
      addNotification(
        'error',
        getErrorMessage(error, intl) || <FormattedMessage {...messages.deleteFailed} />,
        <FormattedMessage {...messages.errorHeader} />,
      );
    }
  };

  // Initial fetch
  useEffect(() => {
    fetchJobDetails();
  }, [fetchJobDetails]);

  // Auto-refresh for in-progress jobs
  useEffect(() => {
    if (job && ['IN_PROGRESS', 'TRAINING', 'CREATING', 'DEPLOYING', 'GENERATING_DATA', 'VALIDATING'].includes(job.status?.toUpperCase())) {
      const interval = setInterval(fetchJobDetails, 30000); // Refresh every 30 seconds
      return () => clearInterval(interval);
    }
    return undefined;
  }, [job, fetchJobDetails]);

  // Format date
  const formatDate = (dateString?: string) => {
    if (!dateString) return '-';
    return formatDateTime(new Date(dateString));
  };

  // Get model display name
  const getModelDisplayName = (modelId: string) => {
    return SUPPORTED_BASE_MODELS[modelId] || modelId;
  };

  // Parse JSON safely
  const parseJson = (jsonString?: string) => {
    if (!jsonString) return null;
    try {
      return JSON.parse(jsonString);
    } catch {
      return null;
    }
  };

  if (loading) {
    return (
      <Box textAlign="center" padding="xxl">
        <Spinner size="large" />
        <Box variant="p" margin={{ top: 's' }}>
          {intl.formatMessage(messages.loading)}
        </Box>
      </Box>
    );
  }

  if (!job) {
    return (
      <ContentLayout
        header={
          <Header
            variant="h1"
            actions={
              <Button variant="normal" onClick={() => navigate('/documents/custom-models')}>
                {intl.formatMessage(messages.backToList)}
              </Button>
            }
          >
            {intl.formatMessage(messages.notFoundTitle)}
          </Header>
        }
      >
        <Alert type="error">{intl.formatMessage(messages.notFoundBody, { jobId: jobId ?? '' })}</Alert>
      </ContentLayout>
    );
  }

  const hyperparameters = parseJson(job.hyperparameters);

  return (
    <ContentLayout
      header={
        <SpaceBetween size="m">
          <BreadcrumbGroup
            items={[
              { text: intl.formatMessage(messages.breadcrumbDocuments), href: '#/documents' },
              { text: intl.formatMessage(messages.breadcrumbCustomModels), href: '#/documents/custom-models' },
              { text: job.jobName, href: `#/documents/custom-models/${job.jobId}` },
            ]}
          />
          <Header
            variant="h1"
            actions={
              <SpaceBetween direction="horizontal" size="s">
                <Button iconName="refresh" onClick={fetchJobDetails}>
                  {intl.formatMessage(messages.refresh)}
                </Button>
                <Button
                  variant="normal"
                  onClick={() => setShowDeleteModal(true)}
                  disabled={['IN_PROGRESS', 'TRAINING', 'CREATING', 'DEPLOYING'].includes(job.status?.toUpperCase())}
                >
                  {intl.formatMessage(messages.delete)}
                </Button>
              </SpaceBetween>
            }
          >
            {job.jobName} <Badge color={getStatusBadgeColor(job.status)}>{jobStatusLabel(intl, job.status)}</Badge>
          </Header>
        </SpaceBetween>
      }
    >
      <SpaceBetween size="l">
        {/* Notifications */}
        {notifications.length > 0 && (
          <Flashbar items={notifications as unknown as React.ComponentProps<typeof Flashbar>['items']} stackItems />
        )}

        {/* Error Alert */}
        {job.errorMessage && (
          <Alert type="error" header={intl.formatMessage(messages.jobFailedHeader)}>
            {job.errorMessage}
          </Alert>
        )}

        {/* Status Alert for in-progress jobs */}
        {['IN_PROGRESS', 'TRAINING', 'CREATING', 'DEPLOYING', 'GENERATING_DATA', 'VALIDATING'].includes(job.status?.toUpperCase()) && (
          <Alert type="info" header={intl.formatMessage(messages.inProgressHeader)}>
            {intl.formatMessage(messages.inProgressBody)}
          </Alert>
        )}

        {/* Tabs */}
        <Tabs
          activeTabId={activeTab}
          onChange={({ detail }) => setActiveTab(detail.activeTabId)}
          tabs={[
            {
              id: 'overview',
              label: intl.formatMessage(messages.tabOverview),
              content: (
                <SpaceBetween size="l">
                  {/* Job Details */}
                  <Container header={<Header variant="h2">{intl.formatMessage(messages.jobDetailsHeader)}</Header>}>
                    <ColumnLayout columns={3} variant="text-grid">
                      <div>
                        <Box variant="awsui-key-label">{intl.formatMessage(messages.jobId)}</Box>
                        <div>{job.jobId}</div>
                      </div>
                      <div>
                        <Box variant="awsui-key-label">{intl.formatMessage(messages.jobName)}</Box>
                        <div>{job.jobName}</div>
                      </div>
                      <div>
                        <Box variant="awsui-key-label">{intl.formatMessage(messages.status)}</Box>
                        <StatusIndicator type={getStatusIndicatorType(job.status)}>{jobStatusLabel(intl, job.status)}</StatusIndicator>
                      </div>
                      <div>
                        <Box variant="awsui-key-label">{intl.formatMessage(messages.baseModel)}</Box>
                        <div>{getModelDisplayName(job.baseModelId)}</div>
                      </div>
                      <div>
                        <Box variant="awsui-key-label">{intl.formatMessage(messages.trainingData)}</Box>
                        <div>{job.testSetName || job.testSetId}</div>
                      </div>
                      <div>
                        <Box variant="awsui-key-label">{intl.formatMessage(messages.customModelName)}</Box>
                        <div>{job.customModelName || '-'}</div>
                      </div>
                      <div>
                        <Box variant="awsui-key-label">{intl.formatMessage(messages.created)}</Box>
                        <div>{formatDate(job.createdAt)}</div>
                      </div>
                      <div>
                        <Box variant="awsui-key-label">{intl.formatMessage(messages.lastUpdated)}</Box>
                        <div>{formatDate(job.updatedAt)}</div>
                      </div>
                      <div>
                        <Box variant="awsui-key-label">{intl.formatMessage(messages.completed)}</Box>
                        <div>{formatDate(job.completedAt)}</div>
                      </div>
                    </ColumnLayout>
                  </Container>

                  {/* Custom Model Info (if completed) */}
                  {job.customModelArn && (
                    <Container header={<Header variant="h2">{intl.formatMessage(messages.customModelHeader)}</Header>}>
                      <ColumnLayout columns={2} variant="text-grid">
                        <div>
                          <Box variant="awsui-key-label">{intl.formatMessage(messages.customModelArn)}</Box>
                          <div style={{ wordBreak: 'break-all' }}>{job.customModelArn}</div>
                        </div>
                        <div>
                          <Box variant="awsui-key-label">{intl.formatMessage(messages.customModelName)}</Box>
                          <div>{job.customModelName || '-'}</div>
                        </div>
                      </ColumnLayout>
                    </Container>
                  )}

                  {/* On-Demand Deployment Info */}
                  {(job.customModelDeploymentArn || job.status === 'DEPLOYING' || job.status === 'COMPLETED') && (
                    <Container header={<Header variant="h2">{intl.formatMessage(messages.deploymentHeader)}</Header>}>
                      <ColumnLayout columns={2} variant="text-grid">
                        <div>
                          <Box variant="awsui-key-label">{intl.formatMessage(messages.deploymentStatus)}</Box>
                          {job.customModelDeploymentArn ? (
                            <StatusIndicator type="success">{intl.formatMessage(messages.deployed)}</StatusIndicator>
                          ) : job.status === 'DEPLOYING' ? (
                            <StatusIndicator type="in-progress">{intl.formatMessage(messages.deploying)}</StatusIndicator>
                          ) : (
                            <StatusIndicator type="pending">{intl.formatMessage(messages.pending)}</StatusIndicator>
                          )}
                        </div>
                        <div>
                          <Box variant="awsui-key-label">{intl.formatMessage(messages.deploymentType)}</Box>
                          <div>{intl.formatMessage(messages.deploymentTypeValue)}</div>
                        </div>
                        {job.customModelDeploymentArn && (
                          <>
                            <div>
                              <Box variant="awsui-key-label">{intl.formatMessage(messages.deploymentArn)}</Box>
                              <div style={{ wordBreak: 'break-all' }}>
                                <code>{job.customModelDeploymentArn}</code>
                              </div>
                            </div>
                            <div>
                              <Box variant="awsui-key-label">{intl.formatMessage(messages.deploymentName)}</Box>
                              <div>{job.customModelDeploymentArn.split('/').pop() || '-'}</div>
                            </div>
                          </>
                        )}
                      </ColumnLayout>
                      {job.customModelDeploymentArn && (
                        <Box margin={{ top: 'm' }}>
                          <SpaceBetween size="m">
                            <Alert type="info">
                              <FormattedMessage {...messages.usingModel} values={{ strong: (chunks) => <strong>{chunks}</strong> }} />
                            </Alert>
                            <Button variant="primary" iconName="add-plus" onClick={() => setShowCreateConfigModal(true)}>
                              {intl.formatMessage(messages.createConfigProfile)}
                            </Button>
                          </SpaceBetween>
                        </Box>
                      )}
                    </Container>
                  )}
                </SpaceBetween>
              ),
            },
            {
              id: 'config',
              label: intl.formatMessage(messages.tabConfiguration),
              content: (
                <SpaceBetween size="l">
                  <Container header={<Header variant="h2">{intl.formatMessage(messages.hyperparametersHeader)}</Header>}>
                    {hyperparameters ? (
                      <KeyValuePairs
                        columns={3}
                        items={Object.entries(hyperparameters).map(([key, value]) => ({
                          label: key,
                          value: String(value),
                        }))}
                      />
                    ) : (
                      <Box textAlign="center" color="text-status-inactive" padding="l">
                        {intl.formatMessage(messages.noHyperparameters)}
                      </Box>
                    )}
                  </Container>

                  <Container header={<Header variant="h2">{intl.formatMessage(messages.dataConfigHeader)}</Header>}>
                    <ColumnLayout columns={2} variant="text-grid">
                      <div>
                        <Box variant="awsui-key-label">{intl.formatMessage(messages.trainingDataConfig)}</Box>
                        <div style={{ wordBreak: 'break-all' }}>{job.trainingDataConfig || '-'}</div>
                      </div>
                      <div>
                        <Box variant="awsui-key-label">{intl.formatMessage(messages.validationDataConfig)}</Box>
                        <div style={{ wordBreak: 'break-all' }}>{job.validationDataConfig || '-'}</div>
                      </div>
                      <div>
                        <Box variant="awsui-key-label">{intl.formatMessage(messages.outputDataConfig)}</Box>
                        <div style={{ wordBreak: 'break-all' }}>{job.outputDataConfig || '-'}</div>
                      </div>
                    </ColumnLayout>
                  </Container>
                </SpaceBetween>
              ),
            },
          ]}
        />

        {/* Delete Confirmation Modal */}
        <Modal
          visible={showDeleteModal}
          onDismiss={() => setShowDeleteModal(false)}
          header={intl.formatMessage(messages.deleteTitle)}
          footer={
            <Box float="right">
              <SpaceBetween direction="horizontal" size="xs">
                <Button variant="link" onClick={() => setShowDeleteModal(false)}>
                  {intl.formatMessage(messages.cancel)}
                </Button>
                <Button
                  variant="primary"
                  onClick={async () => {
                    setShowDeleteModal(false);
                    await handleDeleteJob();
                  }}
                >
                  {intl.formatMessage(messages.delete)}
                </Button>
              </SpaceBetween>
            </Box>
          }
        >
          <SpaceBetween size="m">
            <Box>{intl.formatMessage(messages.deleteConfirm, { jobName: job.jobName })}</Box>
            <Alert type="warning">{intl.formatMessage(messages.deleteWarning)}</Alert>
          </SpaceBetween>
        </Modal>

        {/* Create Config Profile Modal */}
        {job.customModelDeploymentArn && (
          <CreateConfigVersionModal
            visible={showCreateConfigModal}
            onDismiss={() => setShowCreateConfigModal(false)}
            deploymentArn={job.customModelDeploymentArn}
            jobName={job.jobName}
            onSuccess={(versionName) => {
              setShowCreateConfigModal(false);
              addNotification(
                'success',
                <FormattedMessage
                  {...messages.configCreatedContent}
                  values={{
                    versionName,
                    strong: (chunks) => <strong>{chunks}</strong>,
                    link: (chunks) => (
                      <a href="#/configuration" style={{ color: 'inherit' }}>
                        {chunks}
                      </a>
                    ),
                  }}
                />,
                <FormattedMessage {...messages.configCreatedHeader} />,
              );
            }}
          />
        )}
      </SpaceBetween>
    </ContentLayout>
  );
};

export default FinetuningJobDetail;
