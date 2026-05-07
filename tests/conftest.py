import pytest


@pytest.fixture
def tmp_db_path(tmp_path):
    """返回临时 SQLite 数据库路径"""
    return str(tmp_path / "test_advisory.db")
