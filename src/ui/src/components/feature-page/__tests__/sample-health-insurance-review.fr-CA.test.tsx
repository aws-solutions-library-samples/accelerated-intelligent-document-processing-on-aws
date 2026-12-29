// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The health insurance review sample's page (feature-platform/sample-health-insurance-review)
 * in French (Canada): its tabs, table, filters, claim page and Rules Discovery tab show their
 * text from the catalog; the statuses and rule results the backend sends are worded by value,
 * and one the page does not know is shown as sent; counts take the plural forms of the text's
 * own language; a language switch rewords an error and the selected filter on screen without a
 * remount (issue #2267).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';

import App from '@feature-platform/sample-health-insurance-review/feature-ui/src/App';
import { catalogText, extensionContext } from '../../../test-utils/bundledExtension';
import { textOutsideCatalog } from '../../../test-utils/markedCatalog';

// With `marks.on`, the page's formatter marks everything it words, so a test can list the text
// the page shows that its catalog did not supply.
const marks = vi.hoisted(() => ({ on: false }));
vi.mock('@feature-platform/sample-health-insurance-review/feature-ui/src/i18n.generated', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@feature-platform/sample-health-insurance-review/feature-ui/src/i18n.generated')>();
  const { markText } = await import('../../../test-utils/bundledExtension');
  return {
    ...actual,
    createText: (locale: string | undefined) => (marks.on ? markText(actual.createText(locale)) : actual.createText(locale)),
  };
});

type Values = Record<string, string | number>;
const fr = (id: string, values?: Values) => catalogText('fr-CA', `extensions.sampleHealthInsuranceReview.${id}`, values);
const english = (id: string, values?: Values) => catalogText('en', `extensions.sampleHealthInsuranceReview.${id}`, values);
const textOf = (element: Element | null | undefined) => element?.textContent?.replace(/\s+/g, ' ').trim();

const PROFILE = 'sample-health-insurance-review';

const claim = (documentId: string, overrides: Record<string, unknown> = {}) => ({
  documentId,
  status: 'CLEAN_CLAIM',
  passCount: 3,
  failCount: 0,
  notFoundCount: 0,
  totalRules: 3,
  recommendationCounts: {},
  policyTypes: ['prior_authorization'],
  summaryJsonUri: '',
  summaryMdUri: '',
  executionArn: '',
  updatedAt: '2026-12-29T03:00:00Z',
  ...overrides,
});

const CLAIMS = [
  claim('claim-a.pdf'),
  claim('claim-b.pdf', { status: 'REVIEW_REQUIRED', passCount: 2, failCount: 1 }),
  claim('claim-c.pdf', { status: 'INSUFFICIENT_DOCUMENTATION', passCount: 2, notFoundCount: 1 }),
];

const DETAIL = {
  ...CLAIMS[1],
  ruleDetails: {
    prior_authorization: {
      total_rules: 4,
      pass_count: 1,
      fail_count: 1,
      information_not_found_count: 1,
      pass_percentage: 25,
      rules: [
        { rule: 'Rule one', recommendation: 'Pass', supporting_pages: ['1'], reasoning: 'Met.' },
        { rule: 'Rule two', recommendation: 'Fail', supporting_pages: ['2'], reasoning: 'Not met.' },
        { rule: 'Rule three', recommendation: 'Information Not Found', supporting_pages: [], reasoning: 'Absent.' },
        { rule: 'Rule four', recommendation: 'Needs a second look', supporting_pages: [], reasoning: 'Unclear.' },
      ],
    },
  },
};

const S3_URL = 'https://s3.example.test/discovery-bucket';
/** What the feature API's /config names as the discovery bucket (none: the page has no bucket). */
let discoveryBucket: string | null = 'discovery-bucket';
/** What the S3 POST answers. */
let s3Answer: () => Promise<Response> | Response = () => new Response('', { status: 200 });

