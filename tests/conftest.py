import os
from datetime import UTC, datetime

import pytest
import time_machine
from ortools.sat.python import cp_model

from tri_planner.core.settings import Settings
from tri_planner.planning import solver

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


def solver_threads() -> int:
    """The most threads one CP-SAT solve may use in this test process: the machine's CPUs shared among the test
    processes running side by side (pytest-xdist's workers), so parallel tests never ask for more threads than there
    are CPUs. The app's own solves ask for 8; here each gets its share, at least one."""
    cpus = len(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else os.cpu_count() or 1
    workers = int(os.environ.get("PYTEST_XDIST_WORKER_COUNT", "1"))
    return max(1, cpus // workers)


class _SharedCpus(cp_model.CpSolver):
    def solve(self, model, *args, **kwargs):
        threads = solver_threads()
        if self.parameters.num_workers == 0 or self.parameters.num_workers > threads:
            self.parameters.num_workers = threads
        return super().solve(model, *args, **kwargs)


def pytest_configure(config):
    _travel.start()
    # Every solve in the run, the app's included, takes its share of the CPUs; `one_worker` pins it to one thread.
    solver.cp_model.CpSolver = _SharedCpus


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

        monkeypatch.setattr(solver.cp_model, "CpSolver", OneWorker)

    return pin
