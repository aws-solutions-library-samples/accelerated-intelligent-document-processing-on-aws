// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * Blueprint mode: whether a configuration profile processes its documents with an AWS
 * managed blueprint service, which service it selects, and which service processed a
 * given document. Every screen that asks one of those questions asks it here.
 *
 * Blueprint mode runs on one of two services: Amazon Bedrock Data Automation (the
 * default) or Amazon Textract Insights. The configuration names the mode
 * `use_aws_blueprints` and the service `blueprint_service`. Earlier releases named
 * the flag `use_bda`; the backend migrates it on read, but an older stack's API can
 * still return it during an upgrade, so it is read after the current key.
 *
 * Read from the document's OWN configuration profile, never from the stack's
 * `IDPPattern` setting: every stack deploys the one unified pattern, so that setting
 * names no processing mode.
 */
import { defineMessages, type IntlShape, type NoMessageValues } from 'react-intl';

/** The services Blueprint mode runs on, as `blueprint_service` spells them. */
export type BlueprintService = 'bedrock-data-automation' | 'textract-insights';

/** The service a profile that names none runs on. */
export const DEFAULT_BLUEPRINT_SERVICE: BlueprintService = 'bedrock-data-automation';

/** The configuration keys of the Blueprint-mode flag, the current one first. */
export const BLUEPRINT_MODE_FLAG_KEYS = ['use_aws_blueprints', 'use_bda'] as const;

/** The configuration keys of the service selection, the current one first. */
export const BLUEPRINT_SERVICE_KEYS = ['blueprint_service'] as const;

type Config = Record<string, unknown> | null | undefined;

// The flag can arrive as a string after a YAML or DynamoDB round-trip, where "false"
// is truthy, so it is read with Pydantic's spellings (the backend's `flag_is_true`).
const TRUE_SPELLINGS = ['true', 'yes', 'on', '1', 't', 'y'];

const flagIsTrue = (raw: unknown): boolean => {
  if (typeof raw === 'boolean') return raw;
  if (typeof raw === 'number') return raw !== 0;
  if (typeof raw === 'string') return TRUE_SPELLINGS.includes(raw.trim().toLowerCase());
  return false;
};

/** The value of the first of `keys` the configuration carries, or undefined. */
const firstPresent = (config: Config, keys: readonly string[]): unknown => {
  if (!config) return undefined;
  for (const key of keys) {
    if (!Object.hasOwn(config, key)) continue;
    const value = config[key];
    if (value !== undefined && value !== null) return value;
  }
  return undefined;
};

/** Whether `path` (a form field path) is the Blueprint-mode flag, under either name. */
export const isBlueprintModeFlagPath = (path: string): boolean => (BLUEPRINT_MODE_FLAG_KEYS as readonly string[]).includes(path);

/**
 * Whether a configuration processes its documents in Blueprint mode.
 *
 * `use_aws_blueprints` decides when the configuration carries it, even when its
 * value is unrecognised; `use_bda` is read only when it does not. An unrecognised
 * value, or no configuration yet, reads as Pipeline mode.
 */
export const usesAwsBlueprints = (config: Config): boolean => flagIsTrue(firstPresent(config, BLUEPRINT_MODE_FLAG_KEYS));

/** A service name as the backend's validator accepts it, or null when it is not one. */
const normalizeService = (raw: unknown): BlueprintService | null => {
  if (typeof raw !== 'string') return null;
  const value = raw.trim().toLowerCase().replace(/_/g, '-');
  if (value === 'textract' || value === 'textract-insights') return 'textract-insights';
  if (value === 'bda' || value === 'bedrock' || value === 'bedrock-data-automation') return 'bedrock-data-automation';
  return null;
};

/**
 * The service a configuration selects for Blueprint mode. A configuration that names
 * none, or names one the backend would not accept, selects the default, as the
 * backend reads it. Says nothing about whether Blueprint mode is on: ask
 * `usesAwsBlueprints` for that.
 */
export const blueprintService = (config: Config): BlueprintService =>
  normalizeService(firstPresent(config, BLUEPRINT_SERVICE_KEYS)) ?? DEFAULT_BLUEPRINT_SERVICE;

/**
 * The metering-key prefix each service records its pages under. The Pipeline-mode
 * OCR backend that also runs on Bedrock Data Automation records under `OCR/bda/...`,
 * which matches neither.
 */
const METERING_PREFIXES: readonly (readonly [string, BlueprintService])[] = [
  ['BDAProject/bda/', 'bedrock-data-automation'],
  ['TextractInsights/textract-insights/', 'textract-insights'],
];

/**
 * Whether a metering key records pages a Blueprint service processed, under
 * either service's prefix.
 */
export const isBlueprintMeteringKey = (key: string): boolean => METERING_PREFIXES.some(([prefix]) => key.startsWith(prefix));

/**
 * Recorded when the blueprint step is skipped, on top of the metering the document
 * already carries, whichever service the profile selects: it says no service ran.
 */
const SKIP_UNIT = 'documents-skip';

/**
 * The Blueprint services that processed a document, read from its metering keys, in
 * the order of `METERING_PREFIXES`. Empty for a Pipeline-mode document and for one
 * with no metering yet. A document reprocessed after its profile switched service
 * can carry both.
 */
export const blueprintServicesFromMetering = (metering: Record<string, unknown> | null | undefined): BlueprintService[] => {
  if (!metering || typeof metering !== 'object') return [];
  const keys = Object.keys(metering);
  return METERING_PREFIXES.filter(([prefix]) => keys.some((key) => key.startsWith(prefix) && key.slice(prefix.length) !== SKIP_UNIT)).map(
    ([, service]) => service,
  );
};

/** The display name of each service. Both are AWS product names. */
export const blueprintServiceMessages = defineMessages<Record<BlueprintService, NoMessageValues>>({
  'bedrock-data-automation': {
    id: 'blueprints.service.bedrockDataAutomation',
    defaultMessage: 'Amazon Bedrock Data Automation',
    description: 'Name of an AWS service that Blueprint mode can run on (the default). A product name.',
  },
  'textract-insights': {
    id: 'blueprints.service.textractInsights',
    defaultMessage: 'Amazon Textract Insights',
    description: 'Name of an AWS service that Blueprint mode can run on. A product name.',
  },
});

/** The display name of a Blueprint service. */
export const blueprintServiceName = (service: BlueprintService, intl: IntlShape): string =>
  intl.formatMessage(blueprintServiceMessages[service]);
