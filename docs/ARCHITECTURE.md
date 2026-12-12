# 系统架构 · CrossBorder-Support-Agent

本文档描述 **当前已实现架构** 与 **目标架构**，并标注两者的差距。

---

## 1. 当前已实现架构（MVP-1：统一模型 + 适配器层）

```mermaid
graph LR
    subgraph Client[客户端]
        CURL[curl / 前端]
    end

    subgraph App[FastAPI 应用 app.main:app]
        H[/GET /api/health/]
        O[/GET /api/orders/&#123;order_id&#125;/]
        R[app/routers/orders.py]
    end

    subgraph Core[核心层 app/core]
        CFG[config.Settings 单例]
        DB[database: async engine + async_session]
        LLM[llm: ChatOpenAI]
    end

    subgraph Data[存储]
        PG[(PostgreSQL 16 · crossborder)]
        CH[(Chroma 1.5.9)]
    end

    CURL --> H & O
    O --> R --> DB --> PG
    R -.读取.-> CFG
    LLM -.读取.-> CFG
    Core -.未接入.-> CH
```

> 上图为 HTTP 主链路（订单查询）。适配器层 `app/adapters/`（基类 + 工厂 + 三个 Mock）已通过 `app/agents/tools.py` 接入 Agent 工具层；订单查询路由仍直接走 PostgreSQL。

### 1.1 分层职责

| 层 | 目录 / 文件 | 职责 | 状态 |
| :--- | :--- | :--- | :--- |
| 应用入口 | [app/main.py](../app/main.py) | 创建 FastAPI 实例、注册路由、健康检查 | ✅ |
| 路由层 | [app/routers/orders.py](../app/routers/orders.py) | HTTP 契约、参数校验、错误码 | ✅ |
| 核心配置 | [app/core/config.py](../app/core/config.py) | 环境变量加载（pydantic-settings） | ✅ |
| 数据访问 | [app/core/database.py](../app/core/database.py) | 异步引擎、会话工厂、`get_db` 依赖注入 | ✅ |
| LLM 客户端 | [app/core/llm.py](../app/core/llm.py) | OpenAI 兼容 ChatModel，`temperature=0` | ✅ |
| 数据模型 | [app/models/order.py](../app/models/order.py) / [app/models/approval.py](../app/models/approval.py) | SQLAlchemy 2.x `Mapped` 风格 ORM（订单 + 审批工单） | ✅ |
| 初始化脚本 | [init_db.py](../init_db.py) | 建表 + 插入种子订单 | ✅ |
| 数据库迁移 | [alembic/](../alembic/) | Alembic 基线迁移（orders / approval_requests），幂等 DDL | ✅ |
| 平台适配器 | [app/adapters/](../app/adapters/)（base / factory / Amazon·Shopify·Shopee Mock） | 屏蔽异构平台差异、按平台隔离能力 | ✅ |
| Agent 编排 | [app/agents/](../app/agents/)（state / entry / router / tools / order_agent / rag_agent / synthesizer / human_approval / graph） | LangGraph 状态机：订单加载 + 身份核验 + Router 条件边 + Order 动态工具 + 真实 RAG + HITL 挂起 | ✅ |
| RAG | [app/rag/](../app/rag/)（store / embeddings / bm25 / retriever / rerank / query_rewrite / ingestion） | Chroma 稠密 + BM25 + RRF + LLM 重排 + Query Rewrite；离线评估见 `evals/` | ✅ |
| 护栏 | [app/guardrails/](../app/guardrails/)（rules / policy / node） | 正则硬拦截 + Policy LLM 审查 + Self-Correction 回边 | ✅ |
| 审批服务 | [app/services/orders.py](../app/services/orders.py) / [approvals.py](../app/services/approvals.py) / [alerts.py](../app/services/alerts.py) | 统一订单解析（适配器优先 + 数据库兜底）、工单持久化与 Webhook 告警 | ✅ |
| 可观测 | [app/core/trace.py](../app/core/trace.py) / [errors.py](../app/core/errors.py) / [logging.py](../app/core/logging.py) / [metrics.py](../app/core/metrics.py) / [observability.py](../app/core/observability.py) | trace\_id、统一错误响应、JSON 日志、P95 / 工具成功率 / 护栏通过率快照、Langfuse 全链路 Trace | ✅ |
| Schema | [app/schemas/unified.py](../app/schemas/unified.py) | `UnifiedOrder` / `UnifiedMessage` / `ShipmentEvent` 统一模型 | ✅ |
| 评估 | [evals/](../evals/)（retrieval_eval.py / agent_eval.py / ragas_eval.py / compare_report.py）+ [CI](../.github/workflows/ci.yml) | 离线检索评估、100 条 Agent 评估、Ragas 生成质量评估、CI 基线对比报告 | ✅ |
| 前端 | `frontend/`（未创建） | Streamlit 仿真工作台 | ⬜ |

