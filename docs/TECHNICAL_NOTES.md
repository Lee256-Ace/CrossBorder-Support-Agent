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
- `app/core/metrics.py`：进程内线程安全指标聚合；`GET /api/metrics` 返回请求 P95、工具调用成功率与护栏通过率，多实例聚合留给 Langfuse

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

## 6. 待办 / 技术债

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

## 7. 排障 CheckList

1. 
2. 
3. 
