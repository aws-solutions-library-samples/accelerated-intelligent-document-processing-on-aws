# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A moto UsersTable with the ``EmailIndex`` the configuration-scope lookup reads."""

_PK_SK = [
    {"AttributeName": "PK", "KeyType": "HASH"},
    {"AttributeName": "SK", "KeyType": "RANGE"},
]


def create_users_table(dynamodb, name):
    """Create the table on ``dynamodb`` (a boto3 resource) and return it."""
    return dynamodb.create_table(
        TableName=name,
        KeySchema=_PK_SK,
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
            {"AttributeName": "email", "AttributeType": "S"},
        ],
        GlobalSecondaryIndexes=[
            {
                "IndexName": "EmailIndex",
                "KeySchema": [{"AttributeName": "email", "KeyType": "HASH"}],
                "Projection": {"ProjectionType": "ALL"},
            }
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def scope_user(table, email, versions):
    """A user row restricting ``email`` to ``versions``."""
    table.put_item(
        Item={
            "PK": f"USER#{email}",
            "SK": f"USER#{email}",
            "email": email,
            "allowedConfigVersions": versions,
        }
    )
