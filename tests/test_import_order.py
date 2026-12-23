"""The order of the code: every module is in a package's folder, a package imports only itself and the ones before it,
and no modules import each other in a circle. Every import counts, also one inside a function or for a type only.

When this fails for an import, the thing imported usually belongs in a lower package, or the caller above should pass it
in; hiding the import inside a function doesn't pass.
"""

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

SOURCE = Path(__file__).parents[1] / "src" / "tri_planner"

# The packages, the folders in `src/tri_planner`, in order: each may import only itself and the ones before it.
ORDER = ["core", "planning", "storage", "sources", "training", "replanning", "sending", "web"]
# What stays outside the folders, and the package it counts as. `version` keeps its place because the container image is
# checked by that name (.github/workflows/image.yml, which releases run too); nothing new belongs here.
TOP_LEVEL = {"__init__": "core", "version": "core"}


class Import(NamedTuple):
    module: str  # what is imported, without `tri_planner.`
    line: int
    text: str


def package_of(module: str) -> str | None:
    folder = module.split(".")[0]
    return folder if folder in ORDER else TOP_LEVEL.get(module)


def modules(root: Path) -> dict[str, Path]:
    """Every module under ``root`` by its dotted name; a folder's `__init__.py` is the folder's name."""
    found = {}
    for path in sorted(root.rglob("*.py")):
        parts = path.relative_to(root).with_suffix("").parts
        found[".".join(parts[:-1] if len(parts) > 1 and parts[-1] == "__init__" else parts)] = path
    return found


def imports(path: Path, root: Path, known: dict[str, Path]) -> Iterator[Import]:
    """The app's own modules a file imports, anywhere in it."""
    folder = ["tri_planner", *path.relative_to(root).parts[:-1]]
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            wanted = [(a.name, None) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = folder[: len(folder) - node.level + 1] if node.level else []
            source = ".".join([*base, *([node.module] if node.module else [])])
            wanted = [(source, a.name) for a in node.names]
        else:
            continue
        for source, name in wanted:
            if source.split(".")[0] != "tri_planner":
                continue
            inside = source.removeprefix("tri_planner").lstrip(".")
            whole = ".".join(x for x in (inside, name) if x)
            # `from .web import site` is the module `web.site`; `from .store import Store` is `store`.
            target = whole if whole in known else inside or "__init__"
            yield Import(target, node.lineno, ast.unparse(node))


def problems(root: Path) -> list[str]:
    known = modules(root)
    graph = {m: list(imports(path, root, known)) for m, path in known.items()}
    found = [f"{known[m]}: move {m} into one of the packages: {', '.join(ORDER)}" for m in known if not package_of(m)]
    for m, wanted in graph.items():
        for i in wanted:
            here, there = package_of(m), package_of(i.module)
            if here and there and ORDER.index(there) > ORDER.index(here):
                found.append(f"{known[m]}:{i.line}: {here} may not import {there}: {i.text}")
    for circle in circles({m: {i.module for i in wanted} - {m} for m, wanted in graph.items()}):
        lines = [f"  {known[m]}:{i.line}: {i.text}" for m in circle for i in graph[m] if i.module in circle]
        found.append("\n".join([f"{', '.join(circle)} import each other in a circle:", *lines]))
    return found


def circles(graph: dict[str, set[str]]) -> list[list[str]]:
    """The groups of modules that each reach every other one of their group."""
    reached = {}
    for start in graph:
        seen, left = set(), [start]
        while left:
            for m in graph.get(left.pop(), ()):
                if m not in seen:
                    seen.add(m)
                    left.append(m)
        reached[start] = seen
    groups = {tuple(sorted(n for n in reached[m] if m in reached[n])) for m in graph if m in reached[m]}
    return [list(g) for g in sorted(groups)]


def test_every_import_points_down_the_order():
    found = problems(SOURCE)
    assert not found, "\n" + "\n".join(found)


def test_the_table_names_only_modules_that_exist():
    known = modules(SOURCE)
    assert len(ORDER) == len(set(ORDER))
    assert [m for m in [*ORDER, *TOP_LEVEL] if m not in known] == []


def test_a_wrong_import_is_found_wherever_it_is(tmp_path):
    files = {
        "web/__init__.py": "",
        "web/site.py": "from tri_planner.storage import store\n",
        "storage/store.py": "def f():\n    from ..web import site\n",
        "planning/plan.py": (
            "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n    from ..training.load import read_fit\n"
        ),
        "training/load.py": "import tri_planner.planning.plan\n",
        "core/settings.py": "from .zones import pace\n",
        "core/zones.py": "from . import settings\n",
        "version.py": "from .planning.plan import season\n",
        "brand_new.py": "",
        "helpers/words.py": "",
    }
    for name, text in files.items():
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(text)
    text = "\n".join(problems(tmp_path))
    assert f"{tmp_path / 'brand_new.py'}: move brand_new into one of the packages: core, planning" in text
    assert f"{tmp_path / 'helpers/words.py'}: move helpers.words into one of the packages" in text
    assert f"{tmp_path / 'storage/store.py'}:2: storage may not import web: from ..web import site" in text
    plan = f"{tmp_path / 'planning/plan.py'}:4: planning may not import training: from ..training.load import read_fit"
    assert plan in text
    assert f"{tmp_path / 'version.py'}:1: core may not import planning: from .planning.plan import season" in text
    assert "storage.store, web.site import each other in a circle" in text
    assert "planning.plan, training.load import each other in a circle" in text
    assert "core.settings, core.zones import each other in a circle" in text
