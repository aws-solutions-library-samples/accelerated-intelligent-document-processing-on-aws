"""Offline tests for the data family's hand mappings (aws_mappers_data)."""

from __future__ import annotations

import json
import re

import pytest
from idp_tf import aws_mappers_data, mapper_registry
from idp_tf.awscc_schema import AwsccSchema, awscc_type_name
from idp_tf.cli import VENDORED_SCHEMA
from idp_tf.translate import TranslationError, Translator


@pytest.fixture(scope="module")
def schema() -> AwsccSchema:
    return AwsccSchema(VENDORED_SCHEMA)


def translate(resources: dict, schema: AwsccSchema, **extra) -> tuple[Translator, str]:
    template = {
        "Parameters": {
            "KeyArn": {"Type": "String"},
            "Prefixes": {"Type": "String", "Default": ""},
            "Freq": {"Type": "String", "Default": "daily"},
        },
        "Conditions": {
            "On": {"Fn::Equals": [{"Ref": "Freq"}, "daily"]},
            "HasPrefixes": {"Fn::Not": [{"Fn::Equals": [{"Ref": "Prefixes"}, ""]}]},
        },
        "Resources": resources,
        **extra,
    }
    tr = Translator(template, schema)
    return tr, tr.render()["main.tf"]


def block_of(hcl_text: str, header: str) -> str:
    """The text of the resource block opening with ``header``."""
    start = hcl_text.index(header)
    depth = 0
    for i in range(start, len(hcl_text)):
        if hcl_text[i] == "{":
            depth += 1
        elif hcl_text[i] == "}":
            depth -= 1
            if depth == 0:
                return hcl_text[start : i + 1]
    raise AssertionError(header)


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def lowercase(resources: dict) -> dict:
    return {
        "GetLowercase": {
            "Type": "Custom::GetLowercase",
            "Properties": {
                "ServiceToken": "arn:aws:lambda:us-east-1:111122223333:function:f",
                "InputString": {"Ref": "AWS::StackName"},
            },
        },
        **resources,
    }


def role(name: str = "CrawlerRole") -> dict:
    return {
        name: {
            "Type": "AWS::IAM::Role",
            "Properties": {
                "AssumeRolePolicyDocument": {
                    "Version": "2012-10-17",
                    "Statement": [
                        {
                            "Effect": "Allow",
                            "Principal": {"Service": "glue.amazonaws.com"},
                            "Action": "sts:AssumeRole",
                        }
                    ],
                }
            },
        }
    }


GLUE = lowercase(
    {
        **role(),
        "ReportingDatabase": {
            "Type": "AWS::Glue::Database",
            "Properties": {
                "CatalogId": {"Ref": "AWS::AccountId"},
                "DatabaseInput": {
                    "Name": {"Fn::Sub": "${GetLowercase.Lowercase}-reporting-db"},
                    "Description": "Database for evaluation results",
                },
            },
        },
        "MeteringTable": {
            "Type": "AWS::Glue::Table",
            "Properties": {
                "CatalogId": {"Ref": "AWS::AccountId"},
                "DatabaseName": {"Ref": "ReportingDatabase"},
                "TableInput": {
                    "Name": "metering",
                    "Description": "Metering",
                    "TableType": "EXTERNAL_TABLE",
                    "Parameters": {
                        "classification": "parquet",
                        "projection.date.type": "date",
                        "storage.location.template": {
                            "Fn::Sub": ["s3://b/m/date=${date}/", {"date": "${date}"}]
                        },
                    },
                    "StorageDescriptor": {
                        "Location": "s3://b/m/",
                        "InputFormat": "in.Format",
                        "OutputFormat": "out.Format",
                        "Compressed": True,
                        "SerdeInfo": {"SerializationLibrary": "serde.Lib"},
                        "Columns": [
                            {"Name": "a", "Type": "string", "Comment": "first"},
                            {"Name": "b", "Type": "double"},
                        ],
                    },
                    "PartitionKeys": [{"Name": "date", "Type": "string"}],
                },
            },
        },
        "CrawlerSecurity": {
            "Type": "AWS::Glue::SecurityConfiguration",
            "Properties": {
                "Name": {"Fn::Sub": "${AWS::StackName}-sec"},
                "EncryptionConfiguration": {
                    "S3Encryptions": [
                        {"S3EncryptionMode": "SSE-KMS", "KmsKeyArn": {"Ref": "KeyArn"}}
                    ]
                },
            },
        },
        "Crawler": {
            "Type": "AWS::Glue::Crawler",
            "Properties": {
                "Name": {"Fn::Sub": "${AWS::StackName}-crawler"},
                "Description": "Crawler",
                "Role": {"Fn::GetAtt": ["CrawlerRole", "Arn"]},
                "DatabaseName": {"Ref": "ReportingDatabase"},
                "CrawlerSecurityConfiguration": {"Ref": "CrawlerSecurity"},
                "Targets": {"S3Targets": [{"Path": "s3://b/sections/"}]},
                "SchemaChangePolicy": {
                    "UpdateBehavior": "UPDATE_IN_DATABASE",
                    "DeleteBehavior": "LOG",
                },
                "TablePrefix": "sections_",
                "Configuration": '{"Version": 1.0}\n',
                "Schedule": {
                    "Fn::If": [
                        "On",
                        {"ScheduleExpression": "cron(0 1 * * ? *)"},
                        {"Ref": "AWS::NoValue"},
                    ]
                },
            },
        },
    }
)


