// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The PII Anonymization extension's page (feature-platform/pii-anonymizer) in French (Canada):
 * its warning, tabs, Config Pairing form and Redaction Report show their text from the catalog,
 * the mode names as the glossary keeps them, and the bold parts inside their sentences with no
 * key warning; the report's counts take the plural forms of the text's own language, and the
 * English thousands separator from 1,000; a language switch rewords the chosen options and an
 * error on screen without a remount (issue #2267).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import createWrapper from '@cloudscape-design/components/test-utils/dom';

import App from '@feature-platform/pii-anonymizer/feature-ui/src/App';
import { catalogText, extensionContext } from '../../../test-utils/bundledExtension';
import { textOutsideCatalog } from '../../../test-utils/markedCatalog';

// With `marks.on`, the page's formatter marks everything it words, so a test can list the text
// the page shows that its catalog did not supply.
const marks = vi.hoisted(() => ({ on: false }));
vi.mock('@feature-platform/pii-anonymizer/feature-ui/src/i18n.generated', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@feature-platform/pii-anonymizer/feature-ui/src/i18n.generated')>();
  const { markText } = await import('../../../test-utils/bundledExtension');
  return {
    ...actual,
    createText: (locale: string | undefined) => (marks.on ? markText(actual.createText(locale)) : actual.createText(locale)),
  };
});

type Values = Record<string, string | number>;
const fr = (id: string, values?: Values) => catalogText('fr-CA', `extensions.piiAnonymizer.${id}`, values);
const english = (id: string, values?: Values) => catalogText('en', `extensions.piiAnonymizer.${id}`, values);
const textOf = (element: Element | null | undefined) => element?.textContent?.replace(/\s+/g, ' ').trim();

const row = (documentId: string, overrides: Record<string, unknown> = {}) => ({
  documentId,
  createdAt: '2026-12-29T03:00:00Z',
  mode: 'redactcopy_and_stop',
  piiCount: 3,
  mappingStored: true,
  attributesCarried: 'inline',
  companionConfigVersion: 'my-base__pii_target',
  ...overrides,
});

const ROWS = [
  row('claim-a.pdf'),
  row('claim-b.pdf', { mode: 'redactcopy_and_continue', piiCount: 5, mappingStored: false, attributesCarried: 'dropped' }),
  row('other.pdf', { piiCount: 4 }),
];

/** What the feature API's /config reports: each test sets the ARNs a save needs. */
let featureConfig: { hookFunctionArn: string | null; tokenizerFunctionArn: string | null } = {
  hookFunctionArn: null,
  tokenizerFunctionArn: null,
};

/** The feature API: its configuration, the report and one document's mapping. */
function serve(rows: unknown[] = ROWS, totalPiiRedacted = 12) {
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string) => {
      const path = String(url).replace('https://api.example.test', '');
      if (path === '/config') {
        return new Response(JSON.stringify({ feature: 'pii-anonymizer', region: 'us-east-1', ...featureConfig }), { status: 200 });
      }
      if (path.endsWith('/mapping')) {
        const mapping = { 'Original value': 'Replacement value' };
        return new Response(JSON.stringify({ documentId: 'claim-a.pdf', mapping }), { status: 200 });
      }
      return new Response(JSON.stringify({ rows, total: rows.length, totalPiiRedacted, window: '2h', asOf: '2026-12-29T03:00:00Z' }), {
        status: 200,
      });
    }),
  );
}

const VERSIONS = {
  data: { getConfigVersions: { success: true, versions: [{ versionName: 'my-base', isActive: true }, { versionName: 'other' }] } },
};

/** What the host's GraphQL-shaped client answers: each test sets it. */
let hostAnswer: (query: string, variables?: Record<string, unknown>) => unknown = () => VERSIONS;

