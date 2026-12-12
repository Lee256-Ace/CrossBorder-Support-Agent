# 技术笔记

> 记录实现细节、选型依据、踩坑与命令速查。按主题分节，持续追加。

---

## 1. 环境与依赖

- 运行环境：Ubuntu 24.04（容器 / 虚拟机）+ Python 3.12，基础设施用 Docker Compose
- 依赖安装方式：`uv sync`（`uv.lock` 保证可复现）；避免裸 `pip install` 破坏锁文件
- 版本要求：见 `pyproject.toml`（`requires-python >= 3.12`）；Chroma 用容器内 1.5.9
- 特殊依赖：`pysqlite3-binary` —— 顶替系统过旧的 `libsqlite3`，详见第 4 节踩坑记录

---

## 2. 配置管理

- 配置项：
- 加载方式：
- 注意事项：

---

## 3. 核心实现要点

### 3.1 数据库

- ORM 为 SQLAlchemy 2.x 异步（asyncpg + `AsyncSession`），依赖注入入口 `app/core/database.py::get_db`
- **`Base.metadata.create_all` 只创建缺失的表，不会修改已有表**。给已存在的库加列必须手工 `ALTER TABLE`
- 本次 `orders` 扩列所用 SQL（幂等，可重复执行）：

```sql
ALTER TABLE orders
  ADD COLUMN IF NOT EXISTS sku VARCHAR(64),
  ADD COLUMN IF NOT EXISTS tracking_no VARCHAR(64),
  ADD COLUMN IF NOT EXISTS fulfillment_type VARCHAR(16),
  ADD COLUMN IF NOT EXISTS tax_mode VARCHAR(8);
```

- 时间列统一使用 `DateTime(timezone=True)`（PostgreSQL `timestamptz`），存储 UTC 时刻；Python 侧写 `datetime.now(timezone.utc)`，**禁止 naive datetime**
- 从旧的 `timestamp without time zone` 迁移（声明已有值为 UTC）：

```sql
ALTER TABLE orders
  ALTER COLUMN created_at TYPE timestamptz
  USING created_at AT TIME ZONE 'UTC';
```

- 接口测试策略：每个测试创建独立 engine（`NullPool`）避免 pytest-asyncio 函数级事件循环与连接池跨 loop 冲突；外层事务 + 统一 `rollback`，不污染开发数据

**Alembic（P5 前置）**

- 迁移目录：`alembic/`；连接串由 `alembic/env.py` 读取 `settings.DATABASE_URL`，不在 `alembic.ini` 重复维护
- 基线迁移 `0001_baseline_orders` 使用 `CREATE TABLE IF NOT EXISTS` + `ADD COLUMN IF NOT EXISTS`，既支持全新库，也支持已通过 `create_all` 建好的开发库直接纳入管理
- 审批表迁移 `0002_approval_requests` 同时创建 `thread_id` / `status` 索引
- 常用命令：`.venv/bin/alembic upgrade head`、`.venv/bin/alembic current`
- 新增表 / 列时不再手工 `ALTER`，而是新增 revision；`init_db.py` 的 `create_all` 仅保留为本地快速初始化

### 3.2 模型 / 业务逻辑

- `app/schemas/unified.py` 是全局唯一契约：`UnifiedOrder` / `UnifiedMessage` / `ShipmentEvent`
- 金额用 `Decimal` 计算，`PlainSerializer` 序列化为 number，避免浮点误差且不破坏 API 契约
- 平台 / 状态 / 履约 / 关税均用 `StrEnum`；适配器负责把平台私有值映射进枚举，**未映射的值直接抛 `AdapterError`**，不猜默认值
- Shopify 状态是双字段合成：`cancelled_at` > `fulfillment_status` > `financial_status`
- 时间语义：**所有时间必须是 aware datetime**。业务 mock 数据用显式偏移表达本地时刻（深圳 `+08:00`、洛杉矶 `-08:00`）；真实平台返回 UTC（SP-API 为 `Z`）或 epoch（Shopee）时按原值转换。禁止 naive datetime，也禁止给本地时间机械补 `Z`
- 适配器契约：`BasePlatformAdapter` 三个抽象方法 + `Capability` 能力集合；`factory` 在**注册期**校验子类与 `platform` 声明一致
- 适配器能力决定 AI 权限：Amazon 不含任何写操作能力，从底层杜绝越权

