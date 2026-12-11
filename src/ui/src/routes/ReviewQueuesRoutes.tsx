// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// /review-queues: the edit page for one Test Studio document and a test set's queue
// page (Admin, Annotator, and Author, who edits authored ground truth there), each
// Production queue's page (Admin, and the Annotators listed on it, who reach it from Home › Queues)
// and Review Studio › Review Management (Admin only). A Production item's former route,
// items/:objectKey, redirects to the document's edit page (/documents/:objectKey/edit),
// which opens the item while the document is in review. A case item, the review of a
// workflow case's step, has its own page, cases/:objectKey, for whoever works its queue.
import React, { useCallback, useState } from 'react';
import { Navigate, Route, Routes, useLocation, useParams } from 'react-router';
import { defineMessages, useIntl } from 'react-intl';

import GenAIIDPTopNavigation from '../components/genai-idp-top-navigation';
import ReviewQueuesLayout from '../components/review-queues/ReviewQueuesLayout';
import QueuesPage from '../components/review-queues/QueuesPage';
import ReviewQueuePage from '../components/review-queues/ReviewQueuePage';
import CaseItemEdit from '../components/edit-screen/CaseItemEdit';
import TestSetItemEdit from '../components/edit-screen/TestSetItemEdit';
import AnnotationWorkspace from '../components/test-studio/AnnotationWorkspace';
import { ReviewManagementToolsPanel, QueueToolsPanel } from '../components/review-queues/tools-panel';
import useUserRole from '../hooks/use-user-role';
import { queuePageTrail } from '../components/review-queues/breadcrumbs';
import RequireRole from './RequireRole';
import { MY_TASKS_PATH, REVIEW_QUEUES_PATH, documentEditPath, productionQueuePath } from './constants';

const messages = defineMessages<{ testSetCrumb: { readonly name: string } }>({
  testSetCrumb: {
    id: 'routes.reviewQueues.testSetCrumb',
    defaultMessage: 'Test set: {name}',
    description: 'Breadcrumb of a test set’s queue page, after Review Management or Home › Queues. {name} is the test set’s name.',
  },
});

/** The Cognito groups that open Review Management (group names, not display text). */
const ADMIN_ROLES = ['Admin'] as const;
/** The Cognito groups that open a test set's items and its queue page (group names, not display text). */
const TEST_SET_ROLES = ['Admin', 'Annotator', 'Author'] as const;
/** The Cognito groups that open a Production queue's page (group names, not display text). */
const QUEUE_ROLES = ['Admin', 'Annotator', 'Reviewer'] as const;

/**
 * A Production item's former route, which Inbox messages (kept up to a year) and copied
 * field links still point to: permanently the document's edit page, with the whole query
 * (`?field=`, `?view=`, `?section=`). The key is decoded once by the router and encoded
 * once here. No role gate: the edit page decides what the caller sees.
 */
export const ReviewItemRedirect = (): React.JSX.Element => {
  const { objectKey = '' } = useParams();
  const { search } = useLocation();
  return <Navigate replace to={`${documentEditPath(objectKey)}${search}`} />;
};

export const TestSetItemPage = (): React.JSX.Element => {
  // The router has already decoded the params once.
  const { testSetId = '', objectKey = '' } = useParams();
  // Keyed on the item, so per-item state (the opened version transition) never carries over.
  return <TestSetItemEdit key={`${testSetId}/${objectKey}`} testSetId={testSetId} objectKey={objectKey} />;
};

/** A case item's page, keyed on the item, so nothing of one item carries over to the next. */
const CaseItemPage = (): React.JSX.Element => {
  // The router has already decoded the key once.
  const { objectKey = '' } = useParams();
  return <CaseItemEdit key={objectKey} objectKey={objectKey} />;
};

/**
 * A test set's queue page (Admin, and the Annotators listed on it). Keyed on the set
 * so moving between sets remounts the workspace: its per-set state — above all the
 * opened version transition — must never carry over to another set.
 */
const TestSetQueuePage = (): React.JSX.Element => {
  const { testSetId = '' } = useParams();
  // The set's name arrives with its queue, keyed on the set; its id stands in until then.
  const [loaded, setLoaded] = useState<{ id: string; name: string } | null>(null);
  const onName = useCallback((name: string) => setLoaded({ id: testSetId, name }), [testSetId]);
  const name = loaded?.id === testSetId ? loaded.name : testSetId;
  const { isAdmin } = useUserRole();
  const intl = useIntl();
  const trail = queuePageTrail(!!isAdmin, { text: intl.formatMessage(messages.testSetCrumb, { name }), href: '#' }, 'test', intl);
  return (
    <ReviewQueuesLayout trail={trail} tools={<QueueToolsPanel />}>
      <AnnotationWorkspace key={testSetId} onName={onName} />
    </ReviewQueuesLayout>
  );
};

