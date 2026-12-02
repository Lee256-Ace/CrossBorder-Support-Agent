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
