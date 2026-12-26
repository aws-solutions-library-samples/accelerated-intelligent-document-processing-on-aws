# The custom-resource handler contract (`idp_common.cfn`)

Every custom resource in this solution is served by a handler built on
`idp_common.cfn.custom_resource`. This page explains why the contract exists, what it
decides for a handler, and how to write and test a handler with it. The module's
docstring holds the same table; `tests/unit/cfn/test_custom_resource.py` tests it, and
`scripts/tests/test_custom_resource_contract.py` checks every handler in the tree
against it.

Install it with the `cfn` extra, by path, from the handler's `requirements.txt`, for
example `../../../lib/idp_common_pkg[cfn]` from `src/lambda/<name>/`. The extra adds
nothing to `idp_common`'s base dependencies, which are installed with it; the module
itself uses only the standard library and boto3.

## Why a Delete is not always a deletion

CloudFormation sends a custom resource a Delete in four situations, and only the first
two mean that what the resource manages should go:

1. the stack is deleted (`DELETE_IN_PROGRESS`);
2. the stack's first create failed and is rolling back (`ROLLBACK_IN_PROGRESS`);
3. an update that created the resource failed and is rolling back. The rollback
   Deletes arrive in `UPDATE_ROLLBACK_COMPLETE_CLEANUP_IN_PROGRESS`, not in
   `UPDATE_ROLLBACK_IN_PROGRESS`; that was measured, and a handler keyed on the second
   status alone treats the rollback Delete as an ordinary cleanup Delete;
4. an update removed, renamed or replaced the resource
   (`UPDATE_COMPLETE_CLEANUP_IN_PROGRESS`). When a new resource has taken over the same
   state (a renamed custom resource adopting a fixed-name gateway, dashboard or table
   item), the old resource's Delete destroying it breaks the stack that was just
   upgraded.

So a handler does not decide what its Delete does. `custom_resource.run` reads the
owning stack's status with `DescribeStacks` on the event's `StackId` (never
`DescribeStackResources`, which stops at 100 resources), and calls the handler's
callbacks according to this table:

| Stack status when the Delete arrives | Adopted by its Create | Created by its Create |
|---|---|---|
| `DELETE_IN_PROGRESS` | `destroy` | `destroy` |
| `ROLLBACK_IN_PROGRESS` | nothing: the state existed before the stack | `destroy` |
| any `UPDATE_ROLLBACK*` | nothing: the resource the rollback returns to owns the state | `remove_created` |
| `UPDATE_COMPLETE_CLEANUP_IN_PROGRESS` | `update_cleanup` (by default `destroy` unless renamed) | `update_cleanup` |
| the Terraform bridge (`StackId` ending `/terraform`) | `destroy` | `destroy` |
| a `DescribeStacks` the role's own policy refuses (`AccessDenied`, "no identity-based policy allows") | nothing, as in any `UPDATE_ROLLBACK*` | `remove_created` |
| any other status, a status that cannot be reached, or a refusal by a permissions boundary or service control policy | nothing | nothing |

A rollback reverts a role that the update changed in place before CloudFormation sends
the rollback Delete, so a permission the update added can be gone when the Delete
arrives. Every handler's role is granted `DescribeStacks` on its own stack (see "The
grants" below), so a read refused because no identity-based policy allows it means
exactly that: the Delete is an update rollback's, and it is classified as one. A
permissions boundary or a service control policy that leaves out `DescribeStacks`
names itself in the refusal and can refuse any Delete, so that refusal is answered
without acting; give the boundary `cloudformation:DescribeStacks` on the stack, or
deletes and rollbacks leave behind what the handlers would remove. Answering the
reverted-role case without acting would skip the
rollback actions that exist for this case: measured on an upgrade from a zip release
rolled back after the neutraliser, the renamed test-set notification resource then left
the bucket's trigger naming a function the rollback had deleted. A handler that raised
on the denied `DescribeStacks` left its stack waiting an hour for a response, so the
read never raises, and a status the API cannot be reached for (no route, throttling) is
answered without acting.