### 1.2 请求链路（订单查询）

```
GET /api/orders/{order_id}[?platform=shopify]
  └─ FastAPI 依赖注入 get_db() → 创建 AsyncSession
       └─ services.orders.resolve_order()
            1) 平台适配器（Amazon / Shopify / Shopee Mock）
            2) orders 表兜底：select(Order).where(order_id=...)
                 └─ asyncpg → PostgreSQL
                 └─ 命中返回 UnifiedOrder；两处都未命中抛 404
  └─ finally: await session.close()
```

---

## 2. 数据模型

### 2.1 `orders` 表（业务订单）

| 字段 | 类型 | 约束 | 说明 |
| :--- | :--- | :--- | :--- |
| `id` | int | PK, autoincrement | 自增主键 |
| `order_id` | varchar(32) | unique, index | 业务订单号，如 `ORD-1001` |
| `platform` | varchar(16) | | `amazon` / `shopify` / `shopee` |
| `customer_email_suffix` | varchar(8) | | 邮箱后 4 位，用于身份核验（脱敏存储） |
| `status` | varchar(16) | | 订单状态，如 `delivered` |
| `paid_amount` | numeric(10,2) | | 实付金额 |
| `currency` | varchar(8) | default `USD` | 币种 |
| `items_summary` | varchar(255) | | 商品摘要 |
| `sku` | varchar(64) | nullable | 商品 SKU，RAG 检索隔离依据 |
| `tracking_no` | varchar(64) | nullable | 物流单号 |
| `fulfillment_type` | varchar(16) | nullable | `fba` / `fbm` / `merchant` |
| `tax_mode` | varchar(8) | nullable | `ddp`（包税）/ `ddu`（买家到付） |
| `created_at` | datetime | server_default `now()` | 创建时间 |

### 2.2 规划补充

- 物流轨迹子表 `shipment_events`（当前仅存在于统一模型，未落库）
- 会话表 `conversations` / `messages`（或交给 LangGraph Checkpointer）
- 迁移方式：已引入 Alembic；新库与已有库统一执行 `alembic upgrade head`，迁移脚本使用 `IF NOT EXISTS` 保持幂等

### 2.3 `approval_requests` 表（P5）

| 字段 | 类型 | 约束 | 说明 |
| :--- | :--- | :--- | :--- |
| `id` | int | PK, autoincrement | 工单主键 |
| `thread_id` | varchar(64) | index | 会话线程号，对应 LangGraph Checkpointer 的 `thread_id` |
| `order_id` | varchar(32) | nullable | 关联订单号 |
| `platform` | varchar(16) | nullable | 平台 |
| `intent` | varchar(32) | nullable | 意图 |
| `risk_score` | float | default 0 | 触发时的风险分 |
| `reason` | text | | 审批原因（风险分 / 金额 / 护栏连续失败） |
| `draft_reply` | text | nullable | 待人工确认的草稿 |
| `status` | varchar(16) | index, default `pending` | `pending` / `approved` / `rejected` |
| `decision_comment` | text | nullable | 人工意见 |
| `reviewer` | varchar(64) | nullable | 审批人 |
| `created_at` | timestamptz | server_default `now()` | 创建时间 |
| `decided_at` | timestamptz | nullable | 处理时间 |

