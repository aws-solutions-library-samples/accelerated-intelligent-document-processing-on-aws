// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
//
// The tabs of a configuration profile's page, as its URL names them. The page's tab is
// the `?tab=` of its URL, so a tab change is a history entry and browser Back and
// Forward move between tabs. A tab can carry query keys of its own: Processing
// Settings takes `?section=`, the section it opens expanded and scrolled to. A tab
// change drops the keys of the tab it leaves and keeps the others, such as
// `?highlight=`. With no `tab`, or one the page does not have, the page shows the
// default tab.
//
// To open a tab, and something on it, from a link or a component, build the query here:
// `configurationProfileHref(profile, { tab })` for a link, `configTabSearch` for a
// `navigate()` on the page itself. A tab's own key goes in `TAB_KEYS`.
import { CONFIGURATION_ROUTING_TAB } from '../../routes/constants';

/** The page's tabs, by their `?tab=` id, in the order the page shows them. */
export const CONFIG_TABS = ['workflow', 'configuration', 'extraction-schema', 'rule-schema', CONFIGURATION_ROUTING_TAB] as const;

export type ConfigTabId = (typeof CONFIG_TABS)[number];

/** The tab a profile opens on: a URL with no `tab`, or one the page does not have, shows it. */
export const DEFAULT_CONFIG_TAB: ConfigTabId = 'workflow';

/** Processing Settings, the tab that takes `?section=`. */
export const SETTINGS_TAB: ConfigTabId = 'configuration';

export const TAB_PARAM = 'tab';
export const SECTION_PARAM = 'section';

/** The query keys that belong to one tab: a change to another tab drops them. */
const TAB_KEYS: Readonly<Partial<Record<ConfigTabId, readonly string[]>>> = {
  configuration: [SECTION_PARAM],
};

export const isConfigTab = (value: string | null | undefined): value is ConfigTabId =>
  typeof value === 'string' && (CONFIG_TABS as readonly string[]).includes(value);

export interface ConfigTabState {
  /** The tab to show. */
  tab: ConfigTabId;
  /** The section of Processing Settings to open, when that tab is shown. */
  section: string | null;
  /** The `tab` the URL holds, as written; null when it holds none. */
  requested: string | null;
}

/** The tab, and the section, that a page URL's query names. */
export const readConfigTab = (search: string): ConfigTabState => {
  const params = new URLSearchParams(search);
  const requested = params.get(TAB_PARAM);
  const tab = isConfigTab(requested) ? requested : DEFAULT_CONFIG_TAB;
  const section = tab === SETTINGS_TAB ? params.get(SECTION_PARAM) || null : null;
  return { tab, section, requested };
};

export interface ConfigTabOptions {
  /** For Processing Settings: the section to open. */
  section?: string | null;
}

/**
 * The query of a page URL showing `tab`: the current query with `tab` set (left out for
 * the default tab), the keys of other tabs dropped, and the tab's own keys from
 * `options`. Every other key is kept. Starts with `?`, or is empty.
 */
export const configTabSearch = (search: string, tab: ConfigTabId, options: ConfigTabOptions = {}): string => {
  const params = new URLSearchParams(search);
  Object.values(TAB_KEYS)
    .flat()
    .forEach((key) => params.delete(key));
  if (tab === DEFAULT_CONFIG_TAB) params.delete(TAB_PARAM);
  else params.set(TAB_PARAM, tab);
  if (tab === SETTINGS_TAB && options.section) params.set(SECTION_PARAM, options.section);
  const query = params.toString();
  return query ? `?${query}` : '';
};
