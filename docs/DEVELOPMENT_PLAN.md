# 开发计划 · CrossBorder-Support-Agent

> 分阶段推进，每阶段以「可运行 + 可验证」为验收标准。

***

## 0. 总体路线

```mermaid
graph LR
    P0[P0 基础设施] --> P1[P1 订单查询 MVP]
    P1 --> P2[P2 统一模型与平台适配器]
    P2 --> P3[P3 LangGraph 多 Agent 编排]
    P3 --> P4[P4 Agentic RAG]
    P4 --> P5[P5 合规护栏与 HITL]
    P5 --> P6[P6 评估与可观测]
    P6 --> P7[P7 前端与部署]
```

| 阶段 | 主题                      | 状态                |
| :- | :---------------------- | :---------------- |
| P0 | 基础设施与工程骨架               | ✅ 核心完成（待补 1 项: Redis 限流）    |
| P1 | 订单查询 MVP                | ✅ 核心完成（待补 1 项: 分页列表）    |
| P2 | 统一模型与平台适配器              | ✅ 核心完成（真实沙盒待补）    |
| P3 | LangGraph 多 Agent 编排    | ✅ 核心完成（SSE 可选）    |
| P4 | Agentic RAG             | ✅ 核心完成             |
| P5 | 合规护栏与 Human-in-the-loop | ✅ 核心完成             |
| P6 | 评估与可观测                  | ✅ 完成（检索 / Agent / Ragas / Langfuse / CI） |
| P7 | 前端与部署                   | ⬜ 未开始             |

> 状态口径：✅ 表示该阶段**验收标准已达成**，不代表清单全部完成；未勾选项均为主动顺延，已标注归属阶段。

***

## 阶段收尾检查（所有阶段通用）

每个阶段在标记 ✅ 或宣布完成前，必须逐项确认下列三条，并在该阶段小节内贴出勾选结果。任一条未通过，阶段状态只能标 🔶。

- [ ] **端到端复审**：通读本阶段全部新增 / 改动代码，确认链路闭合、无悬空字段、无未接线模块
- [ ] **可请求**：通过真实 HTTP 请求（而非仅进程内调用或单测）走通核心链路；无法走通则明确标注未达成
- [ ] **状态字段生产者**：`unified_order`、`is_verified`、`language`、`retrieved_docs` 等每个状态字段，在图中都有明确负责写入的节点

> 背景：测试全绿只证明「已实现的没有坏」，不证明「该有的都有了」。缺失的接线、悬空字段与未做入口不会让任何测试变红，只能靠本检查发现。

***

## P0 · 基础设施与工程骨架 ✅（核心完成，1 项待补）

- [x] `pyproject.toml` 依赖声明（FastAPI / SQLAlchemy / LangGraph / Chroma 等）
- [x] `pydantic-settings` 统一配置，支持 `.env`
- [x] 异步数据库引擎与会话工厂 `get_db`
- [x] Docker Compose：PostgreSQL 16 + Chroma 1.5.9，数据卷持久化
- [x] FastAPI 入口与 `/api/health`
- [x] 补齐 `.env.example`
- [ ] Docker Compose 增加 Redis 服务 → **顺延至 P5 后续增量**（令牌桶限流）；会话窗口裁剪优先用 Checkpointer + 消息窗口，不依赖 Redis
- [x] 引入 Alembic 迁移目录，替代 `create_all` → **P5 前置已完成**：`alembic/versions/0001_baseline_orders.py`、`0002_approval_requests.py`
- [x] 统一日志（logging JSON 格式） → **P5 前置已完成**：`app/core/logging.py`，日志行携带 trace\_id
- [x] 配置 `pytest-asyncio` 的 `asyncio_mode = auto`（含 `asyncio_default_fixture_loop_scope`，已移除显式 marker；另配置 `pythonpath = ["."]` 使裸 `pytest` 可直接 import `app`）

**验收标准**：`docker compose up -d` + `uvicorn` 启动后 `/api/health` 返回 200。

***

## P1 · 订单查询 MVP ✅（核心完成，1 项待补）

- [x] `Order` 模型（order\_id / platform / status / paid\_amount 等）
- [x] `GET /api/orders/{order_id}` 只读接口
- [x] `init_db.py` 建表 + 种子数据
- [x] 修复 `init_db.py` 中 "MySQL" 错误文案（随 `39652cd` 完成）
- [x] 补充接口单测（`tests/test_orders_api.py`，httpx AsyncClient + 真实 PostgreSQL 事务回滚，7 用例）
- [ ] 增加分页列表接口 `GET /api/orders` → **非阻塞增量，按需排期**
- [x] 统一错误响应结构（`code` / `message` / `trace_id`） → **P5 前置已完成**：`app/core/errors.py` + `TraceIdMiddleware`

