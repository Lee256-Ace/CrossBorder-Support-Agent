# 项目开发日志

> 记录规则：
>
> 1. 每天新增一条 `## Day X - YYYY-MM-DD`，**不覆盖历史记录**。
> 2. 编号连续递增，跨周不重置。
> 3. 遇到的问题必须写清「现象 → 原因 → 解决」，便于复盘。
> 4. 日志与代码提交保持同一天，避免事后补记。

***

## Day X - YYYY-MM-DD

### 1. 今日开发目标

- <br />

### 2. 今日完成内容

- \[ ]
- \[ ]
- \[ ]

### 3. 涉及的代码模块

- 文件：
- 修改内容：

### 4. 遇到的问题

**问题描述：**

**原因分析：**

**解决方案：**

### 5. 今日学习总结

- 新学到的技术：
- 理解的技术原理：
- 仍然不理解的地方：

### 6. 当前项目进度

- 已完成：
- 进行中：
- 未开始：

### 7. 明日开发计划

- \[ ]
- \[ ]

### 8. 今日 Git 提交记录

- Commit：
- 备注：

***

## Day 1 - 2026-11-27

### 1. 开发目标

- 市场、行业分析，计划使用多个LLM模型（DeepSeek、KIMI、ChatGPT）完成需求分析编写项目大纲
- 配置初始环境：安装docker、uv、git、
- 创建GitHub仓库，命名为CorssBorder-Support-Agent 
- 配置Docker-compose文件，启动PostgreSQL、Chroma、Redis服务
- <br />

### 2. 完成内容

- \[ ]
- \[ ]
- \[ ]

### 3. 涉及的代码模块

- 文件：
- 修改内容：

### 4. 遇到的问题

**问题描述：Windows开发需要下载dockerdesktop 同时需要在本机安装Linux镜像环境，配置起来相对麻烦，害怕对本机已安装的软件起冲突。使用虚拟机VMware安装ubuntu24.4.3进行项目编程。**

**原因分析：**

**解决方案：**

### 5. 今日学习总结

- 新学到的技术：
- 理解的技术原理：
- 仍然不理解的地方：

### 6. 当前项目进度

- 已完成：
- 进行中：
- 未开始：

### 7. 明日开发计划

- \[ ]
- \[ ]

### 8. 今日 Git 提交记录

- Commit：
- 备注：

***

## Day 2 - 2026-11-28

### 1. 开发目标

- 对现有项目做完整现状审查，确认真实架构与 README 规划之间的差距
- 执行阶段 0 基线加固：修复 LLM 客户端导入即崩溃、补齐 `.env.example`、修复 Chroma 无法导入的环境问题

### 2. 完成内容

- \[x] 输出项目审查报告：实际架构 / 已实现 / 未实现 / 问题清单 / 能否启动 / README 差异 / 推荐开发顺序 / 首个任务
- \[x] 改造 `app/core/llm.py`：模块级实例化 → `get_llm()` 惰性工厂（`lru_cache` 缓存 + 空 Key 友好报错）
- \[x] 新增 `.env.example`，与 `app/core/config.py` 的 10 个配置字段一一对应
- \[x] 修复 Chroma 环境：`uv add pysqlite3-binary` + 新增 `app/core/_sqlite_compat.py` 垫片，`sqlite3` 升级到 3.51.1，`chromadb` 端到端写入 / 检索验证通过
- \[x] 回归验证：无 LLM Key 时 FastAPI 仍可正常启动，`/api/health` 与 `/api/orders/{order_id}` 正常

### 3. 涉及的代码模块

- 文件：`app/core/llm.py`、`.env.example`（新增）、`app/core/_sqlite_compat.py`（新增）、`app/__init__.py`、`pyproject.toml`、`uv.lock`
- 修改内容：
  - `app/core/llm.py`：删除模块级 `llm` 单例，改为 `@lru_cache` 装饰的 `get_llm()`，实例化前校验 `LLM_API_KEY`
  - `app/core/_sqlite_compat.py`：将 `sys.modules["sqlite3"]` 指向 `pysqlite3`，兼容旧系统 `libsqlite3` 缺符号问题
  - `app/__init__.py`：最顶部 import 垫片，保证先于 `chromadb` 执行
  - `pyproject.toml` / `uv.lock`：新增依赖 `pysqlite3-binary>=0.5.4.post2`