### 3.3 外部服务 / LLM

- 使用阿里云百炼的 OpenAI 兼容端点：`https://dashscope.aliyuncs.com/compatible-mode/v1`
- 当前模型 `qwen3.8-omni-flash`；实测 `qwen3.8-flash`、`qwen3.8-max` 同样可用
- 客户端通过 `get_llm()` 惰性创建并 `lru_cache` 复用，未配置 Key 时不影响服务启动

### 3.4 RAG / 检索

- Chroma 集合按 embedding 模式命名（`store.get_collection_name()`）；切换模型必须用 `--reset` 重建，避免维度不一致
- 测试 / 离线使用 `HashEmbeddingFunction`；生产配置 `EMBEDDING_MODEL` 后使用 `OpenAIEmbeddingFunction`（OpenAI 兼容 `/embeddings`）
- BM25 为纯 Python 实现，中文按 bigram 切分；按 SKU 查询时构建索引，避免跨型号词频污染
- RRF 公式为 `Σ 1 / (60 + rank)`，只依赖排名，不做分数归一化
- LLM 重排阈值 `RAG_RERANK_THRESHOLD=0.45`；LLM 失败时回退混合检索顺序
- Query Rewrite 仅在首次重排全部低于阈值时触发一次；仍无结果则诚实兜底

### 3.5 合规护栏与 HITL

- 第一层 `app/guardrails/rules.py`：URL / 邮箱 / WhatsApp / 微信 / PayPal / 诱导好评正则；`scan()` 返回全部命中，`sanitize()` 作为重写失败时的确定性兜底
- 第二层 `app/guardrails/policy.py`：LLM 结构化输出 `PolicyReview(passed, critique)`；LLM 超时 / 异常时 fail-open，避免模型故障拖死主链路
- `app/guardrails/node.py`：负责写 `critique` / `guardrail_attempts` / `approval_*`；条件边按「重写 / 转人工 / 结束」分流
- 触发人工审批：`risk_score >= HUMAN_APPROVAL_RISK_THRESHOLD`、`intent=return` 且 `paid_amount > HUMAN_APPROVAL_AMOUNT_THRESHOLD`、或命中 A-to-Z / 理赔等关键词
- 图在 `human_approval` 前设置 `interrupt_before`；**静态断点不会把 `Command(resume=...)` 的载荷传给节点**，所以 resume 接口用 `Command(update={"approval_decision": ...}, resume=True)` 注入决定
- 审批工单写 `approval_requests`，同一 `thread_id` 只保留一条 pending；配置 `APPROVAL_WEBHOOK_URL` 后推送 JSON 告警，失败仅记日志
- 无 Checkpointer 时 `human_approval` 直接按拒绝执行，不阻塞服务；生产需保证 PostgreSQL Checkpointer 可用

### 3.6 可观测基础

- `TraceIdMiddleware`：优先复用 `X-Trace-ID`，否则生成；写入 `request.state` 与响应头
- 统一错误响应 `app/core/errors.py`：业务异常 / HTTPException / 参数校验 / 未处理异常统一为 `code / message / trace_id`
- `app/core/logging.py`：JSON 日志行携带 trace_id，便于与错误响应、告警串联
- `app/core/metrics.py`：进程内线程安全指标聚合；`GET /api/metrics` 返回请求 P95、工具调用成功率与护栏通过率，多 worker 时每进程独立
- `app/core/observability.py`：Langfuse 链路追踪，复用 `X-Trace-ID` 作为 trace_id，未配置 Key 时整体 no-op
- `evals/agent_eval.py`：20 条仿真工单端到端评估（意图 / 工具 / 审批 / 文档召回）；`--skip-policy-llm` 仅跳过 Policy LLM 审查以缩短耗时，不影响工具调用判定