A Delete under the Terraform bridge is a real deletion: `terraform destroy`, or the
bridge's cleanup after an Update reported a new physical id. It is recognised from the
stack id alone, without a CloudFormation call, because a service control policy may
deny every `cloudformation:` action there.

## Writing a handler

```python
from idp_common.cfn import custom_resource


def create(request):
    if dashboard_exists(request.properties["Name"]):
        update_dashboard(request.properties)
        return custom_resource.Created(physical_id=request.properties["Name"], adopted=True)
    put_dashboard(request.properties)
    return custom_resource.Created(physical_id=request.properties["Name"])


def update(request):
    put_dashboard(request.properties)
    return custom_resource.Updated(data={"Name": request.properties["Name"]})


def destroy(request):
    delete_dashboard(request.physical_id)
    return "dashboard deleted"


def handler(event, context):
    return custom_resource.run(
        event, context, create=create, update=update, destroy=destroy
    )
```

- **Create is adopt-or-create.** When the state the resource manages already exists,
  adopt it without resetting it and return `Created(adopted=True)`.
- **The physical id carries what the rollback Delete needs.** A Delete carries the
  physical id and the resource properties, not the data a Create returned. `run`
  appends the adoption flag and any `Created(companion={...})` record to the handler's
  own id as `;idp=<base64url JSON>`, and `request.physical_id` and `request.companion`
  read them back. The record is limited to `MAX_COMPANION_CHARACTERS`; a larger one is
  replaced by `{"overflow": true}`, so keep it to what a restore needs (a previous
  interceptor list, the URLs a Create added).
- **An Update keeps the physical id it was sent**, because a new id reads as a
  replacement and is followed by a Delete of the old one. Return
  `Updated(physical_id=...)` only when you mean that.