### 4. 遇到的问题

**问题描述 1：** `import app.core.llm` 直接抛 `openai.OpenAIError: Missing credentials`，导致服务在未配置 LLM Key 时无法启动。

**原因分析：** `llm.py` 在模块顶层就执行 `ChatOpenAI(...)` 实例化，底层 openai 客户端在构造时会立即校验 `api_key`；当前 `LLM_API_KEY` 默认值为空字符串。只要有代码 import 该模块（后续接入 Agent 必然会），整个 FastAPI 启动就会失败，属于「假安全」。

**解决方案：** 改为 `@lru_cache(maxsize=1)` 装饰的 `get_llm()` 惰性工厂，仅在首次真正调用 LLM 时才构造客户端；构造前先判空并抛出带修复指引的中文 `RuntimeError`。

**问题描述 2：** `import chromadb` 失败，报错 `_sqlite3...so: undefined symbol: sqlite3_deserialize`；进一步验证发现连标准库 `import sqlite3` 本身都失败。

**原因分析：** 当前容器的系统 `libsqlite3` 版本过旧，缺少 `sqlite3_deserialize` 符号（SQLite 3.23+ 才有），而 Python 的 `_sqlite3` 扩展引用了该符号；环境无免密 sudo，无法 `apt` 升级系统库。`chromadb` 在其 `__init__.py` 顶层 `import sqlite3`，因此连带无法导入。

**解决方案：** `uv add pysqlite3-binary`（自带静态编译的新版 SQLite 3.51.1），编写 `app/core/_sqlite_compat.py` 把 `sys.modules["sqlite3"]` 替换为 `pysqlite3`，并在 `app/__init__.py` 最顶部触发——利用 Python 导入子模块前先执行父包 `__init__` 的机制，保证垫片先于 `chromadb` 运行。端到端验证：内存客户端建集合、写入、检索均正常。

### 5. 今日学习总结

- 新学到的技术：用 `pysqlite3-binary` 顶替系统旧 `sqlite3` 的兼容手法；用 `functools.lru_cache` 实现客户端单例与惰性初始化。
- 理解的技术原理：Python 包导入顺序——导入任何 `app.*` 子模块前会先执行 `app/__init__.py`，因此可在包入口做全局前置补丁；模块级实例化的副作用会把「运行时错误」放大成「导入即崩溃」。
- 仍然不理解的地方：Chroma 与 Qdrant 的最终选型权衡，留到 P3 前定稿。

### 6. 当前项目进度

- 已完成：项目审查；阶段 0 基线加固（`llm.py` 惰性加载、`.env.example`、Chroma 环境修复）
- 进行中：准备进入阶段 1 / P2——统一数据模型 schemas 层
- 未开始：平台适配器、LangGraph 状态机、RAG、Guardrails、HITL、Redis、Streamlit、评估

### 7. 明日开发计划

- \[ ] 阶段 1：`app/schemas/unified.py` 定义 `UnifiedOrder` / `UnifiedMessage` / `ShipmentEvent`（Pydantic v2）
- \[ ] 为 `orders` 路由接入 `response_model`，用统一模型替代裸 dict 返回

### 8. 今日 Git 提交记录

- Commit：当前目录尚未初始化 git 仓库，暂无提交
- 备注：本次改动文件为 `app/core/llm.py`、`.env.example`、`app/core/_sqlite_compat.py`、`app/__init__.py`、`pyproject.toml`、`uv.lock`

***

## Day 3 - 2026-12-01 ~ 2026-12-02

### 1. 开发目标

- 阶段 1：定义跨平台统一数据模型，并让订单接口使用统一响应契约
- P2：实现平台适配器基类、工厂与 Amazon / Shopify / Shopee 三个 Mock
- 扩展 `orders` 表，把适配器产出的字段落库
- 把临时验证脚本固化为 pytest 用例

### 2. 完成内容

