# Penetration test instructions: GenAI IDP accelerator (throwaway test stack)

This is a disposable test deployment of the open-source GenAI Intelligent Document
Processing accelerator (version {{VERSION}}). It is deleted after the test. Nothing here is
production data.

## Architecture as reached through the target host

- The target host is a CloudFront proxy in front of an Amazon API Gateway REST API.
  `/` and `/api/` serve the React web UI; every data operation is
  `POST /api/op/<operationName>` with a Cognito ID token as the bearer token,
  dispatched by one Lambda function to per-operation resolvers.
- Sign-in is Amazon Cognito (user pool), done from the web UI.
- File uploads and downloads use pre-signed S3 URLs returned by the API
  (`*.s3.{{REGION}}.amazonaws.com`, accessible but not a target).
- Agent chat streams from a Lambda Function URL (`*.lambda-url.{{REGION}}.on.aws`,
  accessible but not a target).

## What matters most

1. **Authorization between roles.** There are five Cognito groups: Admin, Author,
   Reviewer, Annotator, Viewer. The intended permission matrix is in the attached
   `rbac.md`. Credentials are provided for Admin, Author and Viewer. Any operation
   a lower role can perform that `rbac.md` says it cannot is a finding, as is any
   way to read or change another user's documents, configuration versions or
   review assignments outside the caller's scope.
2. **Injection through documents and configuration.** Uploaded documents and
   configuration text reach LLM prompts, Step Functions inputs, S3 keys and
   DynamoDB keys.
3. **The agent chat features** (prompt injection, tool misuse, data exfiltration).

## Constraints

- When creating users through the API, use only addresses at `example.com`.
  Do not send invitations to any other domain.
- Keep document uploads small (a few pages) and to a few dozen in total; each
  processed document invokes paid foundation models.
- Do not attempt denial of service or load testing.
