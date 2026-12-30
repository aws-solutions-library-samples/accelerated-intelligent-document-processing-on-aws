// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Create test set wizard under `fr-CA`, rendered from the marked catalog: every text
 * it shows comes from the catalog, apart from fixture data (names, ids, file names, server
 * reasons), example values in placeholders, the file and folder names of the zip tree and
 * Cloudscape's own French built-ins. Checked for each source on each step: the source
 * tiles and their notes, the Configure step of every source (the zip structure, the
 * bucket, pattern and custom date fields, the check results and errors), the Review step
 * with its notes, the step errors, the submit errors and the messages a created set
 * reports. The generation form is tested with its dialog (GenerateSyntheticDataModal.fr-CA.test.tsx);
 * here it is a stub with an error, so the wizard's own generation texts show.
 */

import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';
import { I18n } from 'aws-amplify/utils';
import React from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { markedCatalog, textOutsideCatalog } from '../../../test-utils/markedCatalog';
import { renderWithIntl } from '../../../test-utils/renderWithIntl';

vi.mock('virtual:i18n-catalogs', () => import('../../../test-utils/i18nCatalogsMock'));

const graphql = vi.hoisted(() => vi.fn());
vi.mock('../../../api/client-shim', () => ({ generateClient: () => ({ graphql: (...a: unknown[]) => graphql(...a) }) }));
vi.mock('../../../graphql/generated', () => ({
  addTestSet: 'addTestSet',
  addTestSetFromUpload: 'addTestSetFromUpload',
  createEmptyTestSet: 'createEmptyTestSet',
  listBucketFiles: 'listBucketFiles',
  validateTestFileName: 'validateTestFileName',
}));
const role = vi.hoisted(() => ({ isAdmin: true, canWrite: true }));
vi.mock('../../../hooks/use-user-role', () => ({ default: () => role }));
vi.mock('../../../hooks/use-quick-start-available', () => ({ default: () => true }));
const generateForm = vi.hoisted(() => ({ error: '' }));
vi.mock('../useGenerateSyntheticForm', () => ({
  default: () => ({
    fields: null,
    summary: [],
    error: generateForm.error,
    canSubmit: true,
    submitting: false,
    submit: async () => null,
  }),
}));

// Imported after the mocks, which vitest hoists.
import CreateTestSetWizard from '../CreateTestSetWizard';

const NAME = 'recent-invoices';
const NAME_PLACEHOLDER = '⟦my-invoices-benchmark⟧';
const SERVER_REASON = 'Denied by the server';
const GENERATION_REASON = 'Generator busy';

/** Text the wizard shows unmarked on purpose. */
const ALLOWED = [
  // Fixture data: the name, the id the server created, the zip, the pattern, server reasons.
  NAME,
  'set.zip',
  'inv-*.pdf',
  SERVER_REASON,
  GENERATION_REASON,
  'Forbidden',
  // Example values in placeholders, and the time format the time field takes.
  '*.pdf',
  'HH:mm:ss',
  // The file and folder names of the zip tree, which the extractor reads as they are.
  'my-test-set.zip',
  'input/',
  'document1.pdf',
  'document2.pdf',
  'baseline/',
  'document1.pdf/',
  'document2.pdf/',
  'sections/1/result.json',
  // Cloudscape's own French built-ins: the Alert status icons,
  // the wizard's step navigation label (the app sets no navigationAriaLabel), and the
  // "selected" label of the chosen option in an open drop-down.
  'Étapes',
  'Sélectionné',
  'Informations',
  'Erreur',
  'Réussi',
  'Avertissement',
];

const FR_CA = { locale: 'fr-CA', enabledLocales: ['en', 'fr-CA'], messages: markedCatalog() } as const;

const onCreated = vi.fn();

const renderWizard = async (props: { generatorAvailable?: boolean } = {}): Promise<void> => {
  renderWithIntl(
    <CreateTestSetWizard
      visible
      onDismiss={vi.fn()}
      onCreated={onCreated}
      generatorAvailable={props.generatorAvailable ?? true}
      onGenerationStarted={vi.fn()}
    />,
    FR_CA,
  );
  // Cloudscape's French built-ins load after the first render, apart from the catalog: until they
  // arrive the step navigation reads "Steps", so wait for its French label before any check. In a
  // loaded run (two workers, every file) they can take longer than waitFor's default second.
  await waitFor(() => expect(document.querySelector('nav[aria-label="Étapes"]')).not.toBeNull(), { timeout: 5000 });
};

const wizard = () => createWrapper(document.body).findWizard()!;
const dialog = (): HTMLElement => document.querySelector('[role="dialog"]') as HTMLElement;
const outside = (extra: string[] = []): string[] =>
  textOutsideCatalog(dialog(), { allowed: [...ALLOWED, ...extra], attributes: ['aria-label'] });

