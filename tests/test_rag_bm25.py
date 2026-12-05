"""BM25 稀疏检索测试。"""

from app.rag.bm25 import BM25Index, tokenize_for_bm25


def test_tokenizer_keeps_ascii_and_cjk_bigrams():
    tokens = tokenize_for_bm25("SKU-CM200 水箱缺水 E04")

    assert "sku" in tokens
    assert "cm200" in tokens
    assert "e04" in tokens
    assert "水箱" in tokens
    assert "箱缺" in tokens
    assert "缺水" in tokens


def test_bm25_prefers_exact_error_code():
    index = BM25Index(["故障代码 E04 红灯闪烁 水箱缺水", "日常维护 使用柠檬酸除垢剂"])

    ranked = index.search("E04", top_k=2)

    assert ranked
    assert ranked[0][0] == 0
    assert ranked[0][1] > 0


def test_bm25_ranks_matching_model_first():
    index = BM25Index(
        [
            "SKU-LAMP-01 护眼台灯安装步骤",
            "SKU-CM200 智能咖啡机故障代码 E04",
        ]
    )

    ranked = index.search("SKU-CM200", top_k=2)

    assert ranked[0][0] == 1


def test_empty_query_returns_no_hits():
    index = BM25Index(["a", "b"])

    assert index.search("") == []


def test_idf_is_non_negative_when_term_appears_everywhere():
    index = BM25Index(["same", "same", "same"])

    assert index.idf("same") >= 0
