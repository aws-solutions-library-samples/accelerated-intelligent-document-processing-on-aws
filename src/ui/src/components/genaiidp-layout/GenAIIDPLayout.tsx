// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
import React, { useState } from 'react';
import { Routes, Route } from 'react-router';
import { AppLayout, Flashbar } from '@cloudscape-design/components';

import { ConsoleLogger } from 'aws-amplify/utils';

import { DocumentsContext } from '../../contexts/documents';
import { Document } from '../../types/documents';

import useNotifications, { WELCOME_NOTIFICATION_ID } from '../../hooks/use-notifications';
import { mapNotificationsToFlashbar } from '../common/notification-flashbar';
import useGraphQlApi from '../../hooks/use-graphql-api';
import useAppContext from '../../contexts/app';

import { useAppLayoutLabels } from '../common/labels';

import Navigation from './navigation';
import Breadcrumbs from './breadcrumbs';
import ToolsPanel from './tools-panel';
import DocumentList from '../document-list';
import DocumentDetails from '../document-details';
import DocumentsQueryLayout from '../document-kb-query-layout';
import DocumentsAgentsLayout from '../document-agents-layout/DocumentsAgentsLayout';
import UploadDocumentPanel from '../upload-document';
import DiscoveryPage from '../discovery/DiscoveryPage';
import DiscoveryJobDetails from '../discovery/DiscoveryJobDetails';
import UserManagementLayout from '../user-management/UserManagementLayout';
import ConfigPrefixMappingsLayout from '../config-prefix-mappings/ConfigPrefixMappingsLayout';
import McpConfigurationLayout from '../mcp-configuration/McpConfigurationLayout';
import { ConfigurationProfileRoute, ConfigurationProfilesRoute } from '../../routes/ConfigurationRoutes';
import PricingLayout from '../pricing-layout';
import ModelConfigLimitsLayout from '../model-config-limits-layout';
import CapacityPlanningLayout from '../capacity-planning/CapacityPlanningLayout';
import CustomModelsLayout from '../custom-models/CustomModelsLayout';
import { FinetuningJobDetail } from '../custom-models';
import RequireRole from '../../routes/RequireRole';
import {
  CAPACITY_PLANNING_ROLES,
  CONFIGURATION_ROLES,
  CUSTOM_MODELS_ROLES,
  CUSTOM_MODEL_JOB_ROLES,
  DISCOVERY_JOB_ROLES,
  DISCOVERY_ROLES,
  DOCUMENT_AGENTS_ROLES,
  MCP_ROLES,
  MODEL_LIMITS_ROLES,
  PREFIX_MAPPINGS_ROLES,
  PRICING_ROLES,
  UPLOAD_ROLES,
  USER_MANAGEMENT_ROLES,
} from '../../routes/page-roles';

import { LATEST_PERIODS, PERIODS_TO_LOAD_STORAGE_KEY, resolveInitialPeriodsToLoad } from '../document-list/documents-table-config';

const logger = new ConsoleLogger('GenAIIDPLayout');

interface GenAIIDPLayoutProps {
  children?: React.ReactNode;
  /** Override the right-side info (Tools) panel. Defaults to the document ToolsPanel. */
  tools?: React.ReactNode;
  /**
   * Control whether the tools panel is open, for a caller that needs to open it
   * from outside the layout (the Extensions routes, for a feature's openTools).
   * Pass both or neither; without them the layout keeps the state itself.
   */
  toolsOpen?: boolean;
  setToolsOpen?: React.Dispatch<React.SetStateAction<boolean>>;
  /** Render no breadcrumb trail: the stack's landing feature is shown full-bleed. */
  hideBreadcrumbs?: boolean;
  /**
   * Leave out the host's "Welcome to GenAI IDP" banner, keeping every error and
   * confirmation message: the landing feature is the application its users see.
   */
  hideWelcome?: boolean;
}

