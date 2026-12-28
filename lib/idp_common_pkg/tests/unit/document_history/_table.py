# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""A moto tracking table (``PK``/``SK`` strings) for the history suites."""

import boto3

REGION = "us-east-1"
TRACKING_TABLE = "tracking-test"


def create_tracking_table(name: str = TRACKING_TABLE):
    ddb = boto3.resource("dynamodb", region_name=REGION)
    return ddb.create_table(
        TableName=name,
        KeySchema=[
            {"AttributeName": "PK", "KeyType": "HASH"},
            {"AttributeName": "SK", "KeyType": "RANGE"},
        ],
        AttributeDefinitions=[
            {"AttributeName": "PK", "AttributeType": "S"},
            {"AttributeName": "SK", "AttributeType": "S"},
        ],
        BillingMode="PAY_PER_REQUEST",
    )


def put_row(table, object_key: str, expires_after=None) -> None:
    item = {"PK": f"doc#{object_key}", "SK": "none", "ObjectKey": object_key}
    if expires_after is not None:
        item["ExpiresAfter"] = expires_after
    table.put_item(Item=item)


def history_items(table, object_key: str) -> list[dict]:
    from boto3.dynamodb.conditions import Key

    return table.query(
        KeyConditionExpression=Key("PK").eq(f"doc#{object_key}")
        & Key("SK").begins_with("hist#")
    )["Items"]