- \[x] 新增 `app/schemas/unified.py`：`Platform` / `OrderStatus` / `FulfillmentType` / `TaxMode` / `MessageRole` 枚举，以及 `UnifiedOrder` / `UnifiedMessage` / `ShipmentEvent`
- \[x] `orders` 路由接入 `response_model=UnifiedOrder`，`amount` 更名为 `paid_amount`，并排除 `customer_email_suffix`
- \[x] 新增 `app/adapters/base.py`：抽象基类 + `Capability` 能力枚举 + `AdapterError`
- \[x] 新增 `app/adapters/factory.py`：注册表 + 注册期校验 + 未知平台异常
- \[x] 新增三个 Mock 适配器：Amazon（只读，无写操作）、Shopify（全量能力）、Shopee（COD 标记）
- \[x] `orders` 表新增 `sku` / `tracking_no` / `fulfillment_type` / `tax_mode`
- \[x] 新增 `tests/test_adapters.py`，19 个用例全部通过
- \[x] 配置 `pytest-asyncio` auto 模式与 `pythonpath`，移除显式 marker 并消除告警
- \[x] 新增 `tests/test_orders_api.py`，7 个接口用例（真实 PostgreSQL + 事务回滚）
- \[x] 将 LLM 切换为百炼 Qwen：`qwen3.8-omni-flash` + DashScope 兼容端点，端到端验证通过
- \[x] 时间字段统一改为 `timestamptz`（UTC）；Mock 轨迹时间改用显式偏移表达本地业务时刻

### 3. 涉及的代码模块

- 文件：`app/schemas/unified.py`（新增）、`app/routers/orders.py`、`app/adapters/*`（6 个新增）、`app/models/order.py`、`tests/test_adapters.py`（新增）、`.env`
- 修改内容：
  - `unified.py`：统一模型 + 枚举约束；金额 `Decimal` 计算、序列化为 number；新增 `is_cod`
  - `orders.py`：统一响应模型，排除身份核验字段
  - `adapters/base.py`：三方法契约；`capabilities` 决定平台权限
  - `adapters/factory.py`：`Platform -> 适配器类` 注册表，注册期校验声明一致性
  - `adapters/*_mock.py` / `shopify.py`：平台原始字段 → 统一模型，状态显式映射
  - `models/order.py`：4 个可空列

### 4. 遇到的问题

**问题描述 1：** Amazon 适配器转换时抛 `ValueError: 'DDP' is not a valid TaxMode`。

**原因分析：** 统一枚举定义的是小写 `ddp`/`ddu`，而 SP-API 原始数据是大写 `DDP`，平台约定与统一模型不一致。

**解决方案：** 在适配器内转换前统一 `.lower()`；确立原则——平台字段归一化只发生在适配器层，不通过放宽枚举来兼容。

**问题描述 2：** 给已有库加列后，若只改模型不执行 SQL，接口读取会报列不存在。

**原因分析：** `Base.metadata.create_all` 只创建缺失的表，不会 `ALTER` 已存在的表。

**解决方案：** 对现有开发库执行幂等 `ADD COLUMN IF NOT EXISTS`；新库仍由 `init_db.py` 自动建全。已记入技术债，长期用 Alembic 收敛。

**问题描述 3：** 清理无用常量时误删了 `class ShopifyAdapter` 声明，文件结构被破坏。

**原因分析：** 编辑时替换范围包含了类声明行，且仅凭「替换成功」的提示就继续推进。

**解决方案：** 立即读取文件确认结构并恢复，随后用 `compileall` + 全量测试复验。结论：每次编辑后必须回读或跑校验，不能只看工具返回。

**问题描述 4：** `orders.created_at` 建表时是 `timestamp without time zone`，测试写入带时区 datetime 时报 `can't subtract offset-naive and offset-aware datetimes`。

**原因分析：** SQLAlchemy `DateTime` 默认映射为无时区类型。值本身恰好是 UTC（容器时区为 UTC），但 schema 无任何约束；跨境电商跨时区场景下，前端会把无偏移字符串按本地时区解析，物流时长计算也可能出错。

**解决方案：** 模型改为 `DateTime(timezone=True)`；已有列执行 `ALTER ... TYPE timestamptz USING created_at AT TIME ZONE 'UTC'`；接口测试新增「`created_at` 必须带时区偏移」断言。（轨迹时间的处理见问题 5）

**问题描述 5：** 复盘发现上一步「给轨迹时间补 `Z`」是错误修复——原本表达「深圳上午 9 点揽收」的数据被变成 UTC 9 点，换算回深圳是 17:00。

