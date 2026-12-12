from pydantic_settings import BaseSettings
from pydantic import ConfigDict

class Settings(BaseSettings):
    # 1. 数据库连接：已替换为 PostgreSQL (asyncpg 驱动)
    DATABASE_URL: str = "postgresql+asyncpg://app:app123@localhost:5432/crossborder"
    # LangGraph Checkpointer 使用 psycopg，留空则由 DATABASE_URL 去掉 +asyncpg 推导
    CHECKPOINT_DB_URL: str = ""
    
    # 2. Chroma 向量数据库
    CHROMA_HOST: str = "localhost"
    CHROMA_PORT: int = 8001
    
    # 3. 大语言模型接口配置
    LLM_API_KEY: str = ""
    LLM_BASE_URL: str = "https://api.openai.com/v1"
    LLM_MODEL: str = "gpt-4o-mini"
    # 单次请求超时（秒）：避免模型无响应时把整张图拖住
    LLM_TIMEOUT_SECONDS: float = 15.0
    # SDK 层重试次数：1 表示首次失败后再试一次
    LLM_MAX_RETRIES: int = 1

    # 检索 Embedding（OpenAI 兼容接口）
    # 留空则回退到确定性的哈希词袋向量，保证离线开发与测试不依赖网络。
    # 生产/演示可设为 text-embedding-v4 等在线模型。
    EMBEDDING_MODEL: str = ""
    # 留空则复用 LLM_BASE_URL / LLM_API_KEY
    EMBEDDING_BASE_URL: str = ""
    EMBEDDING_API_KEY: str = ""
    # 部分服务商限制单次 embedding 输入条数，默认 10 条一批
    EMBEDDING_BATCH_SIZE: int = 10
    # 单次 embedding 请求超时（秒）
    EMBEDDING_TIMEOUT_SECONDS: float = 20.0

    # RAG 重排：混合检索先召回该数量候选，再由 LLM 逐条打分
    RAG_RERANK_CANDIDATES: int = 8
    # 重排相关性阈值：低于该分数的片段不会进入最终上下文
    RAG_RERANK_THRESHOLD: float = 0.45

    # 合规护栏：草稿连续未通过的次数上限，超过则转人工审批
    GUARDRAIL_MAX_ATTEMPTS: int = 2

    # Human-in-the-loop：风险分与退款金额阈值
    HUMAN_APPROVAL_RISK_THRESHOLD: float = 0.7
    HUMAN_APPROVAL_AMOUNT_THRESHOLD: float = 100.0
    # 待审批工单告警：留空则不推送，仅落库供工作台拉取
    APPROVAL_WEBHOOK_URL: str = ""
    # Webhook 推送超时（秒）
    APPROVAL_WEBHOOK_TIMEOUT_SECONDS: float = 5.0

    
    # Langfuse 可观测：Public / Secret Key 同时配置才启用
    # 任一为空则追踪整体降级为 no-op，不导入 langfuse、不发任何网络请求
    LANGFUSE_PUBLIC_KEY: str = ""
    LANGFUSE_SECRET_KEY: str = ""
    # 自建实例改为自己的地址；默认指向 Langfuse Cloud
    LANGFUSE_HOST: str = "https://cloud.langfuse.com"
    # 环境标签，便于在同名项目下区分 dev / staging / prod
    LANGFUSE_ENVIRONMENT: str = ""

    # 4. 安全密钥 (用于管理员登录)
    SECRET_KEY: str = "dev-secret-key-change-in-production"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 480
    
    # 5. MVP 初始管理员账号
    ADMIN_USERNAME: str = "admin"
    ADMIN_PASSWORD: str = "admin123"
    
    # 使用 Pydantic v2 推荐的写法读取 .env 文件
    model_config = ConfigDict(env_file=".env")

# 全局单例
settings = Settings()