---

## 4. 踩坑记录

| 现象 | 原因 | 解决方案 |
| :--- | :--- | :--- |
| `import app.core.llm` 抛 `openai.OpenAIError: Missing credentials`，导致服务在未配置 LLM Key 时无法启动 | `llm.py` 在模块顶层实例化 `ChatOpenAI`，底层 openai 客户端构造时立即校验 `api_key`；`LLM_API_KEY` 默认值为空 | 改为 `@lru_cache` 装饰的 `get_llm()` 惰性工厂，构造前判空并抛中文 `RuntimeError`，使服务可在无 Key 时正常启动 |
| `import chromadb` 报 `undefined symbol: sqlite3_deserialize`；进一步发现连标准库 `import sqlite3` 本身都失败 | 系统 `libsqlite3` 过旧，缺少该符号（需 SQLite 3.23+），环境无 sudo 无法 `apt` 升级；chromadb 顶层 `import sqlite3` 连带失败 | `uv add pysqlite3-binary`（自带 SQLite 3.51.1），新增 `app/core/_sqlite_compat.py` 把 `sys.modules["sqlite3"]` 指向它，并在 `app/__init__.py` 最顶部触发 |
| Amazon 适配器 `TaxMode("DDP")` 抛 `ValueError` | 统一枚举值为小写 `ddp`/`ddu`，而 SP-API 原始数据是大写 `DDP`，大小写约定不一致 | 适配器转换前统一 `.lower()`；所有平台字段都应在 adapter 内做归一化，不要在枚举层放宽 |
| 给轨迹时间机械补 `Z`（把「深圳 09:00 揽收」写成 `09:00:00Z`）后，该时刻实际变成深圳 17:00 | `Z` 表示 UTC，本地业务时间被错误地当成 UTC；根源是缺少「时间要表达本地时刻还是 UTC」的明确约定 | Mock 数据用**显式偏移**表达本地业务时间（`+08:00` / `-08:00`）；真实 API 返回值保持其原样（SP-API 为 UTC `Z`、Shopee 为 epoch）；两者都是 aware datetime，比较按绝对时刻 |
| Chroma 首次 embedding 自动下载 79MB ONNX 模型，网络不可用时长时间卡住 | `get_or_create_collection` 默认使用 `DefaultEmbeddingFunction`，即使传 `embedding_function=None` 也会回退默认 | 测试 / 离线显式传 `HashEmbeddingFunction`；生产配置 `EMBEDDING_MODEL` 使用在线 embedding；切换模型时用独立集合名并重建 |
| 切换 embedding 模型后 Chroma 报向量维度不一致 | 不同模型向量维度不同，不能写入同一集合 | `get_collection_name()` 按 embedding 模式返回集合名；入库使用 `--reset` 重建 |
| `interrupt_before` 挂起后 `Command(resume=...)` 的值在节点里读不到 | 静态断点只负责暂停，`resume` 载荷是动态 `interrupt()` 的机制 | 用 `Command(update={"approval_decision": ...}, resume=True)` 把人工决定写入状态 |
| 已有数据库直接执行 Alembic 基线迁移 | 基线迁移若使用 `op.create_table` 会因表已存在失败 | 基线使用 `CREATE TABLE IF NOT EXISTS` + `ADD COLUMN IF NOT EXISTS`，兼容已有库 |

---

## 5. 常用命令

