"""PDF 说明书入库。

用法::

    python -m app.rag.ingestion --data-dir ./data/manuals

约定：

- 每个 PDF 视为一个 SKU 的说明书；
- SKU 优先从正文中的 ``SKU-XXXX`` 提取，找不到时使用文件名（需以 ``SKU-`` 开头）；
- 逐页提取文本，再按段落 / 长度切块；
- 以 ``source`` 为键先删除该文件的旧片段，再 upsert 新片段，
  保证修改 PDF 后重复入库不会残留旧内容。

当前只做文本层提取；扫描版 PDF（无文本层）会被跳过并提示。
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path
from typing import Any

import pymupdf

from app.rag.store import (
    get_chroma_client,
    get_collection,
    get_collection_name,
    ingest_documents,
)

DEFAULT_DATA_DIR = "data/manuals"
DEFAULT_MAX_CHARS = 800
DEFAULT_OVERLAP = 100

_SKU_PATTERN = re.compile(r"SKU-[A-Za-z0-9-]+", re.IGNORECASE)


def split_text(
    text: str,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    overlap: int = DEFAULT_OVERLAP,
) -> list[str]:
    """把一页文本切成不超过 ``max_chars`` 的片段。

    优先保留段落边界；单段超长时按固定窗口切分，并保留 ``overlap``
    个字符的重叠，避免把一句话从中间截断后丢失上下文。
    """
    if max_chars <= 0:
        raise ValueError("max_chars 必须大于 0")
    overlap = max(0, min(overlap, max_chars - 1))

    normalized = re.sub(r"\r\n?", "\n", text or "")
    paragraphs = [
        re.sub(r"[ \t]+", " ", paragraph).strip()
        for paragraph in re.split(r"\n\s*\n", normalized)
        if paragraph.strip()
    ]

    chunks: list[str] = []
    current = ""

    for paragraph in paragraphs:
        if len(paragraph) > max_chars:
            if current:
                chunks.append(current)
                current = ""
            start = 0
            while start < len(paragraph):
                end = min(start + max_chars, len(paragraph))
                chunks.append(paragraph[start:end].strip())
                if end == len(paragraph):
                    break
                start = max(end - overlap, start + 1)
            continue

        if not current:
            current = paragraph
        elif len(current) + 1 + len(paragraph) <= max_chars:
            current = f"{current}\n{paragraph}"
        else:
            chunks.append(current)
            current = paragraph

    if current:
        chunks.append(current)

    return [chunk for chunk in chunks if chunk]


def extract_sku(text: str, pdf_path: Path) -> str:
    """从正文或文件名识别 SKU。

    Raises:
        ValueError: 正文没有 ``SKU-XXXX``，且文件名也不以 ``SKU-`` 开头。
    """
    match = _SKU_PATTERN.search(text or "")
    if match:
        return match.group(0).upper()

    stem = pdf_path.stem.upper()
    if stem.startswith("SKU-"):
        return stem

    raise ValueError(
        f"无法从 {pdf_path.name} 识别 SKU：正文未出现 SKU-XXX，"
        f"文件名也不以 SKU- 开头"
    )


def extract_pages(pdf_path: Path) -> list[tuple[int, str]]:
    """逐页提取文本，返回 ``(页码, 文本)``；空页自动跳过。"""
    pages: list[tuple[int, str]] = []
    document = pymupdf.open(str(pdf_path))
    try:
        for page_number, page in enumerate(document, start=1):
            text = page.get_text("text").strip()
            if text:
                pages.append((page_number, text))
    finally:
        document.close()
    return pages


def documents_from_pdf(
    pdf_path: Path,
    *,
    max_chars: int = DEFAULT_MAX_CHARS,
    overlap: int = DEFAULT_OVERLAP,
) -> list[dict[str, Any]]:
    """把一个 PDF 转成可直接写入 Chroma 的文档列表。"""
    pages = extract_pages(pdf_path)
    if not pages:
        return []

    full_text = "\n\n".join(text for _, text in pages)
    sku = extract_sku(full_text, pdf_path)

    documents: list[dict[str, Any]] = []
    for page_number, page_text in pages:
        for index, chunk in enumerate(
            split_text(page_text, max_chars=max_chars, overlap=overlap), start=1
        ):
            documents.append(
                {
                    "id": f"{pdf_path.stem}:p{page_number}:c{index}",
                    "text": chunk,
                    "sku": sku,
                    "source": pdf_path.name,
                    "page": page_number,
                }
            )
    return documents


def delete_documents_by_source(source: str, *, client: Any | None = None) -> None:
    """删除某个 PDF 之前入库的全部片段，避免重复入库残留旧内容。"""
    collection = get_collection(client)
    if collection.count() == 0:
        return
    collection.delete(where={"source": source})


def reset_collection(*, client: Any | None = None) -> None:
    """删除当前 embedding 模式对应的集合，用于切换模型后重建索引。"""
    chroma_client = client or get_chroma_client()
    try:
        chroma_client.delete_collection(get_collection_name())
    except Exception:
        # 集合不存在时无需处理
        pass


def ingest_directory(
    directory: str | Path,
    *,
    client: Any | None = None,
    max_chars: int = DEFAULT_MAX_CHARS,
    overlap: int = DEFAULT_OVERLAP,
    reset: bool = False,
) -> dict[str, Any]:
    """解析目录下所有 PDF 并写入 Chroma。

    Args:
        reset: 为 True 时先删除当前 embedding 模式的集合再重建，
            切换 embedding 模型后必须使用。

    Returns:
        汇总信息：``directory`` / ``files`` / ``documents`` / ``skus`` / ``skipped``。
        其中 ``skipped`` 为无文本层或解析失败的 PDF 文件名。

    Raises:
        FileNotFoundError: 目录不存在。
    """
    directory = Path(directory)
    if not directory.exists():
        raise FileNotFoundError(f"说明书目录不存在: {directory}")

    if reset:
        reset_collection(client=client)

    pdf_paths = sorted(directory.glob("*.pdf"))
    summary: dict[str, Any] = {
        "directory": str(directory),
        "files": 0,
        "documents": 0,
        "skus": set(),
        "skipped": [],
    }

    for pdf_path in pdf_paths:
        try:
            documents = documents_from_pdf(
                pdf_path, max_chars=max_chars, overlap=overlap
            )
        except ValueError as exc:
            summary["skipped"].append(f"{pdf_path.name}（{exc}）")
            continue

        delete_documents_by_source(pdf_path.name, client=client)

        if not documents:
            summary["skipped"].append(pdf_path.name)
            continue

        ingest_documents(documents, client=client)
        summary["files"] += 1
        summary["documents"] += len(documents)
        summary["skus"].update(document["sku"] for document in documents)

    summary["skus"] = sorted(summary["skus"])
    return summary


def main(argv: list[str] | None = None) -> int:
    """命令行入口：``python -m app.rag.ingestion``。"""
    parser = argparse.ArgumentParser(description="解析 PDF 说明书并写入 Chroma")
    parser.add_argument("--data-dir", default=DEFAULT_DATA_DIR, help="PDF 目录")
    parser.add_argument(
        "--max-chars", type=int, default=DEFAULT_MAX_CHARS, help="单个片段最大字符数"
    )
    parser.add_argument(
        "--overlap", type=int, default=DEFAULT_OVERLAP, help="片段重叠字符数"
    )
    parser.add_argument(
        "--reset",
        action="store_true",
        help="先删除当前 embedding 模式对应的集合再重建（切换模型后使用）",
    )
    args = parser.parse_args(argv)

    try:
        summary = ingest_directory(
            args.data_dir,
            max_chars=args.max_chars,
            overlap=args.overlap,
            reset=args.reset,
        )
    except FileNotFoundError as exc:
        print(f"错误: {exc}")
        return 1

    print(f"目录: {summary['directory']}")
    print(
        f"成功文件: {summary['files']}，写入片段: {summary['documents']}，"
        f"SKU: {', '.join(summary['skus']) or '-'}"
    )
    if summary["skipped"]:
        print(f"跳过: {', '.join(summary['skipped'])}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
