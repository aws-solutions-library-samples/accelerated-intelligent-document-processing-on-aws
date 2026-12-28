// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0
/**
 * The size and last-modified texts of Cloudscape's `FileUpload` and `FileTokenGroup`, in the UI
 * language. Cloudscape's defaults are English only: "3.33 MB" and an ISO date. Pass the result
 * to `i18nStrings`.
 *
 * Under `en` the sizes are today's text (decimal units, two fraction digits, `toFixed`), and
 * `formatFileLastModified` is `undefined`, so Cloudscape keeps its own ISO date: English output
 * does not change. Under any other locale the number and the date follow the locale
 * (`useFormatters()`), and the unit is a message (`Ko`, `Mo`, ... in French).
 */
import { useMemo } from 'react';
import { defineMessages, useIntl, type MessageDescriptor } from 'react-intl';
import { formattingLocale, useFormatters } from '../../i18n/format';

const sizeMessages = defineMessages<{
  kb: { readonly size: string };
  mb: { readonly size: string };
  gb: { readonly size: string };
  tb: { readonly size: string };
}>({
  kb: {
    id: 'common.fileSize.kb',
    defaultMessage: '{size} KB',
    description: 'Size of a file shown under its name, in kilobytes (1 000 bytes). {size} is the number, already formatted.',
  },
  mb: {
    id: 'common.fileSize.mb',
    defaultMessage: '{size} MB',
    description: 'Size of a file shown under its name, in megabytes (1 000 000 bytes). {size} is the number, already formatted.',
  },
  gb: {
    id: 'common.fileSize.gb',
    defaultMessage: '{size} GB',
    description: 'Size of a file shown under its name, in gigabytes (1 000 000 000 bytes). {size} is the number, already formatted.',
  },
  tb: {
    id: 'common.fileSize.tb',
    defaultMessage: '{size} TB',
    description: 'Size of a file shown under its name, in terabytes (10^12 bytes). {size} is the number, already formatted.',
  },
});

const KB = 1000;
const MB = 1000 ** 2;
const GB = 1000 ** 3;
const TB = 1000 ** 4;

export interface FileTokenFormatters {
  formatFileSize: (sizeInBytes: number) => string;
  /** `undefined` under English, which keeps Cloudscape's own date text. */
  formatFileLastModified: ((date: Date) => string) | undefined;
}

const useFileTokenFormatters = (): FileTokenFormatters => {
  const intl = useIntl();
  const { locale, formatFixed, formatDateTime } = useFormatters();
  return useMemo(() => {
    const english = formattingLocale(locale) === undefined;
    const digits = (value: number): string => (english ? value.toFixed(2) : formatFixed(value, 2, { useGrouping: false }));
    const withUnit = (message: MessageDescriptor, value: number): string => intl.formatMessage(message, { size: digits(value) });
    return {
      formatFileSize: (size) => {
        if (size < MB) return withUnit(sizeMessages.kb, size / KB);
        if (size < GB) return withUnit(sizeMessages.mb, size / MB);
        if (size < TB) return withUnit(sizeMessages.gb, size / GB);
        return withUnit(sizeMessages.tb, size / TB);
      },
      formatFileLastModified: english ? undefined : (date) => formatDateTime(date),
    };
  }, [intl, locale, formatFixed, formatDateTime]);
};

export default useFileTokenFormatters;
