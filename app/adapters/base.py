"""平台适配器抽象基类。

所有平台适配器（Amazon / Shopify / Shopee / TikTok）都必须实现本类定义的契约，
把各平台私有的数据结构转换成 app.schemas.unified 中的统一模型，
使上层业务服务与 Agent 只需面向统一模型编程。
"""

from abc import ABC, abstractmethod
from enum import StrEnum

from app.schemas.unified import Platform, UnifiedOrder


class Capability(StrEnum):
    """适配器对外提供的操作能力。

    取值与后续 P3 阶段注册的 Function Tool 名称保持一致，
    这样动态工具绑定时无需再做名称映射。
    """

    TRACK_SHIPMENT = "track_cross_border_shipment"
    UPDATE_SHIPPING_ADDRESS = "update_shipping_address"
    CANCEL_ORDER = "cancel_order"
    EVALUATE_RETURN_RETENTION = "evaluate_return_retention"
    ISSUE_DISCOUNT_CODE = "issue_discount_code"
    GENERATE_VAT_INVOICE = "generate_vat_invoice"


class AdapterError(Exception):
    """适配器层统一异常基类。

    上层（服务层 / Agent 节点）只需捕获 AdapterError，
    不必关心底层是 HTTP 失败、字段缺失还是平台限流。
    """


class BasePlatformAdapter(ABC):
    """平台适配器抽象基类。

    子类必须声明 ``platform`` 类属性，并实现三个抽象方法：

        adapter = ShopifyAdapter()
        order = await adapter.fetch_order("SHP-9021")
    """

    # 子类必须覆盖，例如 Platform.AMAZON
    platform: Platform

    @abstractmethod
    async def fetch_order(self, order_id: str) -> UnifiedOrder | None:
        """拉取订单并转换为统一模型。

        Returns:
            统一订单；订单不存在时返回 None（由上层决定是否返回 404）。
        Raises:
            AdapterError: 平台请求失败或返回数据无法解析。
        """

    @abstractmethod
    async def send_message(self, order_id: str, content: str) -> str:
        """向买家发送消息（站内信 / 邮件 / 平台 IM）。

        Returns:
            平台侧返回的消息 ID，便于日志追踪与去重。
        Raises:
            AdapterError: 发送失败。注意各平台对内容有合规限制。
        """

    @abstractmethod
    def list_capabilities(self) -> set[Capability]:
        """返回当前平台允许执行的操作集合。

        这是「按平台隔离 AI 权限」的数据来源：
        Amazon 不包含任何写操作能力，从底层杜绝越权。
        """

    def supports(self, capability: Capability) -> bool:
        """判断当前平台是否支持某项能力。

        供工具层在进行动态工具绑定前做权限校验，避免把无权操作暴露给 LLM。
        """
        return capability in self.list_capabilities()
