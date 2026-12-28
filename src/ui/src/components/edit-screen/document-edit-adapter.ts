// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The direct-edit adapter of the unified editor: loads any processed document (whether
// or not it is in review), its page images and section results; saves a section's
// edits without reprocessing (Save); and submits the document for
// reprocessing (Complete).
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { defineMessages, type NoMessageValues } from 'react-intl';
import { ConsoleLogger } from 'aws-amplify/utils';

import { generateClient } from '../../api/client-shim';
import { getDocument as getDocumentQuery } from '../../graphql/generated';
import useUserRole from '../../hooks/use-user-role';
import mapDocumentsAttributes from '../common/map-document-attributes';
import { submitProcessChanges } from '../common/process-changes';
import { isInReviewQueue } from '../common/review-status';
import { saveDirectSectionEdits, sha256Hex } from './document-edit-save';
import { EditPageError } from './edit-messages';
import { fetchSectionResult } from './section-result';
import type { LoadedSection, ReviewPage, ReviewSectionRef } from './types';
import type { SectionEvaluation } from './use-section-evaluation';
import type { RawDocument } from './use-edit-mode';
import { displayImageUri } from '../common/page-image-uri';

const client = generateClient();
const logger = new ConsoleLogger('DocumentEditAdapter');

const messages = defineMessages<{ noResultToEdit: NoMessageValues; noResultToSave: NoMessageValues }>({
  noResultToEdit: {
    id: 'editScreen.directEdit.noResultToEdit',
    defaultMessage: 'This section has no result to edit',
    description:
      'Why the section editor of a document\'s edit page could not open a section, shown after "Failed to load ground truth:": the section has no extraction result.',
  },
  noResultToSave: {
    id: 'editScreen.directEdit.noResultToSave',
    defaultMessage: 'This section has no result to save',
    description:
      'Why the section editor of a document\'s edit page could not save a section, shown after "Failed to save:": the section has no extraction result to write the changes to.',
  },
});

/** The document fields the direct edit reads (from mapDocumentsAttributes). */
export interface DirectEditDocument {
  objectKey: string;
  objectStatus?: string;
  evaluationStatus?: string | null;
  /** A Test Studio run submitted the document (getDocument's IsTestRunDocument). */
  isTestRunDocument?: boolean;
  /** The document's summary report (`s3://…`), once summarization has run. */
  summaryReportUri?: string | null;
  /** The document's policy rule validation report (`s3://…`), when policy rule validation has run. */
  ruleValidationResultUri?: string | null;
  hitlStatus?: string;
  hitlReviewOwner?: string;
  hitlReviewOwnerEmail?: string;
  configVersion?: string | null;
  sections?: { Id: string | number; Class?: string | null; PageIds?: (string | number)[] | null; OutputJSONUri?: string | null }[];
  pages?: { Id: string | number; ImageUri?: string; ReviewImageUri?: string | null }[];
}

export interface DocumentEditModel {
  document: DirectEditDocument | null;
  loading: boolean;
  /**
   * Why the read failed: `'NOT_FOUND'`, the error thrown (the page words it, so a `UiError` or the
   * server's coded text reads in the UI's language), or `'load-failed'` when what was thrown was not an Error.
   */
  loadError: Error | 'NOT_FOUND' | 'load-failed' | null;
  reload: () => Promise<void>;
  /** The same read as `reload`, for Refresh: a failed read throws (a missing document still shows as not found). */
  refresh: () => Promise<void>;
  pages: ReviewPage[];
  sections: ReviewSectionRef[];
  loadSection: (sectionId: string) => Promise<LoadedSection>;
  /** Save a section's edits (and the baseline's, when `evaluation` has some); returns the stored prediction. */
  saveSection: (sectionId: string, data: Record<string, unknown>, evaluation?: SectionEvaluation) => Promise<Record<string, unknown>>;
  processChanges: () => Promise<void>;
  /** The document is in a review queue: edits are made in the queue. */
  inReview: boolean;
  /** A Reviewer without the Admin or Author role, who saves through the review API. */
  reviewerOnly: boolean;
}

const mapDocument = (raw: RawDocument): DirectEditDocument =>
  mapDocumentsAttributes([raw as unknown as { ObjectKey: string }])[0] as unknown as DirectEditDocument;

/**
 * `seed`: the document as the edit page has just read it (to choose the mode), so the
 * first read is not repeated.
 */
