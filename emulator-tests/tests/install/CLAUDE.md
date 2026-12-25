# install

Tests here assert what the stack holds when its deployment has finished, before anyone
uses it.

**Belongs here:** a resource that must exist, an output other parts read, a custom
resource's effect, the default configuration.

**Goes elsewhere:** what the application does with those resources. A queue that exists is
`install`. A message that moves through it is `ingest`.

`test_every_resource_can_be_read_back` asks each resource's own service for it, because the
emulator has reported `CREATE_COMPLETE` for resources it did not create. If you add a
resource of a new type to a template, that test fails and names the type. Add a reader for
it to `READERS` in `harness/resources.py`. If the emulator cannot create the type, add it
to `NOT_READ` with the reason.
