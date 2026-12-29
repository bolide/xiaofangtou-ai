import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


@pytest.fixture(scope="session", autouse=True)
def isolated_memory(tmp_path_factory):
    """测试用独立 SQLite 记忆库，避免把对话轮次写进真实 deploy/memory。"""
    db = tmp_path_factory.mktemp("xft_memory") / "test_memory.db"
    os.environ["XFT_MEMORY_DB"] = str(db)
    yield
    os.environ.pop("XFT_MEMORY_DB", None)