export const useDocumentEdit = (objectKey: string, seed?: { document: RawDocument }): DocumentEditModel => {
  const { isReviewerOnly, canReview, canWrite } = useUserRole();
  const [document, setDocument] = useState<DirectEditDocument | null>(() => (seed ? mapDocument(seed.document) : null));
  const [loading, setLoading] = useState(!seed);
  const seeded = useRef(!!seed);
  const [loadError, setLoadError] = useState<DocumentEditModel['loadError']>(null);
  // Each section's result as loaded or last saved: what an edit is compared with.
  const originals = useRef<Record<string, Record<string, unknown>>>({});
  // The sha256 of each section result's text as loaded or last saved, and of its baseline
  // as last saved here: the text a save says it was made from.
  const baseHashes = useRef<Record<string, string>>({});
  const baselineHashes = useRef<Record<string, string | null>>({});

  const read = useCallback(
    async (rethrow: boolean) => {
      if (!objectKey) return;
      setLoading(true);
      try {
        const result = await client.graphql({ query: getDocumentQuery, variables: { objectKey } });
        const raw = result.data?.getDocument;
        if (!raw) {
          setDocument(null);
          setLoadError('NOT_FOUND');
          return;
        }
        setDocument(mapDocument(raw));
        setLoadError(null);
      } catch (err) {
        logger.error('getDocument failed', err);
        if (rethrow) throw err;
        setLoadError(err instanceof Error ? err : 'load-failed');
      } finally {
        setLoading(false);
      }
    },
    [objectKey],
  );
  const reload = useCallback(() => read(false), [read]);
  const refresh = useCallback(() => read(true), [read]);

  useEffect(() => {
    originals.current = {};
    baseHashes.current = {};
    baselineHashes.current = {};
    // A seeded document is already read.
    if (seeded.current) {
      seeded.current = false;
      return;
    }
    void reload();
  }, [reload]);

  const sections: ReviewSectionRef[] = useMemo(
    () =>
      (document?.sections ?? []).map((s) => ({
        sectionId: String(s.Id),
        documentClass: s.Class ?? null,
        resultUri: s.OutputJSONUri ?? '',
        pageIds: (s.PageIds ?? []).map(String),
      })),
    [document?.sections],
  );

  const pages: ReviewPage[] = useMemo(
    () =>
      (document?.pages ?? [])
        .filter((p) => p.Id != null && !!displayImageUri(p))
        .map((p) => ({ Id: String(p.Id), ImageUri: displayImageUri(p) as string })),
    [document?.pages],
  );

  const loadSection = useCallback(
    async (sectionId: string): Promise<LoadedSection> => {
      const section = sections.find((s) => s.sectionId === sectionId);
      if (!section?.resultUri) throw new EditPageError({ descriptor: messages.noResultToEdit });
      const loaded = await fetchSectionResult(section.resultUri);
      originals.current[sectionId] = JSON.parse(loaded.raw) as Record<string, unknown>;
      // The exact text loaded, so the server can tell whether it changed since.
      baseHashes.current[sectionId] = await sha256Hex(loaded.raw);
      return loaded;
    },
    [sections],
  );

  const reviewerOnly = isReviewerOnly || (canReview && !canWrite);

  const saveSection = useCallback(
    async (sectionId: string, data: Record<string, unknown>, evaluation?: SectionEvaluation): Promise<Record<string, unknown>> => {
      const section = sections.find((s) => s.sectionId === sectionId);
      if (!section?.resultUri) throw new EditPageError({ descriptor: messages.noResultToSave });
      const saved = await saveDirectSectionEdits({
        objectKey,
        sectionId,
        reviewerOnly,
        prediction: data,
        originalPrediction: originals.current[sectionId] ?? {},
        baseHash: baseHashes.current[sectionId],
        baseline: evaluation?.available ? evaluation.baseline : null,
        originalBaseline: evaluation?.available ? evaluation.originalBaseline : null,
        baselineBaseHash: baselineHashes.current[sectionId] ?? null,
      });
      originals.current[sectionId] = JSON.parse(JSON.stringify(saved.prediction)) as Record<string, unknown>;
      // The server's text is the base of the next save.
      if (saved.baseHash) baseHashes.current[sectionId] = saved.baseHash;
      if (saved.baselineBaseHash) baselineHashes.current[sectionId] = saved.baselineBaseHash;
      if (evaluation?.available && !saved.baselineSkipped) evaluation.markBaselineSaved(saved.baseline);
      return saved.prediction;
    },
    [objectKey, reviewerOnly, sections],
  );

  const processChanges = useCallback(() => submitProcessChanges(objectKey, []), [objectKey]);

  return {
    document,
    loading,
    loadError,
    reload,
    refresh,
    pages,
    sections,
    loadSection,
    saveSection,
    processChanges,
    inReview: isInReviewQueue(document?.hitlStatus),
    reviewerOnly,
  };
};