/** The feature API: the claims list, a claim, its summary and the configuration. */
function serve(claims: unknown[] = CLAIMS) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      const path = String(url).replace('https://api.example.test', '');
      if (String(url).startsWith(S3_URL)) return s3Answer();
      if (path === '/config') return new Response(JSON.stringify(discoveryBucket ? { discoveryBucket } : {}), { status: 200 });
      if (path.endsWith('/summary.md')) return new Response('# Summary', { status: 200 });
      if (path.startsWith('/claims/')) return new Response(JSON.stringify(DETAIL), { status: 200 });
      return new Response(JSON.stringify({ claims, total: claims.length, status: '', window: '', asOf: '2026-12-29T03:00:00Z' }), {
        status: 200,
      });
    }),
  );
}

/** A Cognito ID token whose `cognito:groups` claim holds `groups` (the page reads only that claim). */
const idToken = (groups: string[]) => {
  const part = (value: unknown) => btoa(JSON.stringify(value)).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
  return `${part({ alg: 'none' })}.${part({ 'cognito:groups': groups })}.signature`;
};

/** The host's GraphQL-shaped client: each test sets what its operations answer. */
let hostAnswer: (query: string) => unknown = () => ({ data: {} });

beforeEach(() => {
  hostAnswer = () => ({ data: {} });
  discoveryBucket = 'discovery-bucket';
  s3Answer = () => new Response('', { status: 200 });
  // The page keeps the first client it is given, so the stub answers through `hostAnswer`.
  (window as unknown as { IdpFeatureHost?: unknown }).IdpFeatureHost = {
    generateClient: () => ({ graphql: async ({ query }: { query: string }) => hostAnswer(query) }),
  };
});

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
  marks.on = false;
  delete (window as unknown as { IdpFeatureHost?: unknown }).IdpFeatureHost;
});

const context = (overrides: Parameters<typeof extensionContext>[0] = {}) =>
  extensionContext({
    featureId: PROFILE,
    installedVersion: '0.2.16',
    featureApiEndpoint: 'https://api.example.test',
    ...overrides,
  });

const triggers = () =>
  createWrapper(document.body)
    .findAllSelects()
    .map((s) => textOf(s.findTrigger().getElement()));

