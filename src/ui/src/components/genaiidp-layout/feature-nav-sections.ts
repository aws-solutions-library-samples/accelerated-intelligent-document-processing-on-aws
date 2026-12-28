// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Side-navigation sections that extensions declare (`FeatureRegistration.nav`),
 * and the reduced navigation of a landing-group user.
 *
 * All of this is navigation only. It decides which links a user is shown, never
 * which pages a user may open: the routes and the API authorize exactly as they
 * do without it.
 */

import React from 'react';
import Icon, { type IconProps } from '@cloudscape-design/components/icon';
import type { SideNavigationProps } from '@cloudscape-design/components';

import type { FeatureNavItem } from '../../types/feature-platform';
import { FEATURES_PATH_PREFIX, featureDetailHref } from '../../routes/constants';

/** One extension's declared navigation, with the name its section is titled by. */
export interface FeatureNavSource {
  featureId: string;
  displayName: string;
  nav: FeatureNavItem[];
}

const trimSlashes = (value: string): string => value.replace(/^\/+|\/+$/g, '');

/**
 * The usable entries of a registration's `nav`: an array of objects with a
 * non-empty string `label` and a string `subPath`. Anything else is dropped
 * rather than rendered, because the value comes from an extension's bundle.
 */
export const normalizeFeatureNav = (nav: unknown): FeatureNavItem[] => {
  if (!Array.isArray(nav)) return [];
  return nav.flatMap((raw): FeatureNavItem[] => {
    if (!raw || typeof raw !== 'object') return [];
    const { label, subPath, icon } = raw as Record<string, unknown>;
    if (typeof label !== 'string' || !label.trim() || typeof subPath !== 'string') return [];
    const item: FeatureNavItem = { label, subPath: trimSlashes(subPath) };
    if (typeof icon === 'string' && icon) item.icon = icon;
    return [item];
  });
};

/** `#/features/<featureId>` for the root, `#/features/<featureId>/<subPath>` below it. */
export const featureNavHref = (featureId: string, subPath: string): string => {
  const clean = trimSlashes(subPath);
  return clean ? `${featureDetailHref(featureId)}/${clean}` : featureDetailHref(featureId);
};

/** The section for one extension: titled with its display name, expanded, its links in declared order. */
export const buildFeatureNavSection = (source: FeatureNavSource): SideNavigationProps.Section => ({
  type: 'section',
  text: source.displayName,
  defaultExpanded: true,
  items: source.nav.map(
    (item): SideNavigationProps.Link => ({
      type: 'link',
      text: item.label,
      href: featureNavHref(source.featureId, item.subPath),
      // The side navigation has no leading-icon slot; `info` is the only place a
      // link can carry an adornment.
      ...(item.icon ? { info: React.createElement(Icon, { name: item.icon as IconProps.Name }) } : {}),
    }),
  ),
});

/**
 * The href of the declared entry to highlight at `pathname`, or undefined when
 * the path is not below a feature that declares navigation. An entry matches its
 * own sub-path and everything below it, and the longest match wins, so a root
 * entry (`''`) is highlighted only where no other entry matches.
 */
export const activeFeatureNavHref = (pathname: string, sources: readonly FeatureNavSource[]): string | undefined => {
  const prefix = `${FEATURES_PATH_PREFIX}/`;
  if (!pathname.startsWith(prefix)) return undefined;
  const rest = pathname.slice(prefix.length);
  const slash = rest.indexOf('/');
  const featureId = slash < 0 ? rest : rest.slice(0, slash);
  const subPath = trimSlashes(slash < 0 ? '' : rest.slice(slash + 1));
  const source = sources.find((s) => s.featureId === featureId || encodeURIComponent(s.featureId) === featureId);
  if (!source) return undefined;
  let best: FeatureNavItem | undefined;
  for (const item of source.nav) {
    const matches = item.subPath === '' || subPath === item.subPath || subPath.startsWith(`${item.subPath}/`);
    if (matches && (!best || item.subPath.length > best.subPath.length)) best = item;
  }
  return best ? featureNavHref(source.featureId, best.subPath) : undefined;
};

/** `LandingFeatureGroups` from the settings: comma-separated Cognito group names, blanks dropped. */
export const parseLandingGroups = (value: unknown): string[] =>
  typeof value === 'string'
    ? value
        .split(',')
        .map((g) => g.trim())
        .filter(Boolean)
    : [];

/**
 * Whether the user gets the reduced landing navigation: a landing feature is
 * configured, the user is not an Admin, and every one of the user's groups is a
 * landing group. A user in no group is not a landing user (they are refused
 * before any navigation renders). Group names compare exactly, as Cognito's do.
 */
export const isLandingUser = ({
  groups,
  landingGroups,
  isAdmin,
  defaultFeatureId,
}: {
  groups: readonly string[];
  landingGroups: readonly string[];
  isAdmin: boolean;
  defaultFeatureId: string | undefined;
}): boolean =>
  !isAdmin && !!defaultFeatureId && landingGroups.length > 0 && groups.length > 0 && groups.every((g) => landingGroups.includes(g));

/** Whether `href` is the href of an item anywhere in `items`. */
export const containsHref = (items: readonly SideNavigationProps.Item[], href: string | undefined): boolean =>
  !!href &&
  items.some((item) => {
    if ('href' in item && item.href === href) return true;
    return 'items' in item && Array.isArray(item.items) && containsHref(item.items as SideNavigationProps.Item[], href);
  });