**原因分析：** 只想着「让 Pydantic 能解析成 aware datetime」，没有先确定数据要表达「本地时刻」还是「UTC 时刻」；`Z` 与 `+08:00` 是不同时刻，不是同一种写法的两种形式。

**解决方案：** Mock 数据改用显式偏移（深圳 `+08:00`、洛杉矶 `-08:00`、吉隆坡 `+08:00`）；新增测试断言「换算回本地时区后小时数符合业务叙事」「不同写法指向同一绝对时刻时相等」「轨迹先后顺序正确」。

### 5. 今日学习总结

- 新学到的技术：Pydantic v2 `from_attributes` 直接校验 ORM；`StrEnum` 约束平台字段；`PlainSerializer` 控制 Decimal 的 JSON 输出；`ABC` + `@abstractmethod` 固化适配器契约
- 理解的技术原理：`create_all` 不修改已有表，schema 变更必须走迁移；平台差异应全部收敛在适配器层，上层只面向统一模型；工厂在注册期校验可把错误提前到启动期
- 仍然不理解的地方：Qdrant 与 Chroma 的取舍、LangGraph Checkpointer 的恢复语义，留到 P3/P4 前定稿

### 6. 当前项目进度

- 已完成：阶段 0 基线加固；阶段 1 统一模型与响应契约；P2 适配器基类 / 工厂 / 三个 Mock / 表扩展 / 契约单测 / 接口单测 / pytest 配置
- 进行中：P2 收尾（Shopify 真实沙盒待定、Alembic 待定）
- 未开始：P3 LangGraph 编排、P4 RAG、P5 护栏与 HITL、P6 评估、P7 前端

### 7. 明日开发计划

- \[ ] 进入 P3：`app/agents/state.py` 定义 `AgentState`，`graph.py` 搭建 StateGraph 骨架
- \[ ] 视情况引入 Alembic，替代手工 `ALTER TABLE`
- \[ ] 更新 README 与实现对齐（当前 README 仍是目标架构描述）

### 8. 今日 Git 提交记录

- Commit：`9ddc758 feat: 统一订单数据模型与订单接口响应契约`、`8d7c45b feat: 平台适配器层（基类 / 工厂 / 三个 Mock）`
- 备注：`orders` 表扩展、契约测试与文档同步尚未提交

***

## Day 4 - 2026-12-04

### 1. 开发目标

- P3 第一批：把 Router / Order 节点 / 动态工具 / 条件边图跑通，全部可离线验证
- 补齐适配器写操作方法（Mock），让工具层有真实可调用的能力
- 保持「Amazon 无写操作」的权限隔离不被工具层绕过

### 2. 完成内容

- \[x] `app/agents/state.py`：`AgentState` + `Intent`；`messages` 用 `add_messages` 累加，其余字段整值覆盖
- \[x] `app/agents/router.py`：语种识别（字符集规则）、意图分类（关键词 + 优先级）、风险打分（风险词累加），LLM 结构化输出失败时自动降级为规则
- \[x] `app/agents/tools.py`：按 `Capability` 生成 `StructuredTool`；写操作幂等键由工具层按「操作 + 订单 + 参数」哈希生成，LLM 无法传入或篡改
- \[x] `app/agents/order_agent.py`：未核验身份直接拦截；已核验则按平台绑定工具、执行工具调用并回灌结果，工具轮次上限 3 转人工
- \[x] `app/agents/graph.py`：`START → router → 条件边 → END`，高风险优先转人工，RAG / 人工 / 兜底暂为占位节点
- \[x] 适配器写操作 Mock：Shopify 改地址 / 取消 / 挽留评估 / 发券，Amazon 开票；终态订单拒绝修改
- \[x] 新增 5 个测试文件（state / router / tools / order / graph），全量 88 个用例通过

### 3. 涉及的代码模块

- 文件：`app/agents/{state,router,tools,order_agent,graph}.py`（新增）、`app/adapters/{amazon_mock,shopify}.py`、`tests/test_agent_*.py`（5 个新增）
- 修改内容：
  - `state.py`：LangGraph 共享状态契约；`build_initial_state` 在入口把字符串平台转枚举、把 `UnifiedOrder` 转 JSON 字典，保证 Checkpointer 可序列化
  - `router.py`：确定性规则与 LLM 双路径，规则作为降级兜底
  - `tools.py`：工具的可见性完全来自 `adapter.list_capabilities()`，不在工具层另写权限判断
  - `order_agent.py`：先校验身份再创建 LLM 客户端，未核验时连客户端都不构造
  - `graph.py`：条件边策略集中在 `route_after_router`，便于单测

