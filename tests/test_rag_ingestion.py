"""PDF 说明书入库测试。

用临时生成的 PDF 验证：切块、SKU 识别、幂等入库、SKU 隔离、
空目录与无文本层 PDF 的处理。不访问 Docker 中的 Chroma 服务。
"""

from pathlib import Path

import chromadb
import pymupdf
import pytest

from app.rag.ingestion import (
    documents_from_pdf,
    extract_sku,
    ingest_directory,
    split_text,
)
from app.rag.store import COLLECTION_NAME, get_collection, search_manuals


def _write_pdf(path: Path, pages: list[str]) -> None:
    """用 PyMuPDF 生成中文 PDF，作为测试输入。"""
    document = pymupdf.open()
    for text in pages:
        page = document.new_page()
        page.insert_textbox(
            pymupdf.Rect(50, 50, 550, 800),
            text,
            fontname="china-s",
            fontsize=12,
        )
    document.save(str(path))
    document.close()


@pytest.fixture
def client():
    """独立的 Chroma 内存客户端，测试前后清理同名集合。"""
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


@pytest.fixture
def pdf_dir(tmp_path):
    _write_pdf(
        tmp_path / "SKU-CM200.pdf",
        [
            (
                "SKU-CM200 智能咖啡机\n"
                "故障代码 E04：红灯闪烁表示水箱缺水或水位传感器未复位。\n"
                "处理步骤：取下水箱加满清水，装回后长按启动键 3 秒复位。"
            ),
            "日常维护：使用食品级柠檬酸除垢剂清洗，完成后用清水冲洗两遍。",
        ],
    )
    _write_pdf(
        tmp_path / "SKU-LAMP-01.pdf",
        [
            (
                "SKU-LAMP-01 护眼台灯安装\n"
                "将底座与灯臂对齐后顺时针旋紧，接通电源后长按触控键 2 秒开机。"
            )
        ],
    )
    return tmp_path


def test_split_text_keeps_chunks_within_limit():
    chunks = split_text("第一段内容。" * 200, max_chars=100, overlap=20)

    assert len(chunks) > 1
    assert all(len(chunk) <= 100 for chunk in chunks)
    assert "第一段内容" in chunks[0]


def test_split_text_keeps_short_paragraph_together():
    chunks = split_text("第一段\n\n第二段", max_chars=100)

    assert chunks == ["第一段\n第二段"]


def test_extract_sku_from_text(tmp_path):
    assert extract_sku("型号 SKU-CM200 说明书", tmp_path / "manual.pdf") == "SKU-CM200"


def test_extract_sku_from_filename(tmp_path):
    assert extract_sku("正文没有型号", tmp_path / "SKU-LAMP-01.pdf") == "SKU-LAMP-01"


def test_extract_sku_rejects_unknown_file(tmp_path):
    with pytest.raises(ValueError):
        extract_sku("正文没有型号", tmp_path / "manual.pdf")


def test_documents_from_pdf_carry_sku_source_and_page(pdf_dir):
    documents = documents_from_pdf(pdf_dir / "SKU-CM200.pdf")

    assert documents
    assert all(document["sku"] == "SKU-CM200" for document in documents)
    assert all(document["source"] == "SKU-CM200.pdf" for document in documents)
    assert {document["page"] for document in documents} == {1, 2}
    assert len({document["id"] for document in documents}) == len(documents)


def test_ingest_directory_writes_documents(pdf_dir, client):
    summary = ingest_directory(pdf_dir, client=client)

    assert summary["files"] == 2
    assert summary["documents"] > 0
    assert set(summary["skus"]) == {"SKU-CM200", "SKU-LAMP-01"}
    assert summary["skipped"] == []
    assert get_collection(client).count() == summary["documents"]


def test_reingest_replaces_old_chunks(pdf_dir, client):
    first = ingest_directory(pdf_dir, client=client)
    first_count = get_collection(client).count()

    second = ingest_directory(pdf_dir, client=client)

    assert second["documents"] == first["documents"]
    assert get_collection(client).count() == first_count


def test_ingested_pdf_is_searchable_and_sku_isolated(pdf_dir, client):
    ingest_directory(pdf_dir, client=client)

    cm200_hits = search_manuals("E04 水箱缺水", "SKU-CM200", client=client)
    assert cm200_hits
    assert cm200_hits[0]["metadata"]["sku"] == "SKU-CM200"
    assert "水箱" in cm200_hits[0]["text"]

    lamp_hits = search_manuals("E04 水箱缺水", "SKU-LAMP-01", client=client)
    assert all(hit["metadata"]["sku"] == "SKU-LAMP-01" for hit in lamp_hits)
    assert all("水箱" not in hit["text"] for hit in lamp_hits)


def test_empty_directory_returns_zero(tmp_path, client):
    empty = tmp_path / "empty"
    empty.mkdir()

    summary = ingest_directory(empty, client=client)

    assert summary == {
        "directory": str(empty),
        "files": 0,
        "documents": 0,
        "skus": [],
        "skipped": [],
    }


def test_missing_directory_raises(tmp_path, client):
    with pytest.raises(FileNotFoundError):
        ingest_directory(tmp_path / "missing", client=client)


def test_pdf_without_text_is_skipped(tmp_path, client):
    document = pymupdf.open()
    document.new_page()
    document.save(str(tmp_path / "SKU-EMPTY.pdf"))
    document.close()

    summary = ingest_directory(tmp_path, client=client)

    assert summary["files"] == 0
    assert summary["documents"] == 0
    assert summary["skipped"] == ["SKU-EMPTY.pdf"]