**验收标准**：查询 `ORD-1001` 返回 `UnifiedOrder` 全量字段（金额字段为 `paid_amount`，number 类型，不含 `customer_email_suffix`）；不存在返回 404。

***

## P2 · 统一模型与平台适配器 ✅（核心完成，真实沙盒待补）

目标：屏蔽 Amazon / Shopify / Shopee 的异构数据结构与权限差异。

- [x] `app/schemas/unified.py`：`UnifiedOrder` / `UnifiedMessage` / `ShipmentEvent`（Pydantic v2）
- [x] `app/adapters/base.py`：`BasePlatformAdapter` 抽象基类（`fetch_order` / `send_message` / `list_capabilities`）+ `Capability` 能力枚举
- [x] `app/adapters/factory.py`：按平台标识返回适配器实例，注册期校验平台声明
- [x] `app/adapters/shopify.py`：写操作方法（改地址 / 取消订单 / 挽留评估 / 发券）**Mock 实现**，已发货等终态订单拒绝修改
- [ ] `app/adapters/shopify.py`：接真实沙盒 API 替换上述 Mock
- [x] `app/adapters/amazon_mock.py`：FBA/FBM 分支，无改单能力；仅新增 `generate_vat_invoice`（Mock）
- [x] `app/adapters/shopee_mock.py`：COD 标记 + 多语种混合消息
- [x] `orders` 表扩展：`sku`、`tracking_no`、`fulfillment_type`、`tax_mode`
- [x] 适配器契约单测（`tests/test_adapters.py`，19 个用例）

**验收标准**：三种 mock 订单经 Factory 转换后字段结构完全一致。（已由 `test_field_structure_is_identical_across_platforms` 覆盖）

> 技术债：`orders` 加列采用手工 `ALTER TABLE`（`create_all` 不会修改已有表），待引入 Alembic 后收敛，详见 TECHNICAL\_NOTES.md 第 6 节。

**验收标准**：三种 mock 订单经 Factory 转换后字段结构完全一致。

***

## P3 · LangGraph 多 Agent 编排 ✅

- [x] `app/agents/state.py`：`AgentState` TypedDict（`messages` 用 `add_messages` 累加，其余整值覆盖）
- [x] `app/agents/graph.py`：`StateGraph` 拓扑 + Router 条件边（RAG / 人工 / 兜底暂为占位节点）
- [x] `Router Node`：语种识别 + 意图分类 + 风险打分（当前为关键词规则 + LLM 结构化输出，失败自动降级）
- [x] `Order Action Node`：校验 `is_verified` → 按平台动态绑定工具 → 执行并回灌结果，工具轮次上限 3
- [x] `app/agents/tools.py`：按平台注册 `StructuredTool`，写操作幂等键由工具层确定性生成
- [x] `Response Synthesizer`：统一回复出口（语种一致透传，不一致时改写；失败沿用草稿）
- [x] 订单加载 / 身份核验节点：`load_order` 按平台 + 订单号拉单，`verify_identity` 比对邮箱后缀，失败短路 END
- [x] 图接入 HTTP 入口：`POST /api/chat`（platform / order\_id / message / buyer\_email\_suffix）
- [x] PostgreSQL Checkpointer（`AsyncPostgresSaver`）：启动建表，数据库不可用时降级为无状态
- [x] LLM 显式超时与重试：`LLM_TIMEOUT_SECONDS=15`、`LLM_MAX_RETRIES=1`
- [ ] SSE / WebSocket 流式输出（可选）

**验收标准**：输入 Shopify 改地址请求 → 图正确路由到 Order 节点并返回确认；Amazon 请求无法调用改单工具。

> 现状：两条验收标准均已由测试覆盖（`test_graph_wires_real_order_agent`、`test_amazon_binding_excludes_order_mutation_tools`），并已通过真实 HTTP 请求（uvicorn + `POST /api/chat`）验证。

**收尾检查（P3 当前状态）**

- [x] 端到端复审：核心链路闭合（`load_order → verify_identity → router → order_agent`），失败路径直接短路
- [x] 可请求：真实 uvicorn + `POST /api/chat` 走通成功与失败链路
- [x] 状态字段生产者：P3 范围内齐全；`retrieved_docs` 已在 P4 由 `rag_agent` 写入，`critique` 仍归 P5
- [x] 多轮会话：同一 `conversation_id` 从检查点恢复，第二轮可不再传核验信息（真实 HTTP 已验证）