### 4. 遇到的问题

**问题描述 1：** `.venv/bin/python` 指向的 `/usr/bin/python3.12` 已不存在，`pytest` 直接报「没有那个文件或目录」。

**原因分析：** 虚拟环境只登记了解释器路径的符号链接，宿主升级/清理 Python 后链接失效，但 `.venv` 目录本身看起来仍完好。

**解决方案：** 用 `uv venv --clear --python 3.12 .venv` 重建，再按 `pyproject.toml` 依赖清单 `uv pip install` 重装。`.venv` 已被 gitignore，不影响仓库。

**问题描述 2：** 图测试若直接走 Router 的 LLM 路径，会依赖网络、API Key 与模型稳定性，测试既慢又不可复现。

**原因分析：** `router_node` 默认优先调用 LLM，只有异常时才降级；测试没有隔离这一层。

**解决方案：** 图测试用 `monkeypatch` 把 `_classify_with_llm` 替换成规则分类，Order 节点用只实现 `bind_tools` / `ainvoke` 的假 LLM；这样路由断言与模型质量解耦，全量测试 5.5 秒完成。

**问题描述 3：** 若把 `messages` 当作普通字段，节点返回新消息会覆盖历史，买家原话丢失。

**原因分析：** LangGraph 的合并规则取决于字段是否有 reducer，普通字段是整值覆盖。

**解决方案：** `messages` 声明为 `Annotated[list[AnyMessage], add_messages]`，节点只返回增量消息；并新增测试断言「节点返回后历史长度为 2 且首条仍是买家原话」。

### 5. 今日学习总结

- 新学到的技术：LangGraph `StateGraph` / `add_messages` reducer / 条件边；`StructuredTool.from_function`；`with_structured_output` 让 LLM 直接产出 Pydantic 决策对象
- 理解的技术原理：权限隔离应做在「工具可见性」这一层，而不是靠提示词约束；幂等键必须在服务端确定性生成，模型只负责选择操作；状态字段必须可 JSON 序列化，否则接 Checkpointer 时会失败
- 仍然不理解的地方：`AsyncPostgresSaver` 的中断恢复语义、条件边与 interrupt 的组合行为，留到接入 Checkpointer 时验证

### 6. 当前项目进度

- 已完成：P0 / P1 / P2 核心能力；P3 的 state / router / tools / order_agent / graph 与对应测试
- 进行中：P3 剩余项（Response Synthesizer、订单加载与身份核验节点、HTTP 入口、Checkpointer、Router 超时）
- 未开始：P4 RAG、P5 护栏与 HITL、P6 评估、P7 前端

### 7. 明日开发计划

- \[ ] 增加订单加载 / 身份核验节点，使图能自行补齐 `unified_order` 与 `is_verified`
- \[ ] 接入 `POST /api/chat` 入口，从进程内调用升级为可请求链路
- \[ ] 视情况接入 `AsyncPostgresSaver`，验证挂起与恢复语义

### 8. 今日 Git 提交记录

- Commit：`75d76b2 feat(adapters): 补齐 Shopify 写操作与 Amazon 开票 Mock`、`feat(agents): P3 Router / Order 节点与动态工具绑定`（本次提交）
- 备注：本次只提交到本地，尚未 push；RAG / 人工 / 兜底仍为占位节点

---

## Day 5 - 2026-12-04（续）

### 1. 开发目标

- 闭合图入口：订单加载 → 身份核验 → Router → Order Agent
- 提供可请求的 HTTP 入口，并用真实请求验证
- 固化 LLM 超时与重试，避免模型卡住拖死整张图

### 2. 完成内容

- \[x] `AgentState` 增加 `order_id` / `buyer_email_suffix`；`build_initial_state` 支持从订单快照推导订单号
- \[x] `app/agents/entry.py`：`load_order_node` 按 platform + order_id 拉单，失败清空订单并短路 END
- \[x] `verify_identity_node`：邮箱后缀忽略大小写比对；订单无可核验后缀（如 Shopee Mock）时一律拒绝
- \[x] `app/agents/graph.py`：`START → load_order → verify_identity → router → ...`，任一步失败直接 END
- \[x] `POST /api/chat`：请求/响应模型、503 兜底；未通过核验时 `intent` 返回 null
- \[x] `ChatOpenAI` 显式 `timeout=15s` / `max_retries=1`，同步 `.env.example`
- \[x] 新增 entry / chat / llm 测试，全量 112 个用例通过

