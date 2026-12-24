#!/usr/bin/env bash
# measure.sh <file.duckdb> <out folder> <tree> [versions-only]
# Runs keys and joins (or the version search alone) of one tree on a copy of one database.
set -eu
db=$1; out=$2; tree=$3; only=${4:-}
here=$(cd "$(dirname "$0")/.." && pwd)
rm -rf "$out"; mkdir -p "$out"; cp "$db" "$out/db.duckdb"; cd "$out"
fact() { PYTHONPATH="$tree/src" uv run --locked --project "$here" --extra duckdb python -c 'from factmodel.cli import app; app()' "$@"; }
export FACT_DSN_DB="duckdb:///$out/db.duckdb"
fact init m --profile statistics >/dev/null
fact source add --root m --id db --title DB --kind warehouse --access-mode agent_read --adapter sql --engine duckdb --location main --dsn-env FACT_DSN_DB >/dev/null
fact snapshot --root m --source db --date 2026-12-24 >/dev/null
if [ "$only" = versions-only ]; then
  PYTHONPATH="$tree/src" uv run --locked --project "$here" --extra duckdb python "$here/prototype/versions_only.py" m
else
  fact propose keys --root m --source db --environment local --data-quality synthetic | tee keys.out
  fact propose joins --root m --source db --environment local --data-quality synthetic | tee joins.out
  cp m/drafts/db/joins.yaml joins.yaml
fi
rm -f db.duckdb db.duckdb.wal
