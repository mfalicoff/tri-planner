"""Which Tri Planner is running: its version (`pyproject.toml`, raised by release-please) and the commit its image was
built from (`TRI_PLANNER_COMMIT`, set by the Dockerfile). Pure."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as installed_version

REPOSITORY = "https://github.com/mfalicoff/tri-planner"
_COMMIT = re.compile(r"[0-9a-f]{7,40}")


@dataclass(frozen=True)
class Build:
    version: str
    commit: str | None = None  # None for a build that doesn't say, such as a checkout run directly

    @property
    def short_commit(self) -> str | None:
        return self.commit[:7] if self.commit else None

    @property
    def commit_url(self) -> str | None:
        return f"{REPOSITORY}/commit/{self.commit}" if self.commit else None

    @property
    def releases_url(self) -> str:
        return f"{REPOSITORY}/releases"


def running(env: Mapping[str, str] = os.environ) -> Build:
    try:
        version = installed_version("tri-planner")
    except PackageNotFoundError:
        version = "unknown"
    commit = env.get("TRI_PLANNER_COMMIT", "").strip().lower()
    return Build(version, commit if _COMMIT.fullmatch(commit) else None)
