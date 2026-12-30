// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0
// Types of ./third-party-notices.mjs, for the TypeScript callers (the Vitest suite and
// the extensions' vite.config.ts).

export const NOTICE_FILE: string;
export const HEADER: string;
export const SEPARATOR: string;
export const NO_COPYRIGHT: string;
export const NOTICES_DIR: string;
export function extensionHeader(displayName: string): string;
export default function thirdPartyNotices(options?: {
  header?: string;
  copiedPackages?: string[];
  allowEmpty?: boolean;
  noticesDir?: string;
}): object;

export type NoticeEntry = {
  name: string;
  version: string;
  url: string;
  license: string;
  declared: string;
  note: string;
  source: string[];
  copyrights: string[];
  texts: string[];
};
export type BundledPackage = { name: string; version: string; dir: string };
export const ELECTIONS: Record<string, { license: string; note: string }>;
export function packageRoot(id: string): string | null;
export function copyrightLines(texts: string[]): string[];
export function describe(
  entry: {
    name: string;
    version: string;
    url: string;
    declared: string;
    files: { name: string; text: string }[];
    banners?: string[];
    notes?: string[];
  },
  noticesDir?: string,
): NoticeEntry;
export function formatNotices(entries: NoticeEntry[], header?: string): string;
export function entryHeading(name: string, version: string): string;
export function checkNotices(text: string, packages: BundledPackage[], header?: string): void;
export function bundledPackages(moduleIds: string[]): BundledPackage[];
export function chunkModuleIds(bundle: Record<string, unknown>): string[];
export function buildNotices(
  moduleIds: string[],
  noticesDir?: string,
  header?: string,
): { text: string; packages: BundledPackage[]; entries: NoticeEntry[] };
export function upstreamEntry(
  name: string,
  version: string,
  noticesDir?: string,
): { files: { name: string; text: string; source: string }[]; note: string } | null;