describe('the health insurance review sample page in French (Canada)', () => {
  it('shows its title, tab, filters, columns and claim statuses from the catalog', async () => {
    serve();
    render(<App {...context()} />);
    expect(screen.getByText(fr('page.title'))).toBeTruthy();
    expect(screen.getByText(fr('page.description', { version: '0.2.16' }))).toBeTruthy();
    expect(screen.getByRole('tab', { name: fr('tabs.claims') })).toBeTruthy();
    await waitFor(() => expect(screen.getByText(fr('status.cleanClaim'))).toBeTruthy());
    expect(screen.getByText(fr('status.reviewRequired'))).toBeTruthy();
    expect(screen.getByText(fr('status.insufficientDocumentation'))).toBeTruthy();
    expect(screen.getByText(fr('table.header'))).toBeTruthy();
    for (const column of ['table.document', 'table.status', 'table.counts', 'table.totalRules', 'table.policyTypes', 'table.updated']) {
      expect(screen.getAllByText(fr(column)).length).toBeGreaterThan(0);
    }
    expect(screen.getByText(fr('table.countsValue', { pass: 2, fail: 1, notFound: 0 }))).toBeTruthy();
    expect(screen.getByRole('button', { name: fr('table.refresh') })).toBeTruthy();
    expect(triggers()).toEqual([fr('status.all'), fr('window.allTime')]);
    // An ID token with no Admin or Author group: no Rules Discovery tab.
    expect(screen.queryByRole('tab', { name: fr('tabs.discovery') })).toBeNull();
  });

  it('shows the empty table’s sentence whole, its code inside it, with no key warning', async () => {
    const errors = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    serve([]);
    const { container } = render(<App {...context()} />);
    await waitFor(() => expect(screen.getByText(fr('table.emptyTitle'))).toBeTruthy());
    const codes = [...container.querySelectorAll('code')];
    expect(codes.map((code) => code.textContent)).toEqual([PROFILE, 'prior_auth_packet.pdf']);
    expect(textOf(codes[0].parentElement)).toBe(fr('table.emptyBody', { profile: PROFILE, fileName: 'prior_auth_packet.pdf' }));
    expect(errors).not.toHaveBeenCalled();
  });

  it('asks in French whether to delete the selected claims, their count bold inside the question', async () => {
    serve();
    render(<App {...context()} />);
    await waitFor(() => expect(screen.getByText('claim-a.pdf')).toBeTruthy());
    const table = createWrapper(document.body).findTable()!;
    act(() => table.findRowSelectionArea(1)!.click());
    act(() => table.findRowSelectionArea(2)!.click());
    // The dialog's own Delete button, rendered closed, comes after the table's in the page.
    act(() => fireEvent.click(screen.getAllByRole('button', { name: fr('table.delete') })[0]));
    const dialog = createWrapper(document.body).findModal()!;
    await waitFor(() => expect(textOf(dialog.findContent().getElement())).toContain(fr('delete.question', { count: 2 })));
    const bold = [...dialog.findContent().getElement().querySelectorAll('b')].map((b) => textOf(b));
    expect(bold).toEqual(['2 réclamations']);
  });

  it('opens a claim: its status and rule results in French, a result the page does not know as sent', async () => {
    serve();
    render(<App {...context()} />);
    await waitFor(() => expect(screen.getByText('claim-b.pdf')).toBeTruthy());
    fireEvent.click(screen.getByText('claim-b.pdf'));
    await waitFor(() => expect(screen.getByText(fr('detail.claimStatus'))).toBeTruthy());
    expect(screen.getByRole('button', { name: fr('detail.back') })).toBeTruthy();
    expect(screen.getByText(fr('status.reviewRequired'))).toBeTruthy();
    expect(screen.getByText(fr('detail.policySection', { policyType: 'prior_authorization', passCount: 1, totalRules: 4 }))).toBeTruthy();
    for (const column of ['detail.rule', 'detail.recommendation', 'detail.pages', 'detail.reasoning']) {
      expect(screen.getByText(fr(column))).toBeTruthy();
    }
    expect(screen.getByText(fr('recommendation.pass'))).toBeTruthy();
    expect(screen.getByText(fr('recommendation.fail'))).toBeTruthy();
    expect(screen.getByText(fr('recommendation.notFound'))).toBeTruthy();
    expect(screen.getByText('Needs a second look')).toBeTruthy();
    expect(screen.getByText(fr('detail.fullSummary'))).toBeTruthy();
  });

  it('writes the counts of 1,000 or more with the English thousands separator', async () => {
    serve([claim('claim-large.pdf', { passCount: 1234, failCount: 3, totalRules: 1500 })]);
    render(<App {...context({ locale: 'en' })} />);
    await waitFor(() => expect(screen.getByText(english('table.countsValue', { pass: '1,234', fail: 3, notFound: 0 }))).toBeTruthy());
    expect(screen.getByText('1,500')).toBeTruthy();
  });

  it('shows Rules Discovery to an Admin, its rule counts with the plural forms of each language at 0, 1 and 2', async () => {
    serve();
    hostAnswer = (query) =>
      query.includes('listDiscoveryJobs')
        ? {
            data: {
              listDiscoveryJobs: { DiscoveryJobs: [{ jobId: 'j1', documentKey: 'policy.pdf', status: 'COMPLETED', jobType: 'rules' }] },
            },
          }
        : {
            data: {
              getConfigVersion: {
                success: true,
                Custom: {
                  policy_classes: [
                    { 'x-aws-idp-policy-type': 'no_rules', rule_properties: {} },
                    { 'x-aws-idp-policy-type': 'one_rule', rule_properties: { first: { description: 'The first rule.' } } },
                    { 'x-aws-idp-policy-type': 'two_rules', rule_properties: { first: {}, second: {} } },
                  ],
                },
              },
            },
          };
    const admin = context({ getAuthToken: async () => idToken(['Admin']) });
    const { rerender } = render(<App {...admin} />);
    const tab = await screen.findByRole('tab', { name: fr('tabs.discovery') });
    act(() => fireEvent.click(tab));
    await waitFor(() => expect(screen.getByText(fr('discovery.policyRules', { policyType: 'two_rules', count: 2 }))).toBeTruthy());
    expect(screen.getByText(fr('discovery.title'))).toBeTruthy();
    expect(screen.getByText(fr('discovery.intro', { configVersion: PROFILE }))).toBeTruthy();
    expect(screen.getByText(fr('discovery.jobsTitle'))).toBeTruthy();
    expect(screen.getByText(fr('discovery.rulesTitle'))).toBeTruthy();
    // French takes the singular at 0 and 1.
    expect(screen.getByText('no_rules (0 règle)')).toBeTruthy();
    expect(screen.getByText('one_rule (1 règle)')).toBeTruthy();
    expect(screen.getByText('two_rules (2 règles)')).toBeTruthy();
    rerender(<App {...admin} locale="en" />);
    expect(screen.getByText('no_rules (0 rules)')).toBeTruthy();
    expect(screen.getByText('one_rule (1 rule)')).toBeTruthy();
    expect(screen.getByText('two_rules (2 rules)')).toBeTruthy();
  });

  it('words an error the Rules Discovery tab threw where it shows it, and rewords it on a switch', async () => {
    serve();
    hostAnswer = (query) =>
      query.includes('listDiscoveryJobs')
        ? { data: { listDiscoveryJobs: { DiscoveryJobs: [] } } }
        : { data: { getConfigVersion: { success: false } } };
    const admin = context({ getAuthToken: async () => idToken(['Author']) });
    const { rerender } = render(<App {...admin} />);
    // The tab appears once the ID token is read.
    const tab = await screen.findByRole('tab', { name: fr('tabs.discovery') });
    act(() => fireEvent.click(tab));
    await waitFor(() => expect(screen.getByText(fr('errors.couldNotRead', { versionName: PROFILE }))).toBeTruthy());
    rerender(<App {...admin} locale="en" />);
    expect(screen.getByText(english('errors.couldNotRead', { versionName: PROFILE }))).toBeTruthy();
    expect(screen.queryByText(fr('errors.couldNotRead', { versionName: PROFILE }))).toBeNull();
  });

  it('rewords an error and the chosen period on screen when the language switches, without a remount', async () => {
    // Only the language changes, as when the host re-renders the page on a switch.
    const noEndpoint = context({ featureApiEndpoint: null });
    const { rerender } = render(<App {...noEndpoint} />);
    await waitFor(() => expect(screen.getByText(fr('errors.noEndpoint'))).toBeTruthy());
    const period = createWrapper(document.body).findAllSelects()[1];
    act(() => period.openDropdown());
    act(() => period.selectOptionByValue('24h'));
    expect(triggers()).toEqual([fr('status.all'), fr('window.last24Hours')]);
    // The new period loads the claims again, and the error comes back.
    await waitFor(() => expect(screen.getByText(fr('errors.noEndpoint'))).toBeTruthy());
    rerender(<App {...noEndpoint} locale="en" />);
    expect(screen.getByText(english('errors.noEndpoint'))).toBeTruthy();
    expect(screen.queryByText(fr('errors.noEndpoint'))).toBeNull();
    expect(triggers()).toEqual([english('status.all'), english('window.last24Hours')]);
    expect(screen.getByText(english('page.title'))).toBeTruthy();
  });
});