同一 `thread_id` 在挂起期间只保留一条 `pending` 记录，重复请求走更新。

---

## 3. API 契约（当前）

| 方法 | 路径 | 说明 | 响应 |
| :--- | :--- | :--- | :--- |
| GET | `/api/health` | 健康检查 | `{"ok": true}` |
| GET | `/api/orders/{order_id}` | 只读订单查询（`response_model=UnifiedOrder`） | `UnifiedOrder` 全量字段，金额为 `paid_amount`（number），并排除 `customer_email_suffix`；不存在返回 404 |
| POST | `/api/chat` | 仿真对话入口：`platform` / `order_id` / `message` / `buyer_email_suffix` / `conversation_id`（可选，用于多轮） | `reply` / `conversation_id` / `order_id` / `intent` / `is_verified` / `status`（`completed` 或 `pending_approval`）/ `approval_id` / `approval_reason`；不返回订单快照与核验材料；未核验时 `intent=null` |
| GET | `/api/approvals/pending` | 待审批工单列表 | `id` / `thread_id` / `order_id` / `platform` / `intent` / `risk_score` / `reason` / `draft_reply` / `status` / `created_at` |
| POST | `/api/approvals/{thread_id}/resume` | 提交人工决定并恢复挂起的图 | body：`approved` / `edited_reply` / `comment` / `reviewer`；返回 `thread_id` / `status` / `approved` / `reply` |

### 3.0 统一错误响应

所有非 2xx 响应（业务异常、HTTPException、参数校验、未处理异常）均为：

```json
{"code": "not_found", "message": "订单不存在", "trace_id": "..."}
```

响应头同时带 `X-Trace-ID`。`trace_id` 优先复用调用方传入的 `X-Trace-ID`，否则服务端生成；
结构化日志的每一行也携带该 `trace_id`。

### 3.1 规划中的接口

| 方法 | 路径 | 说明 |
| :--- | :--- | :--- |
| POST | `/api/webhooks/{platform}` | 接收平台消息回调，触发 Agent 图 |
| POST | `/api/auth/login` | 管理员 JWT 登录（`SECRET_KEY` 已预留） |

---

## 4. 目标架构（README 设计）

```mermaid
graph TD
    subgraph Platforms[外部平台 / 沙盒]
        AMZ[Amazon]
        SHP[Shopify]
        SHPE[Shopee / TikTok]
    end

    subgraph L1[1. 接入与上下文层]
        GW[FastAPI Async Gateway]
        ADP[BasePlatformAdapter 工厂]
        PII[身份核验 + PII 脱敏]
        AMZ & SHP & SHPE --> GW --> ADP --> PII
    end

    subgraph L2[2. LangGraph 状态机]
        START((Start)) --> ROUTER[Router: 语种 + 意图 + 情绪]
        ROUTER -->|物流/改地址/退货| ORDER[Order Action Agent]
        ROUTER -->|安装/故障| RAG[Agentic RAG Node]
        ROUTER -->|差评威胁/大额退款| HITL[Human-in-the-loop]
        ORDER & RAG --> DRAFT[Response Synthesizer]
        DRAFT --> GUARD[Guardrail Agent]
        GUARD -->|不通过: 写 critique| DRAFT
        GUARD -->|通过| END((End))
    end

    subgraph L3[3. 存储与可观测]
        QD[(Qdrant / Chroma 混合检索)]
        REDIS[(Redis 记忆 + 限流)]
        PG[(PostgreSQL Checkpointer)]
        LF[Langfuse]
        RAG <--> QD
        L2 <--> REDIS & PG
        L2 -.trace.-> LF
    end

    PII --> START
    HITL -->|Webhook 告警| DESK[人工审批工作台]
```

### 4.1 `AgentState` 关键字段

