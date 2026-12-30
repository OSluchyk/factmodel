"""The files of the repository without the generated pages of the site.

`docs/_site/hooks.py` deletes `docs/_site/pages` and writes it again on every build of the
site, so what stands there depends on another process and on the last build. Git
ignores all of it but `.gitkeep`.
"""

import os
from collections.abc import Iterator
from pathlib import Path

GENERATED = Path("docs/_site/pages")


def written_files(root: Path, folder: str = ".") -> Iterator[Path]:
    """Every file under ``folder`` of the repository ``root``, without the generated pages.

    ``folder`` is a plain path, not one of a generated folder. The walk does not enter the
    generated pages, so no path of them reaches the caller, who would fail to read a page that
    a build has deleted meanwhile.
    """
    generated = root / GENERATED
    for here, dirs, files in os.walk(root / folder):
        dirs[:] = [d for d in dirs if Path(here, d) != generated]
        yield from (Path(here, name) for name in files)
