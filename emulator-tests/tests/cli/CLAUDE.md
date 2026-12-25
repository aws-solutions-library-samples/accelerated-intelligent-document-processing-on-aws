# cli

Tests here assert what an `idp-cli` command does to a running stack.

**Belongs here:** a command that needs a deployed stack, run as a user runs it, with its
exit status and the files it writes.

**Goes elsewhere:** a command's options and messages, which `lib/idp_cli_pkg/tests` checks
without a stack. The commands that build, publish or deploy cannot run here, because the
emulator holds no container images.

Run the checkout's CLI in its own process, as `idp_cli()` in `run_inference_test.py` does.