```
messages: list                 # 对话历史
platform: str                  # 当前平台
order_id: str | None           # 待加载订单号
buyer_email_suffix: str | None # 买家核验信息（不对外返回）
is_verified: bool              # 买家身份核验（verify_identity 写入）
unified_order: dict            # 标准化订单 + 物流清关上下文（load_order 写入）
language: str | None           # ISO 639-1 语种（Router 写入）
intent: str                    # 意图标签（Router 写入）
risk_score: float              # 客诉风险分（Router 写入）
retrieved_docs: list           # 召回知识片段（P4）
critique: str | None           # 护栏打回意见（guardrail 写入）
guardrail_attempts: int        # 护栏已拦截次数（guardrail 写入）
approval_required: bool        # 是否需要人工审批（guardrail 写入）
approval_reason: str | None    # 审批原因（guardrail 写入）
approval_kind: str | None      # risk / guardrail
approval_decision: dict | None # 人工决定（resume 接口注入）
approval_status: str | None    # approved / rejected（human_approval 写入）
```

### 4.2 动态工具绑定（按平台隔离权限）

| 平台 | 可用工具 |
| :--- | :--- |
| Shopify | `track_cross_border_shipment`、`update_shipping_address`、`cancel_order`、`evaluate_return_retention`、`issue_discount_code` |
| Amazon | 仅 `track_cross_border_shipment`、`generate_vat_invoice`（写操作物理剥离） |
| Shopee/TikTok | 只读查询 + COD 拒收挽单（规划） |

所有写操作由工具层按「操作 + 订单 + 业务参数」确定性生成 `idempotency_key`，LLM 既不可见也不可篡改；平台侧按该键去重，防止重试造成资损。

### 4.3 双层护栏与人工审批（已实现）

1. **确定性正则**（`app/guardrails/rules.py`）：外部 URL、邮箱、WhatsApp / 微信、PayPal、诱导好评词 → 毫秒级拦截，不依赖 LLM。
2. **Policy LLM**（`app/guardrails/policy.py`）：校验售后权责（如 Amazon FBA 破损应引导官方客服），结构化输出 `passed` / `critique`；LLM 失败时 fail-open，只保留规则层结果。
3. **Self-Correction**：`guardrail` 未通过时写 `critique` 并回到 `response_synthesizer` 重写；`GUARDRAIL_MAX_ATTEMPTS=2`，超限转 `human_approval`。
4. **HITL 挂起**：`human_approval` 前设置静态断点 `interrupt_before`；高风险分（≥0.7）、退款金额 > $100、或命中 A-to-Z / 理赔关键词时触发。工单落 `approval_requests` 并可按 `APPROVAL_WEBHOOK_URL` 推送告警。
5. **恢复**：`POST /api/approvals/{thread_id}/resume` 以 `Command(update={"approval_decision": ...}, resume=True)` 注入人工决定；批准时可带 `edited_reply` 作为最终回复。

> 静态断点不会把 `Command(resume=...)` 的载荷传入节点，因此人工决定通过 `Command.update` 写入状态。
> 无 Checkpointer 时无法挂起，`human_approval` 直接按拒绝处理，服务保持可用。

### 4.4 RAG 管道（当前实现）

```
PDF → PyMuPDF 逐页提取 → 按段落 / 长度切块（800 / 100）→ Chroma 入库
查询 → Chroma 稠密召回 + 纯 Python BM25（中文 bigram）
     → RRF 融合（k=60，按排名，不依赖原始分数）
     → LLM 结构化重排（阈值 0.45）
     → 全部低于阈值：Query Rewrite 二次检索
     → 仍无结果：诚实转人工
```

- 检索时强制 `where={"sku": ...}`，Dense 与 BM25 两路都按 SKU 隔离；
- 当前重排使用 LLM 结构化打分，BGE-Reranker-v2-m3 为后续优化项；
- 测试 / 离线环境使用 `HashEmbeddingFunction`，生产配置 `EMBEDDING_MODEL` 后使用在线 embedding。

---

## 5. 架构决策记录（ADR 摘要）