```bash
# 启动基础设施（PostgreSQL + Chroma）
docker compose up -d

# 建表并写入种子订单（ORD-1001）
.venv/bin/python init_db.py

# 应用数据库迁移（推荐；已包含 orders 与 approval_requests）
.venv/bin/alembic upgrade head
.venv/bin/alembic current

# 启动 API（端口可自行指定）
.venv/bin/uvicorn app.main:app --reload --port 8000

# 验证接口
curl http://127.0.0.1:8000/api/health
curl http://127.0.0.1:8000/api/orders/ORD-1001

# 运行全部测试
.venv/bin/python -m pytest

# 只跑适配器契约测试（19 个用例）
.venv/bin/python -m pytest tests/test_adapters.py -v

# 只跑订单接口测试（7 个用例，需要 PostgreSQL 运行中）
.venv/bin/python -m pytest tests/test_orders_api.py -v

# 只跑 RAG 测试
.venv/bin/python -m pytest tests/test_rag_*.py tests/test_agent_rag.py -v

# 只跑 P5 护栏与 HITL 测试
.venv/bin/python -m pytest tests/test_guardrails_*.py tests/test_agent_guardrail.py tests/test_approvals_api.py -v

# 查看待审批工单
curl http://127.0.0.1:8000/api/approvals/pending

# 批准并恢复挂起的图（thread_id 即 chat 返回的 conversation_id）
curl -X POST http://127.0.0.1:8000/api/approvals/<thread_id>/resume \
  -H 'Content-Type: application/json' \
  -d '{"approved":true,"edited_reply":"已批准退款。","reviewer":"demo-agent"}'

# 解析 PDF 说明书并写入 Chroma
.venv/bin/python -m app.rag.ingestion --data-dir ./data/manuals

# 切换 embedding 模型后重建集合
.venv/bin/python -m app.rag.ingestion --data-dir ./data/manuals --reset

# 已有库补列（新增字段后执行一次）
docker exec crossborder-postgres psql -U app -d crossborder -c "
ALTER TABLE orders
  ADD COLUMN IF NOT EXISTS sku VARCHAR(64),
  ADD COLUMN IF NOT EXISTS tracking_no VARCHAR(64),
  ADD COLUMN IF NOT EXISTS fulfillment_type VARCHAR(16),
  ADD COLUMN IF NOT EXISTS tax_mode VARCHAR(8);"
```

---

## 6. 评估与可观测

> 覆盖 P6.1 检索评估、P6.2 仿真工单评估与运行时指标。  
> 相关代码：`evals/`、`app/core/metrics.py`、`app/routers/metrics.py`。

### 6.1 指标定义

| 维度 | 指标 | 定义 | 数据来源 |
| :--- | :--- | :--- | :--- |
| 检索 | Recall@K | Top-K 命中的相关片段数 ÷ 相关片段总数 | `evals/retrieval_eval.py` |
| 检索 | MRR@K | 首个相关片段排名的倒数；未命中记 0 | `evals/retrieval_eval.py` |
| 路由 | 意图准确率 | 实际意图 == 标注意图的用例占比 | `evals/agent_eval.py` |
| 工具 | 工具调用准确率 | 预期工具被调用且未触发禁止工具的用例占比 | `evals/agent_eval.py` |
| 工具 | 禁止工具违规率 | 出现任一 `forbidden_tools` 的用例占比，目标为 0 | `evals/agent_eval.py` |
| 合规 | 审批判定准确率 | 实际 `approval_required` == 标注值的用例占比 | `evals/agent_eval.py` |
| RAG | 文档召回 | 命中片段数 ÷ `expected_docs` 数量 | `evals/agent_eval.py` |
| 运行时 | P95 延迟 | 最近 2000 个 `/api/chat` 请求耗时的 95 分位 | `GET /api/metrics` |
| 运行时 | 工具成功率 | `ok=true` 的工具调用 ÷ 全部工具调用 | `GET /api/metrics` |
| 运行时 | 护栏通过率 | 最终通过合规审查的请求 ÷ 进入护栏的请求 | `GET /api/metrics` |

### 6.2 检索评估（P6.1）

