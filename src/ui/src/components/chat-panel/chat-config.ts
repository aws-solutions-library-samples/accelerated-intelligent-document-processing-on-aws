// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * How a configuration profile's `chat` section shapes the document chat panel. The
 * server reads the same keys (`idp_common.chat_models`) and refuses or reroutes a
 * turn on the same rules, so the panel only reflects what the server will do.
 */

/** The `chat.model` value that sends every turn to the profile's Lambda function. */
export const LAMBDA_HOOK_MODEL = 'LambdaHook';

const FALSE_WORDS = new Set(['false', '0', 'no', 'off']);

type Section = { enabled?: unknown; model?: unknown } | undefined;

const section = (config: Record<string, unknown> | null | undefined, name: string): Section => (config?.[name] as Section) ?? undefined;

/**
 * Whether the profile turns Chat with Document on. `chat.enabled` defaults to true, so
 * a profile that is still loading, or cannot be read, leaves the panel shown; the
 * server refuses the turn if the profile turns chat off.
 */
export const isChatEnabled = (config: Record<string, unknown> | null | undefined): boolean => {
  const value = section(config, 'chat')?.enabled;
  if (value === undefined || value === null) return true;
  if (typeof value === 'string') return !FALSE_WORDS.has(value.trim().toLowerCase());
  return Boolean(value);
};

/** The profile's chat model: `chat.model`, else `summarization.model` for a profile written before the chat section existed. */
export const configuredChatModel = (config: Record<string, unknown> | null | undefined): string => {
  const chat = section(config, 'chat')?.model;
  const summarization = section(config, 'summarization')?.model;
  return String(chat || summarization || '');
};

/** Whether every turn goes to the profile's Lambda function, whatever model is picked. */
export const usesLambdaHook = (config: Record<string, unknown> | null | undefined): boolean =>
  configuredChatModel(config).trim() === LAMBDA_HOOK_MODEL;