const GenAIIDPLayout = ({
  children,
  tools,
  toolsOpen: controlledToolsOpen,
  setToolsOpen: controlledSetToolsOpen,
  hideBreadcrumbs = false,
  hideWelcome = false,
}: GenAIIDPLayoutProps): React.JSX.Element => {
  const { navigationOpen, setNavigationOpen } = useAppContext();
  const appLayoutLabels = useAppLayoutLabels();

  const allNotifications = useNotifications();
  const notifications = hideWelcome ? allNotifications.filter((n) => n.id !== WELCOME_NOTIFICATION_ID) : allNotifications;
  const [ownToolsOpen, setOwnToolsOpen] = useState(false);
  const controlled = controlledToolsOpen !== undefined && controlledSetToolsOpen !== undefined;
  const toolsOpen = controlled ? controlledToolsOpen : ownToolsOpen;
  const setToolsOpen = controlled ? controlledSetToolsOpen : setOwnToolsOpen;
  const [selectedItems, setSelectedItems] = useState<Document[]>([]);

  const getInitialPeriodsToLoad = () => {
    let periods = LATEST_PERIODS;
    try {
      periods = resolveInitialPeriodsToLoad(JSON.parse(localStorage.getItem(PERIODS_TO_LOAD_STORAGE_KEY) ?? '0'));
    } catch {
      logger.warn('failed to parse initialPeriodsToLoad from local storage');
    }
    // Written back so the resolved scope is what the next visit reads, including
    // when an out-of-range or unparseable value was replaced by the default.
    localStorage.setItem(PERIODS_TO_LOAD_STORAGE_KEY, JSON.stringify(periods));
    return periods;
  };
  const initialPeriodsToLoad = getInitialPeriodsToLoad();

  const {
    documents,
    getDocumentDetailsFromIds,
    isDocumentsListLoading,
    hasListBeenLoaded,
    periodsToLoad,
    setIsDocumentsListLoading,
    setPeriodsToLoad,
    customDateRange,
    setCustomDateRange,
    documentView,
    setDocumentView,
    latestTruncated,
    deleteDocuments,
    reprocessDocuments,
    abortWorkflows,
  } = useGraphQlApi({ initialPeriodsToLoad });

  const documentsContextValue = {
    documents,
    getDocumentDetailsFromIds,
    isDocumentsListLoading,
    hasListBeenLoaded,
    selectedItems,
    setIsDocumentsListLoading,
    setPeriodsToLoad,
    setToolsOpen,
    setSelectedItems,
    periodsToLoad,
    customDateRange,
    setCustomDateRange,
    documentView,
    setDocumentView,
    latestTruncated,
    toolsOpen,
    deleteDocuments,
    reprocessDocuments,
    abortWorkflows,
  };

  return (
    <DocumentsContext.Provider value={documentsContextValue}>
      <AppLayout
        headerSelector="#top-navigation"
        navigation={<Navigation />}
        navigationOpen={navigationOpen}
        onNavigationChange={({ detail }) => setNavigationOpen(detail.open)}
        breadcrumbs={hideBreadcrumbs ? undefined : <Breadcrumbs />}
        notifications={<Flashbar items={mapNotificationsToFlashbar(notifications)} />}
        tools={tools ?? <ToolsPanel />}
        toolsOpen={toolsOpen}
        onToolsChange={({ detail }) => setToolsOpen(detail.open)}
        content={
          children || (
            <Routes>
              <Route index element={<DocumentList />} />
              <Route path="query" element={<DocumentsQueryLayout />} />
              <Route
                path="agents"
                element={
                  <RequireRole roles={DOCUMENT_AGENTS_ROLES}>
                    <DocumentsAgentsLayout />
                  </RequireRole>
                }
              />
              {/* The profile list, and one profile's page; above the path="*" catch-all below. */}
              <Route
                path="config"
                element={
                  <RequireRole roles={CONFIGURATION_ROLES}>
                    <ConfigurationProfilesRoute />
                  </RequireRole>
                }
              />
              <Route
                path="config/:profile"
                element={
                  <RequireRole roles={CONFIGURATION_ROLES}>
                    <ConfigurationProfileRoute />
                  </RequireRole>
                }
              />
              <Route
                path="pricing"
                element={
                  <RequireRole roles={PRICING_ROLES}>
                    <PricingLayout />
                  </RequireRole>
                }
              />
              <Route
                path="model-limits"
                element={
                  <RequireRole roles={MODEL_LIMITS_ROLES}>
                    <ModelConfigLimitsLayout />
                  </RequireRole>
                }
              />
              <Route
                path="capacity-planning"
                element={
                  <RequireRole roles={CAPACITY_PLANNING_ROLES}>
                    <CapacityPlanningLayout />
                  </RequireRole>
                }
              />
              <Route
                path="custom-models"
                element={
                  <RequireRole roles={CUSTOM_MODELS_ROLES}>
                    <CustomModelsLayout />
                  </RequireRole>
                }
              />
              <Route
                path="custom-models/:jobId"
                element={
                  <RequireRole roles={CUSTOM_MODEL_JOB_ROLES}>
                    <FinetuningJobDetail />
                  </RequireRole>
                }
              />
              <Route
                path="upload"
                element={
                  <RequireRole roles={UPLOAD_ROLES}>
                    <UploadDocumentPanel />
                  </RequireRole>
                }
              />
              <Route
                path="discovery"
                element={
                  <RequireRole roles={DISCOVERY_ROLES}>
                    <DiscoveryPage />
                  </RequireRole>
                }
              />
              <Route
                path="discovery/job/:jobId"
                element={
                  <RequireRole roles={DISCOVERY_JOB_ROLES}>
                    <DiscoveryJobDetails />
                  </RequireRole>
                }
              />
              <Route
                path="users"
                element={
                  <RequireRole roles={USER_MANAGEMENT_ROLES}>
                    <UserManagementLayout />
                  </RequireRole>
                }
              />
              {/* Above the path="*" catch-all below, or it never matches. */}
              <Route
                path="prefix-mappings"
                element={
                  <RequireRole roles={PREFIX_MAPPINGS_ROLES}>
                    <ConfigPrefixMappingsLayout />
                  </RequireRole>
                }
              />
              <Route
                path="mcp"
                element={
                  <RequireRole roles={MCP_ROLES}>
                    <McpConfigurationLayout />
                  </RequireRole>
                }
              />
              <Route path="*" element={<DocumentDetails />} />
            </Routes>
          )
        }
        ariaLabels={appLayoutLabels}
      />
    </DocumentsContext.Provider>
  );
};

export default GenAIIDPLayout;
