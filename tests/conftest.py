import pytest
from loopflow import core


@pytest.fixture
def db(tmp_path):
    conn = core.connect(str(tmp_path / "loopflow.db"))
    yield conn
    conn.close()