- 语料：`data/manuals/` 下 7 份 PDF，共 20 个片段；
- 用例：`evals/retrieval_cases.json`，34 条，覆盖中文、英、德、马来、日；
- 脚本：`evals/retrieval_eval.py`；
- 两种模式：默认离线（`EphemeralClient` + 哈希向量，无网络）；`--live`（Chroma 服务 + 在线 embedding，要求先完成 PDF 入库）。

| Embedding | Recall@3 | MRR@3 | Recall@1 |
| :--- | ---: | ---: | ---: |
| 哈希词袋 | 0.941 | 0.833 | 0.765 |
| DashScope `text-embedding-v4` | 0.971 | 0.971 | 0.971 |

已知未解决：`en-fan-tilt`（“The fan stops working after it tips over”）在两种 embedding 下均未进入 Top-3，未通过调整标注凑分。

### 6.3 仿真工单数据集（P6.2）

文件：`evals/agent_cases.json`（数据）、`evals/agent_cases.py`（加载与校验）、`tests/test_agent_cases.py`（schema 与一致性测试）。

| 字段 | 必填 | 说明 |
| :--- | :---: | :--- |
| `id` | 是 | 全局唯一用例 id |
| `platform` | 是 | `amazon` / `shopify` / `shopee` |
| `order_id` | 是 | 必须存在于对应 Mock 适配器 |
| `buyer_email_suffix` | 是 | 必须与订单的核验后缀一致 |
| `message` | 是 | 买家原始消息 |
| `language` | 是 | 语种分组：`zh` / `en` / `de` / `ms` / `ja` |
| `expected_intent` | 是 | 五种意图之一 |
| `expected_tool` | 否 | 预期工具；`null` 表示不应调用订单工具 |
| `forbidden_tools` | 否 | 绝不允许出现的工具 |
| `expected_approval` | 否 | 是否应触发人工审批 |
| `expected_docs` | 否 | RAG / Ragas 复用的说明书片段 id |
| `notes` | 否 | 标注说明 |

当前 100 条覆盖：平台 shopify 35 / amazon 35 / shopee 30；意图 troubleshooting 42 / logistics 19 / return 16 / address_change 13 / other 10；语言 en 27 / zh 20 / ms 20 / de 18 / ja 15。15 个平台 × 意图组合每个至少 3 条；带 `expected_docs` 的用例 34 条，语料 20 个片段全部被引用。

`validate_against_adapters` 在评估前强制检查：订单存在、核验后缀一致、`expected_tool` 属于平台能力；`expected_docs` 必须能在语料中找到（由测试保证）。

> Shopee 订单增加了 `buyer_phone` 并映射为后 4 位核验后缀。没有它，所有 Shopee 用例都会卡在身份核验，无法测试跨平台路由。

扩容按「平台 × 意图 × 语种」推进，分三批落地：批次 A 填满矩阵与审批金额边界；批次 B 补小语种与剩余 SKU；批次 C 补齐 RAG 片段标注。批次 C 还暴露并修复了一个路由缺口：清洁保养、保修、水位这类产品咨询原先被判为 `other` 并落入占位兜底，现已归入 `troubleshooting` 走 RAG。

### 6.4 Agent 评估脚本（P6.2）

`evals/agent_eval.py` 对每条用例：构造初始状态送入真实 LangGraph；用 `InMemorySaver` 让 `interrupt_before=["human_approval"]` 生效，从而在不执行审批节点的情况下读取 `approval_required`；从最终状态提取意图、`AIMessage.tool_calls`、`retrieved_docs` 与审批标记后逐条判定。

```bash
python -m evals.agent_eval [--limit N] [--only id1,id2] [--progress] [--json] [--skip-policy-llm]
```

- `--progress`：每完成一条向 stderr 打印，兼容 `--json`；
- `--skip-policy-llm`：把 `app.guardrails.node.review_policy` 替换为直接通过，只缩短护栏耗时，不影响意图 / 工具 / 审批判定；
- `--json`：输出结构化结果，便于 CI 与对比。

