"""``FACT_ALL_CODES=1`` judges the whole run also when pytest-xdist splits it over workers: each
worker sends the codes of its tests, and the controller adds them up (``tests/codes_plugin.py``).
"""

import os
import subprocess
import sys
from pathlib import Path

from tests.test_issue_codes import source_codes

ROOT = Path(__file__).resolve().parents[1]

MAKE = """
from factmodel.model.loader import LoadIssue


def test_make() -> None:
    LoadIssue("s", "{code}", "f", 1, 1, "m", "h")
"""


def test_the_codes_of_every_worker_are_counted(tmp_path: Path) -> None:
    first, second = sorted(source_codes()[0])[:2]
    # two files, so the two workers each run one and make one code
    (tmp_path / "test_a.py").write_text(MAKE.format(code=first), encoding="utf-8")
    (tmp_path / "test_b.py").write_text(MAKE.format(code=second), encoding="utf-8")
    env = {**os.environ, "FACT_ALL_CODES": "1", "PYTHONPATH": str(ROOT)}
    done = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-n",
            "2",
            "--dist",
            "loadfile",
            "-p",
            "tests.codes_plugin",
            "-p",
            "no:cacheprovider",
            str(tmp_path),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
    )
    out = done.stdout + done.stderr
    assert "2 passed" in out, out[-3000:]
    (line,) = [x for x in out.splitlines() if "issue code(s) no test produced" in x]
    missing = line.split(": ", 2)[2].split(", ")
    # the run fails (most codes were made by no test), but not for the two the workers made
    assert done.returncode == 1
    assert first not in missing and second not in missing
    assert len(missing) == len(source_codes()[0]) - 2