const deferred = <T,>() => {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
};

const PDF = () => new File(['%PDF-1.4'], 'policy-manual.pdf', { type: 'application/pdf' });
const PRESIGNED = JSON.stringify({ url: S3_URL, fields: { key: 'policy-manual.pdf' } });
const UPLOAD_OK = { data: { uploadDiscoveryDocument: { presignedUrl: PRESIGNED, objectKey: 'k', usePostMethod: 'true' } } };
const NO_JOBS = { data: { listDiscoveryJobs: { DiscoveryJobs: [] } } };
const CONFIG = (policyClasses: unknown[]) => ({ data: { getConfigVersion: { success: true, Custom: { policy_classes: policyClasses } } } });

/** The host's answers on the Rules Discovery tab; each test sets the ones it changes. */
function discoveryHost(answers: { upload?: () => unknown; jobs?: () => unknown; policyClasses?: unknown[] } = {}) {
  hostAnswer = (query) => {
    if (query.includes('uploadDiscoveryDocument')) return (answers.upload ?? (() => UPLOAD_OK))();
    if (query.includes('listDiscoveryJobs')) return (answers.jobs ?? (() => NO_JOBS))();
    return CONFIG(answers.policyClasses ?? [{ 'x-aws-idp-policy-type': 'one_rule', rule_properties: { first: {} } }]);
  };
}