def test_glue_database(schema):
    _, out = translate(GLUE, schema)
    db = squash(
        block_of(out, 'resource "aws_glue_catalog_database" "reporting_database"')
    )
    assert "catalog_id = local.pseudo.account_id" in db
    assert (
        'name = "${jsondecode(aws_lambda_invocation.get_lowercase.result)'
        '.Data.Lowercase}-reporting-db"' in db
    )
    assert 'description = "Database for evaluation results"' in db
    # The name comes from GetLowercase of the stack name: kept, not force-new.
    assert "ignore_changes = [name]" in db


def test_glue_table(schema):
    _, out = translate(GLUE, schema)
    t = squash(block_of(out, 'resource "aws_glue_catalog_table" "metering_table"'))
    for line in (
        "catalog_id = local.pseudo.account_id",
        # Ref of the database is its name.
        "database_name = aws_glue_catalog_database.reporting_database.name",
        'name = "metering"',
        'description = "Metering"',
        'table_type = "EXTERNAL_TABLE"',
        '"classification" = "parquet"',
        '"projection.date.type" = "date"',
        '"storage.location.template" = "s3://b/m/date=${"$${date}"}/"',
        'location = "s3://b/m/"',
        'input_format = "in.Format"',
        'output_format = "out.Format"',
        "compressed = true",
        'ser_de_info { serialization_library = "serde.Lib" }',
        'columns { name = "a" type = "string" comment = "first" }',
        'columns { name = "b" type = "double" }',
        'partition_keys { name = "date" type = "string" }',
    ):
        assert line in t, line
    assert "lifecycle" not in t


def test_glue_security_configuration(schema):
    _, out = translate(GLUE, schema)
    s = squash(
        block_of(out, 'resource "aws_glue_security_configuration" "crawler_security"')
    )
    assert 'name = "${var.stack_name}-sec"' in s
    assert (
        's3_encryption { s3_encryption_mode = "SSE-KMS" kms_key_arn = var.key_arn }'
        in s
    )
    # Required by the provider, unset in the template: empty (DISABLED) and kept.
    assert "cloudwatch_encryption {}" in s
    assert "job_bookmarks_encryption {}" in s
    assert (
        "ignore_changes = [encryption_configuration[0].cloudwatch_encryption, "
        "encryption_configuration[0].job_bookmarks_encryption]" in s
    )


def test_glue_security_configuration_refuses_two_s3_encryptions(schema):
    res = dict(GLUE)
    sec = res["CrawlerSecurity"]["Properties"]["EncryptionConfiguration"]
    res["CrawlerSecurity"] = {
        "Type": "AWS::Glue::SecurityConfiguration",
        "Properties": {
            "Name": "x",
            "EncryptionConfiguration": {
                "S3Encryptions": sec["S3Encryptions"] * 2,
            },
        },
    }
    with pytest.raises(TranslationError, match="exactly one s3_encryption"):
        translate(res, schema)