### 3. 涉及文件

- 新增：`app/agents/entry.py`、`app/routers/chat.py`、`tests/test_agent_entry.py`、`tests/test_chat_api.py`、`tests/test_llm.py`
- 修改：`app/agents/state.py`、`app/agents/graph.py`、`app/main.py`、`app/core/{config,llm}.py`、`.env.example`、`tests/test_agent_{state,graph,order}.py`

### 4. 遇到的问题

**问题描述 1：** 真实 HTTP 冒烟时，身份核验失败的响应里 `intent` 返回默认值 `"other"`。

**原因分析：** 入口状态预填了 `Intent.OTHER`，响应层直接透传；但此时 Router 并未运行。

**解决方案：** `ChatResponse` 仅在 `is_verified=True` 时返回 `intent`，否则返回 `null`，避免把默认值误当分类结果。

**待决策：** Shopee Mock 没有邮箱后缀，入口核验会一律失败；等真实 Shopee 身份字段确定后，再补对应核验方式（当前不做用户名兜底）。

### 5. 验证

- 全量测试：`112 passed`
- 真实 HTTP（uvicorn + curl）：
  - Shopify 改地址 → 200，`intent=address_change`，`is_verified=true`
  - 错误邮箱后缀 → 200，`is_verified=false`，`intent=null`

### 6. 今日 Git 提交记录

- `8c95866 feat(agents): 图入口闭环（订单加载 / 身份核验）与 LLM 超时`
- `2c21f87 feat(api): 新增 POST /api/chat 仿真对话入口`
- 备注：仅本地提交，未 push

### 7. 当前项目进度

- P3 剩余：`Response Synthesizer`、PostgreSQL Checkpointer
- P4-P7 未开始

### 8. 明日开发计划

- \[ ] `Response Synthesizer`：多语言草稿生成
- \[ ] 接入 `AsyncPostgresSaver`，验证挂起与恢复语义

---

## Day 5 - 2026-12-04（续 2）

### 1. 今日完成内容

- \[x] `Response Synthesizer`：业务分支统一出口，语种一致直接透传、不一致才改写、改写失败沿用草稿
- \[x] PostgreSQL Checkpointer：`AsyncPostgresSaver` 启动建表，数据库不可用时降级为无状态
- \[x] `/api/chat` 新增可选 `conversation_id`，同会话第二轮可复用已核验身份与历史
- \[x] 新增 9 个测试（Synthesizer 6 / 多轮会话 2 / 降级 1），全量 `121 passed`

### 2. 涉及文件

- 新增：`app/agents/synthesizer.py`、`app/agents/checkpoint.py`、`tests/test_agent_synthesizer.py`、`tests/test_chat_checkpoint.py`、`tests/test_checkpoint.py`
- 修改：`app/agents/graph.py`、`app/routers/chat.py`、`app/main.py`、`app/core/config.py`、`pyproject.toml`、`.env.example`、`tests/test_agent_graph.py`、`tests/test_chat_api.py`

### 3. 遇到的问题

**问题描述 1：** 导入 `psycopg` 时报 `no pq wrapper available`。

**原因分析：** `langgraph-checkpoint-postgres` 默认安装纯 Python 版 psycopg，而运行环境没有 libpq。

**解决方案：** 追加安装 `psycopg[binary]`，并把 `langgraph-checkpoint-postgres`、`psycopg[binary]` 写入 `pyproject.toml`。

**问题描述 2：** Checkpointer 不能直接复用 `DATABASE_URL`。

**原因分析：** SQLAlchemy 的 `postgresql+asyncpg://` 方言前缀 psycopg 不识别。

**解决方案：** 新增可选 `CHECKPOINT_DB_URL`；留空时自动去掉 `+asyncpg` 推导，`.env.example` 同步说明。

### 4. 设计取舍

