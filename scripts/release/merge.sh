#!/usr/bin/env bash
# The merge block: one change, from the working tree to a merge commit on main. No version, no
# tag, no upload (CONTRIBUTING.md, "From a change to a release").
#
# Template. Copy it to _work/merge-<issue>.sh and fill in the block below, or set the same names
# in the environment. The files it reads live under _work/merge-<issue>/ (never committed):
#   commit.txt   the commit message
#   pr.md        the pull request description
#   files.txt    the paths to commit, one a line
#
# Each step prints its name and can be run again: a step whose work is done says so and goes on.
# Needs: git, gh (signed in), uv, docker (for PostgreSQL).
set -euo pipefail

# --- fill in -----------------------------------------------------------------------------------
ISSUE="${ISSUE:?the issue number, as in 48}"
BRANCH="${BRANCH:?the branch, as in issue-48-faster-release-path}"
TITLE="${TITLE:?the title of the pull request}"
# -----------------------------------------------------------------------------------------------

ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"
WORK="$ROOT/_work/merge-$ISSUE"
PG_DSN="${FACT_PG_DSN:-postgresql://postgres@localhost:55432/postgres}"

step() { printf '\n== %s\n' "$*"; }
fail() { printf 'stop: %s\n' "$*" >&2; exit 1; }

for f in commit.txt pr.md files.txt; do
  test -s "$WORK/$f" || fail "$WORK/$f is missing or empty"
done
# bash 3.2 (macOS) has no mapfile
FILES=()
while IFS= read -r line; do
  [ -n "${line// /}" ] && FILES+=("$line")
done < "$WORK/files.txt"

step "1. branch $BRANCH"
git fetch --quiet origin main
if [ "$(git branch --show-current)" != "$BRANCH" ]; then
  if git show-ref --verify --quiet "refs/heads/$BRANCH"; then
    git switch "$BRANCH"
  else
    # the working tree comes along to the new branch
    git switch -c "$BRANCH" origin/main
  fi
fi

step "2. checks (locked, PostgreSQL, one suite on every core)"
# the state checked: the commit and every change on top of it; the same state is not checked twice
state="$(
  {
    git rev-parse HEAD
    git status --porcelain=v1 -uall
    git diff HEAD
    # a new file is only a name in the two lines above: its content counts too
    git ls-files --others --exclude-standard -z | xargs -0 shasum -a 256
  } | shasum -a 256 | cut -d' ' -f1
)"
if [ "$(cat "$WORK/checked" 2>/dev/null)" = "$state" ]; then
  echo "already checked: this state passed"
else
  uv sync --locked
  uv run ruff check .
  uv run ruff format --check .
  uv run mypy src
  docker compose up -d --wait
  FACT_PG_DSN="$PG_DSN" uv run pytest -q -n auto
  uv run fact check --root examples/chinook
  uv run fact check --root examples/qcew
  uv run fact check --root examples/tpch
  NO_MKDOCS_2_WARNING=1 uv run mkdocs build --strict
  echo "$state" > "$WORK/checked"
fi

step "3. commit"
git add -- "${FILES[@]}"
if git diff --cached --quiet; then
  echo "nothing to commit: the branch holds the files"
else
  git commit -F "$WORK/commit.txt"
fi
test -z "$(git status --porcelain=v1 -- "${FILES[@]}")" || fail "a listed file is not committed"
HEAD_SHA="$(git rev-parse HEAD)"
echo "head $HEAD_SHA"

step "4. push"
git push -u origin "$BRANCH"

step "5. pull request"
if PR="$(gh pr view "$BRANCH" --json number --jq .number 2>/dev/null)"; then
  echo "pull request #$PR exists"
else
  gh pr create --base main --head "$BRANCH" --title "$TITLE" --body-file "$WORK/pr.md"
  PR="$(gh pr view "$BRANCH" --json number --jq .number)"
fi
gh pr view "$PR" --json url --jq .url

step "6. CI of the pull request (ci.yml, one run on $HEAD_SHA)"
# the checks of a new push take a few seconds to show
for _ in $(seq 1 30); do
  gh pr checks "$PR" >/dev/null 2>&1 && break
  sleep 10
done
gh pr checks "$PR" --watch --fail-fast

step "7. merge (a merge commit; the head must be the commit CI checked)"
if [ "$(gh pr view "$PR" --json state --jq .state)" = "MERGED" ]; then
  echo "already merged"
else
  gh pr merge "$PR" --merge --match-head-commit "$HEAD_SHA"
fi
MERGE_SHA="$(gh pr view "$PR" --json mergeCommit --jq .mergeCommit.oid)"
echo "merge commit $MERGE_SHA"

step "8. CI of main on the merge commit (the commit a release would tag)"
RUN=""
for _ in $(seq 1 30); do
  RUN="$(gh run list --workflow ci.yml --branch main --event push --commit "$MERGE_SHA" \
    --limit 1 --json databaseId --jq '.[0].databaseId // empty')"
  [ -n "$RUN" ] && break
  sleep 10
done
test -n "$RUN" || fail "no ci run of main on $MERGE_SHA"
gh run watch "$RUN" --exit-status

step "done: #$PR merged as $MERGE_SHA, CI of main green"
