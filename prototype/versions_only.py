"""The version search alone, without the inclusions: versions_only.py <model root>."""

import sys
import time
from pathlib import Path

from factmodel import propose
from factmodel.cli import _propose_setup

snap, session, _, _ = _propose_setup(Path(sys.argv[1]), "db", None, None, "synthetic")
tables = propose._tables(snap)
stats = {o.name: propose.stats_of(session, o) for o in tables}
first, start = session.queries, time.perf_counter()
for v in propose._versions(session, tables, stats):
    print(v)
print(f"{len(tables)} tables, {session.queries - first} version queries, "
      f"{time.perf_counter() - start:.1f} s, failed {session.failed}")