def test_glue_crawler(schema):
    _, out = translate(GLUE, schema)
    c = squash(block_of(out, 'resource "aws_glue_crawler" "crawler"'))
    for line in (
        'name = "${var.stack_name}-crawler"',
        'description = "Crawler"',
        # AWSCC_PROPERTY_FIXUPS role_name: Glue stores the role's name.
        "role = aws_iam_role.crawler_role.name",
        "database_name = aws_glue_catalog_database.reporting_database.name",
        "security_configuration = aws_glue_security_configuration.crawler_security.name",
        's3_target { path = "s3://b/sections/" }',
        'schema_change_policy { update_behavior = "UPDATE_IN_DATABASE" '
        'delete_behavior = "LOG" }',
        'table_prefix = "sections_"',
        'configuration = "{\\"Version\\": 1.0}\\n"',
        'schedule = (local.c_on ? "cron(0 1 * * ? *)" : null)',
    ):
        assert line in c, line


def test_glue_crawler_schedule_takes_only_its_expression(schema):
    res = dict(GLUE)
    props = dict(res["Crawler"]["Properties"])
    props["Schedule"] = {"ScheduleExpression": "x", "Other": "y"}
    res["Crawler"] = {"Type": "AWS::Glue::Crawler", "Properties": props}
    with pytest.raises(TranslationError, match="expected only ScheduleExpression"):
        translate(res, schema)


def test_glue_crawler_name_is_generated_when_unset(schema):
    res = dict(GLUE)
    props = {k: v for k, v in res["Crawler"]["Properties"].items() if k != "Name"}
    res["Crawler"] = {"Type": "AWS::Glue::Crawler", "Properties": props}
    _, out = translate(res, schema)
    c = squash(block_of(out, 'resource "aws_glue_crawler" "crawler"'))
    assert 'name = "${substr("${var.stack_name}-Crawler", 0, 246)}' in c
    # Adopted from awscc: the name Cloud Control generated is kept.
    assert "ignore_changes = [name]" in c


OSS = {
    "AdjustedStackName": {
        "Type": "Custom::GetLowercase",
        "Properties": {
            "ServiceToken": "arn:aws:lambda:us-east-1:111122223333:function:f",
            "InputString": {"Ref": "AWS::StackName"},
        },
    },
    "OSSCollection": {
        "Type": "AWS::OpenSearchServerless::Collection",
        "Condition": "On",
        "DependsOn": "OSSEncryptionPolicy",
        "Properties": {
            "Name": {"Fn::Sub": "${AdjustedStackName.OutputString}"},
            "Type": "VECTORSEARCH",
            "Description": "collection",
        },
    },
    "OSSEncryptionPolicy": {
        "Type": "AWS::OpenSearchServerless::SecurityPolicy",
        "Condition": "On",
        "Properties": {
            "Name": {"Fn::Sub": "${AdjustedStackName.OutputString}"},
            "Type": "encryption",
            "Description": "enc",
            "Policy": {
                "Fn::Sub": [
                    '{"Rules":[{"Resource":["collection/${C}"]}],"AWSOwnedKey":true}',
                    {"C": {"Fn::Sub": "${AdjustedStackName.OutputString}"}},
                ]
            },
        },
    },
    "OSSDataAccessPolicy": {
        "Type": "AWS::OpenSearchServerless::AccessPolicy",
        "Condition": "On",
        "Properties": {
            "Name": "fixed-name",
            "Type": "data",
            "Policy": '[{"Rules": [], "Principal": ["x"]}]',
        },
    },
}


