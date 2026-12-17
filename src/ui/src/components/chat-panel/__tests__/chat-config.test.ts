// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * How a profile's `chat` section shapes the chat panel: `chat.enabled` turns it off only
 * when it says false, and `LambdaHook` as the profile's chat model (or, for a profile
 * written before the chat section existed, as its summarization model) sends chat to
 * the profile's Lambda function. The server reads the same keys the same way
 * (`idp_common.chat_models`).
 */
import { describe, expect, it } from 'vitest';
import { configuredChatModel, isChatEnabled, usesLambdaHook } from '../chat-config';

describe('isChatEnabled', () => {
  it.each([undefined, null, {}, { chat: {} }, { chat: { enabled: true } }, { chat: { enabled: null } }, { chat: { enabled: 'true' } }])(
    'leaves chat on for %j',
    (config) => {
      expect(isChatEnabled(config as Record<string, unknown> | null | undefined)).toBe(true);
    },
  );

  it.each([false, 'false', 'FALSE', ' off ', 'no', '0', 0])('turns chat off for enabled=%j', (enabled) => {
    expect(isChatEnabled({ chat: { enabled } })).toBe(false);
  });
});

describe('usesLambdaHook', () => {
  it('is true when the chat model is LambdaHook', () => {
    expect(usesLambdaHook({ chat: { model: 'LambdaHook' } })).toBe(true);
  });

  it('is false for a Bedrock chat model, even with a summarization hook', () => {
    expect(usesLambdaHook({ chat: { model: 'us.amazon.nova-pro-v1:0' }, summarization: { model: 'LambdaHook' } })).toBe(false);
  });

  it('follows summarization for a profile written before the chat section existed', () => {
    const config = { summarization: { model: 'LambdaHook' } };
    expect(configuredChatModel(config)).toBe('LambdaHook');
    expect(usesLambdaHook(config)).toBe(true);
  });

  it('is false with no configuration', () => {
    expect(usesLambdaHook(undefined)).toBe(false);
    expect(configuredChatModel(null)).toBe('');
  });
});
