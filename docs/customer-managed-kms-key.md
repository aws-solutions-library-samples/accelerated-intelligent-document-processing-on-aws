---
title: "Customer Managed KMS Key"
description: "Encrypting a new deployment's data with a KMS key you supply, and the key policy it needs"
---

Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
SPDX-License-Identifier: MIT-0

# Customer Managed KMS Key

By default a deployment creates one AWS KMS key, `CustomerManagedEncryptionKey`,
and encrypts its data at rest with it: the S3 buckets, the DynamoDB tables, the SQS
queues, the SNS topics, the CloudWatch log groups, the Secrets Manager secrets and
the nested stacks' resources. If your organisation requires that all data at rest
uses a centrally managed key, you can supply your own key instead with the
`CustomerManagedKmsKeyArn` parameter when you create the stack. The stack then
creates no key, and every resource that would have used the stack's key uses
yours.

## Supplying a key

Set `CustomerManagedKmsKeyArn` to the key's ARN when you create the stack, for
example with the IDP CLI:

```bash
idp-cli deploy \
    --stack-name my-idp-stack \
    --admin-email your.email@example.com \
    --parameters "CustomerManagedKmsKeyArn=arn:aws:kms:us-east-1:111122223333:key/1234abcd-12ab-34cd-56ef-1234567890ab" \
    --wait
```

In the CloudFormation console the parameter is in the **Advanced - Encryption (new
stacks only)** group. The value must be a key ARN (`arn:<partition>:kms:<region>:<account>:key/<key-id>`),
not an alias, and a multi-Region key (`mrk-…`) is accepted. Leave it empty to have
the stack create and manage its own key, which is the default.

The stack checks the key before anything uses it, and refuses to create if the key:

- is not in the stack's account and Region;
- is an AWS managed key rather than a customer managed key;
- is not a symmetric (`SYMMETRIC_DEFAULT`) encrypt-and-decrypt key;
- is not enabled (for example disabled, or pending deletion);
- cannot be described by the stack, which usually means its key policy does not let
  the account's IAM principals use it.

## The key policy the key needs