const admin = () => context({ getAuthToken: async () => idToken(['Admin']) });

/** Opens the Rules Discovery tab of a page whose user is an Admin. */
async function openDiscovery() {
  const tab = await screen.findByRole('tab', { name: fr('tabs.discovery') });
  act(() => fireEvent.click(tab));
  await waitFor(() => expect(screen.getByText(fr('discovery.title'))).toBeTruthy());
}

/** Chooses `file` in the upload control. */
function chooseFile(file = PDF()) {
  const input = createWrapper(document.body).findFileUpload()!.findNativeInput().getElement();
  act(() => fireEvent.change(input, { target: { files: [file] } }));
}

const startButton = () => screen.getByRole('button', { name: fr('discovery.start') });
const start = () => act(() => fireEvent.click(startButton()));
const modalText = () => textOf(createWrapper(document.body).findModal()!.getElement());

describe('the health insurance review sample page: dialogs, upload phases, notices and plurals', () => {
  it('words the claims table’s preferences dialog from the catalog, and rewords it on a switch', async () => {
    serve();
    const page = context();
    const { rerender } = render(<App {...page} />);
    await waitFor(() => expect(screen.getByText('claim-a.pdf')).toBeTruthy());
    act(() => createWrapper(document.body).findCollectionPreferences()!.findTriggerButton().click());
    const dialog = () => createWrapper(document.body).findCollectionPreferences()!.findModal()!;
    const check = (words: (id: string, values?: Values) => string, other: (id: string, values?: Values) => string) => {
      const text = textOf(dialog().getElement())!;
      for (const id of [
        'prefs.title',
        'prefs.pageSize',
        'prefs.wrapLines',
        'prefs.wrapLinesDescription',
        'prefs.visibleColumns',
        'prefs.claimProperties',
        'prefs.confirm',
        'cancel',
      ]) {
        expect(text).toContain(words(id));
      }
      for (const column of ['table.document', 'table.status', 'table.counts', 'table.totalRules', 'table.policyTypes', 'table.updated']) {
        expect(text).toContain(words(column));
      }
      expect(textOf(dialog().findConfirmButton()!.getElement())).toBe(words('prefs.confirm'));
      expect(textOf(dialog().findCancelButton()!.getElement())).toBe(words('cancel'));
      // The words of the other language are gone.
      expect(text).not.toContain(other('prefs.wrapLinesDescription'));
      expect(text).not.toContain(other('prefs.visibleColumns'));
    };
    check(fr, english);
    rerender(<App {...page} locale="en" />);
    check(english, fr);
  });

  it('words the page size options with each language’s plural rules at 10, 25 and 50', async () => {
    serve();
    const page = context();
    const { rerender } = render(<App {...page} />);
    await waitFor(() => expect(screen.getByText('claim-a.pdf')).toBeTruthy());
    act(() => createWrapper(document.body).findCollectionPreferences()!.findTriggerButton().click());
    const options = () =>
      createWrapper(document.body)
        .findCollectionPreferences()!
        .findModal()!
        .findPageSizePreference()!
        .findOptions()
        .map((option) => textOf(option.getElement()));
    expect(options()).toEqual([10, 25, 50].map((count) => fr('prefs.pageSizeOption', { count })));
    rerender(<App {...page} locale="en" />);
    expect(options()).toEqual([10, 25, 50].map((count) => english('prefs.pageSizeOption', { count })));
  });

  it('shows no text of its own outside its catalog in the preferences dialog', async () => {
    marks.on = true;
    serve();
    const { container } = render(<App {...context()} />);
    await waitFor(() => expect(screen.getByText('claim-a.pdf')).toBeTruthy());
    act(() => createWrapper(document.body).findCollectionPreferences()!.findTriggerButton().click());
    const dialog = createWrapper(document.body).findCollectionPreferences()!.findModal()!.getElement();
    expect(textOutsideCatalog(dialog, { attributes: ['aria-label'] })).toEqual([]);
    expect(textOutsideCatalog(container, { allowed: [...CLAIMS.map((c) => c.documentId), 'prior_authorization'] })).toEqual([]);
  });

  it('words the upload section of the Rules Discovery tab, and rewords it on a switch', async () => {
    serve();
    discoveryHost();
    const page = admin();
    const { rerender } = render(<App {...page} />);
    await openDiscovery();
    const upload = () => createWrapper(document.body).findFileUpload()!;
    const check = (words: (id: string, values?: Values) => string) => {
      expect(textOf(upload().findUploadButton().getElement())).toBe(words('discovery.uploadButton'));
      expect(textOf(upload().findConstraint()!.getElement())).toBe(words('discovery.uploadConstraint'));
      expect(textOf(screen.getByText(words('discovery.title')))).toBe(words('discovery.title'));
      expect(screen.getByRole('button', { name: words('discovery.start') })).toBeTruthy();
    };
    // The dropzone replaces the upload button while a file is dragged over the page.
    const dropzone = async (words: (id: string, values?: Values) => string) => {
      const files = { dataTransfer: { types: ['Files'] } };
      act(() => fireEvent.dragOver(document, files));
      expect(textOf(upload().getElement())).toContain(words('discovery.dropzone'));
      act(() => fireEvent.dragLeave(document, files));
      await waitFor(() => expect(upload().findUploadButton()).toBeTruthy());
    };
    check(fr);
    await dropzone(fr);
    chooseFile();
    // The remove button of the chosen file, labelled by position.
    const remove = () => upload().findFileToken(1)!.findRemoveButton().getElement().getAttribute('aria-label');
    expect(remove()).toBe(fr('discovery.removeFile', { position: 1 }));
    rerender(<App {...page} locale="en" />);
    check(english);
    await dropzone(english);
    expect(remove()).toBe(english('discovery.removeFile', { position: 1 }));
  });

  it('shows the three phases of an upload one after the other, and rewords the one on screen on a switch', async () => {
    serve();
    const requesting = deferred<unknown>();
    const posting = deferred<Response>();
    const refreshing = deferred<unknown>();
    let listed = 0;
    discoveryHost({
      upload: () => requesting.promise,
      jobs: () => (++listed > 1 ? refreshing.promise : NO_JOBS),
    });
    s3Answer = () => posting.promise;
    const page = admin();
    const { rerender } = render(<App {...page} />);
    await openDiscovery();
    chooseFile();
    start();
    await waitFor(() => expect(screen.getByText(fr('discovery.phaseRequesting'))).toBeTruthy());
    await act(async () => requesting.resolve(UPLOAD_OK));
    await waitFor(() => expect(screen.getByText(fr('discovery.phaseUploading'))).toBeTruthy());
    expect(screen.queryByText(fr('discovery.phaseRequesting'))).toBeNull();
    // A switch with the phase on screen rewords it, with no remount.
    rerender(<App {...page} locale="en" />);
    expect(screen.getByText(english('discovery.phaseUploading'))).toBeTruthy();
    expect(screen.queryByText(fr('discovery.phaseUploading'))).toBeNull();
    rerender(<App {...page} />);
    await act(async () => posting.resolve(new Response('', { status: 200 })));
    await waitFor(() => expect(screen.getByText(fr('discovery.phaseStarted'))).toBeTruthy());
    expect(screen.queryByText(fr('discovery.phaseUploading'))).toBeNull();
    rerender(<App {...page} locale="en" />);
    expect(screen.getByText(english('discovery.phaseStarted'))).toBeTruthy();
    await act(async () => refreshing.resolve(NO_JOBS));
    await waitFor(() => expect(screen.queryByText(english('discovery.phaseStarted'))).toBeNull());
  });

  it('shows no text of its own outside its catalog on the Rules Discovery tab, with a phase on screen', async () => {
    marks.on = true;
    serve();
    discoveryHost({ upload: () => new Promise(() => undefined) });
    const { container } = render(<App {...admin()} />);
    // The Rules Discovery tab is the second; its label is marked.
    await waitFor(() => expect(screen.getAllByRole('tab')).toHaveLength(2));
    act(() => fireEvent.click(screen.getAllByRole('tab')[1]));
    await waitFor(() => expect(createWrapper(document.body).findFileUpload()).toBeTruthy());
    chooseFile();
    act(() => fireEvent.click(screen.getAllByRole('button').find((b) => b.textContent?.includes(fr('discovery.start')))!));
    await waitFor(() => expect(container.textContent).toContain(fr('discovery.phaseRequesting')));
    expect(
      textOutsideCatalog(container, {
        // The file name the user chose, and the policy class and rule name the fake host sends.
        allowed: ['policy-manual.pdf', 'one_rule', 'first'],
        attributes: ['aria-label'],
      }),
    ).toEqual([]);
  });

  it('words the error of an upload with no discovery bucket, and rewords it on a switch', async () => {
    discoveryBucket = null;
    serve();
    discoveryHost();
    const page = admin();
    const { rerender } = render(<App {...page} />);
    await openDiscovery();
    chooseFile();
    start();
    await waitFor(() => expect(screen.getByText(fr('discovery.noBucket'))).toBeTruthy());
    rerender(<App {...page} locale="en" />);
    expect(screen.getByText(english('discovery.noBucket'))).toBeTruthy();
    expect(screen.queryByText(fr('discovery.noBucket'))).toBeNull();
  });

  it('words the error when the host refuses the upload for the user’s role, and rewords it on a switch', async () => {
    serve();
    discoveryHost({ upload: () => Promise.reject({ errors: [{ message: 'Unauthorized' }] }) });
    const page = admin();
    const { rerender } = render(<App {...page} />);
    await openDiscovery();
    chooseFile();
    start();
    await waitFor(() => expect(screen.getByText(fr('discovery.roleRequired'))).toBeTruthy());
    rerender(<App {...page} locale="en" />);
    expect(screen.getByText(english('discovery.roleRequired'))).toBeTruthy();
    expect(screen.queryByText(fr('discovery.roleRequired'))).toBeNull();
  });

  it('words the error when the host asks for an upload method the page cannot do, and rewords it on a switch', async () => {
    serve();
    discoveryHost({
      upload: () => ({ data: { uploadDiscoveryDocument: { presignedUrl: PRESIGNED, objectKey: 'k', usePostMethod: 'false' } } }),
    });
    const page = admin();
    const { rerender } = render(<App {...page} />);
    await openDiscovery();
    chooseFile();
    start();
    await waitFor(() => expect(screen.getByText(fr('errors.unsupportedUpload'))).toBeTruthy());
    rerender(<App {...page} locale="en" />);
    expect(screen.getByText(english('errors.unsupportedUpload'))).toBeTruthy();
    expect(screen.queryByText(fr('errors.unsupportedUpload'))).toBeNull();
  });

  it('words the error when S3 refuses the upload, its status inside it, and rewords it on a switch', async () => {
    serve();
    discoveryHost();
    s3Answer = () => new Response('', { status: 403 });
    const page = admin();
    const { rerender } = render(<App {...page} />);
    await openDiscovery();
    chooseFile();
    start();
    await waitFor(() => expect(screen.getByText(fr('errors.s3UploadFailed', { status: 403 }))).toBeTruthy());
    rerender(<App {...page} locale="en" />);
    expect(screen.getByText(english('errors.s3UploadFailed', { status: 403 }))).toBeTruthy();
    expect(screen.queryByText(fr('errors.s3UploadFailed', { status: 403 }))).toBeNull();
  });

  it('words the empty rules section with its field name in code, and rewords it on a switch', async () => {
    serve();
    discoveryHost({ policyClasses: [] });
    const page = admin();
    const { container, rerender } = render(<App {...page} />);
    await openDiscovery();
    const empty = () => [...container.querySelectorAll('code')].find((code) => code.textContent === 'policy_classes')?.parentElement;
    await waitFor(() => expect(empty()).toBeTruthy());
    expect(textOf(empty())).toBe(fr('discovery.rulesEmpty', { field: 'policy_classes' }));
    rerender(<App {...page} locale="en" />);
    expect(textOf(empty())).toBe(english('discovery.rulesEmpty', { field: 'policy_classes' }));
  });

  it('shows the read-only notice from the catalog, and rewords it on a switch', async () => {
    serve();
    const page = context({ uiAccessAllowed: false });
    const { rerender } = render(<App {...page} />);
    expect(screen.getByText(fr('page.readOnlyHeader'))).toBeTruthy();
    expect(screen.getByText(fr('page.readOnlyBody'))).toBeTruthy();
    rerender(<App {...page} locale="en" />);
    expect(screen.getByText(english('page.readOnlyHeader'))).toBeTruthy();
    expect(screen.getByText(english('page.readOnlyBody'))).toBeTruthy();
    expect(screen.queryByText(fr('page.readOnlyHeader'))).toBeNull();
  });

  it('shows no text of its own outside its catalog in the read-only notice', async () => {
    marks.on = true;
    serve();
    const { container } = render(<App {...context({ uiAccessAllowed: false })} />);
    await waitFor(() => expect(container.textContent).toContain('⟦'));
    expect(textOutsideCatalog(container, { allowed: CLAIMS.map((c) => c.documentId).concat('prior_authorization') })).toEqual([]);
  });

  it.each([1, 2])('words the delete question for %i selected claim(s) in each language', async (count) => {
    serve();
    const page = context();
    const { rerender } = render(<App {...page} />);
    await waitFor(() => expect(screen.getByText('claim-a.pdf')).toBeTruthy());
    const table = createWrapper(document.body).findTable()!;
    for (let row = 1; row <= count; row++) act(() => table.findRowSelectionArea(row)!.click());
    act(() => fireEvent.click(screen.getAllByRole('button', { name: fr('table.delete') })[0]));
    await waitFor(() => expect(modalText()).toContain(fr('delete.question', { count })));
    rerender(<App {...page} locale="en" />);
    expect(modalText()).toContain(english('delete.question', { count }));
    expect(modalText()).not.toContain(fr('delete.question', { count }));
  });

  it('words the count of matches of the filter at 0, 1 and 2 in each language', async () => {
    serve([claim('x-1.pdf'), claim('x-2.pdf'), claim('y-1.pdf')]);
    const page = context();
    const { rerender } = render(<App {...page} />);
    await waitFor(() => expect(screen.getByText('x-1.pdf')).toBeTruthy());
    const matches = () => textOf(createWrapper(document.body).findTextFilter()!.findResultsCount()!.getElement());
    for (const [filter, count] of [
      ['zzz', 0],
      ['y-', 1],
      ['x-', 2],
    ] as const) {
      act(() => createWrapper(document.body).findTextFilter()!.findInput().setInputValue(filter));
      await waitFor(() => expect(matches()).toBe(fr('table.matches', { count })));
      rerender(<App {...page} locale="en" />);
      expect(matches()).toBe(english('table.matches', { count }));
      rerender(<App {...page} />);
    }
  });

  it('words the select-all checkbox’s label at 0, 1 and 2 selected claims in each language', async () => {
    serve();
    const page = context();
    const { rerender } = render(<App {...page} />);
    await waitFor(() => expect(screen.getByText('claim-a.pdf')).toBeTruthy());
    const table = createWrapper(document.body).findTable()!;
    const label = () => table.findSelectAllTrigger()!.find('input')!.getElement().getAttribute('aria-label');
    for (const count of [0, 1, 2]) {
      if (count > 0) act(() => table.findRowSelectionArea(count)!.click());
      expect(label()).toBe(fr('table.selectedClaims', { count }));
      rerender(<App {...page} locale="en" />);
      expect(label()).toBe(english('table.selectedClaims', { count }));
      rerender(<App {...page} />);
    }
  });
});
