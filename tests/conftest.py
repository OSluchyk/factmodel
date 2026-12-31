from pathlib import Path

import pytest

from factmodel import probes
from factmodel.io.yaml_strict import load
from factmodel.model.types import GeneratorMark
from tests.install.wheel import Installed, install, install_bare

pytest_plugins = ["tests.codes_plugin", "tests.parts_plugin", "tests.skips_plugin"]

# The probe files of the examples name the sqlglot of ``uv.lock``. On a newer one (the job
# ``fresh``) the suite takes that name for the running one: a query that sqlglot words in another
# way fails a test there, and the number of its version alone does not.
_PROBE = Path(__file__).parents[1] / "examples/chinook/probes/row-count-track.yaml"
_LOCKED = load(_PROBE).data["generator"]["sqlglot"]
probes.RUNNING = GeneratorMark(revision=probes.REVISION, sqlglot=_LOCKED)


@pytest.fixture(scope="session")
def installed(tmp_path_factory: pytest.TempPathFactory) -> Installed:
    return install(tmp_path_factory.mktemp("wheel"))


@pytest.fixture(scope="session")
def bare(installed: Installed, tmp_path_factory: pytest.TempPathFactory) -> Installed:
    """The wheel of ``installed`` with no extra, in an environment of its own."""
    return install_bare(tmp_path_factory.mktemp("bare"), installed.wheel)