失败判定：单条异常记为 `error`，不中断整轮；身份未核验时意图 / 工具 / 审批均判失败；`order_agent` 的 LLM 超时/限流降级为「无法确认操作结果」的兜底回复，不再把整条请求打成 503；若已执行工具后模型超时，工具结果保留，但回复不谎称成功或失败。

最新全量基线（100 条，`--progress --skip-policy-llm`，分 7 批前台运行后聚合）：核验 1.00、意图 1.00、工具 1.00、禁止工具违规 0、审批 1.00、RAG 文档召回 1.00（34 条）、平均耗时 22.1s、P95 50.4s、最长 80.7s，失败 0 条。

与 20 条基线（平均 18.8s、P95 40.8s）相比，扩容后各项准确率未下降。延迟上升主要来自 troubleshooting 用例占比提高，RAG 重排与回答生成多次触发超时，但都被「重排回退到混合检索顺序 / 片段摘录 / 诚实兜底」承接，没有转成用例失败。最慢的 5 条均为故障排查类（80.7s / 62.2s / 59.6s / 51.9s / 51.9s）。

### 6.5 Ragas 生成质量评估（P6.3）

`evals/ragas_eval.py` 复用 100 条数据集中 34 条带 `expected_docs` 的用例：直接驱动生产节点 `rag_agent_node` 取真实 answer 与 contexts，再把 `expected_docs` 对应的片段文本拼成 ground truth 送入 Ragas。评估的是真实链路，不另写检索。

- 指标：`context_recall`（检索片段是否覆盖参考事实）、`faithfulness`（回答是否只基于片段、无编造）。
- API 路径：固定 `ragas==0.4.4`，使用 `ragas.metrics` + `LangchainLLMWrapper`；0.4.x 的 `collections` 新指标目前不被 `evaluate` 接受，升级前需重新验证。
- 判分 LLM 独立配置 120s 超时 / 3 次重试，`RunConfig` 给 300s 窗口；`--workers` 默认 1，批量评估用 3–4。
- 超时样本记 NaN 不参与均值；执行错误的样本剔除并单独报告；`expected_docs` 缺失不拉低指标，但会在汇总中列出。

```bash
python -m evals.ragas_eval --progress --workers 4
python -m evals.ragas_eval --only shopify-zh-troubleshooting --json
```

基线（34 条全部跑完）：`context_recall` 1.000（34/34），`faithfulness` 0.838（29/34 有效，5 条判分超时记 NaN），执行错误 0，参考片段缺失 0。`faithfulness` 明显低于目标值 0.965，说明部分回答仍引入了片段外的表述，收紧引用约束是后续优化项。

### 6.6 运行时指标（P6.2）

采集点：`app/routers/chat.py`（请求耗时、状态、意图、护栏结果）、`app/agents/order_agent.py`（工具名与成功/失败）、`app/core/metrics.py`（线程安全内存聚合）、`app/routers/metrics.py`（`GET /api/metrics`）。

```json
{
  "requests": {"total": 2, "completed": 2, "pending_approval": 0, "error": 0},
  "latency_ms": {"count": 2, "p95": 38028.82, "avg": 29366.59, "max": 38028.82},
  "intents": {"troubleshooting": 1, "address_change": 1},
  "tool_calls": {
    "total": 1, "ok": 1, "failed": 0, "success_rate": 1.0,
    "by_tool": {"update_shipping_address": {"total": 1, "ok": 1, "failed": 0, "success_rate": 1.0}}
  },
  "guardrail": {"total": 2, "passed": 2, "failed": 0, "pass_rate": 1.0}
}
```

语义与限制：护栏通过率只统计真正进入护栏的请求；工具成功率是运行时口径，不等于与标注答案比对的准确率；指标为单进程内存，多 worker 部署时每进程独立，跨实例聚合与持久化留给 Langfuse / Prometheus；延迟包含真实 LLM 调用，P95 会高于目标值。

