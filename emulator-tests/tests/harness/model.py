# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The fake model: answers a scenario's model calls from its answer file.

Every model of a scenario's profile is ``LambdaHook``, so ``idp_common`` sends each call
to a Lambda function (``docs/lambda-hook-inference.md``). That function is a forwarder,
and the host worker gives its calls to :class:`FakeModel` instead of to a handler.

An answer file maps the processing step, which is the request's ``context``, to a list of
answers. The first one whose ``document`` text is in the request is given:

.. code-block:: yaml

    Extraction:
      - document: Harbor Supplies
        answer: {invoice_number: INV-7731}

``document`` is text the document itself contains, so editing a prompt changes nothing.
Leave it out for a request that carries only an image, such as OCR through the hook.

An agent, which advanced extraction runs, sends its tools with the request. It gets the
same answer through its extraction tool, and its next turn ends the conversation.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class MissingAnswer(LookupError):
    """The scenario's answer file has nothing for a call."""


def _text(request: dict[str, Any]) -> str:
    return "\n".join(
        block["text"]
        for message in request.get("messages", [])
        for block in message.get("content", [])
        if "text" in block
    )


class FakeModel:
    """One scenario's answers, and the requests they were given to."""

    def __init__(
        self, scenario: str, answers: dict[str, list[dict[str, Any]]], logs: Path
    ) -> None:
        self._scenario = scenario
        self._unanswered = logs / f"{scenario}.unanswered.txt"
        self._answers = answers
        self.requests: list[dict[str, Any]] = []
        #: The calls it had no answer for. The pipeline retries one for longer than a
        #: function can wait, so a scenario looks here instead of at the outcome.
        self.missing: list[str] = []

    def __call__(self, request: dict[str, Any]) -> dict[str, Any]:
        self.requests.append(request)
        step = request.get("context", "")
        text = _text(request)
        for entry in self._answers.get(step, []):
            if entry.get("document", "") in text:
                return _reply(request, entry["answer"])
        known = [entry.get("document") for entry in self._answers.get(step, [])]
        self._unanswered.write_text(text)
        self.missing.append(
            f"the scenario {self._scenario} has no answer for the step {step!r}. Its "
            f"answers for that step are for documents containing {known}. The request "
            f"is in {self._unanswered}"
        )
        raise MissingAnswer(self.missing[-1])

    def steps(self) -> list[str]:
        """The step of each call so far, in order."""
        return [request.get("context", "") for request in self.requests]


def _reply(request: dict[str, Any], answer: Any) -> dict[str, Any]:
    text = answer if isinstance(answer, str) else json.dumps(answer)
    content: dict[str, Any] = {"text": text}
    reason = "end_turn"
    tools = [
        tool["toolSpec"]["name"]
        for tool in request.get("toolConfig", {}).get("tools", [])
        if "toolSpec" in tool
    ]
    last = request["messages"][-1]["content"] if request.get("messages") else []
    if "extraction_tool" in tools and not any("toolResult" in block for block in last):
        content = {
            "toolUse": {
                "toolUseId": "tooluse_1",
                "name": "extraction_tool",
                "input": {"extraction": answer},
            }
        }
        reason = "tool_use"
    reply: dict[str, Any] = {
        "output": {"message": {"role": "assistant", "content": [content]}},
        "stopReason": reason,
        "usage": {"inputTokens": 100, "outputTokens": 10, "totalTokens": 110},
    }
    if "protocolVersion" in request:
        reply["protocolVersion"] = request["protocolVersion"]
    return reply