def test_oss_collection(schema):
    tr, out = translate(
        OSS,
        schema,
        Outputs={
            "Id": {"Value": {"Ref": "OSSCollection"}},
            "Arn": {"Value": {"Fn::GetAtt": ["OSSCollection", "Arn"]}},
            "Endpoint": {
                "Value": {"Fn::GetAtt": ["OSSCollection", "CollectionEndpoint"]}
            },
            "Dash": {"Value": {"Fn::GetAtt": ["OSSCollection", "DashboardEndpoint"]}},
        },
    )
    c = squash(
        block_of(out, 'resource "aws_opensearchserverless_collection" "oss_collection"')
    )
    assert "count = local.c_on ? 1 : 0" in c
    assert (
        'name = "${jsondecode(aws_lambda_invocation.adjusted_stack_name.result)'
        '.Data.OutputString}"' in c
    )
    assert 'type = "VECTORSEARCH"' in c
    assert 'description = "collection"' in c
    # STABLE_CUSTOM_OUTPUTS: the key keeps the awscc path's name.
    key = squash(block_of(out, 'resource "terraform_data" "oss_collection_name_key"'))
    assert "custom-resource:AdjustedStackName.OutputString" in key
    assert "ignore_changes = [name]" in c
    assert (
        "replace_triggered_by = [terraform_data.oss_collection_name_key[count.index]]"
        in c
    )
    # Tags update in place in the provider: no create-only tags rule.
    assert "tags" not in c
    outputs = tr.render()["outputs.tf"]
    for attr in ("id", "arn", "collection_endpoint", "dashboard_endpoint"):
        assert f"one(aws_opensearchserverless_collection.oss_collection[*].{attr})" in (
            outputs
        )


def test_oss_policies(schema):
    _, out = translate(OSS, schema)
    enc = squash(
        block_of(
            out,
            'resource "aws_opensearchserverless_security_policy" "oss_encryption_policy"',
        )
    )
    assert 'type = "encryption"' in enc
    assert 'description = "enc"' in enc
    assert "policy = " in enc and "AWSOwnedKey" in enc
    # The name is GetLowercase of the stack name: kept rather than force-new.
    assert "ignore_changes = [name]" in enc
    data = squash(
        block_of(
            out,
            'resource "aws_opensearchserverless_access_policy" "oss_data_access_policy"',
        )
    )
    assert 'name = "fixed-name"' in data
    assert 'type = "data"' in data
    assert 'policy = "[{\\"Rules\\": [], \\"Principal\\": [\\"x\\"]}]"' in data
    # A literal name is a real template choice: a change replaces, as in
    # CloudFormation, so only the description the index custom resource writes
    # at run time is kept.
    assert "lifecycle { ignore_changes = [description] }" in data


def test_oss_policy_ref_is_its_name(schema):
    tr, _ = translate(OSS, schema)
    tr.begin("x")
    assert tr.ref("OSSDataAccessPolicy") == (
        "one(aws_opensearchserverless_access_policy.oss_data_access_policy[*].name)"
    )


