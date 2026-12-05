"""Agentic RAG 管道（P4）。

当前阶段只包含最小可运行的文档存储与检索：
- ``store.py``：Chroma 文档库 + SKU 元数据隔离 + 确定性检索；
- PDF 解析、混合检索、重排与 Query Rewrite 留到 P4 后续步骤。
"""
