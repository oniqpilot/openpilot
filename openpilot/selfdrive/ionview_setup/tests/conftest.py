import pytest

from openpilot.selfdrive.ionview_setup import setupd


@pytest.fixture(autouse=True)
def fresh_launch_count():
  setupd._window = None
  yield
  setupd._window = None
