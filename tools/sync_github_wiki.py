#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Publish docs/wiki/*.md to the repository's GitHub Wiki.

GitHub renders wiki pages as Markdown. The files in docs/wiki are written so
they also work when browsing the main repository (relative links to sources,
screenshots and HTML help). This script rewrites those repository links to
absolute URLs / GitHub wiki page links in a temporary clone and pushes it.

The wiki repository does not exist until the first page is created in the
GitHub web UI: open https://github.com/freebsdmax/SDRScan/wiki and click
"Create the first page". After that run:

    python tools/sync_github_wiki.py
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WIKI_SRC = ROOT / "docs" / "wiki"
DEFAULT_REMOTE = "https://github.com/freebsdmax/SDRScan.wiki.git"
REPO = "freebsdmax/SDRScan"
SITE = f"https://{REPO.split('/')[0]}.github.io/SDRScan"
RAW = f"https://raw.githubusercontent.com/{REPO}/main"
BLOB = f"https://github.com/{REPO}/blob/main"
SITE_BASE = f"https://github.com/{REPO}"

LINK_RE = re.compile(r"\]\(([^)]+)\)")
IMAGE_RE = re.compile(r"!\[([^\]]*)\]\(([^)]+)\)")


def rewrite_target(target: str) -> str:
    """Turn a repo-relative target into a URL that works on the GitHub Wiki."""
    value = target.strip()
    if value.startswith(("#", "http://", "https://", "mailto:")):
        return value
    # Screenshots and other repository files live in the main repo, not in
    # the wiki git repository.
    prefix = "../screenshots/"
    if value.startswith(prefix):
        return f"{RAW}/docs/screenshots/{value[len(prefix):]}"
    if value.startswith("../help/src"):
        rest = value[len("../help/src"):]
        if rest in ("", "/"):
            rest = "/index.html"
        elif rest.startswith("/"):
            rest = rest if rest.endswith(".html") else rest + ".html"
        return f"{SITE}/help/site{rest}"
    if value.startswith("../help/out/"):
        return f"{SITE}/help/site/"
    if value == "../PROTOCOL.md":
        return f"{BLOB}/docs/PROTOCOL.md"
    if value == "../ARCHITECTURE.md":
        return f"{BLOB}/docs/ARCHITECTURE.md"
    if value in ("../../README.md", "../../README"):
        return f"{SITE_BASE}#readme"
    if value.startswith("docs/wiki/"):
        name = value.rsplit("/", 1)[-1]
        return name[:-3] if name.endswith(".md") else name
    # Wiki pages are siblings: Foo.md -> Foo.
    if "/" not in value and value.endswith(".md"):
        return value[:-3]
    return value


def transform(text: str) -> str:
    def replace(match: re.Match[str]) -> str:
        return "](" + rewrite_target(match.group(1)) + ")"

    return LINK_RE.sub(replace, text)


def run_git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=cwd, text=True, encoding="utf-8", errors="replace",
        capture_output=True, check=check,
    )


def publish(remote: str, message: str) -> int:
    files = sorted(WIKI_SRC.glob("*.md"))
    if not files or not (WIKI_SRC / "Home.md").exists():
        print(f"No wiki pages found in {WIKI_SRC}", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory(prefix="sdrscan-wiki-") as tmp:
        work = Path(tmp) / "wiki"
        clone = run_git(Path(tmp), "clone", "--depth", "1", remote, str(work), check=False)
        if clone.returncode != 0:
            print(
                "Cannot clone the GitHub Wiki repository. Open "
                f"{SITE_BASE}/wiki and create the first page once, then retry.\n"
                + (clone.stderr or "").strip(),
                file=sys.stderr,
            )
            return 1
        for old in work.glob("*.md"):
            old.unlink()
        for source in files:
            target = work / source.name
            target.write_text(transform(source.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")
            print("wiki:", source.name)
        run_git(work, "add", "-A")
        status = run_git(work, "status", "--porcelain")
        if not status.stdout.strip():
            print("Wiki is already up to date.")
            return 0
        run_git(work, "config", "user.name", "SDR Scan")
        run_git(work, "config", "user.email", "sdrscan@localhost")
        run_git(work, "commit", "-m", message)
        push = run_git(work, "push", "origin", "HEAD", check=False)
        if push.returncode != 0:
            print(push.stdout)
            print(push.stderr, file=sys.stderr)
            return push.returncode
        print("GitHub Wiki updated:", f"{SITE_BASE}/wiki")
        return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--remote", default=DEFAULT_REMOTE)
    parser.add_argument("--message", default="Sync wiki from docs/wiki")
    args = parser.parse_args()
    return publish(args.remote, args.message)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    raise SystemExit(main())
