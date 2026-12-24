// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The configuration editor in French (Canada) shows French (issue #3061): the labels, help
 * text and option names that come from the configuration schema, and the editor's own text
 * around them. Before, the schema's text reached the screen as the template wrote it, in
 * English, while the catalog reported every message translated.
 */

import React from 'react';
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import { IntlProvider } from 'react-intl';
import { MemoryRouter } from 'react-router';
import createWrapper from '@cloudscape-design/components/test-utils/dom';

vi.mock('../../../hooks/use-synthetic-data-generator', () => ({ default: () => ({ available: false }) }));

import ConfigBuilder from '../ConfigBuilder';
import en from '../../../i18n/en.json';
import { readConfigSchema } from '../../../../scripts/i18n/config-schema-messages.mjs';

// A fixture catalog translating every message as "FR <English>": the test holds the editor's
// mechanism, not the content of fr-CA.json, whose gaps show English and never fail a job.
const fr: Record<string, string> = Object.fromEntries(Object.entries(en).map(([id, entry]) => [id, `FR ${entry.defaultMessage}`]));
const full = readConfigSchema() as { properties: Record<string, Record<string, unknown>> };

// The top of the form: the Blueprint mode toggle and the Blueprint service it shows.
const schema = {
  type: 'object',
  properties: { use_aws_blueprints: full.properties.use_aws_blueprints, blueprint_service: full.properties.blueprint_service },
};

const renderIn = (locale: string, messages: Record<string, string>) =>
  render(
    <IntlProvider locale={locale} defaultLocale="en" messages={messages} onError={() => undefined}>
      <MemoryRouter>
        <ConfigBuilder schema={schema} formValues={{ use_aws_blueprints: true, blueprint_service: 'bedrock-data-automation' }} />
      </MemoryRouter>
    </IntlProvider>,
  );

describe('the configuration editor in a translated locale', () => {
  it('shows the schema labels and help text in French', () => {
    renderIn('fr-CA', fr);
    expect(screen.getByText(fr['configSchema.useAwsBlueprints.title'])).toBeInTheDocument();
    expect(screen.getByText(fr['configSchema.blueprintService.title'])).toBeInTheDocument();
    expect(screen.queryByText('Use AWS managed blueprints (Blueprint mode)')).toBeNull();
    expect(screen.queryByText('Blueprint service')).toBeNull();
  });

  it('shows its tabs and the profile description field in French', () => {
    renderIn('fr-CA', fr);
    const tabs = createWrapper(document.body).findTabs()!;
    expect(tabs.findTabLinks().map((t) => t.getElement().textContent)).toEqual([
      fr['configuration.builder.processingSettingsTab'],
      fr['configuration.builder.documentSchemaTab'],
    ]);
    expect(screen.getByText(fr['configuration.builder.profileDescriptionLabel'])).toBeInTheDocument();
    expect(screen.queryByText('Profile Description')).toBeNull();
  });

  it('shows the same schema in English under English', () => {
    renderIn('en', {});
    expect(screen.getByText('Use AWS managed blueprints (Blueprint mode)')).toBeInTheDocument();
    expect(screen.getByText('Blueprint service')).toBeInTheDocument();
    expect(screen.getByText('Profile Description')).toBeInTheDocument();
  });
});
