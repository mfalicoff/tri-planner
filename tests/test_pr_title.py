import importlib.util
from pathlib import Path

import pytest

_spec = importlib.util.spec_from_file_location("pr_title", Path(__file__).parents[1] / "scripts" / "pr_title.py")
pr_title = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(pr_title)


@pytest.mark.parametrize(
    "title",
    [
        "feat: add race profiles",
        "fix(scheduler): keep rest days",
        "ci(workflows): run tests on pull requests",
        "refactor!: rename settings",
        "chore(deps)!: drop Python 3.11",
        "docs(agents/dev-worker): clarify hand over",
    ],
)
def test_accepts_conventional_commit_titles(title):
    assert pr_title.check_pr_title(title) is None


@pytest.mark.parametrize(
    "title",
    [
        "Update all dependencies",
        "Feat: capital type",
        "feat add colon",
        "feat:no space",
        "feat(): empty scope",
        "feat(Scope): uppercase scope",
        "feature: unknown type",
        "feat: ",
    ],
)
def test_rejects_other_titles(title):
    assert pr_title.check_pr_title(title) is not None


@pytest.mark.parametrize("title", [None, "", "   "])
def test_rejects_empty_titles(title):
    assert pr_title.check_pr_title(title) == "The PR title is empty."


def test_main_reads_the_title_from_the_environment(monkeypatch, capsys):
    monkeypatch.setenv("PR_TITLE", "ci: check titles")
    assert pr_title.main() == 0
    monkeypatch.setenv("PR_TITLE", "Check titles")
    assert pr_title.main() == 1
    assert "::error title=PR title::" in capsys.readouterr().err
