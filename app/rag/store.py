"""RAG 文档存储：Chroma + SKU 元数据隔离。

本阶段是 P4 的最小闭环，目标是把「检索 → 状态 → 回复」链路打通，
因此刻意做了两个简化：

1. **不依赖外部 embedding 模型**：Chroma 默认会下载 79MB 的 ONNX 模型，
   当前网络环境下不可用。这里用确定性的哈希词袋向量替代，优点是零下载、
   测试可离线复现，且能精确命中型号 / 错误码（如 ``E04``）。
2. **检索结果只做轻量词面重排**：Chroma 向量召回候选后，用「查询词覆盖率」
   修正长文档被词频归一化稀释的问题；BM25、BGE-Reranker 与 Query Rewrite
   留到 P4 后续步骤。

SKU 隔离通过 Chroma 的 ``where`` 元数据过滤实现：调用方必须传入 SKU，
否则直接返回空结果，避免不同型号的说明书参数串台。
"""

from __future__ import annotations

import math
import re
import zlib
from functools import lru_cache
from typing import Any

import chromadb
from chromadb.api.types import Documents, EmbeddingFunction, Embeddings

from app.core.config import settings
from app.rag.embeddings import OpenAIEmbeddingFunction

COLLECTION_NAME = "product_manuals"
# 真实 embedding 使用独立集合：维度与哈希向量不同，混用会导致 Chroma 报错。
OPENAI_COLLECTION_NAME = "product_manuals_openai"

# 英文/数字词 + 单个汉字；用于哈希向量与词面重排。
_TOKEN_PATTERN = re.compile(r"[a-z0-9]+|[\u4e00-\u9fff]")


def _tokenize(text: str) -> list[str]:
    return _TOKEN_PATTERN.findall(text.lower())

# 最小示例知识库：覆盖三个 Mock 订单对应的 SKU。
# 真实 PDF 解析入库在 P4 后续步骤替换这份种子数据。
SEED_DOCUMENTS: list[dict[str, Any]] = [
    {
        "id": "cm200-e04",
        "text": (
            "SKU-CM200 智能咖啡机故障代码 E04：红灯闪烁表示水箱缺水或水位传感器未复位。"
            "处理步骤：1. 取下水箱加满清水；2. 装回水箱并确认卡扣到位；"
            "3. 长按启动键 3 秒复位；4. 若仍显示 E04，清洁水位传感器触点后重启。"
        ),
        "sku": "SKU-CM200",
        "source": "cm200_manual.md",
        "section": "故障代码 E04",
    },
    {
        "id": "cm200-descale",
        "text": (
            "SKU-CM200 智能咖啡机除垢提示：当除垢灯常亮时，请使用食品级柠檬酸除垢剂，"
            "按 1:20 兑水后进入除垢模式，完成后用清水冲洗两遍。"
        ),
        "sku": "SKU-CM200",
        "source": "cm200_manual.md",
        "section": "日常维护",
    },
    {
        "id": "lamp-01-setup",
        "text": (
            "SKU-LAMP-01 护眼台灯安装：将底座与灯臂对齐后顺时针旋紧，接通电源后长按触控键 2 秒开机。"
            "若指示灯闪烁，请检查电源适配器是否为 5V/2A。"
        ),
        "sku": "SKU-LAMP-01",
        "source": "lamp_01_manual.md",
        "section": "安装与开机",
    },
    {
        "id": "rice-02-cod",
        "text": (
            "SKU-RICE-02 智能电饭煲：货到付款订单签收前请当面检查外包装。"
            "若内胆变形或通电后无显示，请拒收并在平台发起售后，不要自行拆机。"
        ),
        "sku": "SKU-RICE-02",
        "source": "rice_02_manual.md",
        "section": "签收与售后",
    },
]


class HashEmbeddingFunction(EmbeddingFunction[Documents]):
    """确定性词袋向量，仅用于最小闭环的可测试检索。

    把文本按「英文/数字词 + 单个汉字」切分，哈希到固定维度并做 L2 归一化。
    它不是语义模型，但能稳定命中错误码、型号和关键词，且不产生网络请求。
    P4 后续会替换为真实多语 embedding。
    """

    def __init__(self, dim: int = 256) -> None:
        self.dim = dim

    @staticmethod
    def name() -> str:
        return "hash-token-v1"

    def get_config(self) -> dict[str, Any]:
        return {"dim": self.dim}

    @staticmethod
    def build_from_config(config: dict[str, Any]) -> "HashEmbeddingFunction":
        return HashEmbeddingFunction(dim=int(config.get("dim", 256)))

    def __call__(self, input: Documents) -> Embeddings:
        return [self._embed(text) for text in input]

    def _embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dim
        for token in _tokenize(text):
            vector[zlib.crc32(token.encode("utf-8")) % self.dim] += 1.0
        norm = math.sqrt(sum(value * value for value in vector)) or 1.0
        return [value / norm for value in vector]


@lru_cache(maxsize=1)
def get_chroma_client() -> Any:
    """惰性创建 Chroma HTTP 客户端。

    使用惰性工厂而不是模块级实例：Chroma 不可用时，服务仍能启动，
    只有真正调用 RAG 的请求才会失败并走诚实兜底。
    """
    return chromadb.HttpClient(host=settings.CHROMA_HOST, port=settings.CHROMA_PORT)


