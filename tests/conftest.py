import pytest

from tests.install.wheel import Installed, install, install_bare

pytest_plugins = ["tests.codes_plugin", "tests.parts_plugin", "tests.skips_plugin"]


@pytest.fixture(scope="session")
def installed(tmp_path_factory: pytest.TempPathFactory) -> Installed:
    return install(tmp_path_factory.mktemp("wheel"))


@pytest.fixture(scope="session")
def bare(installed: Installed, tmp_path_factory: pytest.TempPathFactory) -> Installed:
    """The wheel of ``installed`` with no extra, in an environment of its own."""
    return install_bare(tmp_path_factory.mktemp("bare"), installed.wheel)
