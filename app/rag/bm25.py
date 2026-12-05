"""BM25 稀疏检索（纯 Python，无第三方依赖）。

为什么需要 BM25：
- 向量检索擅长语义，但对型号、错误码等精确 token 不够稳定；
- BM25 擅长精确词面匹配，两者通过 RRF 融合可以互补。

中文分词使用 bigram（如「水箱缺水」→ 水箱 / 箱缺 / 缺水），
比单字更精确，同时保留英文/数字 token（如 ``e04``、``cm200``）。
"""

from __future__ import annotations

import math
import re
from collections import Counter

_ASCII_PATTERN = re.compile(r"[a-z0-9]+")
_CJK_PATTERN = re.compile(r"[\u4e00-\u9fff]+")


def tokenize_for_bm25(text: str) -> list[str]:
    """英文/数字按词切分，中文按 bigram 切分。"""
    normalized = (text or "").lower()
    tokens = _ASCII_PATTERN.findall(normalized)

    for run in _CJK_PATTERN.findall(normalized):
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[index : index + 2] for index in range(len(run) - 1))

    return tokens


class BM25Index:
    """在单个 SKU 的文档集合上构建 BM25 索引。

    说明书场景下每个 SKU 的片段数量很少，因此可以按查询现建索引；
    数据量增大后再考虑按 ``(collection, sku)`` 缓存。
    """

    def __init__(
        self,
        documents: list[str],
        *,
        k1: float = 1.5,
        b: float = 0.75,
    ) -> None:
        self.documents = list(documents)
        self.k1 = k1
        self.b = b

        self.tokens = [tokenize_for_bm25(document) for document in self.documents]
        self.tf = [Counter(tokens) for tokens in self.tokens]
        self.doc_len = [len(tokens) for tokens in self.tokens]
        self.N = len(self.documents)
        self.avgdl = sum(self.doc_len) / self.N if self.N else 0.0
        self.df = Counter(
            term for tokens in self.tokens for term in set(tokens)
        )

    def idf(self, term: str) -> float:
        """非负 IDF：即使词出现在过半文档中也保持正值。"""
        if self.N == 0:
            return 0.0
        df = self.df.get(term, 0)
        return math.log(1 + (self.N - df + 0.5) / (df + 0.5))

    def scores(self, query: str) -> list[float]:
        """返回每个文档的 BM25 分数，顺序与 ``documents`` 一致。"""
        scores = [0.0] * self.N
        if self.N == 0:
            return scores

        for term in tokenize_for_bm25(query):
            if term not in self.df:
                continue
            idf = self.idf(term)
            for index, counter in enumerate(self.tf):
                tf = counter.get(term, 0)
                if tf == 0:
                    continue
                denominator = tf + self.k1 * (
                    1 - self.b + self.b * self.doc_len[index] / (self.avgdl or 1.0)
                )
                scores[index] += idf * tf * (self.k1 + 1) / denominator

        return scores

    def search(self, query: str, *, top_k: int = 10) -> list[tuple[int, float]]:
        """返回 ``(文档下标, 分数)``，按分数降序，同分按下标升序。"""
        if top_k <= 0:
            return []

        scores = self.scores(query)
        ranked = [
            (index, score) for index, score in enumerate(scores) if score > 0.0
        ]
        ranked.sort(key=lambda item: (-item[1], item[0]))
        return ranked[:top_k]