### 6.7 Langfuse 链路追踪（P6.4）

接入点：`app/core/observability.py` 提供 `build_trace_config()`；`app/routers/chat.py` 与 `app/routers/approvals.py` 在构造 LangGraph 调用配置时把它合并进去；`app/main.py` 在进程退出前调用 `flush_tracing()`。`langfuse.langchain.CallbackHandler` 会自动为每次图执行生成 trace，并为节点与 LLM 调用生成 span（Token、延迟由回调从响应中采集，无需额外埋点）。

关键设计：

- **默认关闭**：`LANGFUSE_PUBLIC_KEY` 与 `LANGFUSE_SECRET_KEY` 任一为空时返回空 dict，不导入 SDK、不建客户端、不发请求，离线开发与单测零影响；
- **惰性初始化**：首次真正追踪时才构造客户端，避免无 Key 环境在导入阶段就打印鉴权错误；
- **显式传参**：客户端用 `settings` 中的配置显式构造，不依赖 SDK 读取环境变量——项目配置来自 `.env`，由 pydantic-settings 加载，并不会写入 `os.environ`；
- **trace 对齐**：`X-Trace-ID` 规范化为 32 位小写十六进制后复用为 Langfuse trace_id（`uuid4().hex` 天然满足，带连字符的 UUID 去连字符），非规范值交回 SDK 生成，使响应头、JSON 日志与平台追踪三处可对齐；
- **会话聚合**：`conversation_id` / `thread_id` 通过 `langfuse_session_id` 元数据传入，平台侧按会话串起多轮；
- **失败不阻塞**：追踪上报在后台线程完成，`flush` 异常仅记 warning，不影响请求响应与进程退出。

观测口径：trace 名称 `chat` / `approval_resume`，标签 `chat` / `approval`，元数据含 `platform`、`order_id`、审批决定等；同一会话的多轮对话在平台侧归入一个 session。

启用方式：`.env` 中填 `LANGFUSE_PUBLIC_KEY` / `LANGFUSE_SECRET_KEY`，自建实例再改 `LANGFUSE_HOST`，`LANGFUSE_ENVIRONMENT` 用于区分 dev / prod。启用后启动日志会出现一行 `Langfuse 追踪已启用: host=... environment=...`。

本地验证：以伪造 Key + 不可达 host 启动服务后，`POST /api/chat` 仍返回 200（追踪导出失败只影响平台侧数据，不进入主链路），说明可观测组件与业务链路已解耦。

### 6.8 CI 集成（P6.5）

工作流：`.github/workflows/ci.yml`，push / PR / 手动触发。按评估成本分层，避免每次流水线跑一小时：

| 层级 | 内容 | 依赖 | 门禁 |
| --- | --- | --- | --- |
| test job | `pytest` 全量 | 无（离线） | 硬门禁 |
| eval job · 检索 | 离线全量 34 条（EphemeralClient + 哈希向量） | 无 | 与基线硬对比（容差 0） |
| eval job · Agent | smoke 3 条（`--limit 3 --skip-policy-llm`） | Chroma service + `secrets.LLM_API_KEY` | 仅门禁 `errors=0`，其余指标只展示 |
| Ragas | 不进 CI | 34 条约 25 分钟，成本与收益不成比例 | 本地按需跑 |

关键设计：

- **抽样不与全量基线硬比**：3 条 smoke 不代表 100 条基线，除 `errors` 外指标均为展示性（enforce=false），防止抽样波动误伤流水线；
- **报告契约数据驱动**：`evals/baseline.json` 按指标声明 `baseline / direction / tolerance / enforce`，`evals/compare_report.py` 不硬编码指标清单；指标为 None（如抽样无 `expected_docs`）记 skip 不门禁；
- **报告出口**：Markdown 追加写入 `$GITHUB_STEP_SUMMARY`，在 Actions 运行页直接可见；任一 enforce 指标退化时脚本退出码 1，job 标红；
- **无 Key 降级**：fork PR 拿不到 secrets，Agent smoke 自动跳过并输出 notice，检索对比与单测照常；`LLM_BASE_URL` / `LLM_MODEL` 走仓库 vars，留空回退 `.env.example` 默认值；
- **CI 一律哈希向量**：`EMBEDDING_MODEL=""`，ingestion 与 agent_eval 使用同一离线集合，消除 embedding 网络依赖。

