import os
from datetime import UTC, datetime

import pytest
import time_machine
from ortools.sat.python import cp_model

from tri_planner import scheduler
from tri_planner.settings import Settings

# Background jobs are off in tests; a test that needs them passes run_jobs=True to create_app.
os.environ["TRI_PLANNER_JOBS"] = "0"

# The machine's clock never reaches a test: the whole run starts at this moment and ticks on from it. Tests fix their
# own `today` (and `now` when the time of day matters); a test whose `today` happened to be the real date used to see
# the real time of day, so Move… offered nothing in windows already over and the result changed with the hour.
# TRI_PLANNER_TEST_CLOCK (ISO, UTC unless it has an offset) runs the suite as if at another moment, to check that no
# test depends on it: for example `TRI_PLANNER_TEST_CLOCK=2027-01-06T06:05 uv run pytest`.
CLOCK = datetime(2025, 6, 2, 10, 17, tzinfo=UTC)


def _clock() -> datetime:
    text = os.environ.get("TRI_PLANNER_TEST_CLOCK")
    if not text:
        return CLOCK
    at = datetime.fromisoformat(text)
    return at if at.tzinfo else at.replace(tzinfo=UTC)


_travel = time_machine.travel(_clock(), tick=True)


def pytest_configure(config):
    _travel.start()


def pytest_unconfigure(config):
    _travel.stop()


@pytest.fixture
def settings() -> Settings:
    return Settings()


@pytest.fixture
def one_worker(monkeypatch):
    """Pins the solver for a test whose setup needs one particular week: one worker and a fixed seed, so of the
    equally good weeks it returns the same one every run (on parallel workers it returns any, more so on a loaded
    machine). ``one_worker(seed)``; the seed picks the week."""
    real = cp_model.CpSolver

    def pin(seed: int = 0) -> None:
        class OneWorker(real):
            def solve(self, model, *args, **kwargs):
                self.parameters.num_workers = 1
                self.parameters.random_seed = seed
                self.parameters.max_time_in_seconds = 120
                return super().solve(model, *args, **kwargs)

        monkeypatch.setattr(scheduler.cp_model, "CpSolver", OneWorker)

    return pin
