"""#92: a schema declared with capital letters, against the catalog of PostgreSQL that holds it
in lower case, is one schema to ``fact sync --against`` (D-048)."""

import re
import uuid
from pathlib import Path

from tests.adapters.helpers import PG_DSN, needs_pg
from tests.sync.test_alignment import _declare, _rows
from tests.sync.test_schema_in_physical_name import SCHEMA, _root, _run

# the schema of the model, as a file with capital letters writes it
DECLARED = (
    SCHEMA.replace("stats.areas", "Stats.Areas")
    .replace("stats.employment", "STATS.Employment")
    .replace("area_code TEXT PRIMARY KEY", "Area_Code TEXT PRIMARY KEY")
    .replace(
        "industry_code TEXT NOT NULL,", "Industry_Code TEXT NOT NULL REFERENCES stats.INDUSTRIES,"
    )
    .replace(
        "area_code TEXT NOT NULL", "AREA_CODE TEXT NOT NULL REFERENCES stats.areas (area_code)"
    )
)


@needs_pg
def test_a_schema_declared_in_capital_letters_against_its_catalog(tmp_path: Path) -> None:
    from sqlalchemy import create_engine, text

    assert PG_DSN is not None and DECLARED.count("REFERENCES") == 2 and "Stats.Areas" in DECLARED
    schema = f"t_{uuid.uuid4().hex[:8]}"
    engine = create_engine(PG_DSN)
    root = _root(tmp_path)
    source = root / "sources" / "stats-db.yaml"
    added = "adapter: sql\ndsn_env: FACT_TEST_STATS_DSN\n"
    source.write_text(source.read_text(encoding="utf-8") + added, encoding="utf-8")
    try:
        with engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            deployed = re.sub(r"(?i)\bstats\.", f"{schema}.", DECLARED)
            for statement in filter(str.strip, deployed.split(";")):
                conn.execute(text(statement))
        url = f"{PG_DSN}?options=-csearch_path%3D{schema}"
        _run(root, "snapshot", "--source", "stats-db", "--date", "2026-11-01", url=url)
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        engine.dispose()
    _declare(tmp_path, root, "ddl", DECLARED, "postgres")
    _run(root, "snapshot", "--source", "ddl", "--date", "2026-11-01")
    output = _run(root, "sync", "--source", "ddl", "--against", "stats-db")
    assert _rows(root) == [], output
