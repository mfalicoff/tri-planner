"""Check that a pull request title is a Conventional Commit.

Pull requests are squash-merged, so the title becomes the commit on master. CI passes the
title in the PR_TITLE environment variable, never interpolated into the shell. Standard
library only, so it runs without `uv sync`.
"""

import os
import re
import sys

TYPES = ("feat", "fix", "perf", "refactor", "revert", "docs", "test", "build", "ci", "style", "chore")

_PATTERN = re.compile(rf"^({'|'.join(TYPES)})(\([a-z0-9][a-z0-9._/-]*\))?(!)?: \S")


def check_pr_title(title: str | None) -> str | None:
    """Return None for a valid title, else why it is not valid."""
    if title is None or not title.strip():
        return "The PR title is empty."
    if _PATTERN.match(title):
        return None
    return (
        f'"{title}" is not a Conventional Commit title. Use `type(scope)!: summary` with a lowercase type '
        f"({', '.join(TYPES)}); the scope and `!` are optional, e.g. `fix(scheduler): keep rest days`."
    )


def main() -> int:
    title = os.environ.get("PR_TITLE")
    problem = check_pr_title(title)
    if problem:
        print(f"::error title=PR title::{problem}", file=sys.stderr)
        return 1
    print(f'PR title "{title}" is a Conventional Commit.')
    return 0


if __name__ == "__main__":
    sys.exit(main())