def get_collection_name() -> str:
    """按 embedding 模式选择集合，避免不同向量维度互相污染。"""
    return OPENAI_COLLECTION_NAME if settings.EMBEDDING_MODEL else COLLECTION_NAME


@lru_cache(maxsize=1)
def get_embedding_function() -> Any:
    """返回当前配置对应的 embedding 函数。

    - 未配置 ``EMBEDDING_MODEL``：使用离线哈希向量，测试与无网络环境可用；
    - 已配置：使用 OpenAI 兼容的在线 embedding。
    """
    if not settings.EMBEDDING_MODEL:
        return HashEmbeddingFunction()

    api_key = settings.EMBEDDING_API_KEY or settings.LLM_API_KEY
    if not api_key:
        raise RuntimeError(
            "EMBEDDING_MODEL 已配置，但缺少 EMBEDDING_API_KEY / LLM_API_KEY"
        )

    return OpenAIEmbeddingFunction(
        model=settings.EMBEDDING_MODEL,
        base_url=settings.EMBEDDING_BASE_URL or settings.LLM_BASE_URL,
        api_key=api_key,
        batch_size=settings.EMBEDDING_BATCH_SIZE,
        timeout=settings.EMBEDDING_TIMEOUT_SECONDS,
    )


def get_collection(client: Any | None = None) -> Any:
    """获取（或创建）当前 embedding 模式对应的说明书集合。

    ``hnsw:space=cosine`` 让 Chroma 返回余弦距离，检索分数可以直接用
    ``1 - distance`` 表示相似度。
    """
    client = client or get_chroma_client()
    return client.get_or_create_collection(
        name=get_collection_name(),
        embedding_function=get_embedding_function(),
        metadata={"hnsw:space": "cosine"},
    )


def ingest_documents(
    documents: list[dict[str, Any]], *, client: Any | None = None
) -> int:
    """把文档写入 Chroma（按 id 幂等 upsert）。

    每篇文档必须包含非空的 ``id``、``text``、``sku``。其余字段（如
    ``source`` / ``section``）会作为元数据保存，后续可用于展示引用来源。
    """
    if not documents:
        return 0

    ids: list[str] = []
    texts: list[str] = []
    metadatas: list[dict[str, Any]] = []

    for document in documents:
        doc_id = str(document.get("id") or "").strip()
        text = str(document.get("text") or "").strip()
        sku = str(document.get("sku") or "").strip()
        if not doc_id or not text or not sku:
            raise ValueError("文档必须包含非空的 id、text、sku")

        metadata = {"sku": sku}
        for key, value in document.items():
            if key in {"id", "text", "sku"} or value is None:
                continue
            metadata[key] = value

        ids.append(doc_id)
        texts.append(text)
        metadatas.append(metadata)

    get_collection(client).upsert(ids=ids, documents=texts, metadatas=metadatas)
    return len(ids)


def ensure_seed_data(*, client: Any | None = None) -> int:
    """集合为空时写入示例说明书；已有数据则跳过。"""
    collection = get_collection(client)
    if collection.count() > 0:
        return 0
    return ingest_documents(SEED_DOCUMENTS, client=client)


def search_manuals(
    query: str,
    sku: str,
    *,
    top_k: int = 3,
    client: Any | None = None,
) -> list[dict[str, Any]]:
    """按 SKU 隔离检索说明书片段。

    Args:
        query: 买家问题原文。
        sku: 订单 SKU，必填；为空时直接返回空列表，杜绝跨型号检索。
        top_k: 返回片段数。
        client: 可注入的 Chroma 客户端，测试时传 EphemeralClient。

    Returns:
        命中片段列表，每项包含 ``id`` / ``text`` / ``metadata`` / ``score``，
        以及用于解释排序的 ``vector_score`` / ``keyword_score``。
        ``score`` 是「查询词覆盖率 0.6 + 向量相似度 0.4」的混合分，
        用于修正长文档在词频归一化下被稀释的问题。
    """
    query = (query or "").strip()
    sku = (sku or "").strip()
    if not query or not sku:
        return []

    collection = get_collection(client)
    total = collection.count()
    if total == 0:
        return []

    # 先多召回一些候选，再做轻量词面重排。
    candidate_k = min(max(top_k * 5, 10), total)
    result = collection.query(
        query_texts=[query],
        n_results=candidate_k,
        where={"sku": sku},
        include=["documents", "metadatas", "distances"],
    )

    ids = (result.get("ids") or [[]])[0]
    documents = (result.get("documents") or [[]])[0]
    metadatas = (result.get("metadatas") or [[]])[0]
    distances = (result.get("distances") or [[]])[0]

    query_tokens = set(_tokenize(query))
    hits: list[dict[str, Any]] = []
    for doc_id, text, metadata, distance in zip(
        ids, documents, metadatas, distances
    ):
        text = text or ""
        vector_score = 1.0 - float(distance)
        keyword_score = (
            len(query_tokens & set(_tokenize(text))) / len(query_tokens)
            if query_tokens
            else 0.0
        )
        hybrid_score = 0.6 * keyword_score + 0.4 * max(vector_score, 0.0)
        hits.append(
            {
                "id": doc_id,
                "text": text,
                "metadata": metadata or {},
                "score": round(hybrid_score, 4),
                "vector_score": round(vector_score, 4),
                "keyword_score": round(keyword_score, 4),
            }
        )

    hits.sort(key=lambda hit: (hit["score"], hit["vector_score"]), reverse=True)
    return hits[:top_k]
