#!/usr/bin/env python3
"""Generate or check the table of contents in the repository's Markdown documents.

A document opts in by containing the markers

    <!-- toc -->
    <!-- tocstop -->

and the text between them is replaced with a list of the `##` and `###` headings (code fences are skipped;
anchors follow GitHub's rules). Standard library only.

    python3 scripts/update_toc.py           # rewrite the tables of contents
    python3 scripts/update_toc.py --check   # exit 1 if any is out of date (used by the tests and CI)
"""
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
DOCUMENTS = [
    "README.md", "AGENTS.md", "THIRD_PARTY_NOTICES.md", "tests/README.md", "tests/AGENTS.md",
    "docs/troubleshooting.md", "docs/boot-tests.md", "docs/install/docker.md", "docs/install/unraid.md", "docs/install/portainer.md",
    "docs/install/proxmox.md", "docs/install/linux.md", "docs/install/windows.md",
]
START, END = "<!-- toc -->", "<!-- tocstop -->"
HEADING = re.compile(r"^(#{2,3})\s+(.*?)\s*#*\s*$")


def slug(text):
    """GitHub's heading anchor: lower-case, drop punctuation except hyphens and underscores, spaces to hyphens."""
    return re.sub(r"[^\w\- ]", "", text.lower()).replace(" ", "-")


def build(text):
    entries, seen, fenced = [], {}, False
    block = re.compile(re.escape(START) + r".*?" + re.escape(END), re.S)
    for line in block.sub("", text).splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
        match = None if fenced else HEADING.match(line)
        if not match:
            continue
        title = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", match.group(2))
        anchor = slug(title)
        count = seen.get(anchor, 0)
        seen[anchor] = count + 1
        entries.append((len(match.group(1)) - 2, match.group(2), anchor if not count else f"{anchor}-{count}"))
    return "\n".join(f"{'  ' * level}- [{title}](#{anchor})" for level, title, anchor in entries)


def render(text):
    block = re.compile(re.escape(START) + r".*?" + re.escape(END), re.S)
    if not block.search(text):
        return text
    return block.sub(lambda _: f"{START}\n{build(text)}\n{END}", text, count=1)


def main(argv):
    check = "--check" in argv
    stale = []
    for name in DOCUMENTS:
        path = REPO_ROOT / name
        text = path.read_text(encoding="utf-8")
        updated = render(text)
        if updated != text:
            stale.append(name)
            if not check:
                path.write_text(updated, encoding="utf-8")
    if stale and check:
        print("Out-of-date tables of contents: " + ", ".join(stale) + "\nRun: python3 scripts/update_toc.py", file=sys.stderr)
        return 1
    print("Updated: " + (", ".join(stale) if stale else "nothing to change"))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