/**
 * A Production queue's page. Keyed on the queue, so moving to another queue's page
 * remounts it: its items, counts and selection are the queue's own, never the last
 * queue's while the next poll is due.
 */
export const ProductionQueuePage = (): React.JSX.Element => {
  const { queue = '' } = useParams();
  // The queue's name, as loaded or as just saved, keyed on the queue; its id stands in until then.
  const [loaded, setLoaded] = useState<{ id: string; name: string } | null>(null);
  const onName = useCallback((name: string) => setLoaded({ id: queue, name }), [queue]);
  const name = loaded?.id === queue ? loaded.name : queue;
  const { isAdmin } = useUserRole();
  const intl = useIntl();
  const trail = queuePageTrail(!!isAdmin, { text: name, href: '#' }, 'production', intl);
  return (
    <ReviewQueuesLayout trail={trail} tools={<QueueToolsPanel />}>
      <ReviewQueuePage key={queue} onName={onName} />
    </ReviewQueuesLayout>
  );
};

/** The two-segment queues/:profile/:queue link: queues are system-wide, so the profile is dropped. */
const LegacyProductionQueueRedirect = (): React.JSX.Element => {
  const { queue = '' } = useParams();
  return <Navigate to={productionQueuePath(queue)} replace />;
};

/** Review Management is Admin-only; an Annotator who lands here goes to their Tasks. */
const AdminOnly = ({ children }: { children: React.ReactNode }): React.JSX.Element => {
  const { isAdmin, isQueueWorker, loading } = useUserRole();
  if (!loading && !isAdmin && isQueueWorker) return <Navigate to={MY_TASKS_PATH} replace />;
  return <RequireRole roles={ADMIN_ROLES}>{children}</RequireRole>;
};

const ReviewManagementRoutes = (): React.JSX.Element => (
  <AdminOnly>
    <Routes>
      <Route
        index
        element={
          <ReviewQueuesLayout tools={<ReviewManagementToolsPanel />}>
            <QueuesPage />
          </ReviewQueuesLayout>
        }
      />
      {/* Queue health is part of Review Management and each queue's page. */}
      <Route path="supervise" element={<Navigate to={REVIEW_QUEUES_PATH} replace />} />
      <Route path="*" element={<Navigate to={REVIEW_QUEUES_PATH} replace />} />
    </Routes>
  </AdminOnly>
);

const ReviewQueuesRoutes = (): React.JSX.Element => (
  <div>
    <GenAIIDPTopNavigation />
    <Routes>
      {/* Inbox notification links open these, so both paths must keep working. */}
      <Route path="items/:objectKey" element={<ReviewItemRedirect />} />
      {/* Test Studio items and queues: Admins, Authors and Annotators. A Reviewer works Production queues only. */}
      <Route
        path="test-sets/:testSetId/items/:objectKey"
        element={
          <RequireRole roles={TEST_SET_ROLES}>
            <TestSetItemPage />
          </RequireRole>
        }
      />
      {/* A case item, which its Inbox notices link to: the roles of a queue's page (the API refuses an item of a queue the caller doesn't work). */}
      <Route
        path="cases/:objectKey"
        element={
          <RequireRole roles={QUEUE_ROLES}>
            <CaseItemPage />
          </RequireRole>
        }
      />
      {/* A queue's page: Admins, and Annotators and Reviewers from Home › Queues (the API refuses a queue the caller doesn't work). */}
      <Route
        path="queues/:queue"
        element={
          <RequireRole roles={QUEUE_ROLES}>
            <ProductionQueuePage />
          </RequireRole>
        }
      />
      <Route
        path="queues/:profile/:queue"
        element={
          <RequireRole roles={QUEUE_ROLES}>
            <LegacyProductionQueueRedirect />
          </RequireRole>
        }
      />
      <Route
        path="test-sets/:testSetId"
        element={
          <RequireRole roles={TEST_SET_ROLES}>
            <TestSetQueuePage />
          </RequireRole>
        }
      />
      {/* My Tasks moved to Home › Tasks. */}
      <Route path="my-tasks" element={<Navigate to={MY_TASKS_PATH} replace />} />
      <Route path="*" element={<ReviewManagementRoutes />} />
    </Routes>
  </div>
);

export default ReviewQueuesRoutes;