***

## P4 · Agentic RAG ✅

- [x] `app/rag/ingestion.py`：PyMuPDF 解析 PDF → 按段落 / 长度切块（800 / 100）→ 写入 Chroma
- [x] `app/rag/retriever.py`：Chroma 稠密召回 + 纯 Python BM25（中文 bigram）+ RRF 融合
- [x] SKU 元数据强隔离（Dense 与 BM25 均按 SKU 过滤）
- [x] LLM 重排阈值（`RAG_RERANK_THRESHOLD=0.45`）+ Query Rewrite 二次检索
- [x] 检索失败诚实兜底（禁止编造排查步骤）
- [x] 离线检索评估脚本（Recall@K / MRR）→ **P6.1 已完成**：`evals/retrieval_eval.py`
- [x] 真实 PDF + 德语 E04 检索测试（`tests/test_rag_retriever.py`，覆盖 SKU 隔离）

**验收标准**：德语 E04 报错查询命中 `SKU-CM200` 对应故障树章节，且不串其他型号。

> 现状：德语 E04 + 真实 PDF 已由测试覆盖；离线检索评估已在 P6.1 补齐，P4 清单全部完成。

**P4 收尾决策（2026-12-05）**

- **向量库**：P4 继续使用 Chroma；Qdrant 迁移延后。触发条件：片段规模 > 5 万、需要原生稀疏 / 混合检索，或 SKU 过滤出现性能瓶颈。
- **BM25**：纯 Python bigram 实现，按 SKU 查询时构建；规模增大后按 `(collection, sku)` 缓存。
- **重排**：当前用 LLM 结构化打分替代 BGE-Reranker（本地模型下载不可行）；BGE 仍为后续优化项。
- **会话裁剪**：P4 未引入 Redis；优先用 Checkpointer + 消息窗口裁剪，Redis 留给 P5 限流 / PII 映射。

***

## P5 · 合规护栏与 HITL ✅

- [x] `app/guardrails/rules.py`：URL / 邮箱 / WhatsApp / PayPal / 诱导好评正则规则
- [x] `app/guardrails/policy.py`：Policy LLM 审查节点（结构化输出，失败 fail-open）
- [x] Self-Correction 回边（写入 `critique`，`max_retries=2`）
- [x] `interrupt_before=["human_approval"]` 挂起逻辑
- [x] 审批工单表 `approval_requests` + Webhook 告警（`APPROVAL_WEBHOOK_URL`）
- [x] `POST /api/approvals/{thread_id}/resume` 恢复接口 + `GET /api/approvals/pending`
- [x] 护栏回归用例集（`tests/test_guardrails_*.py`、`tests/test_agent_guardrail.py`、`tests/test_approvals_api.py`）

**前置项（已完成）**

- Alembic 迁移目录与基线迁移：`0001_baseline_orders`、`0002_approval_requests`
- trace\_id 中间件 + 统一错误响应：所有异常返回 `code / message / trace_id`，响应头带 `X-Trace-ID`
- JSON 结构化日志：日志行携带 trace\_id
- Redis 令牌桶限流：未实现，作为 P5 后续增量

**验收标准**：含 PayPal 字样的 Amazon 草稿被拦截并重写；> \$100 退款触发挂起。

> 现状：两条验收均由 `tests/test_agent_guardrail.py` 覆盖；真实 HTTP 已验证大额退款挂起、
> `GET /api/approvals/pending` 与 `POST /api/approvals/{thread_id}/resume` 闭环。

**收尾检查**

- [x] 端到端复审：`order_agent / rag_agent / fallback → synthesizer → guardrail →（重写 | human_approval | END）` 链路闭合
- [x] 可请求：真实 uvicorn + `POST /api/chat` 触发挂起，再通过 `/api/approvals/{thread_id}/resume` 恢复
- [x] 状态字段生产者：`critique` / `guardrail_attempts` 由 `guardrail` 写入，`approval_*` 由 `guardrail`、`human_approval` 与 resume 接口写入
- [x] 降级行为：无 Checkpointer 时 `human_approval` 直接按拒绝处理，不阻塞主链路

> 实现差异：静态断点 `interrupt_before` 不会把 `Command(resume=...)` 的载荷传入节点，
> 因此 resume 接口使用 `Command(update={"approval_decision": ...}, resume=True)` 注入人工决定。

***

## P6 · 评估与可观测 ✅（检索 / Agent / Ragas / Langfuse / CI）

> 指标定义、数据集 schema、评估脚本与复现命令见 [`docs/TECHNICAL_NOTES.md`](TECHNICAL_NOTES.md) 第 6 节。