KB = {
    **role("KnowledgeBaseServiceRole"),
    "Coll": {
        "Type": "AWS::OpenSearchServerless::Collection",
        "Properties": {"Name": "coll", "Type": "VECTORSEARCH"},
    },
    "KnowledgeBaseOpenSearchNative": {
        "Type": "AWS::Bedrock::KnowledgeBase",
        "Properties": {
            "Description": "kb",
            "Name": {"Fn::Sub": "${AWS::StackName}-OpenSearchServerless"},
            "RoleArn": {"Fn::GetAtt": ["KnowledgeBaseServiceRole", "Arn"]},
            "KnowledgeBaseConfiguration": {
                "Type": "VECTOR",
                "VectorKnowledgeBaseConfiguration": {
                    "EmbeddingModelArn": {
                        "Fn::Sub": "arn:${AWS::Partition}:bedrock:${AWS::Region}::"
                        "foundation-model/m"
                    }
                },
            },
            "StorageConfiguration": {
                "Type": "OPENSEARCH_SERVERLESS",
                "OpensearchServerlessConfiguration": {
                    "CollectionArn": {"Fn::GetAtt": ["Coll", "Arn"]},
                    "FieldMapping": {
                        "MetadataField": "meta",
                        "TextField": "text",
                        "VectorField": "vec",
                    },
                    "VectorIndexName": "idx",
                },
            },
        },
    },
    "GetSeedUrls": {
        "Type": "Custom::GetSeedUrls",
        "Properties": {
            "ServiceToken": "arn:aws:lambda:us-east-1:111122223333:function:f",
            "WebCrawlerURLs": "https://example.com",
        },
    },
    "S3DataSource": {
        "Type": "AWS::Bedrock::DataSource",
        "Properties": {
            "DataDeletionPolicy": "RETAIN",
            "DataSourceConfiguration": {
                "Type": "S3",
                "S3Configuration": {
                    "BucketArn": {"Fn::Sub": "arn:${AWS::Partition}:s3:::bucket"},
                    "InclusionPrefixes": {
                        "Fn::If": [
                            "HasPrefixes",
                            {"Fn::Split": [",", {"Ref": "Prefixes"}]},
                            {"Ref": "AWS::NoValue"},
                        ]
                    },
                },
            },
            "Description": "s3 ds",
            "KnowledgeBaseId": {"Ref": "KnowledgeBaseOpenSearchNative"},
            "Name": {"Fn::Sub": "S3KBDataSource-${AWS::StackName}"},
            "VectorIngestionConfiguration": {
                "ChunkingConfiguration": {
                    "ChunkingStrategy": {"Fn::If": ["On", "FIXED_SIZE", "NONE"]},
                    "FixedSizeChunkingConfiguration": {
                        "Fn::If": [
                            "On",
                            {"MaxTokens": 300, "OverlapPercentage": 20},
                            {"Ref": "AWS::NoValue"},
                        ]
                    },
                }
            },
        },
    },
    "WebDataSource": {
        "Type": "AWS::Bedrock::DataSource",
        "Properties": {
            "DataSourceConfiguration": {
                "Type": "WEB",
                "WebConfiguration": {
                    "CrawlerConfiguration": {
                        "CrawlerLimits": {"RateLimit": 300},
                        "Scope": "HOST_ONLY",
                    },
                    "SourceConfiguration": {
                        "UrlConfiguration": {
                            "SeedUrls": {"Fn::GetAtt": ["GetSeedUrls", "SeedUrls"]}
                        }
                    },
                },
            },
            "KnowledgeBaseId": {"Ref": "KnowledgeBaseOpenSearchNative"},
            "Name": "web",
        },
    },
}


def test_bedrock_knowledge_base(schema):
    tr, out = translate(KB, schema)
    kb = squash(
        block_of(
            out,
            'resource "aws_bedrockagent_knowledge_base" '
            '"knowledge_base_open_search_native"',
        )
    )
    for line in (
        'description = "kb"',
        'name = "${var.stack_name}-OpenSearchServerless"',
        "role_arn = aws_iam_role.knowledge_base_service_role.arn",
        'knowledge_base_configuration { type = "VECTOR" '
        "vector_knowledge_base_configuration { embedding_model_arn = "
        '"arn:${local.pseudo.partition}:bedrock:${local.pseudo.region}::'
        'foundation-model/m" } }',
        'storage_configuration { type = "OPENSEARCH_SERVERLESS" '
        "opensearch_serverless_configuration { collection_arn = "
        "aws_opensearchserverless_collection.coll.arn field_mapping { "
        'metadata_field = "meta" text_field = "text" vector_field = "vec" } '
        'vector_index_name = "idx" } }',
        "ignore_changes = [knowledge_base_configuration[0]"
        ".vector_knowledge_base_configuration[0].embedding_model_configuration, "
        "knowledge_base_configuration[0].vector_knowledge_base_configuration[0]"
        ".supplemental_data_storage_configuration]",
    ):
        assert line in kb, line
    tr.begin("x")
    kb_addr = "aws_bedrockagent_knowledge_base.knowledge_base_open_search_native"
    assert tr.ref("KnowledgeBaseOpenSearchNative") == f"{kb_addr}.id"
    assert tr.getatt("KnowledgeBaseOpenSearchNative", "KnowledgeBaseArn") == (
        f"{kb_addr}.arn"
    )