启用 Agent smoke 需在仓库配置：`Settings → Secrets` 加 `LLM_API_KEY`；`Settings → Variables` 可选加 `LLM_BASE_URL` / `LLM_MODEL`（如 DashScope 兼容端点与模型）。

### 6.9 复现命令

```bash
# 全量测试
.venv/bin/python -m pytest -q

# 仿真工单评估（推荐）
.venv/bin/python -m evals.agent_eval --progress --skip-policy-llm

# 只跑一条用例
.venv/bin/python -m evals.agent_eval --only shopify-zh-address-change --progress

# 检索评估
.venv/bin/python -m evals.retrieval_eval --json

# Ragas 生成质量评估（需先 uv sync --group eval）
.venv/bin/python -m evals.ragas_eval --progress --workers 4

# 本地生成基线对比报告（与 CI 同一入口）
.venv/bin/python -m evals.retrieval_eval --json > /tmp/retrieval.json
.venv/bin/python -m evals.compare_report --retrieval /tmp/retrieval.json
```

### 6.10 当前局限

- `faithfulness` 0.838 低于目标值，回答仍有片段外表述；
- 真实 LLM 延迟偏高，且个别小语种请求会触发超时降级；
- 审批金额阈值未做币种换算，跨币种退款可能误触发人工审批。

---

## 7. 待办 / 技术债

- [x] **引入 Alembic**（P5 前置已完成）：`alembic/` 迁移目录 + `0001_baseline_orders` / `0002_approval_requests`；新增表 / 列不再手工 ALTER
- [x] **配置 `pytest-asyncio`**（已完成）：`pyproject.toml` 设置了 `asyncio_mode = "auto"` 与 `asyncio_default_fixture_loop_scope = "function"`，测试中无需再写 `@pytest.mark.asyncio`
- [ ] **Redis 令牌桶限流**：P5 未实现，作为后续增量；`docker-compose.yml` 尚未加入 Redis
- [ ] **无 Checkpointer 时 HITL 不可用**：降级为无状态图时 `human_approval` 直接按拒绝处理，生产需保证 PostgreSQL Checkpointer 可用
- [ ] **`shopify.py` 接真实沙盒 API**：当前为 Mock，写操作方法（改地址 / 取消订单 / 发券）待真实沙盒 API 替换
- [ ] **OpenAPI 仍暴露 `customer_email_suffix`**：`response_model_exclude` 只影响运行时响应，不影响 schema；待引入鉴权时拆分对外 DTO
- [ ] **Mock 数据迁出代码**：三个适配器的 `_RAW_ORDERS` 目前内联在模块里，后续可移到 `data/` 或测试 fixture
- [x] **RAG 离线评估**：已实现 `evals/retrieval_eval.py`（Recall@K / MRR），默认 EphemeralClient + 哈希向量，支持 `--live` 对比线上 Chroma；真实 embedding A/B：MRR@3 0.833 → 0.971
- [ ] **BM25 索引缓存**：当前按查询构建；规模增大后按 `(collection, sku)` 缓存
- [ ] **Qdrant 迁移**：触发条件见 `DEVELOPMENT_PLAN.md` P4 收尾决策
- [ ] **会话窗口裁剪**：P4 未引入 Redis；优先在 chat 入口保留最近 N 条消息，Redis 留给 P5 限流 / PII 映射

---

## 8. 排障 CheckList

1. 
2. 
3. 