- [x] 离线检索评估脚本（Recall@K / MRR）：`evals/retrieval_eval.py` + `evals/retrieval_cases.json`
  - 语料：7 份 PDF、20 个片段；用例：34 条（中文 + 英 / 德 / 马来 / 日跨语言）
  - 哈希向量基线：`Recall@3=0.941`、`MRR@3=0.833`、`Recall@1=0.765`
  - 真实 embedding 对比（DashScope `text-embedding-v4`）：`Recall@3=0.971`、`MRR@3=0.971`、`Recall@1=0.971`
  - 剩余失败用例：`en-fan-tilt`（倾倒保护未进入 Top-3）
  - 支持离线（EphemeralClient）与 `--live`（Chroma 服务）两种模式
- [x] 构建 100 条跨平台多语言仿真工单数据集（`evals/agent_cases.json` + `evals/agent_cases.py`，100 条 / 9 个 Mock 订单 / 20 片段全覆盖）
- [x] Ragas 评估脚本（Context Recall / Faithfulness）：`evals/ragas_eval.py`（34 条基线：Context Recall 1.000、Faithfulness 0.838）
- [x] 运行时指标采集：P95 延迟 / 工具调用成功率 / 护栏通过率（`app/core/metrics.py` + `GET /api/metrics`）
- [x] 工具调用准确率评估脚本：`evals/agent_eval.py`（100 条基线：核验 / 意图 / 工具 / 审批 100%，禁止工具违规 0%，文档召回 100%，失败 0 条）
  - 运行：`python -m evals.agent_eval --progress --skip-policy-llm`
  - `--skip-policy-llm` 只跳过 Policy LLM 审查以缩短耗时，不影响意图 / 工具 / 审批判定
- [x] Langfuse 接入（Trace / Token / Latency）
  - `app/core/observability.py`：未配 Key 时整体 no-op；`X-Trace-ID` 复用为 Langfuse trace_id；`conversation_id` / `thread_id` 作为 session 聚合多轮
  - 覆盖 `POST /api/chat` 与 `POST /api/approvals/{thread_id}/resume` 两个图调用入口，进程退出前 flush 缓冲区
- [x] CI 中跑评估并输出对比报告
  - `.github/workflows/ci.yml`：单测 + 离线检索全量硬门禁 + Agent smoke 3 条（无 LLM Key 自动跳过）
  - `evals/baseline.json` + `evals/compare_report.py`：基线契约与 Markdown 对比报告，写入 Actions Step Summary；enforce 指标退化时退出码 1
  - Ragas 不进 CI（34 条约 25 分钟），本地按需跑；smoke 抽样指标只展示，不与全量基线硬比

**验收标准**：输出 README 中五项指标的实测数值并与基线对比。

> 现状：P6 全部完成。README 已标注实测口径（Context Recall / Faithfulness / Agent 基线为实测，其余为目标态）；CI 每次 push / PR 自动产出检索与 smoke 的基线对比报告。

***

## P7 · 前端与部署 ⬜

- [ ] Streamlit 多平台仿真控制台（4 个演示场景 + 人工审批）
- [ ] Dockerfile 多阶段构建
- [ ] `docker compose` 一键拉起 API + 前端 + PG + Redis + 向量库
- [ ] GitHub Actions：lint + test + 镜像构建

**验收标准**：`docker compose up` 后浏览器可完成一次端到端演示。

***

## 风险与依赖

| 风险                        | 影响      | 应对                           |
| :------------------------ | :------ | :--------------------------- |
| LLM API 成本 / 限流           | 开发调试变慢  | 本地缓存 + mock LLM 模式           |
| 平台真实 API 权限申请周期长          | P2 阻塞   | 先 mock，接口按真实契约设计             |
| 向量库选型摇摆（Chroma vs Qdrant） | P4 返工   | P3 前定稿，封装 Repository 接口隔离    |
| HITL 状态恢复复杂               | P5 进度风险 | 先用内存 Saver 验证图逻辑，再切 Postgres |
| 评估集标注工作量                  | P6 阻塞   | 复用仿真 Mock 数据半自动生成            |

***

## 里程碑

| 里程碑    | 包含阶段  | 交付物            |
| :----- | :---- | :------------- |
| M1 可查询 | P0-P1 | 订单查询 API 可跑通   |
| M2 可对话 | P2-P3 | 仿真前端完成一次改地址闭环  |
| M3 可排障 | P4    | 多语言说明书问答       |
| M4 可上线 | P5-P7 | 护栏 + 人工台 + 部署包 |
