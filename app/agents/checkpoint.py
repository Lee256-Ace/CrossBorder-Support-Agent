"""PostgreSQL Checkpointer 的生命周期管理。

图状态默认不持久化；应用启动时尝试建立 ``AsyncPostgresSaver``：

- 成功：多轮对话按 ``thread_id`` 从检查点恢复，P5 的 HITL 也能跨请求挂起；
- 失败：只记 warning 并降级为无状态图，服务照常启动（与 ``get_llm`` 的惰性
  降级思路一致，避免数据库抖动直接拖垮整个 API）。

连接串由 ``DATABASE_URL`` 去掉 SQLAlchemy 的 ``+asyncpg`` 后缀推导，
也可用 ``CHECKPOINT_DB_URL`` 显式覆盖（psycopg 不识别 SQLAlchemy 方言前缀）。
"""

import logging

from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from psycopg import AsyncConnection
from psycopg.rows import dict_row

from app.core.config import settings

logger = logging.getLogger(__name__)

_saver: AsyncPostgresSaver | None = None
_conn: AsyncConnection | None = None


def _dsn() -> str:
    """推导 psycopg 可用的连接串。"""
    if settings.CHECKPOINT_DB_URL:
        return settings.CHECKPOINT_DB_URL
    return settings.DATABASE_URL.replace("+asyncpg", "")


async def _close() -> None:
    global _conn
    if _conn is not None:
        await _conn.close()
        _conn = None


async def init_checkpointer() -> AsyncPostgresSaver | None:
    """建立连接并建表；任何失败都降级为无状态，不影响服务启动。"""
    global _saver, _conn
    if _saver is not None:
        return _saver

    try:
        _conn = await AsyncConnection.connect(
            _dsn(), autocommit=True, prepare_threshold=0, row_factory=dict_row
        )
        saver = AsyncPostgresSaver(_conn)
        # 幂等建表：首次启动创建 checkpoints / checkpoint_writes 等表
        await saver.setup()
    except Exception as exc:
        logger.warning("Checkpointer 初始化失败，图将以无状态模式运行: %s", exc)
        await _close()
        return None

    _saver = saver
    logger.info("Checkpointer 已就绪（PostgreSQL）")
    return _saver


async def close_checkpointer() -> None:
    """关闭连接池；进程退出时由 lifespan 调用。"""
    global _saver
    _saver = None
    await _close()


def get_checkpointer() -> AsyncPostgresSaver | None:
    """返回已初始化的 checkpointer；未就绪（或降级）时返回 None。"""
    return _saver
