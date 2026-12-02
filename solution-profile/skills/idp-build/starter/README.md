# IDP configuration repository (starter)

Configuration as code for one deployment of the GenAI IDP Accelerator: the
configuration in `config/config.yaml`, offline tests for it, and `make` targets for
the live steps. See `../SKILL.md` for the whole build.

## Requirements

- Python 3.12 and GNU make (macOS and Linux both ship one)
- A checkout of the accelerator at the release you deploy (`IDP_REPO`). While this
  directory sits inside that checkout, under `solution-profile/skills/idp-build/starter`,
  the default finds it; once you copy the starter out, pass `IDP_REPO=<path>`.
- For the live targets only: `idp-cli` from the same checkout, and AWS credentials for
  the target account

## Offline: no AWS call, no credentials

```bash
make setup     # .venv with idp_common[image] and idp_sdk from IDP_REPO, plus pytest
make check     # validate the configuration, then run tests/
make init PRESET=<name>   # replace config/config.yaml with a preset from IDP_REPO
```

`make check` runs the accelerator's own configuration validation (the check behind
`idp-cli config-validate`) with AWS credentials removed from the environment, then the
tests in `tests/`: the configuration validates, every class is a JSON Schema, every
class's required fields exist, and the review confidence threshold is set.

## Live: approval first

Each of these prints its command and does nothing more unless run with `CONFIRM=1`.
Run that only once a person has approved the step.

| Target | Does | Needs |
|---|---|---|
| `make deploy` | Creates or updates the stack with this configuration | `STACK`, `ADMIN_EMAIL`, optional `REGION`, `TEMPLATE_URL` |
| `make update-config` | Uploads the configuration as a new revision of a profile | `STACK`, optional `CONFIG_PROFILE` |
| `make process-samples` | Processes the documents in `samples/` and waits | `STACK`, optional `SAMPLES` |
| `make evaluate` | Runs a Test Studio test set and waits | `STACK`, `TEST_SET` |
| `make delete` | Deletes the stack; data buckets and the KMS key are retained | `STACK` |

`samples/` is in `.gitignore`: sample documents are customer data.