def test_bedrock_s3_data_source(schema):
    _, out = translate(KB, schema)
    ds = squash(
        block_of(out, 'resource "aws_bedrockagent_data_source" "s3_data_source"')
    )
    for line in (
        'data_deletion_policy = "RETAIN"',
        'data_source_configuration { type = "S3" s3_configuration { bucket_arn = '
        '"arn:${local.pseudo.partition}:s3:::bucket" inclusion_prefixes = '
        '(local.c_has_prefixes ? split(",", var.prefixes) : null) } }',
        'description = "s3 ds"',
        'name = "S3KBDataSource-${var.stack_name}"',
        "knowledge_base_id = aws_bedrockagent_knowledge_base"
        ".knowledge_base_open_search_native.id",
        'chunking_strategy = (local.c_on ? "FIXED_SIZE" : "NONE")',
        'dynamic "fixed_size_chunking_configuration" { for_each = (local.c_on) ? '
        "[1] : [] content { max_tokens = 300 overlap_percentage = 20 } }",
        # STABLE_CUSTOM_OUTPUTS: ignored, and replaced when the key changes.
        "ignore_changes = [knowledge_base_id]",
        "replace_triggered_by = [terraform_data.s3_data_source_knowledge_base_id_key]",
    ):
        assert line in ds, line
    key = squash(
        block_of(
            out, 'resource "terraform_data" "s3_data_source_knowledge_base_id_key"'
        )
    )
    assert "aws_bedrockagent_knowledge_base.knowledge_base_open_search_native.id" in key


def test_bedrock_web_data_source(schema):
    _, out = translate(KB, schema)
    ds = squash(
        block_of(out, 'resource "aws_bedrockagent_data_source" "web_data_source"')
    )
    for line in (
        'data_source_configuration { type = "WEB" web_configuration { '
        "crawler_configuration { crawler_limits { rate_limit = 300 } "
        'scope = "HOST_ONLY" } source_configuration { url_configuration { '
        'dynamic "seed_urls" { for_each = jsondecode(aws_lambda_invocation'
        '.get_seed_urls.result).Data.SeedUrls content { url = seed_urls.value["Url"] '
        "} } } } } }",
        'name = "web"',
        "replace_triggered_by = [terraform_data.web_data_source_knowledge_base_id_key]",
    ):
        assert line in ds, line


def test_bedrock_literal_seed_urls_are_blocks(schema):
    res = dict(KB)
    web = res["WebDataSource"]["Properties"]["DataSourceConfiguration"]
    res["WebDataSource"] = {
        "Type": "AWS::Bedrock::DataSource",
        "Properties": {
            "Name": "web",
            "KnowledgeBaseId": "kb",
            "DataSourceConfiguration": {
                "Type": "WEB",
                "WebConfiguration": {
                    "CrawlerConfiguration": web["WebConfiguration"][
                        "CrawlerConfiguration"
                    ],
                    "SourceConfiguration": {
                        "UrlConfiguration": {
                            "SeedUrls": [{"Url": "https://a"}, {"Url": "https://b"}]
                        }
                    },
                },
            },
        },
    }
    _, out = translate(res, schema)
    ds = squash(
        block_of(out, 'resource "aws_bedrockagent_data_source" "web_data_source"')
    )
    assert 'seed_urls { url = "https://a" } seed_urls { url = "https://b" }' in ds


def test_bedrock_data_source_getatt_and_ref(schema):
    tr, _ = translate(KB, schema)
    tr.begin("x")
    assert tr.getatt("S3DataSource", "DataSourceId") == (
        "aws_bedrockagent_data_source.s3_data_source.data_source_id"
    )
    # Ref is "<kb id>|<ds id>"; the provider's id is "<ds id>,<kb id>".
    assert tr.ref("S3DataSource") == (
        'join("|", reverse(split(",", aws_bedrockagent_data_source.s3_data_source.id)))'
    )


GUARDDUTY = {
    **role("MalwareScanRole"),
    "MalwareProtectionPlan": {
        "Type": "AWS::GuardDuty::MalwareProtectionPlan",
        "Condition": "On",
        "Properties": {
            "Role": {"Fn::GetAtt": ["MalwareScanRole", "Arn"]},
            "ProtectedResource": {"S3Bucket": {"BucketName": "input-bucket"}},
            "Actions": {"Tagging": {"Status": "ENABLED"}},
            "Tags": [{"Key": "idp:plane", "Value": "data"}],
        },
    },
}


