"""The files of the repository that a test may read as written text.

`docs/_site/hooks.py` deletes `docs/_site/pages` and writes it again on every build of the
site, so what stands there depends on another process and on the last build. Git ignores it.
"""

import os
from collections.abc import Iterator
from pathlib import Path

GENERATED = Path("docs/_site/pages")


def written_files(root: Path, folder: str = ".") -> Iterator[Path]:
    """Every file under ``folder`` of the repository ``root``, without the generated pages.

    The walk does not enter the generated folder. To filter the result of ``rglob`` is not
    enough: ``rglob`` lists the folder first, and fails when a build deletes it meanwhile.
    """
    generated = root / GENERATED
    for here, dirs, files in os.walk(root / folder):
        dirs[:] = [d for d in dirs if Path(here, d) != generated]
        yield from (Path(here, name) for name in files)
