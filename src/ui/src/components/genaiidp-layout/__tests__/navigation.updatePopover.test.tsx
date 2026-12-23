// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

/**
 * The Admin's "Update available" popover. A CloudFormation console update applies no
 * extension again, so when an installed extension names host values the popover lists
 * it (whatever its recorded HostValueSource), shows the CLI commands that check and
 * apply it again, and holds the console link behind an acknowledgement. When the list
 * could not be read it says so and holds the link the same way; when the deployment has
 * no feature platform, or no extension names host values, the popover is what it always
 * was.
 */

import React from 'react';
import { fireEvent, render, screen, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { IntlProvider } from 'react-intl';
import type { SideNavigationProps } from '@cloudscape-design/components';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import type { InstalledFeature } from '../../../types/feature-platform';

const state = vi.hoisted(() => ({
  nav: null as SideNavigationProps | null,
  features: [] as unknown[],
  loading: false,
  error: null as Error | null,
  featurePlatformOff: false,
  isAdmin: true,
}));

const STACK = 'idp-stack';
const TEMPLATE = 'https://s3.us-east-1.amazonaws.com/idp-artifacts-us-east-1/idp/0.7.1/idp-main.yaml';
const REGION = 'us-east-1';
const CHECK_COMMAND = `idp-cli upgrade check --stack-name ${STACK} --template-url ${TEMPLATE} --region ${REGION}`;

vi.mock('../../../hooks/use-user-role', () => ({
  default: () => ({ loading: false, isAdmin: state.isAdmin, isAuthor: false, isViewerOnly: !state.isAdmin, isQueueWorker: false }),
}));
vi.mock('../../../hooks/use-installed-features', () => ({
  default: () => ({ features: state.features, loading: state.loading, error: state.error, featurePlatformOff: state.featurePlatformOff }),
}));
vi.mock('../../../hooks/use-catalog-features', () => ({ default: () => ({ features: [] }) }));
vi.mock('../../../hooks/use-latest-version', () => ({
  default: () => ({ latestVersion: '0.7.1', templateUrl: TEMPLATE, isUpdateAvailable: true }),
}));
vi.mock('../../../contexts/settings', () => ({ default: () => ({ settings: { StackName: STACK, Version: '0.7.0' } }) }));
vi.mock('../../../hooks/use-inbox', () => ({ default: () => ({ unreadCount: 0 }) }));
vi.mock('../../../runtime-config', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../../runtime-config')>()),
  getRuntimeConfig: () => ({ region: 'us-east-1' }),
}));
vi.mock('@cloudscape-design/components', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@cloudscape-design/components')>()),
  SideNavigation: (props: SideNavigationProps) => {
    state.nav = props;
    return null;
  },
}));

import Navigation from '../navigation';
import UpdateStackPopoverContent, { shellWord } from '../UpdateStackPopoverContent';

const feature = (featureId: string, displayName: string, extra: Partial<InstalledFeature> = {}): InstalledFeature => ({
  featureId,
  displayName,
  installedVersion: '1.0.0',
  latestVersion: null,
  updateAvailable: false,
  stackName: `idp-feature-${featureId}`,
  stackRegion: 'us-east-1',
  stackId: null,
  uiBundlePath: `features/${featureId}/`,
  featureApiEndpoint: null,
  iconUrl: null,
  installedAt: '2026-01-01T00:00:00Z',
  installedBy: null,
  ...extra,
});

const allLinks = (items: ReadonlyArray<SideNavigationProps.Item>): SideNavigationProps.Link[] =>
  items.flatMap((i) => {
    if (i.type === 'link') return [i as SideNavigationProps.Link];
    const nested = (i as { items?: ReadonlyArray<SideNavigationProps.Item> }).items;
    return nested ? allLinks(nested) : [];
  });

/** Renders the navigation, then the Version entry's badge, and opens its popover. */
const openUpdatePopover = (): HTMLElement => {
  state.nav = null;
  render(
    <IntlProvider locale="en" defaultLocale="en">
      <MemoryRouter initialEntries={['/documents']}>
        <Navigation />
      </MemoryRouter>
    </IntlProvider>,
  );
  if (!state.nav) throw new Error('SideNavigation was not rendered');
  const version = allLinks((state.nav as SideNavigationProps).items ?? []).find((l) => l.href === '#version');
  const info = (version as { info?: React.ReactNode } | undefined)?.info;
  if (!info) throw new Error('the Version entry has no Update badge');
  const { container } = render(
    <IntlProvider locale="en" defaultLocale="en">
      {info}
    </IntlProvider>,
  );
  fireEvent.click(within(container).getByText('Update'));
  return container;
};

const consoleLink = (): HTMLElement | null => screen.queryByRole('link', { name: /Update stack in CloudFormation/ });

beforeEach(() => {
  document.body.innerHTML = '';
  state.features = [];
  state.loading = false;
  state.error = null;
  state.featurePlatformOff = false;
  state.isAdmin = true;
});

