"""Writes `master_2f014cc.sql`: what the commit before plans held their own rules (2f014cc, the first with stored
plans) adds to the release's database when an instance runs it, for `test_upgrade.py`. Applied after
`release_0_7_0.sql`, it gives the database of an instance that upgrades from that commit.

Run it with that commit's code, never this tree's:

    git archive 2f014cc src | tar -x -C <somewhere>
    PYTHONPATH=<somewhere>/src uv run python tests/storage/make_master_db.py

The instance opens the release's database, shows this week and saves its settings, which that commit writes with
its own new fields. Everything in it is invented.
"""

import sqlite3
import tempfile
from datetime import date
from pathlib import Path

from tri_planner.replanning import service
from tri_planner.storage.store import Store

HERE = Path(__file__).parent
TODAY = date(2027, 2, 10)
OUT = HERE / "master_2f014cc.sql"


def main() -> None:
    if not hasattr(Store, "plans") or hasattr(Store, "session_settings"):
        raise SystemExit("this is not that commit's code: put its source first on PYTHONPATH")
    path = Path(tempfile.mkdtemp()) / "master.db"
    with sqlite3.connect(path) as db:
        db.executescript((HERE / "release_0_7_0.sql").read_text())
    with sqlite3.connect(path) as db:
        before = set(db.iterdump())
    store = Store(path)
    service.ensure_solved(store, TODAY, through=TODAY)
    store.save_settings(store.settings().model_copy(update={"strength_sessions": store.settings().strength_sessions}))
    store.db.commit()
    store.close()
    with sqlite3.connect(path) as db:
        after = list(db.iterdump())
    # A table with a row that commit rewrote (the settings, saved with its new fields) is written whole.
    rewritten = {line.split('"')[1] for line in before - set(after) if line.startswith("INSERT INTO")}
    skip = ("BEGIN TRANSACTION;", "COMMIT;")
    added = [f'DELETE FROM "{table}";' for table in sorted(rewritten)]
    added += [
        line
        for line in after
        if line not in skip
        and (line not in before or (line.startswith("INSERT INTO") and line.split('"')[1] in rewritten))
    ]
    OUT.write_text("\n".join(added) + "\n")
    print(f"{OUT}: {len(added)} statements")


if __name__ == "__main__":
    main()