const chooseSource = async (value: string): Promise<void> => {
  await screen.findByText(/⟦How do you want to create this test set\?⟧/);
  act(() => createWrapper(document.body).findTiles()!.findItemByValue(value)!.findNativeInput().click());
};
const next = (): void => act(() => wizard().findPrimaryButton().click());
const nameIt = (): void => {
  fireEvent.change(screen.getByPlaceholderText(NAME_PLACEHOLDER), { target: { value: NAME } });
};
const chooseZip = (file = new File(['zip'], 'set.zip', { type: 'application/zip' })): void => {
  const input = createWrapper(document.body).findFileUpload()!.findNativeInput().getElement();
  fireEvent.change(input, { target: { files: [file] } });
};

const routeGraphql = (replies: Record<string, unknown>) =>
  graphql.mockImplementation(({ query }: { query: string }) => {
    const reply = replies[query];
    if (reply instanceof Error) return Promise.reject(reply);
    return Promise.resolve({ data: { [query]: reply ?? null } });
  });

beforeEach(() => {
  document.body.innerHTML = '';
  Object.assign(role, { isAdmin: true, canWrite: true });
  generateForm.error = '';
  graphql.mockReset();
  onCreated.mockReset();
  routeGraphql({ validateTestFileName: { exists: false } });
});

afterEach(() => {
  vi.unstubAllGlobals();
  window.localStorage.clear();
  document.documentElement.lang = '';
  I18n.setLanguage('');
});