def test_guardduty_malware_protection_plan(schema):
    tr, out = translate(GUARDDUTY, schema)
    p = squash(
        block_of(
            out,
            'resource "aws_guardduty_malware_protection_plan" "malware_protection_plan"',
        )
    )
    for line in (
        "count = local.c_on ? 1 : 0",
        "role = aws_iam_role.malware_scan_role.arn",
        'protected_resource { s3_bucket { bucket_name = "input-bucket" } }',
        'actions = [ { tagging = [ { status = "ENABLED" }, ] }, ]',
        'tags = { "idp:plane" = "data" }',
    ):
        assert line in p, line
    # The module's tags come from default_tags, not a merge.
    assert "var.tags" not in p
    tr.begin("x")
    addr = "aws_guardduty_malware_protection_plan.malware_protection_plan"
    assert tr.ref("MalwareProtectionPlan") == f"one({addr}[*].id)"
    assert tr.getatt("MalwareProtectionPlan", "Arn") == f"one({addr}[*].arn)"


# ------------------------------------------------------------------ contract
ALL = {**GLUE, **OSS, **KB, **GUARDDUTY}

IMPORT_IDS = {
    "ReportingDatabase": "{catalog_id}:{database_input.name}",
    "MeteringTable": "{catalog_id}:{database_name}:{table_input.name}",
    "CrawlerSecurity": "{name}",
    "Crawler": "{name}",
    "OSSCollection": "{id}",
    "Coll": "{id}",
    "OSSEncryptionPolicy": "{name}/{type}",
    "OSSDataAccessPolicy": "{name}/{type}",
    "KnowledgeBaseOpenSearchNative": "{knowledge_base_id}",
    "S3DataSource": "{data_source_id},{knowledge_base_id}",
    "WebDataSource": "{data_source_id},{knowledge_base_id}",
    "MalwareProtectionPlan": "{malware_protection_plan_id}",
}


def test_every_type_is_adopted_with_its_import_id(schema):
    tr, _ = translate(ALL, schema)
    seen = set()
    for lid, plan in tr.plans.items():
        if plan.cfn_type not in aws_mappers_data.MAPPERS:
            continue
        assert mapper_registry.needs_adoption(tr, plan), lid
        targets = mapper_registry.adoption_targets(tr, plan)
        assert targets == [(plan.address, IMPORT_IDS[lid])], lid
        seen.add(plan.cfn_type)
    assert seen == set(aws_mappers_data.MAPPERS)


def test_import_id_placeholders_are_awscc_state_attributes(schema):
    """Each placeholder names an attribute the old awscc resource holds."""
    data = json.loads(VENDORED_SCHEMA.read_text())
    rs = data["provider_schemas"]["registry.terraform.io/hashicorp/awscc"][
        "resource_schemas"
    ]
    tr, _ = translate(ALL, schema)
    for lid, template in IMPORT_IDS.items():
        node = rs[awscc_type_name(tr.plans[lid].cfn_type)]["block"]
        for ph in mapper_registry.PLACEHOLDER.findall(template):
            here = node
            for part in ph.split("."):
                here = here["attributes"][part]
                here = here.get("nested_type", here)
            assert here, (lid, ph)


@pytest.mark.parametrize(
    "lid",
    [
        "ReportingDatabase",
        "MeteringTable",
        "CrawlerSecurity",
        "Crawler",
        "OSSCollection",
        "OSSEncryptionPolicy",
        "OSSDataAccessPolicy",
        "KnowledgeBaseOpenSearchNative",
        "S3DataSource",
        "MalwareProtectionPlan",
    ],
)
def test_an_unmapped_property_fails_the_translation(schema, lid):
    res = dict(ALL)
    res[lid] = dict(res[lid], Properties=dict(res[lid]["Properties"], Bogus=1))
    with pytest.raises(TranslationError, match="unmapped property 'Bogus'"):
        translate(res, schema)


def test_an_unmapped_nested_property_fails_the_translation(schema):
    res = dict(GLUE)
    props = dict(res["MeteringTable"]["Properties"])
    props["TableInput"] = dict(props["TableInput"], Retention=0)
    res["MeteringTable"] = {"Type": "AWS::Glue::Table", "Properties": props}
    with pytest.raises(TranslationError, match="unmapped property 'Retention'"):
        translate(res, schema)