- Synthesizer 先做确定性语种判断，一致时零 LLM 调用，避免每轮多付一次模型成本；改写失败不阻塞已完成业务。
- Checkpointer 初始化失败只记 warning，图降级为无状态，保证数据库抖动时单轮对话仍可用。
- 续轮请求只传增量字段，并把 `is_verified` / `unified_order` 重置后重新加载与核验，避免复用陈旧授权。

### 5. 验证

- 全量测试：`121 passed`
- 真实 HTTP（uvicorn + curl）：
  - 第一轮：Shopify 物流咨询 + 正确后缀 → `is_verified=true`，返回 `conversation_id`
  - 第二轮：同一 `conversation_id`、**不带后缀** → 仍 `is_verified=true`，历史正常延续
- `psql \dt` 确认 `checkpoints` / `checkpoint_blobs` / `checkpoint_writes` / `checkpoint_migrations` 已创建

### 6. 当前项目进度

- P3 核心完成；仅剩 SSE / WebSocket 流式输出（可选）
- 下一步：P4 Agentic RAG

### 7. 后续优化

- 对话历史未做窗口截断：长会话将持续累积消息，P4 引入 Redis / 裁剪策略
- Shopee Mock 缺可核验身份字段，入口核验仍一律失败，待真实字段确定后补

---

## Day 6 - 2026-12-05

### 1. 今日完成内容

- \[x] P4 Agentic RAG：Chroma 稠密召回 + 纯 Python BM25 + RRF 融合 + LLM 重排 + Query Rewrite
- \[x] PDF 说明书入库（PyMuPDF）、SKU 元数据隔离、诚实兜底
- \[x] 在线 embedding（OpenAI 兼容）与哈希向量离线回退
- \[x] 全量测试 `182 passed`

### 2. 涉及文件

- 新增：`app/rag/ingestion.py`、`app/rag/embeddings.py`、`app/rag/bm25.py`、`app/rag/retriever.py`、`app/rag/rerank.py`、`app/rag/query_rewrite.py`
- 修改：`app/agents/rag_agent.py`、`app/agents/graph.py`、`app/core/config.py`、`.env.example`
- 测试：`tests/test_rag_*.py`、`tests/test_agent_rag.py`

### 3. 遇到的问题

**问题描述 1：** Chroma 首次 embedding 会下载 79MB ONNX 模型，当前网络不可用。

**原因分析：** `get_or_create_collection` 默认使用 `DefaultEmbeddingFunction`，即使传 `embedding_function=None` 也会回退默认实现。

**解决方案：** 测试 / 离线显式传 `HashEmbeddingFunction`；生产配置 `EMBEDDING_MODEL` 后使用 `OpenAIEmbeddingFunction`；切换模型时使用独立集合名并重建。

**问题描述 2：** 长文档在词频归一化下被短文档抢排名。

**原因分析：** 纯余弦 / 词频对长文档存在长度稀释。

**解决方案：** 增加 BM25 稀疏路 + RRF 融合 + LLM 重排；RRF 只依赖排名，避免 BM25 与余弦分数不可比。

### 4. 设计取舍

- Chroma 继续作为 P4 向量库，Qdrant 迁移延后（触发条件见 `DEVELOPMENT_PLAN.md`）。
- BM25 用纯 Python bigram，避免新增依赖；按 SKU 查询时构建，规模增大后再缓存。
- 重排用 LLM 结构化打分替代 BGE-Reranker；失败时回退混合检索顺序。
- P4 未引入 Redis；会话裁剪改挂 P5，优先用 Checkpointer + 消息窗口。

### 5. 验证

- 全量测试：`182 passed`
- SKU 隔离：`tests/test_rag_retriever.py`、`tests/test_rag_store.py`
- E04 链路：`tests/test_rag_rerank.py`、`tests/test_agent_rag.py`、`tests/test_rag_retriever.py`（含真实 PDF + 德语 E04 检索与 SKU 隔离）

### 6. 当前项目进度

- P4 核心完成；离线评估脚本（Recall@K / MRR）顺延至 P6
- 下一步：P5 合规护栏与 HITL；前置补 Alembic、trace_id / 错误响应

### 7. 明日开发计划

- \[x] P4 收尾：真实 PDF + 德语 E04 检索测试（`tests/test_rag_retriever.py`）
- \[ ] P5 前置：Alembic 迁移目录 + 统一错误响应 / trace_id
