# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""Create an AWS Context agent context over an IDP stack's reporting tables.

Subcommands:

  create   Create the ingestion role, a Glue Data Catalog connection scoped to
           the stack's reporting database, and an agent context over it.
  demo     Show the column descriptions IDP writes, then search, ask and run
           SQL against the agent context.
  search   Search the agent context's graph.
  ask      Ask a natural-language question and print the cited answer.
  sql      Run one read-only SQL statement through the agent context.
  mcp      Print the command that connects Claude Code to the agent context.
  delete   Delete everything ``create`` made.

``create`` records what it made in a state file, which every other subcommand
reads. See README.md for prerequisites, cost and what each step does.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import unquote

import boto3
from botocore.exceptions import ClientError

#: Regions where AWS Context is generally available.
SUPPORTED_REGIONS = ("us-east-1", "us-west-2", "eu-west-1")

#: How long to wait for a connection or agent context to change state.
WAIT_TIMEOUT_SECONDS = 15 * 60
POLL_SECONDS = 10

#: The built-in ontology a Glue Data Catalog connection maps to. On create it
#: must be named by its AWS managed ARN, whose account segment is empty: a bare
#: ``data`` is read as a custom ontology, which a Glue connection rejects.
DATA_ONTOLOGY_ID = "data"


def data_ontology_arn(partition: str, region: str) -> str:
    return f"arn:{partition}:context:{region}::ontology/{DATA_ONTOLOGY_ID}"


DEFAULT_STATE_FILE = "aws_context_demo_state.json"

DEFAULT_QUESTION = (
    "Which document classes has IDP extracted data for, and what fields does "
    "each one have? Name the table for each class."
)


def fail(message: str) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    sys.exit(1)


def require_context_client(session: boto3.session.Session) -> None:
    if "context" not in session.get_available_services():
        fail(
            "this boto3 has no AWS Context client. Install the versions in "
            "requirements.txt: pip install -r requirements.txt"
        )


def resource_name(prefix: str, stack_name: str, limit: int) -> str:
    """A name AWS Context and IAM accept: a letter first, then letters, digits, hyphens."""
    slug = re.sub(r"[^A-Za-z0-9-]+", "-", stack_name).strip("-")
    return f"{prefix}-{slug}"[:limit].rstrip("-")


def wait_for(
    describe: Callable[[], Dict[str, Any]], what: str, ready: str = "ACTIVE"
) -> Dict[str, Any]:
    """Poll ``describe`` until its status is ``ready``, with a deadline."""
    deadline = time.monotonic() + WAIT_TIMEOUT_SECONDS
    while True:
        result = describe()
        status = result.get("status")
        print(f"  {what}: {status}")
        if status == ready:
            return result
        if status == "FAILED":
            fail(f"{what} failed: {json.dumps(result.get('failure'), default=str)}")
        if time.monotonic() > deadline:
            fail(f"{what} was not {ready} after {WAIT_TIMEOUT_SECONDS} seconds")
        time.sleep(POLL_SECONDS)


def load_state(path: str) -> Dict[str, Any]:
    state_path = Path(path)
    if not state_path.is_file():
        fail(f"no state file at {path}. Run the create subcommand first.")
    return json.loads(state_path.read_text())


def save_state(path: str, state: Dict[str, Any]) -> None:
    Path(path).write_text(json.dumps(state, indent=2) + "\n")
    print(f"State written to {path}")


def reporting_database(session: boto3.session.Session, stack_name: str) -> str:
    """The stack's reporting database, from its ``ReportingDatabase`` output."""
    cfn = session.client("cloudformation")
    stack = cfn.describe_stacks(StackName=stack_name)["Stacks"][0]
    for output in stack.get("Outputs", []):
        if output["OutputKey"] == "ReportingDatabase":
            return output["OutputValue"]
    fail(f"stack {stack_name} has no ReportingDatabase output")
    raise AssertionError  # unreachable; fail() exits


