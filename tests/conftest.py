import pytest

from tri_planner.settings import Settings


@pytest.fixture
def settings() -> Settings:
    return Settings()
