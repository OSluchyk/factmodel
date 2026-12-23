#!/usr/bin/env bash
# Put the DuckDB shell (the `duckdb` command) in a folder: scripts/ci/duckdb-shell.sh <folder>.
#
# CI runs it before the tests, so the test that runs a rendered DuckDB probe script has its
# shell (tests/probes/test_duckdb_script.py). The shell is the file the DuckDB project
# publishes on PyPI as `duckdb-cli`, for Linux on x86-64, named by version and by digest: a
# file with another digest stops the script. The version is the one uv.lock holds for the
# `duckdb` package, because a shell reads a database file of its own version only
# (tests/test_skips.py holds the two together).
set -euo pipefail

VERSION=2.0.0
FILE="duckdb_cli-$VERSION-py3-none-manylinux_2_17_x86_64.manylinux2014_x86_64.whl"
URL="https://files.pythonhosted.org/packages/0c/4e/23b9734e839eef5f004b3b533f52fcd0ad8f1b9b8ae1b30f4c02a4678b19/$FILE"
SHA256=3bc5fc0cdf0736270cc9e88bea6d16bc01c3a093f504a52557af100693202dbf

if [ "$#" -ne 1 ]; then
  echo "usage: scripts/ci/duckdb-shell.sh <folder>" >&2
  exit 2
fi
if [ "$(uname -s)-$(uname -m)" != Linux-x86_64 ]; then
  echo "the file named here is for Linux on x86-64; this is $(uname -s) on $(uname -m)" >&2
  exit 2
fi

folder=$1
mkdir -p "$folder"
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

curl --fail --silent --show-error --location --output "$work/$FILE" "$URL"
echo "$SHA256  $work/$FILE" | sha256sum --check --quiet
# a wheel is a zip file; the shell is one file of it
unzip -p "$work/$FILE" duckdb_cli/duckdb > "$folder/duckdb"
chmod +x "$folder/duckdb"
"$folder/duckdb" --version
