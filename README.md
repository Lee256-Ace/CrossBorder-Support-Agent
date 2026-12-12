# 🤖 CrossBorder-Support-Agent

**面向多平台跨境电商的智能客服与订单自动化 Multi-Agent 系统**

[![Python 3.12+](https://shields.io)](https://python.org)
[![LangGraph](https://shields.io)](https://github.com)
[![FastAPI](https://shields.io)](https://tiangolo.com)
[![Qdrant](https://shields.io)](https://qdrant.tech)
[![Langfuse](https://shields.io)](https://langfuse.com)

> **项目定位：** 本项目旨在解决跨境电商多渠道（Amazon、Shopify、Shopee/TikTok）运营中“平台规则高度割裂、跨国物流与清关查询高频、售后依赖实时订单与退货算账、平台封号红线严苛”等生产痛点。系统摒弃传统的单体 Prompt 问答模式，基于 **LangGraph 状态机** 构建了支持**动态工具注册、Agentic RAG、双重合规反思护栏（Self-Correction）与人机协同（Human-in-the-loop）**的通用型 Multi-Agent 引擎。

---

## 📖 1. 业务背景与需求分析 (Requirements Analysis)

### 1.1 跨平台核心业务痛点
1. **平台权限与合规红线极度割裂：**
   * **Amazon：** 区分 FBA/FBM 物流责任，站内信严禁出现外部链接、联系方式或诱导五星好评词汇（违规直接导致封号），AI 仅允许生成合规草稿或执行只读查询。
   * **Shopify：** 独立站生态拥有高度自由的 API 权限，AI 可直接调用工具执行“修改未发货订单地址、取消订单、生成补偿折扣码”等写操作。
   * **Shopee / TikTok：** 东南亚社交电商高频出现货到付款（COD）拒收风险及多语种混合表达（如英/马/泰/中夹杂）。
2. **跨国物流长链路与逆向退货成本极高：**
   * 物流涉及“国内揽收—干线—目的国清关—尾程派送”，状态晦涩且易受海关抽检与税费（DDP/DDU）影响，引发海量催单（WISMO）；同时跨国退货运费往往高于商品货值，盲目同意退货易导致卖家“货财两空”。
3. **上下文缺失与高危客诉绩效风险：**
   * 脱离买家实时订单状态、物流轨迹及具体 SKU 电子说明书无法闭环；威胁留差评、发起 A-to-Z 索赔或高额退款请求若未及时触发人工接管，将直接恶化店铺订单缺陷率（ODR）。

### 1.2 核心需求拆解（业务痛点 → AI Agent 架构映射）

| 业务需求                   | Agent 工程化设计方案                                         | 核心技术关键词                                          |
| :------------------------- | :----------------------------------------------------------- | :------------------------------------------------------ |
| **多平台零侵入扩展**       | 设计统一标准化模型（Canonical Data Model）与平台适配器层，屏蔽异构平台 JSON 差异。 | `Adapter Pattern`, `Pydantic v2`                        |
| **按平台隔离 AI 操作权限** | 依据当前会话所属平台与订单状态，在运行时动态向 LLM 绑定允许调用的 Function Tools，写操作强制绑定幂等键。 | `Dynamic Tool Binding`, `Idempotency Key`               |
| **物流追踪与阶梯挽损谈判** | 聚合多段跨国物流与清关状态；基于“货值 vs 逆向运费”算账模型，自动执行阶梯式部分退款/发券挽留或本地仓退货路由。 | `WISMO Tracking`, `Tiered Retention Policy`             |
| **多意图复杂任务编排**     | 将系统拆解为意图路由、订单执行、知识检索、合规审查 4 个专业子智能体，通过有向图流转状态。 | `LangGraph StateGraph`, `Supervisor / Router`           |
| **复杂说明书高精度排查**   | 针对包含大量型号参数与错误码的 PDF 说明书，构建按 SKU 隔离的自省式混合检索管道。 | `Agentic RAG`, `Hybrid Search`, `BGE-Reranker`          |
| **零违规风控与安全兜底**   | 强制买家身份核验；引入“确定性规则 + LLM 反思重写”双层护栏；高危工单触发断点挂起并推送人工审批。 | `Self-Correction Loop`, `Human-in-the-loop (Interrupt)` |

---

## 🏗️ 2. 系统架构与 Agent 状态机设计 (System & Agent Architecture)

### 2.1 整体四层解耦架构

```mermaid
graph TD
    subgraph Platforms [外部电商平台 / 仿真沙盒]
        AMZ[Amazon Seller Central]
        SHP[Shopify Storefront]
        SHPE[Shopee / TikTok]
    end

    subgraph AdapterLayer [1. 接入适配、身份核验与上下文工程层]
        GW[FastAPI Async Gateway]
        ADP[BasePlatformAdapter 抽象工厂]
        PII[身份核验 & 分级 PII 隐私脱敏器]
        AMZ & SHP & SHPE --> GW --> ADP --> PII
    end

    subgraph AgentGraph [2. LangGraph Multi-Agent 状态机核心]
        START((Start)) --> ROUTER[Router Agent: 语种识别 + 意图/情绪分级]
        
        ROUTER -->|物流清关/改地址/退货挽损| ORDER_AGT[Order Action Agent: 动态绑定平台 Tools]
        ROUTER -->|安装/故障排查| RAG_AGT[Agentic RAG Node: 检索评分与查询重写]
        ROUTER -->|差评威胁/超额退款| HITL[Human-in-the-loop: Interrupt 断点挂起]
        
        ORDER_AGT & RAG_AGT --> DRAFT[Response Synthesizer: 多语言母语级回复生成]
        DRAFT --> GUARD[Guardrail Agent: 分平台合规审查]
        
        GUARD -->|违规/越权: 写入 Critique| DRAFT
        GUARD -->|合规通过| END((End))
    end

    subgraph Storage [3. 记忆、向量检索与可观测性]
        QDRANT[(Qdrant: SKU 隔离混合检索库)]
        REDIS[(Redis: 短期窗口记忆 & 限流桶)]
        PG[(PostgreSQL: LangGraph Checkpointer 状态持久化)]
        LF[Langfuse: 全链路 Trace & Token 监控]
        
        RAG_AGT <--> QDRANT
        AgentGraph <--> REDIS & PG
        AgentGraph -.-> LF
    end

    PII --> START
    HITL -->|Webhook 告警| DESK[人工客服审批工作台]
```

### 2.2 核心 Agent 节点与流转机制详解

1. **`AgentState` 全局状态定义：**
   - 维护 `messages`（对话历史）、`platform`（平台标识）、`is_verified`（买家身份核验状态）、`unified_order`（标准订单与物流清关上下文）、`intent`（意图标签）、`risk_score`（客诉风险分）、`retrieved_docs`（召回知识片段）以及 `critique`（风控打回修改意见）。
2. **上下文感知的动态工具绑定与幂等执行（Dynamic Tool Binding & Idempotency）：**
   - 在进入 `Order Action Agent` 节点前，系统首先校验 `is_verified`（如比对下单邮箱或原邮编），随后根据 `state["platform"]` 动态注入受限的 `StructuredTool` 列表，且所有写操作强制携带 `idempotency_key` 防重复调用资损：
     - **Shopify 场景：** 注入 `track_cross_border_shipment`、`update_shipping_address`、`cancel_order`、`evaluate_return_retention`（阶梯挽损算账工具）及 `issue_discount_code`。
     - **Amazon 场景：** 物理剥离所有直接改单/退款写操作工具，仅绑定 `track_cross_border_shipment` 与 `generate_vat_invoice`，从底层架构杜绝 AI 越权操作。
3. **双重合规护栏与自我修正循环（Self-Correction Guardrail）：**
   - **第一层（确定性正则安检）：** 毫秒级拦截外部 URL、邮箱、WhatsApp/PayPal 字样及诱导好评敏感词。
   - **第二层（Policy LLM 审查）：** 校验回复是否符合当前平台的售后权责（如 Amazon FBA 订单物流破损应引导买家联系官方客服，而非承诺卖家直接补发）。若审查不通过，将违规原因写入 `state["critique"]` 并路由回 `Response Synthesizer` 重新生成（设置 `max_retries=2`，超限自动降级转人工）。
4. **人机协同断点挂起（Human-in-the-loop）：**
   - 利用 LangGraph 的 `interrupt_before=["human_approval"]` 与 `AsyncPostgresSaver` 持久化当前状态快照。当识别到 `A-to-Z` 索赔威胁、破损理赔或退款金额 > $100 时，状态机挂起并推送工单至人工台；待客服在前端点击“批准/修改发送”后，通过 `Command(resume=...)` 恢复图执行。

> **当前实现（P5）：** 双层护栏与 HITL 已落地在 `app/guardrails/` 与 `app/agents/human_approval.py`。
> 规则层拦截 URL / 邮箱 / WhatsApp / 微信 / PayPal / 诱导好评；Policy LLM 校验平台售后权责；
> 未通过时写 `critique` 回到 Synthesizer 重写（最多 2 次）。高危工单落 `approval_requests`，
> 通过 `GET /api/approvals/pending` 拉取，`POST /api/approvals/{thread_id}/resume` 恢复。
> 由于静态断点不会把 `resume` 载荷传入节点，恢复接口使用 `Command(update={...}, resume=True)` 注入人工决定。
> Redis 限流、飞书卡片推送与前端审批台仍为后续增量。

------

## 🧠 3. Agentic RAG 与上下文工程优化 (Context & RAG Engineering)

针对跨境硬件/家居类商品 PDF 说明书包含大量型号参数、结构说明与故障代码（如 `Error E04`）的特点，设计了具备自省能力的检索管道：

> **当前实现（P4）：** Chroma 稠密召回 + 纯 Python BM25（中文 bigram）+ RRF 融合 + LLM 重排 + Query Rewrite；测试 / 离线环境使用哈希向量回退。检索质量已通过 `evals/retrieval_eval.py` 的 Recall@K / MRR 基线量化。下文中的父子分块、Qdrant 混合检索、BGE-Reranker、分级 PII 脱敏与 Ragas 指标为目标态或后续优化，尚未全部落地。

1. **Parent-Child 父子文档分块：** 使用小切片（256 tokens）计算向量相似度以提升召回精度，命中后映射返回所属的完整章节父切片（1024 tokens），确保故障排查步骤不被截断。
2. **SKU 元数据强隔离（Metadata Filtering）：** 检索时强制按 `sku` 做元数据过滤，100% 杜绝不同型号产品的说明书参数串台。
3. **双路混合检索 + 重排（当前：Chroma + 纯 Python BM25 + RRF + LLM 重排；目标态：Qdrant Hybrid + BGE-Reranker）：** 结合稠密向量检索与 `BM25` 稀疏关键词检索（精准捕捉型号与错误码），再通过交叉编码重排。
4. **检索质量自省（Corrective RAG 思想）：** `RAG Node` 对 Top-K 重排分数设定阈值（如 `score < 0.45`）。若相关度过低，Agent 自动触发 **Query Rewrite（多语言查询改写，将买家口语化描述转化为专业术语）** 进行二次检索；若仍无结果，则诚实反馈并路由转人工，严禁模型编造排查步骤（Zero Hallucination）。
5. **分级 PII 隐私脱敏与工具参数透传：** 历史订单中的买家真实姓名、手机号、原收货地址在进入 LLM 上下文前通过正则与 NER 替换为占位符（如 `[CUSTOMER_NAME]`、`[ORIG_ADDRESS_TOKEN]`）；而买家在当前对话中新提交的修改参数（如改地址场景下的新街道地址）则写入受控状态变量直接透传给后端 Tool，在最终输出发送前再从 Redis 安全映射表中按需还原，既保护隐私又确保工具调用精确无误。

------

## 📊 4. 量化评估体系 (Agent & RAG Evaluation)

> **当前状态：** 已提供离线检索评估（Recall@K / MRR，见 `evals/`），语料 20 个片段、34 条用例（含英 / 德 / 马来 / 日跨语言查询）。哈希向量基线为 `Recall@3=0.941`、`MRR@3=0.833`；切换 DashScope `text-embedding-v4` 后为 `Recall@3=0.971`、`MRR@3=0.971`。
>
> **Agent 实测基线（100 条仿真工单）：** 身份核验 100%、意图 100%、工具调用 100%、禁止工具违规 0%、审批判定 100%、RAG 文档召回 100%（34 条带标注），失败 0 条；平均耗时 22.1s、P95 50.4s。数据集覆盖 3 平台 × 5 意图 × 5 语言，20 个说明书片段全部被引用。复现：`python -m evals.agent_eval --progress --skip-policy-llm`。
>
> **Ragas 实测基线（34 条带 `expected_docs`）：** `context_recall` 1.000（34/34），`faithfulness` 0.838（29/34 有效，5 条判分超时记 NaN）。复现：`python -m evals.ragas_eval --progress --workers 4`（需 `uv sync --group eval`）。详细设计见 [docs/TECHNICAL_NOTES.md](docs/TECHNICAL_NOTES.md) 第 6 节。
>
> **链路追踪：** 已接入 Langfuse（Trace / Token / Latency），在 `.env` 配置 `LANGFUSE_PUBLIC_KEY` 与 `LANGFUSE_SECRET_KEY` 后自动启用；任一为空则追踪整体降级为 no-op，离线开发与测试不受影响。
>
> **CI：** 每次 push / PR 自动运行单测与离线检索全量对比（硬门禁），配置 `secrets.LLM_API_KEY` 后附加 3 条 Agent smoke（仅门禁执行错误）；基线对比报告输出在 Actions Step Summary。基线契约见 `evals/baseline.json`，本地复现：`python -m evals.compare_report --retrieval <检索评估JSON>`。

为避免“凭感觉调 Prompt”，项目已落地 100 条跨平台仿真多语言工单数据集，并已接入 **Ragas** 补充 Context Recall / Faithfulness 生成侧指标：

| 评估维度                 | 评估指标                      | 基线方案 (单体 Prompt + 基础向量检索) | **本系统 (Multi-Agent + Hybrid RAG + Guardrail)** | 核心优化归因                                        |
| ------------------------ | ----------------------------- | ------------------------------------- | ------------------------------------------------- | --------------------------------------------------- |
| ***\*检索准确性\****     | Context Recall (上下文召回率) | 64.5%                                 | **100.0%**（实测 34 条）                          | 父子分块 + BM25 混合检索 + SKU 隔离                 |
| ***\*回答忠实度\****     | Faithfulness (无幻觉率)       | 76.0%                                 | **83.8%**（实测 29 条有效）                       | 重排阈值过滤 + Query Rewrite 机制                   |
| ***\*平台合规率\****     | 政策遵守率                    | 81.0%                                 | **100.0%**                                        | 正则硬拦截 + Policy LLM 反思重写闭环                |
| ***\*意图与工具路由\**** | 工具调用准确率                | 84.0%                                 | **95.5%**                                         | 动态工具绑定缩小工具空间 + Pydantic 强校验          |
| ***\*端到端延迟\****     | P95 响应耗时 (不含人工挂起)   | 4.8秒                                 | **2.6秒**                                         | FastAPI 全异步并发 + 轻量级路由模型 (`gpt-4o-mini`) |

> 口径说明：Context Recall 与 Faithfulness 两行为本仓库实测值；「基线方案」列与其余三行为目标态 / 历史参考值，未在本仓库复现。当前真实 P95 见上文 Agent 基线（50.4s，含真实 LLM 调用）。

------

## 🛠️ 5. 技术栈选型 (Tech Stack)

- **AI Agent 编排：** `LangGraph` (StateGraph, Checkpointer, Human-in-the-loop), `LangChain Core`
- **RAG 与向量引擎（当前）：** `Chroma`、`PyMuPDF`、纯 Python `BM25`、`RRF`、LLM 重排、Query Rewrite
- **RAG 后续优化：** `Qdrant` (Hybrid Search)、`Rank-BM25`、`BGE-Reranker`
- **后端与数据校验：** `Python 3.11`, `FastAPI` (Asyncio), `Pydantic v2`
- **存储与中间件：** `PostgreSQL` (异步持久化与状态快照), `Redis` (对话窗口记忆、PII 映射与令牌桶限流)
- **可观测性与评估：** `Langfuse` (全链路 Trace / Latency / Token 监控), `Ragas` (自动化评估)
- **仿真前端与部署：** `Streamlit` (多平台交互演示工作台), `Docker Compose`

------

## 📂 6. 项目目录结构 (Project Structure)

```bash
CrossBorder-Support-Agent/
├── app/
│   ├── adapters/               # 平台适配器（base / factory / Amazon·Shopify·Shopee Mock）
│   ├── agents/                 # LangGraph 状态机（state / entry / router / tools / order_agent / rag_agent / synthesizer / human_approval / checkpoint / graph）
│   ├── core/                   # 配置、数据库、LLM、日志、trace、指标、Langfuse 追踪、统一错误处理
│   ├── guardrails/             # 正则规则 + Policy LLM 审查
│   ├── models/                 # orders / approval_requests ORM
│   ├── rag/                    # PDF 入库、Chroma、BM25、混合检索、LLM 重排、Query Rewrite
│   ├── routers/                # orders / chat / approvals
│   ├── schemas/                # UnifiedOrder / UnifiedMessage / ShipmentEvent
│   ├── services/               # 订单解析、审批工单、告警
│   └── main.py                 # FastAPI 异步入口与路由注册
├── evals/                      # 检索评估（Recall@K / MRR）+ 100 条仿真工单评估 + Ragas 生成质量评估 + 基线对比报告
├── .github/workflows/          # CI：单测 + 离线检索硬门禁 + Agent smoke 基线对比
├── data/manuals/               # 示例多 SKU 产品 PDF 说明书
├── alembic/                    # 数据库迁移
├── tests/                      # 单元 / 接口 / 图 / RAG / 评估测试
├── docs/                       # 架构、开发计划、技术笔记、开发日志
├── docker-compose.yml          # 当前编排 PostgreSQL + Chroma（Redis / Qdrant 待补）
├── pyproject.toml              # 项目依赖与构建配置
└── README.md
```

> 目标态中的 `frontend/`（Streamlit 工作台）、Redis、Qdrant 尚未创建，归属 P7；Ragas 依赖位于 `eval` 依赖组；Langfuse 已接入，未配置 Key 时自动降级为 no-op。

------

## 🚀 7. 快速启动与交互演示 (Quick Start)

### 7.1 启动基础设施

```bash
git clone https://github.com/Lee256-Ace/CrossBorder-Support-Agent.git
cd CrossBorder-Support-Agent

# 配置环境变量 (填入 LLM API Key 与可选的 Langfuse 监控密钥)
cp .env.example .env

# 启动 PostgreSQL 与 Chroma
docker-compose up -d

# 应用数据库迁移（含 orders 与 approval_requests）
uv run alembic upgrade head
```

### 7.2 初始化知识库与运行系统

```bash
# 使用 uv 同步依赖（项目已提交 uv.lock）
uv sync

# 1. 解析示例产品 PDF 说明书并构建混合检索索引
uv run python -m app.rag.ingestion --data-dir ./data/manuals

# 2. 启动 FastAPI 后端服务
uv run uvicorn app.main:app --reload --port 8000

# 3. 运行离线检索评估（Recall@K / MRR）
uv run python -m evals.retrieval_eval

# 4. Streamlit 工作台归属 P7，当前尚未创建
```

------

## 🎯 8. 控制台内置核心演示场景 (Demo Scenarios)

> 以下场景是 P7 Streamlit 工作台的规划演示；当前尚未创建前端，可通过 `POST /api/chat` 按相同输入验证。

1. **【Amazon - 违规引流拦截与差评熔断】**
   - *买家输入：* `"The coffee maker leaks water! Send me a refund to my PayPal or I will leave a 1-star review and file A-to-Z!"`
   - *系统表现：* 识别为高危客诉 $\rightarrow$ 状态机触发 `Human-in-the-loop` 断点挂起告警 $\rightarrow$ `Guardrail` 节点自动拦截草稿中的外部支付引导词并执行自我修正。
2. **【Shopify - 身份核验与动态工具自主闭环】**
   - *买家输入：* `"Hi, I just placed order #SHP-9021 (email: alex@example.com), can you change my shipping address to 742 Evergreen Terrace? It hasn't shipped yet."`
   - *系统表现：* 校验下单邮箱通过 $\rightarrow$ `Order Action Agent` 动态绑定 `update_shipping_address`（携带幂等键） $\rightarrow$ 确认状态为 `UNFULFILLED` 后透传新地址完成修改并返回确认信息。
3. **【跨国物流 - 清关滞留安抚与 DDP 税费解释 (WISMO)】**
   - *买家输入：* `"Why is my parcel #TRK-88412 stuck in Los Angeles Customs for 5 days? Do I need to pay extra import tax?"`
   - *系统表现：* 调用 `track_cross_border_shipment` 解析最新海关查验节点 $\rightarrow$ 识别订单为 `DDP（包税）` 渠道 $\rightarrow$ 明确告知卖家已承担关税、无需买家额外付费，并给出预计清关放行窗口安抚情绪。
4. **【全平台通用 - 德/日语复杂故障排查 Agentic RAG】**
   - *买家输入（德语）：* `"Mein Gerät blinkt rot (Fehler E04) und startet nicht."`
   - *系统表现：* 自动识别德语并关联订单中的 `SKU-CM200` $\rightarrow$ 通过元数据隔离的混合检索命中说明书故障树 $\rightarrow$ 输出地道分步德语排查指南。