| 决策 | 选择 | 理由 |
| :--- | :--- | :--- |
| ORM | SQLAlchemy 2.x 异步 | 与 FastAPI 全异步链路一致，避免线程阻塞 |
| 数据库驱动 | asyncpg | 性能优于 psycopg2，原生异步 |
| 向量库 | 当前 Chroma，目标 Qdrant | 开发期轻量；Qdrant 原生支持 hybrid + payload filter |
| 配置管理 | pydantic-settings | 类型校验 + `.env` 自动加载 |
| LLM 温度 | 0 | 客服场景要求输出稳定、可复现 |
| 写操作保护 | 幂等键 + 平台工具白名单 | 双重防止重复执行与越权 |
| 高危操作 | LangGraph 静态断点 + 审批工单 | 保留完整状态快照，支持 `Command(update)` 注入人工决定后恢复 |
| 人工决定传递 | `interrupt_before` + `Command.update` | 静态断点不会把 `resume` 载荷传入节点，故用 update 写入 `approval_decision` |
| 错误响应 | 统一 `code / message / trace_id` | 前端与日志可凭 trace\_id 关联同一次请求 |
| 数据库迁移 | Alembic + 幂等 DDL | 已有库与新库统一 `alembic upgrade head`，避免手工 ALTER 漂移 |
| RAG 向量库 | P4 用 Chroma，Qdrant 按触发条件迁移 | Chroma 已运行且语料小；Qdrant 在规模化 / 原生混合检索时再引入 |
| 稀疏检索 | 纯 Python BM25（中文 bigram） | 不新增依赖；按 SKU 建索引，避免跨型号词频污染 |
| 融合 | RRF（k=60） | 只依赖排名，避免 BM25 与余弦分数不可比 |
| 重排 | LLM 结构化打分 | 本地 BGE 模型下载不可行；LLM 已支持多语与结构化输出 |

---

## 6. 已知差距 / 待决策

1. **向量库选型（已决策）**：P4 继续使用 Chroma；Qdrant 迁移触发条件为片段规模 > 5 万、需要原生稀疏 / 混合检索或 SKU 过滤性能瓶颈。README 的 Qdrant 描述视为目标态。
2. **Python 版本**：README 写 3.11+，`pyproject.toml` 要求 ≥3.12。
3. ~~`init_db.py` 打印 "MySQL"~~ —— 已修正为 PostgreSQL。
4. ~~`orders` 表缺 SKU/物流字段~~ —— 已扩展 `sku` / `tracking_no` / `fulfillment_type` / `tax_mode`（**已有库需手工 ALTER**）。
5. **`docker-compose.yml.bak`** 为残留文件，确认后删除。
6. ~~未接入 Alembic~~ —— 已引入 `alembic/` 迁移目录（`0001_baseline_orders`、`0002_approval_requests`），迁移脚本使用幂等 DDL。
7. **`shopify.py` 写操作仍为 Mock**：改地址 / 取消订单 / 挽留评估 / 发券方法已实现，但返回 `simulated: true`，不触达真实平台；真实沙盒 API 待补。
8. ~~Agent 图未接入 HTTP 入口~~ —— 已接入 `POST /api/chat`，并新增 `load_order` / `verify_identity` 节点与 LLM 超时配置；P3 的 `Response Synthesizer` 与 PostgreSQL Checkpointer 也已落地（数据库不可用时降级为无状态），仅剩 SSE/WebSocket 流式输出为可选增量。
9. **对话历史未做窗口截断**：Checkpointer 会累积完整消息历史。P4 未引入 Redis；后续优先用 Checkpointer + 消息窗口裁剪，Redis 留给 P5 限流 / PII 映射。
10. ~~**P4 离线评估缺失**~~ —— 已由 `evals/retrieval_eval.py` 补齐：20 个片段 / 34 条用例（含跨语言），输出 Recall@K 与 MRR；真实 embedding A/B 将 MRR@3 从 0.833 提升到 0.971。Ragas 生成质量评估见 `evals/ragas_eval.py`（Context Recall 1.000 / Faithfulness 0.838）。
11. **无 Checkpointer 时 HITL 不可用**：服务降级为无状态图时无法持久化断点，`human_approval` 直接按拒绝处理；生产环境需保证 PostgreSQL Checkpointer 可用。
12. **Redis 令牌桶限流未实现**：P5 仅完成护栏与 HITL，限流作为后续增量。
