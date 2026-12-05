"""RAG 存储层测试：SKU 隔离、幂等写入与种子数据。

全部使用 Chroma 的 ``EphemeralClient``，不访问 Docker 中的 Chroma 服务，
也不触发默认 embedding 模型下载。
"""

import chromadb
import pytest

from app.rag.store import (
    COLLECTION_NAME,
    ensure_seed_data,
    get_collection,
    ingest_documents,
    search_manuals,
)


@pytest.fixture
def client():
    """每个用例使用独立的 Chroma 内存客户端，并清理同名集合。"""
    chroma_client = chromadb.EphemeralClient()
    try:
        chroma_client.delete_collection(COLLECTION_NAME)
    except Exception:
        pass
    yield chroma_client
    try:
        chroma_client.delete_collection(COLLECTION_NAME)
    except Exception:
        pass


def _doc(doc_id: str, text: str, sku: str) -> dict:
    return {"id": doc_id, "text": text, "sku": sku}


def test_search_is_isolated_by_sku(client):
    """查询只能命中传入 SKU 的文档，不能串到其他型号。"""
    ingest_documents(
        [
            _doc("cm200-e04", "Error E04 红灯闪烁 水箱缺水", "SKU-CM200"),
            _doc("lamp-setup", "LAMP-01 安装步骤 接通电源", "SKU-LAMP-01"),
        ],
        client=client,
    )

    hits = search_manuals("E04 红灯", "SKU-CM200", client=client)

    assert [hit["id"] for hit in hits] == ["cm200-e04"]
    assert all(hit["metadata"]["sku"] == "SKU-CM200" for hit in hits)


def test_search_without_sku_returns_empty(client):
    """缺少 SKU 时不做跨型号检索。"""
    ingest_documents(
        [_doc("cm200-e04", "Error E04 红灯闪烁", "SKU-CM200")], client=client
    )

    assert search_manuals("E04", "", client=client) == []
    assert search_manuals("E04", "   ", client=client) == []


def test_unknown_sku_returns_empty(client):
    """未知 SKU 不返回任何结果。"""
    ingest_documents(
        [_doc("cm200-e04", "Error E04 红灯闪烁", "SKU-CM200")], client=client
    )

    assert search_manuals("E04", "SKU-UNKNOWN", client=client) == []


def test_upsert_is_idempotent(client):
    """相同 id 重复写入不会产生重复文档。"""
    document = _doc("cm200-e04", "Error E04 红灯闪烁", "SKU-CM200")

    ingest_documents([document], client=client)
    ingest_documents([document], client=client)

    collection = get_collection(client)
    assert collection.count() == 1


def test_document_requires_id_text_and_sku(client):
    """缺少任一必填字段时应在写入前报错。"""
    with pytest.raises(ValueError):
        ingest_documents([{"id": "x", "text": "内容"}], client=client)


def test_seed_data_can_be_retrieved(client):
    """种子数据应包含 SKU-CM200 的 E04 故障说明。"""
    ensure_seed_data(client=client)

    hits = search_manuals("E04 红灯", "SKU-CM200", client=client)

    assert hits
    assert hits[0]["id"] == "cm200-e04"
    assert "水箱" in hits[0]["text"]


def test_seed_data_does_not_leak_across_skus(client):
    """即使查询词相同，其他 SKU 也只能拿到自己的文档。"""
    ensure_seed_data(client=client)

    hits = search_manuals("E04 红灯", "SKU-LAMP-01", client=client)

    assert all(hit["metadata"]["sku"] == "SKU-LAMP-01" for hit in hits)
