"""The order of the code: each module belongs to one package, a package imports only itself and the ones before it, and
no modules import each other in a circle. Every import counts, also one inside a function or for a type only.

A new module goes into `PACKAGES`. When this fails for an import, the thing imported usually belongs in a lower module,
or the caller above should pass it in; hiding the import inside a function doesn't pass.
"""

import ast
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

SOURCE = Path(__file__).parents[1] / "src" / "tri_planner"

# In order: each may import only itself and the ones before it. A name ending in `.*` is everything in that folder.
PACKAGES = {
    "core": "__init__ breaks logs pool routine secret_box settings version wording zones",
    "planning": """
        activity actuals calendar_event calendars commute_view conditions course daylight decisions easier open_water
        places plan planner planner_details races scheduler sessions solver tune_up_week tune_ups workouts
    """,
    "storage": "jobs race_plan_saved store sync_status",
    "sources": """
        calendar_fetch garmin geocoding gpx health_import hr_zones ics macrofactor race_forecast weather
    """,
    "training": """
        aerobic feel intensity intervals links load matching nutrition pace_check patterns race_plan readiness route
        session_weather threshold_tests workout_stats
    """,
    "replanning": """
        adaptation after_sync calendar_sync draft forecast_replan notices pace_answers service
    """,
    "sending": """
        calendar_feed fit_workout garmin_connect notifications notify_ntfy send_workouts watch_workouts
    """,
    "web": """
        aerobic_page app auth calendar_view decisions_view form_refill health health_chart health_metrics hours_chart
        intensity_page load_chart oidc pace_check_view patterns_page personal_data settings_view setup time_grid today
        week_phone week_review web.*
    """,
}
ORDER = list(PACKAGES)


class Import(NamedTuple):
    module: str  # what is imported, without `tri_planner.`
    line: int
    text: str


def package_of(module: str) -> str | None:
    for package, names in PACKAGES.items():
        for name in names.split():
            if module == name or (name.endswith(".*") and f"{module}.".startswith(name[:-1])):
                return package
    return None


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
    found = [f"{known[m]}: add {m} to PACKAGES in {Path(__file__).name}" for m in known if package_of(m) is None]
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
    names = " ".join(PACKAGES.values()).split()
    assert len(names) == len(set(names))
    assert [n for n in names if not n.endswith(".*") and n not in known] == []


def test_a_wrong_import_is_found_wherever_it_is(tmp_path):
    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "__init__.py").write_text("")
    (tmp_path / "web" / "site.py").write_text("from tri_planner import store\n")
    (tmp_path / "store.py").write_text("def f():\n    from .web import site\n")
    (tmp_path / "plan.py").write_text(
        "from typing import TYPE_CHECKING\n\nif TYPE_CHECKING:\n    from .load import read_fit\n"
    )
    (tmp_path / "load.py").write_text("import tri_planner.plan\n")
    (tmp_path / "settings.py").write_text("from .zones import pace\n")
    (tmp_path / "zones.py").write_text("from . import settings\n")
    (tmp_path / "brand_new.py").write_text("")
    text = "\n".join(problems(tmp_path))
    assert "add brand_new to PACKAGES" in text
    assert f"{tmp_path / 'store.py'}:2: storage may not import web: from .web import site" in text
    assert f"{tmp_path / 'plan.py'}:4: planning may not import training: from .load import read_fit" in text
    assert "store, web.site import each other in a circle" in text
    assert "load, plan import each other in a circle" in text
    assert "settings, zones import each other in a circle" in text
