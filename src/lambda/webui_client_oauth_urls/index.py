# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""WebUIClientOAuthUrlsFunction: sets the web UI app client's OAuth callback and sign-out URLs (WebUIClientOAuthUrlsG2).

The app client's URL lists are shared: the template declares some, and this resource
adds the API Gateway ``/api`` URLs to them. Under the custom-resource contract
(``idp_common.cfn.custom_resource``):

* Create records in the physical id's companion record which of the URLs it added
  (``cb``/``cb/`` for the callback list, ``lo``/``lo/`` for the sign-out list, the base
  URL coming from the properties), and adopts when every one was already present.
* ``destroy`` (stack delete, failed first create, Terraform destroy) removes the API
  Gateway URLs, best effort, so a cleanup problem never blocks a teardown.
* ``remove_created`` (a rollback Delete of a Create that added URLs) removes only the
  URLs that Create added; an adopted Create's rollback removes nothing, because the
  resource the rollback returns to still needs them.
* ``update_cleanup`` is DESTROY_UNLESS_RENAMED: a renamed resource's successor serves
  the same base URL, so removing the URLs then would break the web UI's sign-in with a
  redirect_mismatch (the old code destroyed it there); a resource the update removed (the
  stack left API Gateway hosting) takes its URLs with it.
"""

import logging
import os

import boto3

from idp_common.cfn import custom_resource

logger = logging.getLogger()
logger.setLevel(os.environ.get("LOG_LEVEL", "INFO"))

PLACEHOLDER = "https://localhost/apigw-placeholder"
cognito = boto3.client("cognito-idp")


def _url_forms(base_url):
    """``{marker: url}`` for the two forms of the base URL.

    base_url ends with '/api'; both forms are registered, with and without the
    trailing slash, to tolerate browser/OAuth-lib normalisation differences.
    """
    return {"": base_url, "/": base_url + "/"} if base_url else {}


def _describe(pool_id, client_id):
    resp = cognito.describe_user_pool_client(UserPoolId=pool_id, ClientId=client_id)
    return resp["UserPoolClient"]


def _write(pool_id, client_id, client, cb, lo):
    # The update is a full replace, so send back every described field
    # the update accepts, per the same SDK model that parsed the describe:
    # no read-only field (ClientType) is sent and no writable one cleared.
    # (A field this runtime's botocore does not model stays invisible.)
    accepted = cognito.meta.service_model.operation_model(
        "UpdateUserPoolClient"
    ).input_shape.members
    update = {k: v for k, v in client.items() if k in accepted and v is not None}
    update.update(
        UserPoolId=pool_id,
        ClientId=client_id,
        CallbackURLs=sorted(cb),
        LogoutURLs=sorted(lo),
    )
    cognito.update_user_pool_client(**update)


def _apply(
    pool_id, client_id, add_cb, add_lo, remove_cb=(), remove_lo=(), declared=None
):
    client = _describe(pool_id, client_id)
    if declared is not None:
        # Terraform only: the client ignores later changes to its URL
        # lists, and this resource writes the client's declared lists
        # (plus the API Gateway URLs) instead of merging into them.
        cb = set(declared.get("CallbackURLs") or [])
        lo = set(declared.get("LogoutURLs") or [])
    else:
        cb = set(client.get("CallbackURLs") or [])
        lo = set(client.get("LogoutURLs") or [])
    cb.discard(PLACEHOLDER)
    lo.discard(PLACEHOLDER)
    cb = (cb | set(add_cb)) - set(remove_cb)
    lo = (lo | set(add_lo)) - set(remove_lo)
    _write(pool_id, client_id, client, cb, lo)


def _inputs(request):
    props = request.properties
    return (
        props.get("UserPoolId"),
        props.get("UserPoolClientId"),
        (props.get("WebUIBaseUrl") or "").rstrip("/"),
        props.get("DeclaredOAuthUrls"),
    )


def create(request):
    pool_id, client_id, base_url, declared = _inputs(request)
    if not (base_url or declared is not None):
        return custom_resource.Created(adopted=True, reason="nothing to write")
    forms = _url_forms(base_url)
    client = _describe(pool_id, client_id)
    have_cb = set(client.get("CallbackURLs") or [])
    have_lo = set(client.get("LogoutURLs") or [])
    added = sorted(
        [f"cb{m}" for m, url in forms.items() if url not in have_cb]
        + [f"lo{m}" for m, url in forms.items() if url not in have_lo]
    )
    _apply(pool_id, client_id, forms.values(), forms.values(), declared=declared)
    if not added and declared is None:
        return custom_resource.Created(adopted=True)
    return custom_resource.Created(companion={"added": added})


def update(request):
    pool_id, client_id, base_url, declared = _inputs(request)
    if base_url or declared is not None:
        forms = _url_forms(base_url).values()
        _apply(pool_id, client_id, forms, forms, declared=declared)
    return custom_resource.Updated()


def _remove(request, markers):
    pool_id, client_id, base_url, _declared = _inputs(request)
    if not base_url or not markers:
        return "no URL to remove"
    forms = _url_forms(base_url)
    remove_cb = [forms[m[2:]] for m in markers if m.startswith("cb")]
    remove_lo = [forms[m[2:]] for m in markers if m.startswith("lo")]
    try:
        _apply(pool_id, client_id, (), (), remove_cb, remove_lo)
    except Exception as e:  # noqa: BLE001 - never block a teardown on URL cleanup
        logger.error(f"Error: {e}")
        return f"URL cleanup attempted: {e}"
    return f"removed {sorted(remove_cb + remove_lo)}"


def remove_urls(request):
    return _remove(request, ["cb", "cb/", "lo", "lo/"])


def remove_added_urls(request):
    return _remove(request, request.companion.get("added") or [])


def handler(event, context):
    return custom_resource.run(
        event,
        context,
        create=create,
        update=update,
        destroy=remove_urls,
        remove_created=remove_added_urls,
        update_cleanup=custom_resource.DeleteAction.DESTROY_UNLESS_RENAMED,
    )
