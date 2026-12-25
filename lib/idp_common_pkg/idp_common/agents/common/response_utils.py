# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0

"""
Utility functions for parsing and handling agent responses.
"""

import json
import logging
import re
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


def extract_json_from_markdown(response: str) -> str:
    """
    Extract JSON content from markdown code blocks.

    The LLM often returns JSON wrapped in markdown code blocks like:
    ```json
    {"key": "value"}
    ```

    This function extracts the JSON content between the code block markers.

    Args:
        response: The raw response string from the LLM

    Returns:
        The extracted JSON string, or the original response if no code blocks found
    """
    # Pattern to match ```json ... ``` or ``` ... ``` code blocks
    json_pattern = r"```(?:json)?\s*\n?(.*?)\n?```"

    match = re.search(json_pattern, response, re.DOTALL | re.IGNORECASE)
    if match:
        extracted_json = match.group(1).strip()
        logger.debug(
            f"Extracted JSON from markdown code block: {extracted_json[:100]}..."
        )
        return extracted_json

    # If no code blocks found, return the original response
    logger.debug("No markdown code blocks found, returning original response")
    return response.strip()


# The response types the result format (``load_result_format_description``)
# defines, and that the Document Analytics page and Agent Chat render.
RESPONSE_TYPES = ("text", "table", "plotData")

# A bound on the scan in ``find_agent_response_json``: how many ``{`` positions
# that do not start a JSON value it tries before giving up. Prose rarely holds
# more than a handful, and a reply is bounded by the model's output limit, so
# the bound matters only for a pathological reply, which then takes the
# fallback instead of a quadratic scan.
MAX_FAILED_DECODES = 1000


def _is_list_of_dicts(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(item, dict) for item in value)


def is_valid_agent_response(candidate: Any) -> bool:
    """Whether ``candidate`` is a result in the agents' result format.

    That is a JSON object whose ``responseType`` is one of ``RESPONSE_TYPES``
    and which carries the fields that type is rendered from:

    - ``text``: a string ``content``;
    - ``table``: a list of header objects ``headers`` and a list of row objects
      ``rows``, at the top level or inside a ``tableData`` object;
    - ``plotData``: a Chart.js ``data`` object holding a ``datasets`` list.
    """
    if not isinstance(candidate, dict):
        return False
    response_type = candidate.get("responseType")
    if response_type == "text":
        return isinstance(candidate.get("content"), str)
    if response_type == "table":
        table = candidate.get("tableData")
        if not isinstance(table, dict):
            table = candidate
        return _is_list_of_dicts(table.get("headers")) and _is_list_of_dicts(
            table.get("rows")
        )
    if response_type == "plotData":
        data = candidate.get("data")
        return isinstance(data, dict) and isinstance(data.get("datasets"), list)
    return False


def _json_objects(text: str) -> List[Dict[str, Any]]:
    """Every top-level JSON object in ``text``, in order.

    Each ``{`` is tried as the start of a JSON value with the standard decoder,
    which only parses: nothing in the text is evaluated. An object that decodes
    is skipped over whole, so the objects nested in it are not reported on
    their own. A ``{`` inside a Markdown code fence is found like any other.
    """
    decoder = json.JSONDecoder()
    objects: List[Dict[str, Any]] = []
    failures = 0
    index = text.find("{")
    while index != -1:
        try:
            value, end = decoder.raw_decode(text, index)
        except ValueError:
            failures += 1
            if failures > MAX_FAILED_DECODES:
                logger.debug("Stopped scanning the response for JSON objects")
                break
            index = text.find("{", index + 1)
            continue
        if isinstance(value, dict):
            objects.append(value)
        index = text.find("{", end)
    return objects


def find_agent_response_json(text: Any) -> Optional[Dict[str, Any]]:
    """The result object in an agent's reply, wherever it is in the reply.

    The agents are told to reply with the JSON object alone, and sometimes
    write a sentence before it ("Perfect! Let me extract just the JSON
    output:"), put it in a code fence, or add a remark after it. This returns
    the last JSON object in ``text`` that ``is_valid_agent_response`` accepts,
    ignoring any prose around it, or ``None`` when no object in the reply is a
    valid result. An object that is not a valid result, such as a log event the
    Error Analyzer quotes, is never chosen.
    """
    if not isinstance(text, str):
        return None
    valid = [obj for obj in _json_objects(text) if is_valid_agent_response(obj)]
    return valid[-1] if valid else None


def parse_agent_response(response) -> Dict[str, Any]:
    """
    Parse the agent response, handling Strands AgentResult objects.

    The result is the last valid result object anywhere in the reply (see
    ``find_agent_response_json``). When the reply holds none, a reply that
    starts with ``{`` or a code fence is parsed as JSON as it is, and anything
    else is returned as a text response holding the whole reply.

    Args:
        response: The response from the Strands agent (AgentResult)

    Returns:
        Parsed JSON response as a dictionary

    Raises:
        ValueError: If the response is not a valid AgentResult
    """
    # Check if response is a Strands AgentResult
    if not hasattr(response, "__str__"):
        raise ValueError(f"Expected Strands AgentResult, got {type(response)}")

    # Convert AgentResult to string using its __str__ method
    response_str = str(response)
    logger.debug(f"Processing AgentResult as string: {response_str[:100]}...")

    response_str = response_str.strip()
    found = find_agent_response_json(response_str)
    if found is not None:
        logger.debug(
            f"Found a {found['responseType']} result object in the agent response"
        )
        return found

    # No valid result object: the reply is parsed as it always was.
    if not (response_str.startswith("{") or response_str.startswith("```")):
        logger.debug("Response doesn't appear to be JSON, returning as text")
        return {"responseType": "text", "content": response_str}

    # Extract JSON from markdown code blocks if present
    json_str = extract_json_from_markdown(response_str)

    try:
        parsed_response = json.loads(json_str)
        logger.debug(
            f"Successfully parsed JSON response with type: {parsed_response.get('responseType', 'unknown')}"
        )
        return parsed_response
    except json.JSONDecodeError as e:
        logger.warning(f"Failed to parse as JSON, returning as text: {e}")
        return {"responseType": "text", "content": response_str}