def ingestion_role_policies(partition: str, region: str, account: str):
    """The trust and permissions policies AWS Context documents for the ingestion role."""
    catalog = f"arn:{partition}:glue:{region}:{account}:catalog"
    trust = {
        "Version": "2012-10-17",
        "Statement": [
            {
                "Sid": "AllowGlueToAssumeRole",
                "Effect": "Allow",
                "Principal": {"Service": "glue.amazonaws.com"},
                "Action": "sts:AssumeRole",
                "Condition": {
                    "StringEquals": {"aws:SourceAccount": account},
                    "ArnLike": {"aws:SourceArn": [catalog, f"{catalog}/*"]},
                },
            }
        ],
    }
    permissions = {
        "Version": "2012-10-17",
        "Statement": [
            {
                # context:IngestAgentContext has no resource-level ARN to name;
                # the source-ARN and account conditions are what scope it.
                "Sid": "IngestFromGlueDataCatalog",
                "Effect": "Allow",
                "Action": "context:IngestAgentContext",
                "Resource": "*",
                "Condition": {
                    "ArnLike": {"context:SourceArn": [catalog, f"{catalog}/*"]},
                    "StringEquals": {"aws:ResourceAccount": "${aws:PrincipalAccount}"},
                },
            },
            {
                "Sid": "SendGlueMetadata",
                "Effect": "Allow",
                "Action": "glue:SendMetadata",
                "Resource": catalog,
            },
        ],
    }
    return trust, permissions


def ensure_catalog_discovery(session: boto3.session.Session, enable: bool) -> None:
    """Glue sends metadata to AWS Context only with catalog discovery opted in."""
    glue = session.client("glue")
    mode = glue.get_catalog_discovery().get("Mode")
    if mode == "OPTED_IN":
        print("Glue catalog discovery: already OPTED_IN")
        return
    if not enable:
        fail(
            "Glue catalog discovery is not turned on for this account and "
            "Region, so Glue would send no metadata to AWS Context. It is an "
            "account-wide setting: turning it on sends the metadata of every "
            "Glue database in this account and Region to the AWS Context "
            "connections that select it. Rerun with --enable-catalog-discovery "
            "to turn it on."
        )
    glue.put_catalog_discovery(Mode="OPTED_IN")
    print("Glue catalog discovery: turned on (OPTED_IN)")


def cmd_create(args: argparse.Namespace, session: boto3.session.Session) -> None:
    region = session.region_name
    if region not in SUPPORTED_REGIONS:
        fail(
            f"AWS Context is available in {', '.join(SUPPORTED_REGIONS)}, not {region}"
        )
    if Path(args.state_file).exists():
        fail(
            f"{args.state_file} already exists. Run delete first, or pass --state-file."
        )

    identity = session.client("sts").get_caller_identity()
    account = identity["Account"]
    partition = identity["Arn"].split(":")[1]
    database = reporting_database(session, args.stack_name)
    print(f"Reporting database: {database}")

    ensure_catalog_discovery(session, args.enable_catalog_discovery)

    state: Dict[str, Any] = {
        "region": region,
        "stackName": args.stack_name,
        "database": database,
        "account": account,
        "partition": partition,
    }

    iam = session.client("iam")
    role_name = resource_name("idp-context-ingest", args.stack_name, 64)
    trust, permissions = ingestion_role_policies(partition, region, account)
    role = iam.create_role(
        RoleName=role_name,
        AssumeRolePolicyDocument=json.dumps(trust),
        Description="Lets AWS Glue send IDP reporting metadata to AWS Context",
    )["Role"]
    # Recorded before anything else can fail, so delete can find the role.
    state["ingestionRoleName"] = role_name
    save_state(args.state_file, state)
    iam.put_role_policy(
        RoleName=role_name,
        PolicyName="ingest-glue-metadata",
        PolicyDocument=json.dumps(permissions),
    )
    print(f"Ingestion role: {role['Arn']}")
    # A role is not assumable everywhere the moment it exists.
    time.sleep(15)

    context = session.client("context")
    scope = [{"level": "glueDatabase", "id": database}]
    connection = context.create_connection(
        name=resource_name("idp", args.stack_name, 63),
        dataSource={
            "type": "GLUE_DATA_CATALOG",
            "location": {"arn": f"arn:{partition}:glue:{region}:{account}:catalog"},
        },
        scope={"selectors": [{"path": scope}]},
        ingestionConfig={"roleArn": role["Arn"]},
        tags={
            "created-by": "idp-aws-context-sample",
            "idp-stack-name": args.stack_name,
        },
    )
    state["connectionId"] = connection["id"]
    save_state(args.state_file, state)
    wait_for(
        lambda: context.get_connection(connectionId=connection["id"]), "connection"
    )

    agent_context = context.create_agent_context(
        name=resource_name("idp", args.stack_name, 63),
        description=(
            f"Data that IDP stack {args.stack_name} extracted from documents, "
            f"and its processing, evaluation and cost records."
        ),
        connectionMappings=[
            {
                "connectionId": connection["id"],
                "type": "GLUE_DATA_CATALOG",
                "ontologyMappings": [
                    {"ontologyId": data_ontology_arn(partition, region)}
                ],
                "pathSegments": scope,
            }
        ],
        tags={
            "created-by": "idp-aws-context-sample",
            "idp-stack-name": args.stack_name,
        },
    )
    state["agentContextId"] = agent_context["id"]
    save_state(args.state_file, state)
    ready = wait_for(
        lambda: context.get_agent_context(agentContextId=agent_context["id"]),
        "agent context",
    )
    state["mcpServerUrl"] = ready.get("mcpServerUrl")
    save_state(args.state_file, state)
    print(
        "\nCreated. Glue sends the catalog metadata in the background, so allow a "
        "few minutes before the first search returns the IDP tables. Then run:\n"
        f"  python3 aws_context_demo.py --region {region} --state-file {args.state_file} demo"
    )


