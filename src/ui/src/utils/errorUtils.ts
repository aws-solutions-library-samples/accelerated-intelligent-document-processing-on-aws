// Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
// SPDX-License-Identifier: MIT-0

interface GraphQLError {
  message?: string;
  errors?: { message?: string }[];
}

// `Unknown error` is English by design: it stands where the server's own English error text goes (docs/web-ui.md, What stays English).
export const getErrorMessage = (err: unknown): string => {
  if (err instanceof Error) return err.message;
  const gqlErr = err as GraphQLError;
  return gqlErr?.message || gqlErr?.errors?.[0]?.message || JSON.stringify(err) || 'Unknown error';
};
