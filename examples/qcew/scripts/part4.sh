#!/usr/bin/env bash
# The commands docs/article-support-part4.md shows, on the published rows, in the order of
# the page. From the framework root, after fetch.sh and load.sh:
#
#   uv run examples/qcew/scripts/part4.sh > examples/qcew/measurements/run-part4.log
#   uv run examples/qcew/scripts/part4.sh before > examples/qcew/measurements/run-part4-before.log
#
# The first form asks the reference consumer as it is now. The second asks the consumer of tag
# v0.3.2 the same requests: ask_before.py extracts the tag with git archive into a temporary
# folder and runs its consumer, its layer and its framework code there, so nothing is checked
# out. Neither form changes a file of the repository; the exports go to OUT.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
cd "$ROOT/../.."
DB="${FACT_QCEW_DB:-examples/qcew/qcew.duckdb}"
case "$DB" in /*) ;; *) DB="$PWD/$DB" ;; esac
export FACT_DSN_QCEW_REAL="duckdb:///$DB"
M=examples/qcew
L=employment-wages
TAG=v0.3.2
OUT="${FACT_QCEW_EXPORT:-/tmp/qcew-export}"
run() { echo; echo "\$ $*"; "$@"; }

if [ "${1:-}" = before ]; then
  run python3 $M/scripts/ask_before.py $TAG new-castle-unclassified-2025q1
  run python3 $M/scripts/ask_before.py $TAG new-castle-unclassified-establishments-2025q1
  run python3 $M/scripts/ask_before.py $TAG new-castle-unclassified-2025q4
  run python3 $M/scripts/ask_before.py $TAG new-castle-unclassified-establishments-2025q4
  run python3 $M/scripts/ask_before.py $TAG new-castle-unclassified-2025q2
  run python3 $M/scripts/ask_before.py $TAG --request measure=employment_month3 area=10001 industry=2121 ownership=5 year=2025 qtr=1
  exit 0
fi

# one code and two measures
run python3 $M/scripts/ask.py new-castle-unclassified-2025q1
run python3 $M/scripts/ask.py new-castle-unclassified-establishments-2025q1
run python3 $M/scripts/ask.py new-castle-unclassified-2025q4
run python3 $M/scripts/ask.py new-castle-unclassified-establishments-2025q4
run python3 $M/scripts/ask.py new-castle-unclassified-2025q2
# no row at all: a request the corpus does not hold, because its reference would read no row
run python3 $M/scripts/ask.py --request measure=employment_month3 area=10001 industry=2121 ownership=5 year=2025 qtr=1
run python3 $M/scripts/ask.py de-private-unclassified-oty-2025q1
# what may be added
run python3 $M/scripts/ask.py de-private-wages-2025
run python3 $M/scripts/ask.py de-private-weekly-wage-2025
run python3 $M/scripts/ask.py new-castle-unclassified-wages-2025
# one full measure with three requests
run fact lookup --root $M --layer $L
run python3 $M/scripts/ask.py de-private-total-2025q1
run python3 $M/scripts/ask.py de-counties-petroleum-2025q3
run python3 $M/scripts/ask.py de-private-employment-2025
# what stays outside the model
run python3 $M/scripts/ask.py msa-coal-mining-2025q1
run python3 $M/scripts/ask.py msa-private-2025q3
run fact export --target dbt --root $M --layer $L --out $OUT/dbt
run grep employment_month3 $OUT/dbt/EXPORT_NOTES.md
run fact export --target ossie --root $M --layer $L --out $OUT/ossie
run grep employment_month3 $OUT/ossie/EXPORT_NOTES.md