The stack's roles are granted the KMS actions they need on your key through their
IAM policies, scoped to the key's ARN, exactly as they are on the key the stack
would have created. For those IAM grants to take effect, and for the AWS services
that use the key on the stack's behalf, the key policy must contain the statements
below. They are the statements of the key policy the stack gives its own key.
Replace `111122223333` with your account ID; in AWS GovCloud (US) the partition is
`aws-us-gov`, and in the China Regions the service principals end in
`amazonaws.com.cn`.

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Sid": "Enable IAM User Permissions",
      "Effect": "Allow",
      "Principal": { "AWS": "arn:aws:iam::111122223333:root" },
      "Action": "kms:*",
      "Resource": "*"
    },
    {
      "Sid": "Allow DynamoDB to use the key",
      "Effect": "Allow",
      "Principal": { "Service": "dynamodb.amazonaws.com" },
      "Action": ["kms:Encrypt", "kms:Decrypt", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:DescribeKey"],
      "Resource": "*"
    },
    {
      "Sid": "Allow CloudWatch Logs to use the key",
      "Effect": "Allow",
      "Principal": { "Service": "logs.amazonaws.com" },
      "Action": ["kms:Encrypt", "kms:Decrypt", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:DescribeKey"],
      "Resource": "*"
    },
    {
      "Sid": "Allow CloudWatch Alarms to use the key for SNS",
      "Effect": "Allow",
      "Principal": { "Service": "cloudwatch.amazonaws.com" },
      "Action": ["kms:Decrypt", "kms:GenerateDataKey*"],
      "Resource": "*"
    },
    {
      "Sid": "Allow CloudFront to read the Web UI bucket",
      "Effect": "Allow",
      "Principal": { "Service": "cloudfront.amazonaws.com" },
      "Action": "kms:Decrypt",
      "Resource": "*",
      "Condition": {
        "ArnLike": { "AWS:SourceArn": "arn:aws:cloudfront::111122223333:distribution/*" }
      }
    },
    {
      "Sid": "Allow S3 Vectors indexing service to use the key",
      "Effect": "Allow",
      "Principal": { "Service": "indexing.s3vectors.amazonaws.com" },
      "Action": ["kms:Encrypt", "kms:Decrypt", "kms:ReEncrypt*", "kms:GenerateDataKey*", "kms:DescribeKey"],
      "Resource": "*"
    }
  ]
}
```

The S3 Vectors statement is needed whenever the document knowledge base is
created with `KnowledgeBaseVectorStore` set to `S3_VECTORS`, which is the default.
Without it the knowledge base's vector index cannot be created and the stack
rolls back, with an `AccessDeniedException` from `CreateIndex` naming
`indexing.s3vectors.amazonaws.com` on the `S3VectorBucketAndIndexG2` resource of the
knowledge base's nested stack. You can leave it out only when the knowledge base
is disabled or uses OpenSearch Serverless.

The same statement is needed when `SectionVectorSearch` is `ENABLED`, because the
[section search](section-search.md) bucket and index are encrypted with the same
key. Without it the `SectionVectorIndex` resource of the root stack fails to create
with the same `AccessDeniedException`.

The CloudFront statement is needed whenever `WebUIHosting` is `CloudFront`, which
is the default. The web UI bucket is encrypted with the deployment's key, and the
CloudFront distribution reads it through origin access control, so the
distribution must be allowed to call `kms:Decrypt` on the key; see
[Restrict access to an Amazon S3 origin](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-restricting-access-to-s3.html#oac-permissions-sse-kms)
in the CloudFront Developer Guide. The statement is scoped to the distributions in
your account rather than to the stack's distribution because the distribution does
not exist until the stack creates it; the web UI bucket's own bucket policy is what
limits reads to the stack's distribution. Once the stack exists you can narrow the
condition to `StringEquals` on the distribution's ARN, which is
`arn:aws:cloudfront::111122223333:distribution/<id>`, with the id of the
distribution whose domain name is in the stack's web UI URL output. The key the
stack creates when you supply none carries the same statement, scoped the same
way, and cannot be narrowed: the distribution's origin is the web UI bucket, which
is encrypted with that key, so naming the distribution in the key's policy would
make the key wait for the distribution and the distribution for the key. With
`WebUIHosting` set to `APIGateway` the statement is not needed: the role API
Gateway reads the bucket with is granted `kms:Decrypt` through IAM. A headless
deployment has no web UI, and its template's key policy has no CloudFront
statement.

A custom resource, `CustomerManagedKmsKeyCloudFrontGrantCheck`, reads your key
policy once the distribution exists and, if no statement lets the distribution
decrypt, fails the stack operation with a message giving the statement to add,
before the web UI is built into the bucket. Without the statement the stack would
otherwise deploy and the web UI would answer every request with HTTP 403. The check
refuses only when it is sure: if the stack cannot read the key policy
(`kms:GetKeyPolicy`), or a statement could grant the access under a condition the
check does not evaluate (it evaluates `aws:SourceArn` and `aws:SourceAccount` with
the string and ARN operators), it lets the operation continue and logs why, at
`WARNING`, so the line is in the function's log group at the stack's default
`LogLevel` of `WARN`. If the web UI answers 403 after a deployment that passed
the check, look there first. It does not read KMS grants.

The first statement is the default key policy AWS KMS gives a new key. It delegates
access to IAM, so an IAM policy in the account can grant use of the key; without
it the roles' grants do nothing. If your key policy instead grants key use to named
principals only, the deployment fails with access-denied errors on its first write.
The principal that deploys the stack, or the CloudFormation service role it
deploys with, uses the key too while it creates the encrypted resources; with the
first statement in place an IAM grant of the KMS actions on the key is enough, and
the [example service role](https://github.com/aws-solutions-library-samples/accelerated-intelligent-document-processing-on-aws/blob/develop/iam-roles/cloudformation-management/README.md)
already has one.
The CloudWatch Alarms statement is what lets an alarm publish to the stack's
encrypted alerts topic: without it every alarm still changes state, but no
notification is delivered.

## Changing the key after the stack is created

The key is chosen when the stack is created, and an update cannot change it. Data
already written stays encrypted with the key it was written with, so pointing the
stack at another key would leave that data unreadable to the application, whose
roles would lose their grant on the old key. A custom resource in the template,
`CustomerManagedKmsKeyCheckG2`, refuses each of these updates, and CloudFormation
rolls the update back:

| Update | What happens |
|---|---|
| Setting `CustomerManagedKmsKeyArn` on an existing stack that has its own key, including a stack created before the parameter existed | Refused. No resource is re-encrypted and the stack's own key is kept. |
| Clearing `CustomerManagedKmsKeyArn` on a stack created with a supplied key | Refused before the stack creates a key of its own. |
| Changing it from one key to another | Refused. |
| Updating the stack with the same value, or leaving it out with `idp-cli`, which keeps each parameter's previous value | Nothing changes. |

Every resource that uses the key waits for the check, so a refused update fails
before anything is re-encrypted. Note that a CloudFormation update made outside
`idp-cli` that does not pass the parameter takes its default, the empty value,
rather than the previous one; on a stack created with a supplied key that is the
"clearing" case above, and it is refused. Pass the parameter with
`UsePreviousValue`, or use `idp-cli`, which does.

The same refusals apply on the upgrade from 0.6.18 or earlier. There the check is a
renamed resource that the update creates, so it has no previous value to compare with;
on a stack created with a supplied key it reads the key the stack's tracking table is
encrypted with (`dynamodb:DescribeTable`) and refuses an empty value or a different
key, and if it cannot read that key it refuses the update too.

`idp-cli deploy` refuses a changed value itself, before calling CloudFormation or
Terraform, and says why.

To move a deployment to a different key, deploy a new stack with the new key.

## What happens when the stack is deleted

A supplied key belongs to you: the stack did not create it and never deletes or
schedules it for deletion. The retained buckets' data stays encrypted with it, so
keep the key while any of that data is needed. `idp-cli delete` names the key and
says it is yours; it does not print the steps for scheduling a key's deletion that
it prints for a key the stack created (see [The retained KMS key](./idp-cli.md#the-retained-kms-key)).

## Terraform

The Terraform module carries the same variable, `customer_managed_kms_key_arn`, with
the same pattern, and creates no key when it is set. `idp-cli deploy --terraform`
refuses a changed value on an existing deployment at plan time, and setting it on
an existing deployment would plan the deletion of the deployment's key, which the
plan guard refuses. Terraform has no rollback, so apply a change to this variable
only through `idp-cli`. Under Terraform the key check runs alongside the resources
that use the key rather than before them, so on a new Terraform deployment a key
the check would refuse fails those resources too, and the apply stops part-way;
correct the key and apply again. See [Terraform](./terraform.md).

## Limits

- The key must be in the stack's account and Region. A key in another account is
  refused by the check.
- One key encrypts everything. A key per service (logs, queues, tables, buckets) is
  not supported.
- The keys a deployment uses for other purposes are unchanged: the optional bastion
  host's EBS key, and the keys given by `ArtifactsBucketKmsKeyArn` and
  `ReportingBucketKmsKeyArn` for buckets you bring.
- A few resources do not use the deployment's key whichever key that is, and
  supplying one does not change them. They are listed, with the reason for each,
  under [Exceptions](#exceptions).

## Exceptions

Every S3 bucket and CloudWatch log group the main stack and its nested stacks own
is encrypted with the deployment's key except the ones below. That includes the
nested stacks a deployment creates only when an option is on: the document
knowledge base (`DOCUMENTKB`) and the Feature Platform (`FeaturePlatformStack`),
whose functions, the install hooks included, each log to a group the stack creates
with the key and `LogRetentionDays`.
`scripts/tests/test_bucket_encryption.py` and
`scripts/tests/test_log_group_encryption.py` fail when a bucket or log group is
added without the key and is not one of them, and the second also fails when the
main template gains a nested stack the gate does not cover.

| Resource | Encryption | Why |
|---|---|---|
| `LoggingBucket` | S3-managed (`AES256`) | It receives the S3 server access logs of the stack's other buckets and the CloudFront standard logs. Amazon S3 requires a server access log destination bucket to use SSE-S3, and with SSE-KMS it might deliver log objects encrypted with a key you cannot access ([Enabling Amazon S3 server access logging](https://docs.aws.amazon.com/AmazonS3/latest/userguide/enable-server-access-logging.html)). |
| `ImageBootstrapLogGroup` | CloudWatch Logs default encryption | The log group of the stack's image bootstrap function, which also answers the stack-name check (`ImageBootstrapPreflight`) and the creation-time key check (`CustomerManagedKmsKeyCheckG2`). The deployment's key waits for both checks, so that a stack name that is too long, or a refused key change, fails before the stack creates a key it would keep after the rollback, and a log group encrypted with the key would have to wait for the key in turn. At `LogLevel` `INFO` or `DEBUG` it logs the request event without its `ResponseURL`, the verdict of each check (the stack name and the supplied key's ARN), the image digests copied and the names of stacks importing an export that changes; at the default `WARN` it logs a refused key change and errors. The CloudFront decrypt-grant check (`CustomerManagedKmsKeyCloudFrontGrantCheck`) runs on a function of its own, `CustomerManagedKmsKeyGrantCheckFunction`, whose log group uses the key. |

The Feature Platform's installed-features table uses the deployment's key, as
every other table of the deployment does; an upgrade re-encrypts it in place,
keeping the table and its items. Installable feature stacks and the sample
stacks own their own buckets, tables and log groups; which of their log groups
use the key is recorded per stack in
`scripts/tests/test_log_group_encryption.py`.

## Upgrading a stack created before the web UI bucket used the key

Updating an existing stack to a release that encrypts the web UI bucket and the
remaining log groups with the deployment's key changes them in place; no resource
is replaced and no data is re-encrypted.

- The web UI bucket's default encryption changes to SSE-KMS. The update runs the
  web UI deployment, which uploads the bundle the release published and so
  overwrites the objects whose names it reuses, such as `index.html`, with SSE-KMS
  copies. The earlier build's hashed assets under `assets/` (for example
  `assets/index-<hash>.js`) have names the new bundle does not reuse, so the
  deployment copies each one that is not under the deployment's key onto itself
  with the key. It deletes none of them, because a browser tab opened before the
  update still loads them. Once a deployment has done this with every copy
  succeeding,
  it writes a marker object, `assets/.encrypted-` followed by the first 16
  hexadecimal characters of the SHA-256 of the key ARN, and later deployments skip
  the check; delete the marker to make the next deployment check again. Each SSE-S3 original remains as a noncurrent version
  until the bucket's lifecycle rule expires it, 30 days after the update; delete
  those versions sooner if you need every stored version under the key.
  Extension bundles under `features/` keep S3-managed encryption, which stays
  readable, until each extension's next update rewrites its own. An object an
  older build wrote at the root of the bucket that the current bundle no longer
  contains also keeps it; list any with
  `aws s3api list-objects-v2 --bucket <web UI bucket> --query "Contents[].Key"`
  and compare against the current bundle's `index.html` and `assets/`.
- Functions that used Lambda's automatically created
  `/aws/lambda/<function name>` log group now log to a log group the stack creates,
  with the key and the stack's `LogRetentionDays`. Their earlier
  `/aws/lambda/<function name>` groups are not deleted by the update and keep no
  retention; delete them by hand if you do not need their logs. They are the
  groups of these functions, named `/aws/lambda/` followed by the function's name:
  - in the main stack, `InitializeConcurrencyTableLambda`,
    `DashboardMergerFunction` and `TestSetBucketNotificationFunction`;
  - in the document knowledge base stack (`DOCUMENTKB`), when it is deployed,
    `GetAdjustedStackNameFunction`, `GetSeedUrlsFunction`,
    `StartIngestionJobFunction`, and `CreateOSSIndexLambdaFunction` or
    `S3VectorManagerFunction` depending on the vector store;
  - in the Feature Platform stack (`FeaturePlatformStack`), when it is deployed,
    the install hooks `RegisterFeatureFunction`, `RegisterFeatureHooksFunction`
    and `ApplyFeatureConfigPresetFunction`.
- **A stack created with a supplied key and `WebUIHosting` set to `CloudFront`
  needs the CloudFront statement above in the key policy before the update.**
  Without it `CustomerManagedKmsKeyCloudFrontGrantCheck` fails the update, which
  rolls back, rather than leaving the web UI unreadable.
- Installed features copy their UI bundles into the web UI bucket. A feature stack
  built from this release grants its UI deployer the key actions it needs; a
  feature stack installed from an earlier release fails to copy its bundle the
  next time that feature stack itself is updated, until it is updated to a release
  that has the grant. Bundles already copied stay readable.