def table_arn(state: Dict[str, Any], table: str) -> str:
    return (
        f"arn:{state['partition']}:glue:{state['region']}:{state['account']}:"
        f"table/{state['database']}/{table}"
    )


def run_sql(context, state: Dict[str, Any], statement: str) -> None:
    """Run ``statement``, where ``{table_name}`` stands for that table's quoted ARN."""
    tables = sorted(set(re.findall(r"\{([A-Za-z0-9_]+)\}", statement)))
    if not tables:
        fail("name each table as {table_name} so its Glue ARN can be filled in")
    sql = statement
    for table in tables:
        sql = sql.replace("{" + table + "}", f'"{table_arn(state, table)}"')
    result = context.execute_sql(
        agentContextId=state["agentContextId"],
        connectionId=state["connectionId"],
        query={
            "sql": {
                "statement": sql,
                "tables": [{"glueTableArn": table_arn(state, t)} for t in tables],
            }
        },
    )
    names = [c["name"] for c in result["columnMetadata"]]
    print(" | ".join(names))
    for row in result["rows"]:
        cells = []
        for value in row["values"]:
            cell = "NULL" if value.get("nullValue") else next(iter(value.values()))
            cells.append(str(cell))
        print(" | ".join(cells))


def short_ref(node_id: Optional[str]) -> str:
    """``glueColumn:glueTable:arn%3A...%2F<db>%2F<table>:<column>`` as ``<table>.<column>``.

    Node ids nest URL-encoded ARNs, so they are decoded until stable and the
    table is the last path segment of the ARN.
    """
    if not node_id:
        return ""
    text = node_id
    for _ in range(3):
        decoded = unquote(text)
        if decoded == text:
            break
        text = decoded
    kind, _, rest = text.partition(":")
    if kind == "glueColumn":
        table_part, _, column = rest.rpartition(":")
        return f"{table_part.rsplit('/', 1)[-1]}.{column}"
    if kind == "glueTable" or rest.startswith("aws:glue"):
        return rest.rsplit("/", 1)[-1]
    if text.startswith("arn:") and "/" in text:
        return text.rsplit("/", 1)[-1]
    return text