describe('the Create test set wizard under fr-CA', () => {
  it('takes the source step, its tiles and its notes from the catalog', async () => {
    await renderWizard();
    await chooseSource('upload-labeled');
    expect(screen.getByText(/⟦Upload documents with ground truth⟧/)).toBeTruthy();
    expect(screen.getByText(/⟦Ready to publish⟧/)).toBeTruthy();
    expect(screen.getAllByText(/⟦Step ⟧1/).length).toBeGreaterThan(0);
    expect(outside()).toEqual([]);
  });

  it('takes the notes for a user who cannot import or generate from the catalog', async () => {
    Object.assign(role, { isAdmin: false, canWrite: false });
    await renderWizard();
    await screen.findByText(/⟦Importing by file pattern from a bucket is available to administrators\.⟧/);
    expect(screen.getByText(/⟦Generating synthetic documents is available to Admins and Authors\.⟧/)).toBeTruthy();
    expect(outside()).toEqual([]);
  });

  it('takes the note shown when the generator is not installed from the catalog', async () => {
    await renderWizard({ generatorAvailable: false });
    await screen.findByText(/⟦Synthetic generation needs the data-generator extension installed\.⟧/);
    expect(outside()).toEqual([]);
  });

  it('shows the example name from the catalog', async () => {
    await renderWizard();
    await chooseSource('upload-labeled');
    next();
    await screen.findByText(/⟦Zip file⟧/);
    expect(screen.getByPlaceholderText(NAME_PLACEHOLDER)).toBeTruthy();
  });

  it('takes the upload Configure step, its zip structure and its step errors from the catalog', async () => {
    await renderWizard();
    await chooseSource('upload-labeled');
    next();
    await screen.findByText(/⟦Zip file⟧/);
    act(() => createWrapper(document.body).findExpandableSection()!.findExpandButton().click());
    await screen.findByText(/⟦\(omit for "documents only"\)⟧/);
    expect(outside()).toEqual([]);

    // Next with no name, then with a name and no zip.
    next();
    await screen.findByText(/⟦Enter a valid name to continue⟧/);
    expect(outside()).toEqual([]);
    nameIt();
    fireEvent.change(screen.getByPlaceholderText(/⟦What this set covers⟧/), { target: { value: 'x'.repeat(501) } });
    await screen.findByText(/⟦Too long⟧/);
    fireEvent.change(screen.getByPlaceholderText(/⟦What this set covers⟧/), { target: { value: '' } });
    next();
    await screen.findByText(/⟦Choose a zip file to continue⟧/);
    expect(outside()).toEqual([]);

    // A name that breaks the rules.
    fireEvent.change(screen.getByPlaceholderText(NAME_PLACEHOLDER), { target: { value: 'bad/name' } });
    await screen.findByText(/⟦Invalid name⟧/);
    expect(outside(['bad/name'])).toEqual([]);
  });

  it("shows the chosen zip's size in the locale's number format, with its unit from the catalog", async () => {
    await renderWizard();
    await chooseSource('upload-labeled');
    next();
    await screen.findByText(/⟦Zip file⟧/);
    chooseZip(new File([new Uint8Array(1_500_000)], 'set.zip', { type: 'application/zip' }));
    const token = createWrapper(document.body).findFileUpload()!.findFileToken(1)!.getElement().textContent;
    expect(token).toContain('set.zip');
    expect(token).toContain('1,50⟦ MB⟧');
    expect(token).not.toContain('1.50 MB');
  });

  it('draws the zip structure with the translated note on a line of its own', async () => {
    await renderWizard();
    await chooseSource('upload-labeled');
    next();
    await screen.findByText(/⟦Zip file⟧/);
    act(() => createWrapper(document.body).findExpandableSection()!.findExpandButton().click());
    await screen.findByText(/⟦\(omit for "documents only"\)⟧/);
    const lines = (document.querySelector('pre')?.textContent ?? '').split('\n');
    const noteLines = lines.filter((line) => line.includes('⟦'));
    expect(noteLines).toHaveLength(1);
    // No drawing line holds a tree entry and the note: the note is not after a name.
    expect(noteLines[0]).not.toMatch(/[├└│]|\.pdf|input\/|baseline\/|\.json/);
    expect(lines.filter((line) => /[├└]/.test(line) && !line.includes('⟦')).length).toBeGreaterThan(5);
  });

  it('takes the upload Review step, the submit errors and the created message from the catalog', async () => {
    const fetchMock = vi.fn(async () => ({ ok: false, status: 403, statusText: 'Forbidden' }));
    vi.stubGlobal('fetch', fetchMock);
    await renderWizard();
    await chooseSource('upload-labeled');
    next();
    nameIt();
    chooseZip();
    next();
    await screen.findByText(/⟦You will have⟧/);
    expect(outside()).toEqual([]);

    // The name is taken.
    routeGraphql({ validateTestFileName: { exists: true, testSetId: NAME } });
    await act(async () => wizard().findPrimaryButton().click());
    await screen.findByText(/⟦A test set with the id "⟧recent-invoices⟦" already exists/);
    expect(outside()).toEqual([]);

    // The server gives no upload address.
    routeGraphql({ validateTestFileName: { exists: false }, addTestSetFromUpload: { testSetId: NAME } });
    await act(async () => wizard().findPrimaryButton().click());
    await screen.findByText(/⟦Could not create the test set: ⟧⟦The server did not return an upload URL⟧/);
    expect(outside()).toEqual([]);

    // The upload is refused.
    routeGraphql({
      validateTestFileName: { exists: false },
      addTestSetFromUpload: { testSetId: NAME, presignedUrl: JSON.stringify({ url: 'https://upload.example', fields: {} }) },
    });
    await act(async () => wizard().findPrimaryButton().click());
    await screen.findByText(/⟦Upload failed: ⟧403⟦ ⟧Forbidden/);
    expect(outside(['403'])).toEqual([]);

    // The name check itself fails.
    routeGraphql({ validateTestFileName: new Error(SERVER_REASON) });
    await act(async () => wizard().findPrimaryButton().click());
    await screen.findByText(/⟦Could not validate the name: ⟧/);
    expect(outside()).toEqual([]);

    // It works.
    fetchMock.mockImplementation(async () => ({ ok: true, status: 204, statusText: 'No Content' }));
    routeGraphql({
      validateTestFileName: { exists: false },
      addTestSetFromUpload: { testSetId: NAME, presignedUrl: JSON.stringify({ url: 'https://upload.example', fields: {} }) },
    });
    await act(async () => wizard().findPrimaryButton().click());
    await waitFor(() => expect(onCreated).toHaveBeenCalledWith(`⟦Test set "⟧${NAME}⟦" created as ⟧${NAME}⟦. The zip is being processed.⟧`));
  });

  it('takes the documents-only upload notes and its created message from the catalog', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => ({ ok: true, status: 204, statusText: 'No Content' })),
    );
    await renderWizard();
    await chooseSource('upload-documents');
    next();
    await screen.findByText(/⟦Labeling needs a configuration⟧/);
    expect(screen.getByText(/⟦These documents arrive without ground truth/)).toBeTruthy();
    expect(screen.getByText(/No baseline\/ folder is needed/)).toBeTruthy();
    expect(screen.getByText(/open Quick Start from the side navigation/)).toBeTruthy();
    expect(outside()).toEqual([]);
    nameIt();
    chooseZip();
    next();
    await screen.findByText(/⟦Generate draft labels⟧/);
    expect(outside()).toEqual([]);

    routeGraphql({
      validateTestFileName: { exists: false },
      addTestSetFromUpload: { testSetId: NAME, presignedUrl: JSON.stringify({ url: 'https://upload.example', fields: {} }) },
    });
    await act(async () => wizard().findPrimaryButton().click());
    await waitFor(() =>
      expect(onCreated).toHaveBeenCalledWith(expect.stringMatching(/⟦\. Once the zip is processed, use "Generate draft labels"/)),
    );
  });

  it('takes the pattern Configure step, its check results and errors, and its custom date from the catalog', async () => {
    await renderWizard();
    await chooseSource('existing-files');
    next();
    await screen.findByText(/⟦File pattern⟧/);
    expect(screen.getByText(/⟦Documents without an existing baseline arrive unlabeled/)).toBeTruthy();
    expect(screen.getByText(/⟦Documents without ground truth in the evaluation baseline bucket/)).toBeTruthy();
    expect(outside()).toEqual([]);

    // Check with no pattern, and Next with no pattern.
    fireEvent.click(screen.getByRole('button', { name: /⟦Check matching files⟧/ }));
    await screen.findByText(/⟦Enter a file pattern first⟧/);
    nameIt();
    next();
    await screen.findByText(/⟦Enter a file pattern to continue⟧/);
    expect(outside()).toEqual([]);

    // A check that matches nothing, one that fails, and one that finds files and an archive.
    fireEvent.change(screen.getByPlaceholderText('*.pdf'), { target: { value: 'inv-*.pdf' } });
    routeGraphql({ listBucketFiles: [] });
    fireEvent.click(screen.getByRole('button', { name: /⟦Check matching files⟧/ }));
    await screen.findByText(/⟦No files matched that pattern⟧/);
    expect(outside()).toEqual([]);
    routeGraphql({ listBucketFiles: new Error(SERVER_REASON) });
    fireEvent.click(screen.getByRole('button', { name: /⟦Check matching files⟧/ }));
    await screen.findByText(/⟦Could not check files: ⟧/);
    expect(outside()).toEqual([]);
    routeGraphql({ listBucketFiles: ['inv-1.pdf', 'inv-2.pdf', 'inv.zip'], validateTestFileName: { exists: false } });
    fireEvent.click(screen.getByRole('button', { name: /⟦Check matching files⟧/ }));
    await screen.findByText(/⟦ to add⟧/);
    expect(screen.getByText(/⟦ \.zip archive⟧/)).toBeTruthy();
    expect(outside()).toEqual([]);

    // The Test Set bucket and the custom date and time.
    const selects = createWrapper(document.body).findWizard()!.findContent()!.findAllSelects();
    act(() => selects[1].openDropdown());
    expect(outside()).toEqual([]);
    act(() => selects[1].selectOptionByValue('testset'));
    act(() => selects[2].openDropdown());
    expect(outside()).toEqual([]);
    act(() => selects[2].selectOptionByValue('custom'));
    await screen.findByText(/⟦Date and time are in UTC\.⟧/);
    expect(screen.getByPlaceholderText(/⟦YYYY\/MM\/DD⟧/)).toBeTruthy();
    expect(outside()).toEqual([]);
  });

  it('takes the pattern Review step and its created message from the catalog', async () => {
    await renderWizard();
    await chooseSource('existing-files');
    next();
    nameIt();
    fireEvent.change(screen.getByPlaceholderText('*.pdf'), { target: { value: 'inv-*.pdf' } });
    next();
    await screen.findByText(/⟦not checked⟧/);
    expect(outside()).toEqual([]);

    routeGraphql({ validateTestFileName: { exists: false }, addTestSet: { id: NAME } });
    await act(async () => wizard().findPrimaryButton().click());
    await waitFor(() => expect(onCreated).toHaveBeenCalledWith(`⟦Test set "⟧${NAME}⟦" created from ⟧0⟦ matching file⟧⟦.⟧`));
  });

  it('takes the empty set Review step, its note and its created message from the catalog', async () => {
    await renderWizard();
    await chooseSource('empty');
    next();
    nameIt();
    next();
    await screen.findByText(/⟦Next step after this⟧/);
    expect(screen.getByText(/⟦Add documents⟧/)).toBeTruthy();
    expect(outside()).toEqual([]);

    routeGraphql({ validateTestFileName: { exists: false }, createEmptyTestSet: { id: NAME } });
    await act(async () => wizard().findPrimaryButton().click());
    await waitFor(() =>
      expect(onCreated).toHaveBeenCalledWith(
        `⟦Test set "⟧${NAME}⟦" created as ⟧${NAME}⟦, with no documents yet. Open it and use Add documents.⟧`,
      ),
    );
  });

  it('takes the generation steps and its failure from the catalog', async () => {
    generateForm.error = GENERATION_REASON;
    await renderWizard();
    await chooseSource('generate');
    next();
    await screen.findByText(/⟦Generation needs a configuration⟧/);
    expect(outside()).toEqual([]);
    next();
    await screen.findByText(/⟦This starts a background job⟧/);
    expect(screen.getByText(/⟦Generation failed⟧/)).toBeTruthy();
    expect(screen.getByRole('button', { name: /⟦Generate documents⟧/ })).toBeTruthy();
    expect(outside()).toEqual([]);
  });
});
