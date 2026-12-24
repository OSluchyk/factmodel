#!/usr/bin/env bash
# The notes of a GitHub release: the section of a version in CHANGELOG.md, without its heading.
#
# GitHub takes at most 125000 characters in the text of a release. A section above LIMIT is
# written short: the text before its first entry, the title of each entry, and a link to the
# file at the tag, which holds every entry in full.
#
# Usage: notes.sh <version> [<changelog>]    (prints the notes)
set -euo pipefail

VERSION="${1:?the version, as in 0.8.0}"
CHANGELOG="${2:-CHANGELOG.md}"
LIMIT="${LIMIT:-120000}"
REPOSITORY="${REPOSITORY:-https://github.com/OSluchyk/factmodel}"

SECTION="$(mktemp)"
trap 'rm -f "$SECTION"' EXIT
awk -v v="## $VERSION - " 'index($0, v) == 1 {on = 1; next} /^## / {on = 0} on' \
  "$CHANGELOG" > "$SECTION"
test -s "$SECTION" || { echo "stop: $CHANGELOG has no section '## $VERSION - <date>'" >&2; exit 1; }

if [ "$(wc -m < "$SECTION")" -le "$LIMIT" ]; then
  cat "$SECTION"
  exit 0
fi

# the text before the first entry
awk '/^- \*\*/ {exit} {print}' "$SECTION"
echo "### Changes"
echo
# the title of each entry: the bold text its line begins with. It ends at the first "**" that
# follows a character other than a space and is followed by a space or the end of the line.
awk '/^- \*\*/ {
  rest = substr($0, 5)
  from = 1
  while ((at = index(substr(rest, from), "**")) > 0) {
    end = from + at - 1
    before = substr(rest, end - 1, 1)
    after = substr(rest, end + 2, 1)
    if (end > 1 && before != " " && (after == " " || after == "")) {
      print "- " substr(rest, 1, end - 1)
      next
    }
    from = end + 2
  }
}' "$SECTION"
echo
echo "Each entry in full, with what changes for a model that exists:" \
  "[CHANGELOG.md]($REPOSITORY/blob/v$VERSION/CHANGELOG.md)."