- **`destroy`** removes what the physical id names. **`remove_created`** removes what
  this resource's own Create made, for a rollback Delete of a resource that did not
  adopt; it defaults to `destroy`, and `None` means there is nothing to remove.
  **`update_cleanup`** decides a Delete in `UPDATE_COMPLETE_CLEANUP_IN_PROGRESS`. The
  default, `DeleteAction.DESTROY_UNLESS_RENAMED`, destroys when the update replaced or
  removed the resource and keeps when it renamed it, because a renamed resource's
  successor has adopted the state: `classify_cleanup` reads the stack's resources with
  `ListStackResources` and calls the Delete a replacement when the logical id is listed
  with another physical id, a rename when another resource of the same type, or one
  holding the same base physical id, is in the stack, and a removal otherwise.
  For the generic type, `AWS::CloudFormation::CustomResource`, which says nothing about
  what a resource is, only the same base physical id or a logical id that extends
  this one's (the rename convention, `Resource` to `ResourceG2`) counts as a rename.
  So a handler whose state survives a rename makes its physical id name that state
  (a feature's id, a dashboard's name), never the logical id: the renamed successor
  then holds the same id whatever it is called, and the first rule applies.
  **A rename of a generic-type resource whose handler destroys under the default
  cleanup must keep the old logical id as a prefix of the new one, or change only
  its generation suffix** (`Resource` to `ResourceG2`, `ResourceG2` to
  `ResourceG3`), unless the handler names its state in its physical id; otherwise
  the old resource's cleanup Delete reads as a removal and destroys what the new
  one adopted. `test_custom_resource_contract.py` checks every entry of
  `terraform/translator/renames.yaml` against this. A list
  that cannot be read keeps. Choose `KEEP` when the state outlives the resource even
  on a removal (a bucket's contents, a counter the running workflows use). `DESTROY`
  is not used by any handler, and the gate refuses it, since it destroys what a
  renamed successor adopted.
- **A failed Create says what it made.** A Create that raises is recorded in its
  physical id as `{"failed": true}`, and an update's rollback then removes nothing,
  because what it made or adopted is unknown. A `create` callback that knows raises
  `custom_resource.CreateFailed(message, physical_id=..., companion=...)`, and the
  rollback's `remove_created` finds what was made. Neither kind of rollback removes
  anything for a failed Create that did not say, and a first create that adopted
  state keeps it when the stack's creation rolls back, because that state existed
  before the stack.
- **The grants.** Every handler is granted `cloudformation:DescribeStacks` on its own
  stack: a failed Create or Update during a rollback is answered by status, and a
  Delete with callbacks is decided by it. A handler with a `destroy` callback under the
  default cleanup also needs `cloudformation:ListStackResources`. Without them the
  status reads as unknown and a real stack delete becomes "keep", silently, so
  `test_custom_resource_contract.py` ties each handler's callbacks to its grants.
- **A Create that is part of an update** (a resource added or renamed by the update)
  sees `request.upgrade` true. With `create_during_upgrade="update"`, `run` hands such a
  Create to `update` with no old properties, for a handler whose Create path would
  reset what an update preserves.
- **Every request is answered.** An exception becomes `FAILED` with its message, except
  during an `UPDATE_ROLLBACK*` status and for a Delete outside the destroy rows, which
  are answered `SUCCESS` with the error in the reason, because a failed rollback leaves
  the stack in `UPDATE_ROLLBACK_FAILED`. A handler that would overrun its function's
  timeout is answered `TIMEOUT_MARGIN_SECONDS` before the deadline.
- **A function that also serves other traffic** routes first:
  `if custom_resource.is_custom_resource_event(event): return custom_resource.run(...)`.
- **A handler that dispatches Create and Update itself** (`crhelper`) passes its Delete
  to `custom_resource.answer_delete(event, context, destroy=...)`, which answers it and
  returns `True`, and returns `False` for anything else.

The gate in `scripts/tests/test_custom_resource_contract.py` holds every handler to
this: its entry function hands the request to `run` or `answer_delete`; no code in its
directory holds a `"Delete"` constant in any case, reads the `RequestType` key outside a
log line, or registers a `crhelper` Delete handler; no call whose name is destructive
(`delete_*`, `remove_*`, `revoke_*`, `stop_*`, ..., and
`put_bucket_notification_configuration` and `update_user_pool_client`) is reachable,
through the module's own functions and those it imports from its directory, from
anything the entry function runs for a custom-resource request outside the contract's
callbacks, before, after or around the call; no code compares a status with
`UPDATE_ROLLBACK_IN_PROGRESS`; none calls `DescribeStackResources`; and each handler
holds the grants its callbacks need.

One case the table does not tell apart: a nested stack that its parent's update
removes reports `DELETE_IN_PROGRESS`, so its handlers treat that Delete as a stack
delete. That is right when the update removes the nested stack's resources for good,
and would be wrong for a nested stack its parent renames, whose successor adopts the
state. No release renames one, and `scripts/tests/test_custom_resource_renames.py`
fails if a nested stack of the main template is renamed or a `renames.yaml` entry
names one, so the case has to be handled here before a release can do it.

## Renaming a custom resource

CloudFormation refuses to change a custom resource's `ServiceToken`, so when its
function is replaced (this release makes every function a container image) the
resource gets a new logical id, the old one with `G2` appended. The update then
sends Create to the new resource through the new function, and in
`UPDATE_COMPLETE_CLEANUP_IN_PROGRESS` sends the old resource's Delete to the old
function. Three things make that safe:

- **The new resource adopts.** Its Create finds the state the old resource managed
  and adopts it, so if the update rolls back, its Delete keeps that state for the
  resource the rollback returns to. When a later release renames it again
  (`ResourceG2` to `ResourceG3`), the rule also accepts a successor with the same
  id once the generation suffix is stripped (`generation_base`), so that release's
  handler reads the cleanup Delete as a rename.
- **The old Delete never runs the old code's destroy path.** It is the previous
  release's handler, which this module cannot change, so the upgrade neutraliser
  stops it. `terraform/translator/renames.yaml` lists every renamed resource under
  `neutralise`, for the neutraliser, in every template including the feature stacks.
- **Terraform forgets the old invocation** instead of destroying it: each renamed
  resource in the main template's tree has a `forget_old` entry under `renames`.

`scripts/tests/test_custom_resource_renames.py` derives the custom resources from
the templates and fails when one is neither renamed and listed nor new in the
release, or when the two lists disagree.

The one handler that cannot import this module is the image bootstrap, which is inline
code limited to the standard library and boto3. It carries its own status read, does
nothing on every Delete (the most conservative row), and
`lib/idp_sdk/tests/unit/test_image_bootstrap_handler.py::TestContract` tests each row.

## Testing a handler

`idp_common.cfn.testing` gives a handler's suite the stack status it needs without a
CloudFormation call, and the table's rows to parametrize over:

```python
import pytest
from idp_common.cfn import custom_resource as cr
from idp_common.cfn import testing


@pytest.mark.parametrize("row", testing.DELETE_ROWS, ids=testing.row_id)
@pytest.mark.parametrize("adopted", [True, False])
def test_delete_follows_the_table(monkeypatch, row, adopted):
    status, stack_id, kind = row
    harness = testing.Harness(monkeypatch, status)
    pid = cr.physical_id_with("my-dashboard", adopted=adopted)
    response = harness.invoke(index.handler, testing.event("Delete", physical_id=pid, stack_id=stack_id))
    action = testing.expected_action(kind, adopted)
    ...  # assert the dashboard exists, or not, as action says
```

A handler that passes neither `destroy` nor `remove_created` is answered before the
stack status is read, so every row runs the same lines; its suite may run one row and
assert that the status was never read, as `tests/unit/test_testset_deployers.py` does.

`DELETE_ROWS` includes both rollback statuses, the Terraform bridge and an unreachable
status. `expected_action` is written out from the design's table rather than calling
`delete_action`, so a test comparing the two does not compare the function with itself.

## Finding the feature platform host's functions (`idp_common.cfn.host_functions`)

An extension's `RegisterFeature` custom resource calls three functions of the host
stack. `host_functions.HostFunctions.shared(<MainStackName>, lambda_client)` finds them
when the handler runs, so that the extension template imports none of their ARNs (an
import would lock the export and block the host's upgrade): it invokes the fixed name
`<MainStackName>-fp-<function>` that a host of this release gives each one, and on an
older host, where that name does not exist, reads the ARN from the host's export with
`ListExports`, which takes no lock. `invoke_resolver(function, field_name, arguments)`
sends the resolver event shape the host functions parse. The module uses only the
standard library and boto3; `tests/unit/cfn/test_host_functions.py` holds its rules.

## What a registration records (`idp_common.cfn.registration`)

An extension's `RegisterFeature` handler adds two fields to its `registerFeature` call,
which the host stores in the extension's `InstalledFeatures` row and a host before 0.7.0
ignores. `registration.host_values(request.properties)` is the custom resource's
`HostValues` property: the host values (`/idp/<host>/<Name>` in Parameter Store) the
extension reads, which `idp-feature-cli validate` checks against the template.
`registration.artifact(stack_id=..., bucket=..., prefix=..., version=...)` is where the
stack came from (bucket, version-free prefix and version) and the stack's parameters,
read with `DescribeStacks` on the stack itself through the contract's `client()`, a
NoEcho one by key only; when they cannot be read the field carries no parameters rather
than failing the registration, and a Terraform bridge stack id is not read at all. The
values are bounded to `MAX_RECORDED_CHARACTERS` (48 KB, under the 64 KB the host's
`registerFeature` accepts), so the registration never fails on size: past it the
longest values are left out whole, never shortened, and their keys listed in
`omitted`. A consumer that applies the stack again from this record must refuse when
`omitted` names a parameter, rather than let the template's default stand in for it.
`idp-cli`'s re-apply after a host update does not depend on it: it reads every
parameter from the live stack, at its previous value, and reads `hostValues` and
`artifact.deployer` from the registration.
`tests/unit/cfn/test_registration.py` holds its rules.