def run_search(context, state: Dict[str, Any], query: str, limit: int = 5) -> None:
    result = context.search_agent_context(
        agentContextId=state["agentContextId"],
        query=query,
        searchType="AUTO",
        maxResults=limit,
    )
    if not result["items"]:
        print("  (no results yet; metadata may still be arriving from Glue)")
    for item in result["items"]:
        node = short_ref(item.get("nodeId")) or str(item.get("edgeId"))
        print(f"  {item['score']:.2f}  {node}")
        if item.get("summary"):
            print(f"        {item['summary']}")


def run_ask(context, state: Dict[str, Any], question: str) -> None:
    result = context.agentic_retrieve(
        agentContextId=state["agentContextId"],
        messages=[{"role": "USER", "content": question}],
    )
    if result.get("authorizationRequired"):
        print(json.dumps(result["authorizationRequired"], indent=2))
        return
    print(result.get("answer") or "(no answer; showing the retrieved context)")
    for citation in result.get("citations", []):
        refs = sorted(
            {
                short_ref(r.get("nodeId") or r.get("documentId"))
                or str(r.get("edgeId"))
                for r in citation["references"]
            }
        )
        shown = ", ".join(refs[:4]) + (
            f" and {len(refs) - 4} more" if len(refs) > 4 else ""
        )
        print(f"  [{citation['startIndex']}-{citation['endIndex']}] {shown}")
    if not result.get("answer"):
        for item in result.get("retrievedContext", []):
            print(f"  - {item.get('summary') or item.get('nodeId')}")


def section_tables(session: boto3.session.Session, database: str) -> List[dict]:
    glue = session.client("glue")
    tables: List[dict] = []
    for page in glue.get_paginator("get_tables").paginate(DatabaseName=database):
        tables.extend(
            t for t in page["TableList"] if t["Name"].startswith("document_sections_")
        )
    return tables


def cmd_demo(args: argparse.Namespace, session: boto3.session.Session) -> None:
    state = load_state(args.state_file)
    context = session.client("context")

    print("== 1. What IDP wrote to the catalog ==")
    tables = section_tables(session, state["database"])
    if not tables:
        fail(
            "the reporting database has no document_sections_* tables. Process "
            "a document through the stack first (see README.md)."
        )
    # Show the table whose extracted columns carry the most descriptions: a
    # class with no attribute descriptions in its schema has nothing to show.
    sample = max(
        tables,
        key=lambda t: sum(
            1
            for c in t["StorageDescriptor"]["Columns"]
            if c["Name"].startswith("inference_result.") and c.get("Comment")
        ),
    )
    print(f"{sample['Name']}: {sample.get('Description', '')}")
    for column in sample["StorageDescriptor"]["Columns"]:
        if column["Name"].startswith("inference_result."):
            print(f"  {column['Name']}: {column.get('Comment', '(no description)')}")

    print("\n== 2. Search the agent context ==")
    run_search(context, state, sample["Name"].removeprefix("document_sections_"))

    print("\n== 3. Ask a question ==")
    run_ask(context, state, args.question)

    print("\n== 4. Query the extracted data through AWS Context ==")
    run_sql(
        context,
        state,
        f'SELECT "config_version", COUNT(DISTINCT "document_id") AS "documents" '
        f'FROM {{{sample["Name"]}}} GROUP BY "config_version"',
    )


def cmd_search(args: argparse.Namespace, session: boto3.session.Session) -> None:
    state = load_state(args.state_file)
    run_search(session.client("context"), state, args.query, args.max_results)


def cmd_ask(args: argparse.Namespace, session: boto3.session.Session) -> None:
    state = load_state(args.state_file)
    run_ask(session.client("context"), state, args.question)


def cmd_sql(args: argparse.Namespace, session: boto3.session.Session) -> None:
    state = load_state(args.state_file)
    run_sql(session.client("context"), state, args.statement)


def cmd_mcp(args: argparse.Namespace, _session: boto3.session.Session) -> None:
    state = load_state(args.state_file)
    region = state["region"]
    url = state.get("mcpServerUrl") or f"https://context-mcp.{region}.api.aws/mcp"
    print(f"Agent context MCP server URL: {url}\n")
    print("Connect Claude Code through mcp-proxy-for-aws, which signs requests")
    print("with your AWS credentials:\n")
    print(
        f"  claude mcp add idp-context --env AWS_PROFILE=<profile> "
        f"--env AWS_REGION={region} \\\n"
        f"    -- uvx mcp-proxy-for-aws {url} \\\n"
        f"    --service context-mcp --region {region}"
    )


