# 项目概述 · CrossBorder-Support-Agent

> 面向多平台跨境电商（Amazon / Shopify / Shopee·TikTok）的智能客服与订单自动化 Multi-Agent 系统。

---

## 1. 项目简介

跨境电商的售后场景中，平台规则、物流链路与合规红线高度割裂：Amazon 站内信禁止外部链接与联系方式，Shopify 允许通过 API 直接改单，Shopee/TikTok 存在 COD 拒收与多语种混说。传统的单体 Prompt 问答无法同时满足「查得准、改得对、不违规」三点。

本项目目标是构建一个基于 **LangGraph 状态机** 的通用 Multi-Agent 引擎，具备：

- **多平台统一接入**：适配器层屏蔽异构平台数据结构差异；
- **按平台隔离的 AI 权限**：运行时动态绑定可用工具，Amazon 物理剥离写操作；
- **Agentic RAG**：按 SKU 隔离的父子分块 + 混合检索 + 重排，杜绝说明书参数串台；
- **双重合规护栏**：正则硬拦截 + Policy LLM 反思重写，形成 Self-Correction 闭环；
- **人机协同**：高危工单通过 LangGraph `interrupt` 挂起，人工审批后恢复执行。

---

## 2. 目标用户与价值

| 角色 | 痛点 | 系统价值 |
| :--- | :--- | :--- |
| 跨境卖家运营 | 多店铺客服分散、回复慢 | 统一工作台，自动处理 60%+ 常规咨询 |
| 客服团队 | 平台规则复杂，易踩封号红线 | 合规护栏强拦截，违规率降至 0 |
| 售后/财务 | 退货挽损靠经验、算账耗时 | 阶梯式挽损模型自动给出最优方案 |
| 开发者 | 平台 API 异构、扩展成本高 | 适配器 + 统一标准模型，新增平台只需实现 Adapter |

---

## 3. 核心业务场景

1. **WISMO（Where Is My Order）**：跨国物流多段状态解析、清关滞留解释、DDP/DDU 关税说明。
2. **订单写操作**：Shopify 未发货订单改地址 / 取消 / 发补偿券（携带幂等键）。
3. **售后挽损谈判**：基于「货值 vs 逆向运费」算账，阶梯式部分退款或本地仓退货路由。
4. **产品故障排查**：PDF 说明书按 SKU 隔离检索，多语言分步排查（如德语 `Fehler E04`）。
5. **高危客诉熔断**：差评威胁、A-to-Z 索赔、超额退款触发人工接管。

---

## 4. 当前项目状态

**阶段：P6 评估与可观测已完成（P0–P5 核心完成；检索 / Agent / Ragas 三类评估、运行时指标、Langfuse 链路追踪与 CI 基线对比均已落地），下一阶段 P7 前端与部署**

已具备：

- FastAPI 异步应用入口与健康检查；
- PostgreSQL 异步连接（SQLAlchemy 2.x + asyncpg）；
- `Order` 数据模型与建表 / 种子数据脚本（含 `sku` / `tracking_no` / `fulfillment_type` / `tax_mode`）；
- 只读订单查询接口 `GET /api/orders/{order_id}`，与图入口共用统一订单解析（适配器优先、数据库兜底）；
- `app/schemas/unified.py`：`UnifiedOrder` / `UnifiedMessage` / `ShipmentEvent` 跨平台统一模型；
- `app/adapters/`：适配器基类 + 工厂 + Amazon / Shopify / Shopee 三个 Mock（按平台隔离能力，Amazon 无写操作）；
- `app/agents/`：LangGraph 图（订单加载、身份核验、Router、Order Action Node、RAG Node、Response Synthesizer、Guardrail、Human Approval），按平台动态绑定工具；
- `app/rag/`：Chroma 稠密召回 + 纯 Python BM25 + RRF 融合 + LLM 重排 + Query Rewrite，支持 PyMuPDF 入库与 SKU 隔离；
- `app/guardrails/`：正则规则 + Policy LLM 审查 + Self-Correction 回边；
- HITL 审批：`approval_requests` 落库、`GET /api/approvals/pending`、`POST /api/approvals/{thread_id}/resume`；
- `POST /api/chat`：仿真对话入口，串起完整图链路；支持 `conversation_id` 多轮会话（PostgreSQL Checkpointer，不可用时降级为无状态）；
- Alembic 迁移、trace_id、统一错误响应与 JSON 日志；`GET /api/metrics` 采集 P95 / 工具成功率 / 护栏通过率；
- `evals/`：离线检索评估（Recall@K / MRR），20 个片段 / 34 条用例（含跨语言）；20 条仿真工单评估（意图 / 工具 / 审批 / 文档召回）；真实 embedding A/B 已跑通；
- `tests/`：适配器、Agent、RAG、护栏、审批、指标、评估与接口共 231 个用例；
- Docker Compose 编排 PostgreSQL 与 Chroma；
- langchain-openai（OpenAI 兼容接口）的 LLM 客户端，惰性初始化（`get_llm()`）。