describe('the Update available popover for an Admin', () => {
  it('shows the console link as before when no extension names host values', () => {
    state.features = [feature('silent', 'Says Nothing', { hostValueSource: 'ssm', hostValues: [] }), feature('old', 'Old Extension')];
    openUpdatePopover();
    expect(consoleLink()).not.toBeNull();
    expect(consoleLink()?.getAttribute('href')).toContain(encodeURIComponent(TEMPLATE));
    expect(screen.queryByText(/host values/)).toBeNull();
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(screen.queryByText(/idp-cli/)).toBeNull();
  });

  it('lists every extension that names host values, whatever its recorded source, with the commands for this stack and template', () => {
    state.features = [
      feature('alpha', 'Alpha Pack', { hostValueSource: 'ssm', hostValues: ['UserPoolClientId', 'UserPoolId'] }),
      // Recorded as exports, but may have been switched to Parameter Store since.
      feature('beta', 'Beta Pack', { hostValueSource: 'exports', hostValues: ['KmsKeyArn'] }),
      feature('gamma', 'Gamma Pack', { hostValues: ['InputBucket'] }),
      feature('delta', 'Delta Pack'),
    ];
    openUpdatePopover();
    expect(screen.getByText('Extensions that read host values')).toBeTruthy();
    expect(screen.getByText(/does not apply these extensions again/)).toBeTruthy();
    const items = screen.getAllByRole('listitem').map((li) => li.textContent);
    expect(items).toEqual(['Alpha Pack: UserPoolClientId and UserPoolId', 'Beta Pack: KmsKeyArn', 'Gamma Pack: InputBucket']);
    expect(screen.getByText(CHECK_COMMAND)).toBeTruthy();
    expect(screen.getByText(`idp-cli deploy --stack-name ${STACK} --template-url ${TEMPLATE} --region ${REGION} --wait`)).toBeTruthy();
    expect(screen.getByText(`idp-cli upgrade reapply-extensions --stack-name ${STACK} --region ${REGION}`)).toBeTruthy();
  });

  it('holds the console link back until the acknowledgement naming the extensions is ticked', () => {
    state.features = [
      feature('alpha', 'Alpha Pack', { hostValueSource: 'ssm', hostValues: ['UserPoolId'] }),
      feature('beta', 'Beta Pack', { hostValueSource: 'exports', hostValues: ['KmsKeyArn'] }),
    ];
    openUpdatePopover();
    expect(consoleLink()).toBeNull();
    const checkbox = screen.getByRole('checkbox', {
      name: 'Update in the console anyway. Alpha Pack and Beta Pack may keep old host values until they are applied again, or the update may fail.',
    });
    fireEvent.click(checkbox);
    expect(consoleLink()).not.toBeNull();
    expect(consoleLink()?.getAttribute('href')).toContain(`stackId=${STACK}`);
  });

  it('offers no console link while the installed extensions are still being read, and says it is checking them', () => {
    state.loading = true;
    openUpdatePopover();
    expect(consoleLink()).toBeNull();
    expect(screen.getByText('Checking installed extensions')).toBeTruthy();
  });

  it('shows no loading indicator once the installed extensions are read', () => {
    openUpdatePopover();
    expect(screen.queryByText('Checking installed extensions')).toBeNull();
  });

  it('says the extensions could not be read, shows the check command, and holds the link behind the acknowledgement', () => {
    state.error = new Error('Request failed (500)');
    openUpdatePopover();
    expect(screen.getByText('Installed extensions could not be read')).toBeTruthy();
    expect(screen.getByText(CHECK_COMMAND)).toBeTruthy();
    expect(screen.queryByText(/reapply-extensions/)).toBeNull();
    expect(consoleLink()).toBeNull();
    fireEvent.click(screen.getByRole('checkbox', { name: 'Update in the console anyway.' }));
    expect(consoleLink()).not.toBeNull();
  });

  it('treats a deployment with no feature platform as having no extensions', () => {
    state.error = new Error('unknown operation: listInstalledFeatures');
    state.featurePlatformOff = true;
    openUpdatePopover();
    expect(consoleLink()).not.toBeNull();
    expect(screen.queryByText(/could not be read/)).toBeNull();
    expect(screen.queryByRole('checkbox')).toBeNull();
  });

  it('shows a user who is not an Admin neither the warning nor the link', () => {
    state.isAdmin = false;
    state.features = [feature('alpha', 'Alpha Pack', { hostValueSource: 'ssm', hostValues: ['UserPoolId'] })];
    openUpdatePopover();
    expect(consoleLink()).toBeNull();
    expect(screen.queryByText(/host values/)).toBeNull();
    expect(screen.getByText('Contact your administrator to update this deployment to the latest version.')).toBeTruthy();
  });
});

describe('the commands without a known Region', () => {
  it('leave --region out of every command', () => {
    render(
      <IntlProvider locale="en" defaultLocale="en">
        <UpdateStackPopoverContent
          versionSummary={null}
          cfnUpdateStackUrl="https://example.invalid/update"
          stackName={STACK}
          templateUrl={TEMPLATE}
          features={[feature('alpha', 'Alpha Pack', { hostValues: ['UserPoolId'] })]}
        />
      </IntlProvider>,
    );
    expect(screen.getByText(`idp-cli upgrade check --stack-name ${STACK} --template-url ${TEMPLATE}`)).toBeTruthy();
    expect(screen.getByText(`idp-cli deploy --stack-name ${STACK} --template-url ${TEMPLATE} --wait`)).toBeTruthy();
    expect(screen.getByText(`idp-cli upgrade reapply-extensions --stack-name ${STACK}`)).toBeTruthy();
  });
});

describe('shellWord', () => {
  it('leaves a stack name and an S3 template URL as they are', () => {
    expect(shellWord(STACK)).toBe(STACK);
    expect(shellWord(TEMPLATE)).toBe(TEMPLATE);
  });

  it('single-quotes a value holding shell characters', () => {
    expect(shellWord('https://x/t.yaml?a=1&b=2')).toBe(`'https://x/t.yaml?a=1&b=2'`);
    expect(shellWord(`a'b; rm`)).toBe(`'a'\\''b; rm'`);
  });
});
