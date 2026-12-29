// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * The page's English, with a note for the translators. `make ui-i18n-extensions` copies these
 * into the web UI's catalog, where they are translated, and writes the translations into
 * ./i18n.generated.ts, which this bundle carries. Keep each value a string literal.
 */
import type { MessageDescriptor } from './i18n.generated';

export const messages = {
  title: {
    id: 'extensions.idpDataGenerator.page.title',
    defaultMessage: 'Test Set Generator',
    description:
      "Title of the Test Set Generator extension's page: the extension's name, as the extension catalog names it in the language.",
  },
  description: {
    id: 'extensions.idpDataGenerator.page.description',
    defaultMessage: 'Generate labeled synthetic test sets · v{version}',
    description:
      "Line under the title of the Test Set Generator extension's page. {version} is the installed version of the extension, such as 0.1.21. Labeled means each document comes with its expected values.",
  },
  intro: {
    id: 'extensions.idpDataGenerator.page.intro',
    defaultMessage:
      'This extension adds synthetic test-set generation to the accelerator. Generate labeled documents (PDF + ground-truth JSON) ' +
      'from a plain-language description or an existing configuration version.',
    description:
      "First paragraph of the Test Set Generator extension's page. The accelerator is the solution. Ground-truth JSON is the file of each document's expected values. A configuration version here is a configuration profile. PDF and JSON stay as written.",
  },
  howTo: {
    id: 'extensions.idpDataGenerator.page.howTo',
    defaultMessage:
      'Start a generation from <b>Test Studio → Test Sets → Generate Test Set</b>. The resulting test set appears in the ' +
      'Test Sets list when the background job completes.',
    description:
      "Paragraph of the Test Set Generator extension's page that says where in the web UI a generation starts. Test Studio and Test Sets are screens of the web UI: write them as its navigation names them in the language. Generate Test Set is the action that generates a test set. Keep the <b></b> tags and the arrows.",
  },
  testStudioLink: {
    id: 'extensions.idpDataGenerator.page.testStudioLink',
    defaultMessage: 'Go to Test Studio → Test Sets',
    description:
      "Link on the Test Set Generator extension's page that opens the Test Sets list of Test Studio. Write Test Studio and Test Sets as the web UI's navigation names them in the language.",
  },
  seedDocsLink: {
    id: 'extensions.idpDataGenerator.page.seedDocsLink',
    defaultMessage: 'SEED generator documentation',
    description:
      "Link on the Test Set Generator extension's page to the documentation of the SEED generator, which opens in a new tab. SEED is a product name: keep it as is.",
  },
  opensInNewTab: {
    id: 'extensions.idpDataGenerator.page.opensInNewTab',
    defaultMessage: 'Opens in a new tab',
    description:
      "Read by screen readers for the icon beside the SEED documentation link on the Test Set Generator extension's page.",
  },
} satisfies Record<string, MessageDescriptor>;
