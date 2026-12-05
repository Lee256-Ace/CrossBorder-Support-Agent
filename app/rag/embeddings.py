"""OpenAI 兼容的 embedding 实现。

生产/演示用在线 embedding（如 DashScope ``text-embedding-v4``），
避免下载本地大模型；测试默认使用 ``app.rag.store.HashEmbeddingFunction``，
因此本模块只在实际配置了 ``EMBEDDING_MODEL`` 时才会被实例化。
"""

from __future__ import annotations

import logging
from typing import Any

from chromadb.api.types import Documents, EmbeddingFunction, Embeddings
from openai import OpenAI

logger = logging.getLogger(__name__)


class OpenAIEmbeddingFunction(EmbeddingFunction[Documents]):
    """把文本批量发送到 OpenAI 兼容的 ``/embeddings`` 接口。

    部分服务商限制单批输入条数（如 DashScope），因此按 ``batch_size``
    分批请求；返回顺序按 ``index`` 还原，保证与输入一一对应。
    """

    def __init__(
        self,
        *,
        model: str,
        base_url: str,
        api_key: str,
        batch_size: int = 10,
        timeout: float = 20.0,
        client: Any | None = None,
    ) -> None:
        if not model:
            raise ValueError("EMBEDDING_MODEL 不能为空")
        if not api_key:
            raise ValueError("EMBEDDING_API_KEY / LLM_API_KEY 未配置")

        self.model = model
        self.batch_size = max(1, batch_size)
        self._client = client or OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=1,
        )

    @staticmethod
    def name() -> str:
        return "openai-embedding"

    def get_config(self) -> dict[str, Any]:
        return {"model": self.model, "batch_size": self.batch_size}

    @staticmethod
    def build_from_config(config: dict[str, Any]) -> "OpenAIEmbeddingFunction":
        # 延迟导入，避免与 app.core.config 形成导入环。
        from app.core.config import settings

        return OpenAIEmbeddingFunction(
            model=str(config.get("model") or settings.EMBEDDING_MODEL),
            base_url=settings.EMBEDDING_BASE_URL or settings.LLM_BASE_URL,
            api_key=settings.EMBEDDING_API_KEY or settings.LLM_API_KEY,
            batch_size=int(config.get("batch_size", settings.EMBEDDING_BATCH_SIZE)),
            timeout=settings.EMBEDDING_TIMEOUT_SECONDS,
        )

    def __call__(self, input: Documents) -> Embeddings:
        texts = list(input)
        if not texts:
            return []

        vectors: Embeddings = []
        for start in range(0, len(texts), self.batch_size):
            batch = texts[start : start + self.batch_size]
            response = self._client.embeddings.create(model=self.model, input=batch)
            items = sorted(response.data, key=lambda item: item.index)
            vectors.extend([list(item.embedding) for item in items])

        logger.debug(
            "embedding 完成: model=%s texts=%s dim=%s",
            self.model,
            len(texts),
            len(vectors[0]) if vectors else 0,
        )
        return vectors
