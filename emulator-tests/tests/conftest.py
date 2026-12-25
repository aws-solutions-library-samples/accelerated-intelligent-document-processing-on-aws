# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""The options and fixtures every theme shares: the deployed stack, and the scenario."""

from __future__ import annotations

import sys
from collections.abc import Iterator

import pytest
from harness import browser, catalogue
from harness.deploy import deployed, the_only_run
from harness.scenario import Deployment, Scenario
from harness.templates import REPO
from harness.verdict import Verdict

sys.path.insert(0, str(REPO / "scripts" / "tests"))
from first_party_provenance import assert_resolves_in  # noqa: E402

# An editable install can point to another checkout, and the run would then be green about
# that one.
for package in ("idp_common", "idp_sdk", "idp_cli"):
    assert_resolves_in(package, REPO / "template.yaml")


def _theme(item: pytest.Item) -> str:
    return item.path.parent.name


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("emulator tests")
    group.addoption("--only", help="run one theme, one scenario, or theme/scenario")
    group.addoption("--scenarios", action="store_true", help="list them and stop")
    group.addoption(
        "--keep",
        action="store_true",
        help="leave the emulator running, and reuse one deployed from the same files",
    )


def pytest_cmdline_main(config: pytest.Config) -> int | None:
    if config.getoption("--scenarios"):
        print(catalogue.text())
        return 0
    only = config.getoption("--only")
    if only and not any(
        catalogue.selected(only, theme, scenario)
        for theme, names in catalogue.scenarios().items()
        for scenario in names
    ):
        raise pytest.UsageError(
            f"no theme or scenario is named {only!r}. These are:\n{catalogue.text()}"
        )
    return None


def pytest_configure(config: pytest.Config) -> None:
    config.pluginmanager.register(Verdict(), "emulator-verdict")


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    if only := config.getoption("--only"):
        items[:] = [
            item
            for item in items
            if catalogue.selected(only, _theme(item), catalogue.name(item.path))
        ]
    for item in items:
        item.add_marker(pytest.mark.emulator)
        if _theme(item) == "web_ui" and (reason := browser.unavailable()):
            item.add_marker(pytest.mark.skip(reason=reason))


@pytest.fixture(scope="session")
def deployment(request: pytest.FixtureRequest) -> Iterator[Deployment]:
    """The checkout's stack in the emulator, deployed once for the whole run."""
    web_ui = any(
        _theme(item) == "web_ui" and not item.get_closest_marker("skip")
        for item in request.session.items
    )
    keep = request.config.getoption("--keep")
    capture = request.config.pluginmanager.getplugin("capturemanager")

    def tell(message: str) -> None:
        with capture.global_and_fixture_disabled():
            print(f"\n{message}", flush=True)

    with the_only_run(tell), deployed(keep=keep, web_ui=web_ui) as deployment:
        yield deployment


@pytest.fixture(autouse=True)
def only_the_emulator_is_called(deployment: Deployment) -> Iterator[None]:
    """Fail a test when anything called another host, even if a handler hid the error."""
    yield
    escaped = list(deployment.escaped)
    deployment.escaped.clear()
    assert not escaped, f"calls to hosts other than the emulator: {escaped}"


@pytest.fixture
def scenario(
    request: pytest.FixtureRequest, deployment: Deployment
) -> Iterator[Scenario]:
    """The test file's scenario, with its data folder of the same name."""
    name = catalogue.name(request.path)
    yield Scenario(name, request.path.parent / "data" / name, deployment)
    deployment.worker.wait_until_idle()
