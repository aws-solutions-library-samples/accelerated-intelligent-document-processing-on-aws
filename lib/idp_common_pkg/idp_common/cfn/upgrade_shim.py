# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The upgrade shim: a layer the upgrade neutraliser attaches to an old function.

During an upgrade from a release whose functions were zip files, CloudFormation sends
each old custom resource a Delete in ``UPDATE_COMPLETE_CLEANUP_IN_PROGRESS``, and that
Delete runs the old release's code. The neutraliser
(``src/lambda/upgrade_neutraliser``) publishes this file as the module
``idp_upgrade_shim`` in a layer, attaches the layer to every old function that backs a
custom resource, and sets the function's handler to
``idp_upgrade_shim.<encoded original handler>``. Then:

* a CloudFormation Delete (an event carrying ``ResponseURL`` with ``RequestType``
  ``Delete``) is answered ``SUCCESS`` without acting, unless its
  ``LogicalResourceId`` is in the pass-through list, which the neutraliser writes
  beside this module as ``idp_upgrade_shim_pass.json`` when it publishes the layer;
  a listed Delete runs the original handler;
* ``{"idpUpgradeShimProbe": true}`` is answered by the shim itself once the original
  handler's module has imported, so the neutraliser can check the shim without the
  original handler running;
* every other event goes to the original handler, so the function keeps serving its
  runtime traffic and any other CloudFormation request during the update.

The original handler is carried in the handler string itself, encoded so that it is
one Python identifier (:func:`encode`), and resolved through a module-level
``__getattr__`` (PEP 562), which the Lambda Python runtime reaches through
``getattr(module, name)``. So the neutraliser never writes the function's
environment, which a customer managed key would need ``kms:Encrypt`` for, and the
undo needs no record of its own: the handler string holds the original.

The original module is imported when the runtime resolves the handler, during the
init phase, as it would be without the shim, so a slow import is charged to the init
budget rather than to an invocation. An import error is kept rather than raised, so a
Delete is still answered; the probe and every other event raise it.

This module uses only the standard library: it runs in the old function's runtime,
next to the old release's code, which may carry any version of ``idp_common`` or none.
It is not a custom-resource handler of this release, and none of this release's
templates names it; it lives beside the contract because it is the one piece of code
that answers the previous release's Deletes, and
``scripts/tests/test_upgrade_neutraliser_targets.py`` holds what it may do.
"""

import importlib
import json
import os
import time
import urllib.request

#: The prefix of an encoded handler attribute.
PREFIX = "h_"
#: The handler module name the neutraliser sets: ``idp_upgrade_shim.<encoded>``.
MODULE = "idp_upgrade_shim"
#: The file, beside this module in the layer, that lists the pass-through ids.
FORWARD_LIST_FILE = "idp_upgrade_shim_pass.json"
#: The probe the neutraliser sends; answered without calling the original handler.
PROBE_KEY = "idpUpgradeShimProbe"
PROBE_ANSWER = {"idpUpgradeShim": "ok"}
#: How many times a Delete's answer is sent before the error is raised.
RESPONSE_ATTEMPTS = 3

_ESCAPES = {"_": "__", ".": "_d", "/": "_s", "-": "_m"}
_UNESCAPES = {"_": "_", "d": ".", "s": "/", "m": "-"}


def encode(handler: str) -> str:
    """``index.handler`` -> ``h_index_dhandler``: one identifier, reversibly."""
    return PREFIX + "".join(_ESCAPES.get(ch, ch) for ch in handler)


def decode(name: str) -> str:
    """The inverse of :func:`encode`; raises ``ValueError`` on anything else."""
    if not name.startswith(PREFIX):
        raise ValueError(f"{name!r} is not an encoded handler")
    body, out, i = name[len(PREFIX) :], [], 0
    while i < len(body):
        ch = body[i]
        if ch == "_":
            if i + 1 >= len(body) or body[i + 1] not in _UNESCAPES:
                raise ValueError(f"{name!r} is not an encoded handler")
            out.append(_UNESCAPES[body[i + 1]])
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _load_pass_list():
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), FORWARD_LIST_FILE)
    try:
        with open(path, encoding="utf-8") as handle:
            return frozenset(str(item) for item in json.load(handle))
    except FileNotFoundError:
        return frozenset()


PASS_DELETE = _load_pass_list()


def _respond(event):
    """Answer a CloudFormation Delete with SUCCESS, without acting."""
    url = str(event["ResponseURL"])
    if not url.startswith("https://"):
        raise ValueError("ResponseURL is not https")
    body = json.dumps(
        {
            "Status": "SUCCESS",
            "Reason": "skipped by the upgrade shim: the new release's resource owns this state",
            "PhysicalResourceId": event.get("PhysicalResourceId")
            or event["LogicalResourceId"],
            "StackId": event["StackId"],
            "RequestId": event["RequestId"],
            "LogicalResourceId": event["LogicalResourceId"],
            "Data": {},
        }
    ).encode()
    for attempt in range(RESPONSE_ATTEMPTS):
        request = urllib.request.Request(url, data=body, method="PUT")  # nosec B310 - https checked above
        request.add_header("Content-Type", "")
        try:
            with urllib.request.urlopen(request, timeout=30):  # nosec B310 - https checked above
                return
        except (OSError, ValueError):
            # An unanswered Delete holds the stack for an hour; retry a transient
            # failure, and raise the last one so the runtime logs it.
            if attempt == RESPONSE_ATTEMPTS - 1:
                raise
            time.sleep(2**attempt)


_resolved = {}


def _resolve(original):
    """The original handler callable; cached per handler string."""
    if original not in _resolved:
        module, _, function = original.rpartition(".")
        if not module:
            raise ValueError(f"handler {original!r} names no module")
        _resolved[original] = getattr(
            importlib.import_module(module.replace("/", ".")), function
        )
    return _resolved[original]


def _shimmed(original):
    try:
        _resolve(original)
    except Exception as error:  # noqa: BLE001 - a Delete must still be answered
        print("UPGRADE SHIM original handler import failed:", repr(error)[:300])

    # Every invocation logs one UPGRADE SHIM line saying what answered it, so that the
    # function's log shows, per request, whether the original handler ran.
    def handler(event, context):
        if isinstance(event, dict):
            if event.get(PROBE_KEY) is True:
                _resolve(original)
                print("UPGRADE SHIM answered probe", original)
                return dict(PROBE_ANSWER, original=original)
            if event.get("RequestType") == "Delete" and "ResponseURL" in event:
                logical_id = event.get("LogicalResourceId")
                request_id = event.get("RequestId")
                if logical_id not in PASS_DELETE:
                    _respond(event)
                    print(
                        "UPGRADE SHIM skipped Delete", logical_id, request_id, original
                    )
                    return None
                print(
                    "UPGRADE SHIM passing Delete",
                    logical_id,
                    request_id,
                    "to",
                    original,
                )
                return _resolve(original)(event, context)
            if "ResponseURL" in event:
                print(
                    "UPGRADE SHIM passing",
                    event.get("RequestType"),
                    event.get("LogicalResourceId"),
                    "to",
                    original,
                )
                return _resolve(original)(event, context)
        print("UPGRADE SHIM passing a non-CloudFormation event to", original)
        return _resolve(original)(event, context)

    return handler


def __getattr__(name):
    if not name.startswith(PREFIX):
        raise AttributeError(name)
    try:
        original = decode(name)
    except ValueError as error:
        raise AttributeError(name) from error
    return _shimmed(original)
