"""模型包：导入所有 ORM 模型，确保 ``Base.metadata`` 能扫描到全部表。"""

from app.models.approval import ApprovalRequest
from app.models.order import Order

__all__ = ["ApprovalRequest", "Order"]
