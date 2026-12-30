// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * A fixture catalog that marks every catalog text, and a check that lists what a render shows
 * outside those marks: the text a screen shows that did not come from the message catalog.
 *
 * `markedCatalog()` takes every message of the extracted English catalog (`src/i18n/en.json`)
 * and wraps each run of literal text in ⟦ ⟧, keeping arguments, plurals, selects and tags as
 * they are, so a render shows `⟦Save⟧` where English shows `Save`. Passed as
 * `renderWithIntl`'s `messages` under `fr-CA`, it renders a screen as the French catalog
 * would, with Cloudscape's own French built-ins and fr-CA number and date formatting, but
 * with every catalog text marked, as the `en-XA` pseudo-locale marks it on a flagged build.
 *
 * `textOutsideCatalog(root, options)` reads the text under `root` (its text nodes and the
 * `placeholder` attribute, plus any attribute named in `options.attributes`) and returns each
 * piece that still holds a letter once the marked runs and the `options.allowed` strings are
 * taken out. `allowed` names what a test expects to see unmarked: its fixture data (names,
 * ids, prefixes) and any Cloudscape built-in text. A test expects `[]`.
 *
 * A message whose English changed after `make ui-i18n-extract` last ran is marked from the
 * catalog's English, so run the extraction before trusting a failure that names new text.
 */
import { parse, TYPE, type MessageFormatElement } from '@formatjs/icu-messageformat-parser';
import en from '../i18n/en.json';
import type { FixtureMessages } from './i18nCatalogsMock';

export const MARK_OPEN = '⟦';
export const MARK_CLOSE = '⟧';

const markElements = (elements: MessageFormatElement[]): MessageFormatElement[] =>
  elements.map((element): MessageFormatElement => {
    switch (element.type) {
      case TYPE.literal:
        return { ...element, value: `${MARK_OPEN}${element.value}${MARK_CLOSE}` };
      case TYPE.tag:
        return { ...element, children: markElements(element.children) };
      case TYPE.plural:
      case TYPE.select:
        return {
          ...element,
          options: Object.fromEntries(
            Object.entries(element.options).map(([key, option]) => [key, { ...option, value: markElements(option.value) }]),
          ),
        };
      default:
        return element;
    }
  });

/** One message's English, marked: the parsed form `renderWithIntl`'s `messages` accepts. */
export const markMessage = (defaultMessage: string): MessageFormatElement[] => markElements(parse(defaultMessage));

let marked: FixtureMessages | undefined;

/** Every message of `en.json`, marked. Parsed once per test file. */
export const markedCatalog = (): FixtureMessages => {
  marked ??= Object.fromEntries(
    Object.entries(en as Record<string, { defaultMessage: string }>).map(([id, { defaultMessage }]) => [id, markMessage(defaultMessage)]),
  );
  return marked;
};

export interface TextOutsideCatalogOptions {
  /** Text the test expects unmarked: fixture data, or a Cloudscape built-in. */
  readonly allowed?: readonly string[];
  /** Attributes read besides `placeholder`, such as `aria-label`. */
  readonly attributes?: readonly string[];
}

const MARKED_RUN = /⟦[^⟦⟧]*⟧/g;
const LETTER = /\p{L}/u;

/** The text under `root` that still holds a letter once the marked runs and `allowed` are removed. */
export const textOutsideCatalog = (root: Element, { allowed = [], attributes = [] }: TextOutsideCatalogOptions = {}): string[] => {
  const pieces: string[] = [];
  const walker = root.ownerDocument.createTreeWalker(root, NodeFilter.SHOW_TEXT);
  for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) pieces.push(node.textContent ?? '');
  for (const attribute of ['placeholder', ...attributes]) {
    const own = root.getAttribute(attribute);
    if (own !== null) pieces.push(own);
    root.querySelectorAll(`[${attribute}]`).forEach((element) => pieces.push(element.getAttribute(attribute) ?? ''));
  }
  // Longest first, so an allowed string that contains a shorter one is removed whole.
  const allowedByLength = [...allowed].sort((a, b) => b.length - a.length);
  return pieces.filter((text) => {
    let rest = text.replace(MARKED_RUN, ' ');
    for (const value of allowedByLength) rest = rest.split(value).join(' ');
    return LETTER.test(rest);
  });
};
