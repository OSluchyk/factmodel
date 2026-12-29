#!/usr/bin/env bash
# The release block: tags the head of main, whose ci run passed, and publishes it. It does not run
# the suite: CI ran it on this commit (CONTRIBUTING.md, "From a change to a release").
#
# Template. Copy it to _work/release-<version>.sh and fill in VERSION, or set it in the
# environment. The version and its CHANGELOG heading are already on main: a pull request made
# them, merged with the merge block (scripts/release/merge.sh).
#
# Each step prints its name and can be run again: a step whose work is done says so and goes on.
# Needs: git, gh (signed in), uv. Target: under 15 minutes when CI is green.
set -euo pipefail

# --- fill in -----------------------------------------------------------------------------------
VERSION="${VERSION:?the version, as in 0.8.0}"
# -----------------------------------------------------------------------------------------------

TAG="v$VERSION"
REPOSITORY="https://github.com/OSluchyk/factmodel"
WHEEL="factmodel-$VERSION-py3-none-any.whl"
SDIST="factmodel-$VERSION.tar.gz"
ROOT="$(git rev-parse --show-toplevel)"
cd "$ROOT"
START=$SECONDS

step() { printf '\n== %s (%ss)\n' "$*" "$((SECONDS - START))"; }
fail() { printf 'stop: %s\n' "$*" >&2; exit 1; }

step "1. the commit to tag is the head of main"
git fetch --quiet --tags origin main
SHA="$(git rev-parse origin/main)"
if [ "$(git branch --show-current)" != "main" ]; then git switch main; fi
git merge --quiet --ff-only origin/main
test "$(git rev-parse HEAD)" = "$SHA" || fail "local main is not origin/main"
test -z "$(git status --porcelain=v1 --untracked-files=no)" || fail "the working tree has changes"
if git rev-parse -q --verify "refs/tags/$TAG" >/dev/null; then
  test "$(git rev-parse "$TAG^{commit}")" = "$SHA" || fail "$TAG exists on another commit"
fi
echo "main $SHA"

step "2. the ci run of that commit passed (it is not run again)"
CI="$(gh run list --workflow ci.yml --branch main --event push --commit "$SHA" --limit 1 \
  --json databaseId,status --jq '.[0] | select(.) | "\(.databaseId) \(.status)"')"
test -n "$CI" || fail "no ci run of main on $SHA: was it merged with the merge block?"
read -r CI_ID CI_STATUS <<<"$CI"
if [ "$CI_STATUS" != "completed" ]; then
  echo "ci run $CI_ID is still running; waiting for it"
  gh run watch "$CI_ID" --exit-status >/dev/null || true
fi
CONCLUSION="$(gh run view "$CI_ID" --json conclusion --jq .conclusion)"
test "$CONCLUSION" = "success" || fail "ci run $CI_ID of $SHA: $CONCLUSION"
echo "ci run $CI_ID: success"

step "3. the last night run (grids, every issue code, newest dependencies)"
HEAVY="$(gh run list --workflow ci.yml --branch main --status completed --limit 20 \
  --json databaseId,event,headSha,conclusion \
  --jq '[.[] | select(.event == "schedule" or .event == "workflow_dispatch")][0]
        | select(.) | "\(.databaseId) \(.headSha) \(.conclusion)"')"
if [ -z "$HEAVY" ]; then
  echo "warning: no night run yet; start one with: gh workflow run ci.yml --ref main"
else
  read -r HEAVY_ID HEAVY_SHA HEAVY_CONCLUSION <<<"$HEAVY"
  echo "run $HEAVY_ID on $HEAVY_SHA: $HEAVY_CONCLUSION"
  test "$HEAVY_CONCLUSION" = "success" ||
    fail "the last night run failed: correct main first, or release a known state"
  test "$HEAVY_SHA" = "$SHA" ||
    echo "note: it ran on an older commit of main; the grids of $SHA run tonight"
fi

step "4. the version"
uv sync --locked --quiet
test "$(uv version --short)" = "$VERSION" || fail "pyproject.toml says $(uv version --short)"
grep -q "^## $VERSION - " CHANGELOG.md || fail "CHANGELOG.md has no heading '## $VERSION - <date>'"
if grep -q '^## Unreleased' CHANGELOG.md; then
  fail "CHANGELOG.md still has '## Unreleased': its entries belong under ## $VERSION"
fi
LEFT="$(git ls-files changelog.d | grep -v '/README\.md$' || true)"
test -z "$LEFT" || fail "changelog.d still has entries, gather them with changelog.py: $LEFT"
echo "factmodel $VERSION"

step "5. the three gates"
uv run fact check --root examples/chinook
uv run fact check --root examples/qcew
uv run fact check --root examples/tpch

step "6. the package, and the notes of the release"
rm -rf dist
uv build --quiet
uv run twine check --strict dist/*
# written before the tag is pushed, so a section the notes cannot be made from leaves no tag.
# The section of the version without its heading, written short when it is above what GitHub
# takes (scripts/release/notes.sh)
NOTES="$(mktemp)"
REPOSITORY="$REPOSITORY" bash scripts/release/notes.sh "$VERSION" CHANGELOG.md > "$NOTES"
test "$(wc -m < "$NOTES")" -le 124000 || fail "the notes are longer than GitHub takes"
echo "notes: $(wc -m < "$NOTES") characters"

step "7. the tag $TAG"
if git ls-remote --exit-code --tags origin "refs/tags/$TAG" >/dev/null; then
  echo "$TAG is on origin"
else
  git rev-parse -q --verify "refs/tags/$TAG" >/dev/null ||
    git tag -a "$TAG" -m "factmodel $VERSION" "$SHA"
  git push origin "$TAG"
fi

step "8. the GitHub release"
if gh release view "$TAG" >/dev/null 2>&1; then
  echo "release $TAG exists"
else
  # how to check that the files on PyPI were built here (publish.yml, docs/faq.md)
  cat >> "$NOTES" <<NOTES

### Verify the files on PyPI

Each file on PyPI carries an attestation that publish.yml built it from this repository:

\`\`\`bash
uvx pypi-attestations verify pypi --repository $REPOSITORY pypi:$WHEEL
uvx pypi-attestations verify pypi --repository $REPOSITORY pypi:$SDIST
\`\`\`
NOTES
  gh release create "$TAG" --verify-tag --title "factmodel $VERSION" --notes-file "$NOTES"
fi

step "9. the upload to PyPI (publish.yml)"
RUN=""
for _ in $(seq 1 30); do
  RUN="$(gh run list --workflow publish.yml --event release --limit 10 \
    --json databaseId,headBranch --jq "[.[] | select(.headBranch == \"$TAG\")][0].databaseId // empty")"
  [ -n "$RUN" ] && break
  sleep 10
done
test -n "$RUN" || fail "no publish run for $TAG"
gh run watch "$RUN" --exit-status

step "10. fact demo from PyPI"
DEMO="$(mktemp -d)"
ok=""
# an upload takes a little while to reach the index
for _ in $(seq 1 10); do
  if (cd "$DEMO" && uvx --refresh --from "factmodel==$VERSION" fact demo); then
    ok=1
    break
  fi
  sleep 30
done
test -n "$ok" || fail "fact demo of factmodel==$VERSION from PyPI"

step "11. the attestation of each file on PyPI"
for file in "$WHEEL" "$SDIST"; do
  uvx pypi-attestations verify pypi --repository "$REPOSITORY" "pypi:$file" ||
    fail "$file on PyPI has no attestation from $REPOSITORY"
done

step "done: $TAG released from $SHA"
echo "installed.yml now runs the demo on three systems: gh run list --workflow installed.yml"
