#!/usr/bin/env python3
"""Fail when the fork differs from upstream at a path the AGENTS.md table does not list.

The fork's rule is that every divergence from upstream is recorded in the table in
`AGENTS.md`. This check diffs the fork against upstream's `main` and fails on any path
that differs without a row, so a merge cannot add a divergence quietly.

Run it from anywhere in the repo:

    git fetch --no-tags https://github.com/chatmail/core main:refs/remotes/upstream/main
    python3 scripts/check-divergences.py

It needs upstream's history in the repository, because the comparison is against the
merge base, not against upstream's tip: paths upstream added since the last merge are
not our divergences.
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
AGENTS = REPO / "AGENTS.md"
HEADING = "## Divergences from upstream"


def is_path_token(token: str) -> bool:
    """Whether a backticked word in the table's first column names a path.

    A path normally has a slash or a dot. A top-level file can have neither,
    which is why `MAINTAINERS` and `CONTRIBUTORS` could not be listed at all: the
    check only looked at the token's shape, so both files sat red from the day
    they landed. Asking the tree settles it for the shapes the shape cannot.
    """
    return "/" in token or "." in token or (REPO / token).is_file()


def listed_paths(text: str) -> list[str]:
    """Paths named in the first column of the divergence table."""
    if HEADING not in text:
        sys.exit(f"no '{HEADING}' section in {AGENTS}")
    section = text.split(HEADING, 1)[1]
    # Only the table under this heading: a later section's tables are not the
    # divergence table, and reading them would let a row that is not a path
    # silence a path that is.
    section = section.split("\n## ", 1)[0]
    paths = []
    for line in section.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        first = stripped.strip("|").split("|")[0].strip()
        if first.lower() == "path" or set(first) <= set("-: "):
            continue
        for token in re.findall(r"`([^`]+)`", first):
            if is_path_token(token):
                paths.append(token)
    return paths


def changed_paths(ref: str) -> list[str]:
    """Paths that differ from `ref`, compared at the merge base."""
    result = subprocess.run(
        ["git", "-C", str(REPO), "diff", "--name-only", f"{ref}...HEAD"],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        sys.exit(
            f"cannot diff against {ref}: {result.stderr.strip()}\n"
            "Fetch upstream first: git fetch --no-tags https://github.com/chatmail/core "
            "main:refs/remotes/upstream/main"
        )
    return [line for line in result.stdout.splitlines() if line.strip()]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--upstream-ref",
        default="upstream/main",
        help="upstream's main as a local ref (default: upstream/main)",
    )
    args = parser.parse_args()

    listed = listed_paths(AGENTS.read_text())
    changed = changed_paths(args.upstream_ref)

    unlisted = sorted(set(changed) - set(listed))
    stale = sorted(set(listed) - set(changed))

    for path in stale:
        print(
            f"note: {path} is in the table but no longer differs from upstream; "
            "drop its row",
            file=sys.stderr,
        )

    if unlisted:
        print(
            "These paths differ from upstream without a row in the AGENTS.md table:",
            file=sys.stderr,
        )
        for path in unlisted:
            print(f"  {path}", file=sys.stderr)
        print(
            f"\nAdd a row for each to {AGENTS.relative_to(REPO)}: path, what changed, why.",
            file=sys.stderr,
        )
        return 1

    print(
        f"OK: all {len(changed)} paths that differ from {args.upstream_ref} "
        f"are listed in {AGENTS.relative_to(REPO)}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