def ignore_missing(call: Callable[[], Any], what: str) -> None:
    try:
        call()
        print(f"  deleted {what}")
    except ClientError as error:
        code = error.response["Error"]["Code"]
        if code in (
            "ResourceNotFoundException",
            "NoSuchEntity",
            "NoSuchEntityException",
        ):
            print(f"  {what} already gone")
        else:
            raise


def wait_gone(describe: Callable[[], Any], what: str) -> None:
    deadline = time.monotonic() + WAIT_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        try:
            describe()
        except ClientError as error:
            if error.response["Error"]["Code"] == "ResourceNotFoundException":
                return
            raise
        time.sleep(POLL_SECONDS)
    fail(f"{what} still exists after {WAIT_TIMEOUT_SECONDS} seconds")


def cmd_delete(args: argparse.Namespace, session: boto3.session.Session) -> None:
    state = load_state(args.state_file)
    context = session.client("context")
    if state.get("agentContextId"):
        agent_context_id = state["agentContextId"]
        ignore_missing(
            lambda: context.delete_agent_context(agentContextId=agent_context_id),
            f"agent context {agent_context_id}",
        )
        wait_gone(
            lambda: context.get_agent_context(agentContextId=agent_context_id),
            "agent context",
        )
    if state.get("connectionId"):
        connection_id = state["connectionId"]
        ignore_missing(
            lambda: context.delete_connection(connectionId=connection_id),
            f"connection {connection_id}",
        )
    if state.get("ingestionRoleName"):
        iam = session.client("iam")
        role_name = state["ingestionRoleName"]
        ignore_missing(
            lambda: iam.delete_role_policy(
                RoleName=role_name, PolicyName="ingest-glue-metadata"
            ),
            "ingestion role policy",
        )
        ignore_missing(lambda: iam.delete_role(RoleName=role_name), f"role {role_name}")
    Path(args.state_file).unlink()
    print(
        "Done. Glue catalog discovery is left as it is, because other "
        "connections in the account may rely on it."
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--profile", help="AWS profile to use")
    parser.add_argument("--region", help="AWS Region (default: the profile's)")
    parser.add_argument(
        "--state-file",
        default=DEFAULT_STATE_FILE,
        help=f"where create records what it made (default: {DEFAULT_STATE_FILE})",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create", help="create the agent context")
    create.add_argument("--stack-name", required=True, help="the IDP stack")
    create.add_argument(
        "--enable-catalog-discovery",
        action="store_true",
        help="turn on Glue catalog discovery for the account if it is off",
    )
    create.set_defaults(func=cmd_create)

    demo = sub.add_parser("demo", help="run the guided demonstration")
    demo.add_argument("--question", default=DEFAULT_QUESTION)
    demo.set_defaults(func=cmd_demo)

    search = sub.add_parser("search", help="search the graph")
    search.add_argument("query")
    search.add_argument("--max-results", type=int, default=10)
    search.set_defaults(func=cmd_search)

    ask = sub.add_parser("ask", help="ask a question")
    ask.add_argument("question")
    ask.set_defaults(func=cmd_ask)

    sql = sub.add_parser(
        "sql", help="run SQL; write tables as {table_name}, e.g. FROM {metering}"
    )
    sql.add_argument("statement")
    sql.set_defaults(func=cmd_sql)

    mcp = sub.add_parser("mcp", help="print the Claude Code MCP setup command")
    mcp.set_defaults(func=cmd_mcp)

    delete = sub.add_parser("delete", help="delete everything create made")
    delete.set_defaults(func=cmd_delete)
    return parser


def main(argv: Optional[List[str]] = None) -> None:
    args = build_parser().parse_args(argv)
    session = boto3.session.Session(profile_name=args.profile, region_name=args.region)
    require_context_client(session)
    args.func(args, session)


if __name__ == "__main__":
    main()