尚未实现（规划中）：

- 平台适配器真实沙盒 API（当前为 Mock）
- P3 剩余：SSE / WebSocket 流式输出（可选）
- Ragas 自动化评估集、工具调用准确率与 Langfuse 可观测
- Redis（限流 / PII 映射 / 会话裁剪）
- Streamlit 前端工作台与人工审批台（P7）
- 管理员鉴权（配置项已预留，未落地接口）

> 详细差距对照见 [DEVELOPMENT_PLAN.md](./DEVELOPMENT_PLAN.md)，架构细节见 [ARCHITECTURE.md](./ARCHITECTURE.md)。

---

## 5. 技术栈

### 5.1 已落地（代码中实际存在）

| 领域 | 技术 |
| :--- | :--- |
| 语言 | Python 3.12+ |
| Web 框架 | FastAPI + Uvicorn |
| ORM / 数据库 | SQLAlchemy 2.x（异步）+ asyncpg + PostgreSQL 16 |
| 向量库 | Chroma 1.5.x（容器） |
| Agent 框架 | LangGraph / LangChain（Router / Order / RAG / Synthesizer + PostgreSQL Checkpointer） |
| RAG | Chroma + 纯 Python BM25 + RRF + LLM 重排 + Query Rewrite + PyMuPDF + OpenAI 兼容 embedding；离线评估（Recall@K / MRR） |
| LLM 客户端 | `langchain-openai`（OpenAI 兼容接口） |
| 配置 | pydantic-settings + `.env` |
| 容器化 | Docker Compose |
| 测试 | pytest + pytest-asyncio（213 用例：适配器 / Agent / RAG / 护栏 / 审批 / 接口 / LLM 配置） |
| 数据校验 | Pydantic v2（统一模型 + `StrEnum` 枚举约束） |

### 5.2 规划中（README 目标架构）

- Qdrant 迁移（触发条件见 `DEVELOPMENT_PLAN.md` P4 收尾决策）
- BGE-Reranker（当前以 LLM 重排替代）
- Redis（会话窗口记忆 / PII 映射 / 令牌桶限流）
- Langfuse（Trace / Token 监控）
- Ragas（评估）
- Streamlit（多平台仿真工作台）

> 注意：README 中部分架构仍写 Qdrant，实际依赖为 Chroma + Python ≥3.12，以代码为准。P4 收尾决策为继续使用 Chroma，Qdrant 延后。

---

## 6. 快速开始

```bash
# 1. 安装依赖（推荐 uv，也可 pip install -e .）
uv sync

# 2. 启动基础设施（PostgreSQL + Chroma）
docker compose up -d

# 3. 建表并写入种子订单（ORD-1001）
#    注意：若数据库已存在且缺少新增列，需先执行 TECHNICAL_NOTES.md 3.1 节的 ALTER TABLE
python init_db.py

# 4. 启动 API
uvicorn app.main:app --reload --port 8000

# 5. 验证
curl http://127.0.0.1:8000/api/health
curl http://127.0.0.1:8000/api/orders/ORD-1001

# 6. 运行测试
uv run pytest
```

环境变量（`.env`，完整清单见根目录 [.env.example](../.env.example)，字段定义见 [config.py](../app/core/config.py)）：

```bash
cp .env.example .env   # 然后填入真实值
```

关键项：`DATABASE_URL`（数据库连接）、`LLM_API_KEY`（未配置时服务可启动，但调用 LLM 会抛错）、`SECRET_KEY` / `ADMIN_PASSWORD`（生产环境必须修改）。

---

## 7. 文档索引

| 文档 | 说明 |
| :--- | :--- |
| [ARCHITECTURE.md](./ARCHITECTURE.md) | 分层架构、数据模型、API 契约、目标 Agent 拓扑 |
| [DEVELOPMENT_PLAN.md](./DEVELOPMENT_PLAN.md) | 分阶段任务计划与验收标准 |
| [DEVELOPMENT_LOG.md](./DEVELOPMENT_LOG.md) | 每日开发日志（按天记录） |
| [TECHNICAL_NOTES.md](./TECHNICAL_NOTES.md) | 技术细节、踩坑记录、命令速查 |
