"""Gather the entries of changelog.d/ into the section of a version in CHANGELOG.md.

Usage: python scripts/release/changelog.py <version> <date>    (in the root of the repository)

What stands under "## Unreleased" goes into the same section, after the entries of the files. The
files are deleted, README.md stays. Nothing is written when an entry is not in the form of
changelog.d/README.md, or when CHANGELOG.md has a section of the version already.
"""

import re
import sys
from pathlib import Path

UNRELEASED = "## Unreleased\n"


def entries(folder: Path) -> list[Path]:
    return sorted(p for p in folder.glob("*.md") if p.name != "README.md")


def problem(text: str) -> str | None:
    """What keeps the text of one file from being a part of a section."""
    if not text.startswith("- **"):
        return "does not start with '- **'"
    if re.search(r"^#{1,2} ", text, re.MULTILINE):
        return "has a heading, which would end the section of the version"
    return None


def gather(changelog: str, texts: list[str], version: str, date: str) -> str:
    """The changelog with one new section, which holds the texts and the unreleased entries."""
    if re.search(rf"^## {re.escape(version)} - ", changelog, re.MULTILINE):
        raise SystemExit(f"stop: CHANGELOG.md already has a section of {version}")
    first = re.search(r"^## ", changelog, re.MULTILINE)
    at = first.start() if first else len(changelog)
    head, rest = changelog[:at].rstrip("\n"), changelog[at:]
    old = ""
    if rest.startswith(UNRELEASED):
        rest = rest[len(UNRELEASED) :]
        after = re.search(r"^## ", rest, re.MULTILINE)
        end = after.start() if after else len(rest)
        old, rest = rest[:end], rest[end:]
    parts = [part.strip("\n") for part in (*texts, old) if part.strip()]
    if not parts:
        raise SystemExit("stop: there is no entry for the version")
    section = "\n\n".join([head, f"## {version} - {date}", *parts])
    return section + "\n" + (f"\n{rest}" if rest else "")


def main(version: str, date: str) -> None:
    changelog = Path("CHANGELOG.md")
    files = entries(Path("changelog.d"))
    texts = [file.read_text(encoding="utf-8") for file in files]
    wrong = [f"{f} {why}" for f, text in zip(files, texts, strict=True) if (why := problem(text))]
    if wrong:
        raise SystemExit("stop: " + "; ".join(wrong))
    new = gather(changelog.read_text(encoding="utf-8"), texts, version, date)
    changelog.write_text(new, encoding="utf-8", newline="\n")
    for file in files:
        file.unlink()
    print(f"CHANGELOG.md: {version}, {len(files)} files gathered")


if __name__ == "__main__":
    if len(sys.argv) != 3 or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", sys.argv[2]):
        raise SystemExit("usage: changelog.py <version> <date as 2026-01-31>")
    main(sys.argv[1], sys.argv[2])
