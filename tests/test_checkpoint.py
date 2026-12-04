"""Checkpointer 初始化与降级测试。

不依赖真实数据库：把连接串指向不可达端口，验证服务仍能降级启动。
"""

import pytest

import app.agents.checkpoint as checkpoint_module
from app.core.config import settings


@pytest.fixture(autouse=True)
async def _clean_singleton():
    await checkpoint_module.close_checkpointer()
    yield
    await checkpoint_module.close_checkpointer()


async def test_init_degrades_when_database_unreachable(monkeypatch):
    """数据库不可达时返回 None，图应继续以无状态模式运行。"""
    monkeypatch.setattr(settings, "CHECKPOINT_DB_URL", "")
    monkeypatch.setattr(
        settings,
        "DATABASE_URL",
        "postgresql+asyncpg://app:app123@127.0.0.1:1/crossborder",
    )

    assert await checkpoint_module.init_checkpointer() is None
    assert checkpoint_module.get_checkpointer() is None