beforeEach(() => {
  hostAnswer = () => VERSIONS;
  featureConfig = { hookFunctionArn: null, tokenizerFunctionArn: null };
  // The page keeps the first client it is given, so the stub answers through `hostAnswer`.
  (window as unknown as { IdpFeatureHost?: unknown }).IdpFeatureHost = {
    generateClient: () => ({
      graphql: async ({ query, variables }: { query: string; variables?: Record<string, unknown> }) => hostAnswer(query, variables),
    }),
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
    featureId: 'pii-anonymizer',
    installedVersion: '0.3.14',
    featureApiEndpoint: 'https://api.example.test',
    ...overrides,
  });

const triggers = () =>
  createWrapper(document.body)
    .findAllSelects()
    .map((s) => textOf(s.findTrigger().getElement()));

describe('the PII Anonymization extension page in French (Canada)', () => {
  it('shows its title, warning, tabs and form from the catalog, the bold text inside its sentence, with no key warning', async () => {
    const errors = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    serve();
    const { container } = render(<App {...context()} />);
    await waitFor(() => expect(screen.getByText(fr('pairing.baseLabel'))).toBeTruthy());
    expect(screen.getByText(fr('app.name'))).toBeTruthy();
    expect(screen.getByText(fr('app.description', { version: '0.3.14' }))).toBeTruthy();
    expect(screen.getByText(fr('app.experimentalHeader'))).toBeTruthy();
    const bold = container.querySelector('b');
    expect(textOf(bold?.parentElement)).toBe(fr('app.experimentalBody'));
    expect(screen.getByRole('tab', { name: fr('app.tabPairing') })).toBeTruthy();
    expect(screen.getByRole('tab', { name: fr('app.tabReport') })).toBeTruthy();
    for (const label of [
      'pairing.description',
      'pairing.baseDescription',
      'pairing.modeLabel',
      'pairing.detectionModelLabel',
      'pairing.redactionLabel',
      'pairing.storeMappingLabel',
      'pairing.storeMappingCheckbox',
    ]) {
      expect(screen.getByText(fr(label))).toBeTruthy();
    }
    expect(screen.getByRole('button', { name: fr('pairing.saveConfigPair') })).toBeTruthy();
    // The mode names stay English: the glossary and the extension's guide name them so.
    expect(fr('mode.stopLabel')).toBe(english('mode.stopLabel'));
    expect(triggers()).toEqual([fr('pairing.basePlaceholder'), fr('mode.stopLabel'), fr('model.haiku'), fr('redaction.synthetic')]);
    expect(errors).not.toHaveBeenCalled();
  });

  it('rewords the chosen profile and options when the language switches, without a remount', async () => {
    serve();
    // Only the language changes, as when the host re-renders the page on a switch.
    const page = context();
    const { container, rerender } = render(<App {...page} />);
    await waitFor(() => expect(screen.getByText(fr('pairing.baseLabel'))).toBeTruthy());
    const [base, , , redaction] = createWrapper(document.body).findAllSelects();
    act(() => base.openDropdown());
    act(() => base.selectOptionByValue('my-base'));
    act(() => redaction.openDropdown());
    act(() => redaction.selectOptionByValue('blackout'));
    const active = { name: 'my-base' };
    expect(triggers()).toEqual([fr('pairing.baseActive', active), fr('mode.stopLabel'), fr('model.haiku'), fr('redaction.blackout')]);
    const names = { initiating: 'my-base__pii_stop', companion: 'my-base__pii_target' };
    const willCreate = () => [...container.querySelectorAll('b')].find((b) => b.textContent === names.initiating)?.parentElement;
    expect(textOf(willCreate())).toBe(fr('pairing.willCreatePair', names));
    rerender(<App {...page} locale="en" />);
    expect(triggers()).toEqual([
      english('pairing.baseActive', active),
      english('mode.stopLabel'),
      english('model.haiku'),
      english('redaction.blackout'),
    ]);
    expect(textOf(willCreate())).toBe(english('pairing.willCreatePair', names));
  });

  it('words an error from the host where it shows it, and rewords it on a switch', async () => {
    serve();
    hostAnswer = () => ({ data: { getConfigVersions: { success: false } } });
    const page = context();
    const { rerender } = render(<App {...page} />);
    await waitFor(() => expect(screen.getByText(fr('host.listFailed'))).toBeTruthy());
    expect(screen.getByText(fr('pairing.errorHeader'))).toBeTruthy();
    rerender(<App {...page} locale="en" />);
    expect(screen.getByText(english('host.listFailed'))).toBeTruthy();
    expect(screen.getByText(english('pairing.errorHeader'))).toBeTruthy();
    expect(screen.queryByText(fr('host.listFailed'))).toBeNull();
  });

  it('shows the Redaction Report in French, its match count with the plural forms of each language at 0, 1 and 2', async () => {
    serve();
    const page = context();
    const { rerender } = render(<App {...page} />);
    act(() => fireEvent.click(screen.getByRole('tab', { name: fr('app.tabReport') })));
    await waitFor(() => expect(screen.getByText('claim-a.pdf')).toBeTruthy());
    // The tab and the report's heading share their words; the heading carries the row count too.
    expect(screen.getByRole('heading', { name: (name) => name.startsWith(fr('report.title')) })).toBeTruthy();
    expect(screen.getByText(fr('report.description', { count: 12 }))).toBeTruthy();
    for (const column of [
      'column.document',
      'column.mapping',
      'column.piiCount',
      'column.mode',
      'column.attributes',
      'column.when',
      'column.processedAs',
    ]) {
      expect(screen.getAllByText(fr(column)).length).toBeGreaterThan(0);
    }
    expect(screen.getAllByRole('button', { name: fr('cell.viewMapping') })).toHaveLength(2);
    expect(screen.getByText(fr('cell.notStored'))).toBeTruthy();
    expect(screen.getAllByText(fr('cell.carried'))).toHaveLength(2);
    expect(screen.getByText(fr('cell.dropped'))).toBeTruthy();
    expect(triggers()).toEqual([fr('window.twoHours')]);
    const filter = createWrapper(document.body).findTextFilter()!;
    const matches = (typed: string) => {
      act(() => filter.findInput().setInputValue(typed));
      return textOf(filter.findResultsCount().getElement());
    };
    // French takes the singular at 0 and 1.
    expect(matches('claim')).toBe('2 correspondances');
    expect(matches('claim-a')).toBe('1 correspondance');
    expect(matches('none')).toBe('0 correspondance');
    rerender(<App {...page} locale="en" />);
    expect(textOf(filter.findResultsCount().getElement())).toBe('0 matches');
    expect(matches('claim-a')).toBe('1 match');
    expect(matches('claim')).toBe('2 matches');
  });

  it('writes the counts of 1,000 or more with the English thousands separator', async () => {
    serve([row('claim-large.pdf', { piiCount: 1200 })], 1204);
    render(<App {...context({ locale: 'en' })} />);
    act(() => fireEvent.click(screen.getByRole('tab', { name: english('app.tabReport') })));
    await waitFor(() => expect(screen.getByText('1,200')).toBeTruthy());
    expect(screen.getByText(english('report.description', { count: '1,204' }))).toBeTruthy();
  });

  it('opens a document’s mapping with its dialog worded in French', async () => {
    serve();
    render(<App {...context()} />);
    act(() => fireEvent.click(screen.getByRole('tab', { name: fr('app.tabReport') })));
    const [view] = await screen.findAllByRole('button', { name: fr('cell.viewMapping') });
    act(() => fireEvent.click(view));
    await waitFor(() => expect(screen.getByText('Replacement value')).toBeTruthy());
    expect(screen.getByText(fr('mapping.title'))).toBeTruthy();
    expect(screen.getByText(fr('mapping.warning'))).toBeTruthy();
    expect(screen.getByText(fr('mapping.columnOriginal'))).toBeTruthy();
    expect(screen.getByText(fr('mapping.columnSynthetic'))).toBeTruthy();
    expect(screen.getByRole('button', { name: fr('mapping.close') })).toBeTruthy();
  });
});

const HOOK_ARN = 'arn:aws:lambda:us-east-1:111122223333:function:pii-hook';
const TOKENIZER_ARN = 'arn:aws:lambda:us-east-1:111122223333:function:pii-tokenizer';
const SERVER_WARNING = 'Server warning about the saved profile';
// The example the custom patterns help text shows: code, the same in every language.
const PATTERNS_EXAMPLE = '[{"name": "member_id", "pattern": "MB-\\d{6}", "entityType": "MEMBER_ID"}]';

/** The host's answers for the Config Pairing form; `calls` lists each operation it received. */
function host(
  options: {
    versions?: Array<Record<string, unknown>>;
    custom?: Record<string, unknown>;
    warnings?: string[];
  } = {},
) {
  const calls: Array<{ query: string; variables?: Record<string, unknown> }> = [];
  const versions = options.versions ?? [{ versionName: 'my-base', isActive: true }, { versionName: 'other' }];
  const custom = options.custom ?? { ocr: { backend: 'textract' } };
  hostAnswer = (query, variables) => {
    calls.push({ query, variables });
    if (query.includes('GetConfigVersions')) return { data: { getConfigVersions: { success: true, versions } } };
    if (query.includes('GetConfigVersion(')) return { data: { getConfigVersion: { success: true, Custom: custom, Default: {} } } };
    if (query.includes('UpdateConfiguration'))
      return { data: { updateConfiguration: { success: true, warnings: options.warnings ?? [] } } };
    return { data: { setActiveVersion: { success: true } } };
  };
  return calls;
}

const ui = () => createWrapper(document.body);
const selects = () => ui().findAllSelects();
const alertWithHeader = (header: string) =>
  ui()
    .findAllAlerts()
    .find((a) => textOf(a.findHeader()?.getElement()) === header);
const chooseIn = (select: ReturnType<typeof selects>[number], value: string) => {
  act(() => select.openDropdown());
  act(() => select.selectOptionByValue(value));
};
const chooseBase = () => chooseIn(selects()[0], 'my-base');
const chooseTokenize = () => chooseIn(selects()[1], 'tokenize_and_restore');
/** Selects or clears a detection method (the Multiselect toggles an option). */
const toggleMethod = (value: string) => {
  const methods = ui().findMultiselect()!;
  if (!methods.findDropdown().findOpenDropdown()) act(() => methods.openDropdown());
  act(() => methods.selectOptionByValue(value));
};
const tokenLabels = () =>
  ui()
    .findMultiselect()!
    .findTokens()
    .map((t) => textOf(t.findLabel().getElement()));
const loaded = () => waitFor(() => expect(screen.getByText(fr('pairing.baseLabel'))).toBeTruthy());
const save = (label: string) => act(() => fireEvent.click(screen.getByRole('button', { name: label })));
/** The browser's own error text for a pattern it cannot compile. */
const browserReason = (pattern: string) => {
  try {
    new RegExp(pattern);
  } catch (e) {
    return (e as Error).message;
  }
  throw new Error('the pattern compiles');
};
const setPatterns = (value: string) => act(() => ui().findTextarea()!.setTextareaValue(value));

describe('the PII Anonymization hook-only warning', () => {
  it('shows the warning of each mode with its header and link, and rewords it on a switch', async () => {
    serve();
    host({ versions: [{ versionName: 'my-base', isActive: true, requireLambdaHook: true }] });
    const page = context();
    const { rerender } = render(<App {...page} />);
    await loaded();
    expect(alertWithHeader(fr('pairing.hookOnlyHeader'))).toBeUndefined();
    chooseBase();
    const content = (language: typeof fr) => alertWithHeader(language('pairing.hookOnlyHeader'))?.findContent();
    // Redact copy and stop is the mode left as it is.
    expect(textOf(content(fr)?.getElement())).toContain(fr('hookOnly.redact'));
    expect(textOf(content(fr)?.findLink()?.getElement())).toContain(fr('pairing.hookOnlyLink'));
    expect(content(fr)?.findLink()?.getElement().getAttribute('href')).toContain('lambda-hook-inference');
    // Tokenize and restore warns only once the LLM method is selected.
    chooseTokenize();
    expect(content(fr)).toBeUndefined();
    toggleMethod('llm');
    expect(textOf(content(fr)?.getElement())).toContain(fr('hookOnly.tokenize'));
    expect(textOf(content(fr)?.getElement())).not.toContain(fr('hookOnly.redact'));
    rerender(<App {...page} locale="en" />);
    expect(textOf(content(english)?.getElement())).toContain(english('hookOnly.tokenize'));
    expect(textOf(content(english)?.findLink()?.getElement())).toContain(english('pairing.hookOnlyLink'));
    expect(content(fr)).toBeUndefined();
  });

  it('shows nothing outside the catalog in the warning', async () => {
    marks.on = true;
    serve();
    host({ versions: [{ versionName: 'my-base', requireLambdaHook: true }] });
    const { container } = render(<App {...context()} />);
    await waitFor(() => expect(container.textContent).toContain('⟦'));
    await waitFor(() => expect(ui().findAllSelects().length).toBeGreaterThan(0));
    chooseBase();
    expect(container.textContent).toContain('Bedrock');
    // Fixture data: the profile name. Cloudscape's own text: none expected.
    expect(textOutsideCatalog(container, { allowed: ['my-base'] })).toEqual([]);
  });
});

describe('the PII Anonymization tokenize and restore form', () => {
  const open = async () => {
    serve();
    host();
    const page = context();
    const view = render(<App {...page} />);
    await loaded();
    chooseBase();
    chooseTokenize();
    return { page, ...view };
  };

  it('shows the detection methods, their description and error, and rewords the chosen methods on a switch', async () => {
    const { page, rerender } = await open();
    expect(screen.getByText(fr('pairing.methodsLabel'))).toBeTruthy();
    expect(screen.getByText(fr('pairing.methodsDescription'))).toBeTruthy();
    expect(screen.getByRole('button', { name: fr('pairing.saveTokenizeProfile') })).toBeTruthy();
    expect(tokenLabels()).toEqual([fr('method.comprehend'), fr('method.regex')]);
    // The mode's own description sits under its option.
    act(() => selects()[1].openDropdown());
    expect(textOf(selects()[1].findDropdown().findOptionByValue('tokenize_and_restore')!.getElement())).toContain(
      fr('mode.tokenizeDescription'),
    );
    act(() => selects()[1].selectOptionByValue('tokenize_and_restore'));
    const methods = ui().findMultiselect()!;
    act(() => methods.openDropdown());
    for (const [value, id] of [
      ['comprehend', 'method.comprehend'],
      ['regex', 'method.regex'],
      ['llm', 'method.llm'],
    ]) {
      expect(textOf(methods.findDropdown().findOptionByValue(value)!.getElement())).toContain(fr(id));
    }
    toggleMethod('llm');
    expect(tokenLabels()).toEqual([fr('method.comprehend'), fr('method.regex'), fr('method.llm')]);
    rerender(<App {...page} locale="en" />);
    expect(tokenLabels()).toEqual([english('method.comprehend'), english('method.regex'), english('method.llm')]);
    expect(screen.getByText(english('pairing.methodsDescription'))).toBeTruthy();
    // No method selected: the error, and Save is off.
    for (const v of ['comprehend', 'regex', 'llm']) toggleMethod(v);
    expect(screen.getByText(english('pairing.methodsError'))).toBeTruthy();
    expect(screen.getByRole('button', { name: english('pairing.saveTokenizeProfile') }).hasAttribute('disabled')).toBe(true);
    rerender(<App {...page} locale="fr-CA" />);
    expect(screen.getByText(fr('pairing.methodsError'))).toBeTruthy();
    expect(screen.queryByText(english('pairing.methodsError'))).toBeNull();
  });

  it('shows the LLM model field once the LLM method is selected, and the page images option, and rewords both on a switch', async () => {
    const { page, rerender } = await open();
    expect(screen.queryByText(fr('pairing.llmModelLabel'))).toBeNull();
    toggleMethod('llm');
    expect(screen.getByText(fr('pairing.llmModelLabel'))).toBeTruthy();
    expect(screen.getByText(fr('pairing.llmModelDescription'))).toBeTruthy();
    expect(screen.getByText(fr('pairing.imageModeLabel'))).toBeTruthy();
    // base, mode, LLM model, page images
    chooseIn(selects()[3], 'masked');
    chooseIn(selects()[2], 'us.anthropic.claude-sonnet-5');
    expect(triggers()).toEqual([
      fr('pairing.baseActive', { name: 'my-base' }),
      fr('mode.tokenizeLabel'),
      fr('model.sonnet'),
      fr('imageMode.masked'),
    ]);
    rerender(<App {...page} locale="en" />);
    expect(triggers()).toEqual([
      english('pairing.baseActive', { name: 'my-base' }),
      english('mode.tokenizeLabel'),
      english('model.sonnet'),
      english('imageMode.masked'),
    ]);
    expect(screen.getByText(english('pairing.llmModelDescription'))).toBeTruthy();
    expect(screen.queryByText(fr('pairing.llmModelLabel'))).toBeNull();
  });

  it('shows the custom patterns field, its problems and its browser compile warning, and rewords them on a switch', async () => {
    const { page, rerender } = await open();
    expect(screen.getByText(fr('pairing.customPatternsLabel'))).toBeTruthy();
    expect(screen.getByText(fr('pairing.customPatternsDescription', { example: PATTERNS_EXAMPLE }))).toBeTruthy();
    // A pattern with no name, and one of 501 characters.
    setPatterns(JSON.stringify([{ pattern: 'a' }, { name: 'big', pattern: 'a'.repeat(501) }]));
    const problems = (language: typeof fr) =>
      `${language('pattern.needsName', { label: '#1' })} ${language('pattern.tooLong', { label: '"big"' })}`;
    expect(screen.getByText(problems(fr))).toBeTruthy();
    expect(screen.getByRole('button', { name: fr('pairing.saveTokenizeProfile') }).hasAttribute('disabled')).toBe(true);
    rerender(<App {...page} locale="en" />);
    expect(screen.getByText(problems(english))).toBeTruthy();
    expect(screen.queryByText(problems(fr))).toBeNull();
    // A pattern JavaScript cannot compile: a warning with the browser's own reason, and Save stays on.
    const reason = browserReason('(');
    setPatterns(JSON.stringify([{ name: 'open', pattern: '(' }]));
    expect(screen.getByText(english('pattern.noCompile', { label: '"open"', reason }))).toBeTruthy();
    expect(screen.getByRole('button', { name: english('pairing.saveTokenizeProfile') }).hasAttribute('disabled')).toBe(false);
    rerender(<App {...page} locale="fr-CA" />);
    expect(screen.getByText(fr('pattern.noCompile', { label: '"open"', reason }))).toBeTruthy();
  });

  it('shows nothing outside the catalog in the form with its problems and warnings', async () => {
    marks.on = true;
    serve();
    host();
    const { container } = render(<App {...context()} />);
    await waitFor(() => expect(ui().findAllSelects().length).toBeGreaterThan(0));
    chooseBase();
    chooseTokenize();
    toggleMethod('llm');
    const reason = browserReason('(');
    const typed = JSON.stringify([{ pattern: 'a' }, { name: 'open', pattern: '(' }]);
    setPatterns(typed);
    expect(container.textContent).toContain('open');
    expect(
      textOutsideCatalog(container, {
        // Fixture data: the profile name, the text typed in the field, the pattern labels and the browser's reason; the help text's code example.
        allowed: ['my-base', typed, '#1', '"open"', reason, PATTERNS_EXAMPLE],
      }),
    ).toEqual([]);
  });
});

describe('the PII Anonymization saved result', () => {
  it('shows the saved pair, its next step and Activate, with the warnings, and rewords them on a switch', async () => {
    featureConfig.hookFunctionArn = HOOK_ARN;
    serve();
    const calls = host({ versions: [{ versionName: 'my-base', isActive: true, requireLambdaHook: true }], warnings: [SERVER_WARNING] });
    const page = context();
    const { rerender } = render(<App {...page} />);
    await loaded();
    // The hook ARN arrives with /config.
    await waitFor(() => expect(vi.mocked(fetch)).toHaveBeenCalled());
    chooseBase();
    save(fr('pairing.saveConfigPair'));
    await screen.findByText(fr('result.pairHeader'));
    const names = { initiating: 'my-base__pii_stop', companion: 'my-base__pii_target' };
    const box = (language: typeof fr) => alertWithHeader(language('result.pairHeader'))!;
    const boxText = () => textOf(box(fr).findContent().getElement());
    expect(boxText()).toContain(fr('result.initiating', { name: names.initiating }));
    expect(boxText()).toContain(fr('result.companion', { name: names.companion }));
    expect(boxText()).toContain(fr('result.pairNext'));
    expect(screen.getByText(fr('result.warningsHeader'))).toBeTruthy();
    // Both profiles come back with the same host warning, listed once, after the hook-only warning.
    const items = (language: typeof fr) => [...box(language).getElement().querySelectorAll('li')].map((li) => textOf(li));
    expect(items(fr)).toEqual([fr('hookOnly.redact'), SERVER_WARNING]);
    expect(screen.getByRole('button', { name: fr('result.activate', { name: names.initiating }) })).toBeTruthy();
    expect(calls.filter((c) => c.query.includes('UpdateConfiguration'))).toHaveLength(2);
    rerender(<App {...page} locale="en" />);
    const englishText = textOf(box(english).findContent().getElement());
    expect(englishText).toContain(english('result.initiating', { name: names.initiating }));
    expect(englishText).toContain(english('result.companion', { name: names.companion }));
    expect(englishText).toContain(english('result.pairNext'));
    expect(screen.getByText(english('result.warningsHeader'))).toBeTruthy();
    expect(items(english)).toEqual([english('hookOnly.redact'), SERVER_WARNING]);
    act(() => fireEvent.click(screen.getByRole('button', { name: english('result.activate', { name: names.initiating }) })));
    await waitFor(() => expect(calls.some((c) => c.query.includes('SetActiveVersion'))).toBe(true));
    expect(calls.find((c) => c.query.includes('SetActiveVersion'))?.variables).toEqual({ versionName: names.initiating });
  });

  it('shows the saved tokenize profile and its next step, with no warnings box when there is nothing to warn of', async () => {
    featureConfig.tokenizerFunctionArn = TOKENIZER_ARN;
    serve();
    host();
    const page = context();
    const { rerender } = render(<App {...page} />);
    await loaded();
    await waitFor(() => expect(vi.mocked(fetch)).toHaveBeenCalled());
    chooseBase();
    chooseTokenize();
    chooseIn(selects()[2], 'masked');
    save(fr('pairing.saveTokenizeProfile'));
    await screen.findByText(fr('result.tokenizeHeader'));
    const name = 'my-base__pii_tokens';
    const box = (language: typeof fr) => textOf(alertWithHeader(language('result.tokenizeHeader'))!.findContent().getElement());
    expect(box(fr)).toContain(fr('result.profile', { name }));
    expect(box(fr)).toContain(fr('result.tokenizeNext'));
    expect(screen.queryByText(fr('result.warningsHeader'))).toBeNull();
    expect(screen.getByRole('button', { name: fr('result.activate', { name }) })).toBeTruthy();
    rerender(<App {...page} locale="en" />);
    expect(box(english)).toContain(english('result.profile', { name }));
    expect(box(english)).toContain(english('result.tokenizeNext'));
  });

  it('shows the text-only warning of a tokenize profile saved with the default page images', async () => {
    featureConfig.tokenizerFunctionArn = TOKENIZER_ARN;
    serve();
    host();
    const page = context();
    const { rerender } = render(<App {...page} />);
    await loaded();
    await waitFor(() => expect(vi.mocked(fetch)).toHaveBeenCalled());
    chooseBase();
    chooseTokenize();
    save(fr('pairing.saveTokenizeProfile'));
    await screen.findByText(fr('result.warningsHeader'));
    expect(screen.getByText(fr('tokenize.textOnlyImages'))).toBeTruthy();
    rerender(<App {...page} locale="en" />);
    expect(screen.getByText(english('result.warningsHeader'))).toBeTruthy();
    expect(screen.getByText(english('tokenize.textOnlyImages'))).toBeTruthy();
  });

  it('shows nothing outside the catalog in the saved pair with its warnings', async () => {
    marks.on = true;
    featureConfig.hookFunctionArn = HOOK_ARN;
    serve();
    host({ warnings: [SERVER_WARNING] });
    const { container } = render(<App {...context()} />);
    await waitFor(() => expect(ui().findAllSelects().length).toBeGreaterThan(0));
    await waitFor(() => expect(vi.mocked(fetch)).toHaveBeenCalled());
    chooseBase();
    // The marked button's name carries the marks: the form's one primary button is the Save button.
    act(() => document.querySelector<HTMLButtonElement>('button[class*="variant-primary"]')!.click());
    await waitFor(() => expect(container.textContent).toContain(SERVER_WARNING));
    expect(
      // Fixture data: the profile names and the host's warning text.
      textOutsideCatalog(container, { allowed: ['my-base', 'my-base__pii_stop', 'my-base__pii_target', SERVER_WARNING] }),
    ).toEqual([]);
  });

  it.each([1, 2])('words the other post-OCR hooks warning with the plural forms of each language at %i', async (count) => {
    featureConfig.tokenizerFunctionArn = TOKENIZER_ARN;
    serve();
    const postHook = Array.from({ length: count }, (_, i) => ({
      arn: `arn:aws:lambda:us-east-1:111122223333:function:audit-${i}`,
      featureId: `audit-${i}`,
      order: 5,
    }));
    host({ custom: { ocr: { backend: 'textract', postHook } } });
    const page = context();
    const { rerender } = render(<App {...page} />);
    await loaded();
    await waitFor(() => expect(vi.mocked(fetch)).toHaveBeenCalled());
    chooseBase();
    chooseTokenize();
    save(fr('pairing.saveTokenizeProfile'));
    await screen.findByText(fr('tokenize.otherHooks', { count }));
    rerender(<App {...page} locale="en" />);
    expect(screen.getByText(english('tokenize.otherHooks', { count }))).toBeTruthy();
    expect(screen.queryByText(fr('tokenize.otherHooks', { count }))).toBeNull();
  });
});

describe('the PII Anonymization Redaction Report preferences and window', () => {
  const openReport = async (page: ReturnType<typeof context>) => {
    serve();
    const view = render(<App {...page} />);
    act(() => fireEvent.click(screen.getByRole('tab', { name: fr('app.tabReport') })));
    await waitFor(() => expect(screen.getByText('claim-a.pdf')).toBeTruthy());
    return view;
  };
  const openPreferences = () => {
    const preferences = ui().findCollectionPreferences()!;
    act(() => preferences.findTriggerButton().click());
    return preferences;
  };

  it('shows the preferences dialog from the catalog, page sizes at 10, 25 and 50 in each language', async () => {
    const page = context();
    const { rerender } = await openReport(page);
    const preferences = openPreferences();
    const shown = () => textOf(preferences.findModal()!.getElement());
    for (const language of [fr, english]) {
      if (language === english) rerender(<App {...page} locale="en" />);
      const text = shown();
      for (const id of [
        'report.prefsTitle',
        'report.prefsPageSize',
        'report.prefsWrapLabel',
        'report.prefsWrapDescription',
        'report.prefsColumnsTitle',
        'report.prefsColumnsGroup',
      ]) {
        expect(text).toContain(language(id));
      }
      for (const count of [10, 25, 50]) expect(text).toContain(language('report.prefsPageSizeOption', { count }));
      expect(textOf(preferences.findModal()!.findConfirmButton()!.getElement())).toBe(language('report.prefsConfirm'));
      expect(textOf(preferences.findModal()!.findCancelButton()!.getElement())).toBe(language('report.prefsCancel'));
    }
    expect(shown()).not.toContain(fr('report.prefsWrapLabel'));
  });

  it('shows nothing outside the catalog in the preferences dialog', async () => {
    marks.on = true;
    serve();
    const { container } = render(<App {...context()} />);
    // The second tab is the report; marked names are not worth spelling.
    act(() => fireEvent.click(screen.getAllByRole('tab')[1]));
    await waitFor(() => expect(screen.getByText('claim-a.pdf')).toBeTruthy());
    const preferences = openPreferences();
    // Fixture data: none in the dialog.
    expect(textOutsideCatalog(preferences.findModal()!.getElement(), { allowed: [] })).toEqual([]);
    expect(container).toBeTruthy();
  });

  it('rewords the chosen time window on a switch', async () => {
    const page = context();
    const { rerender } = await openReport(page);
    chooseIn(selects()[0], '4h');
    await waitFor(() => expect(triggers()).toEqual([fr('window.fourHours')]));
    await waitFor(() => expect(screen.getByText('claim-a.pdf')).toBeTruthy());
    rerender(<App {...page} locale="en" />);
    expect(triggers()).toEqual([english('window.fourHours')]);
  });
});
