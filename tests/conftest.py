import os

import pytest

from tri_planner.settings import Settings

# Background jobs are off in tests; a test that needs them passes run_jobs=True to create_app.
os.environ["TRI_PLANNER_JOBS"] = "0"


@pytest.fixture
def settings() -> Settings:
    return Settings()
