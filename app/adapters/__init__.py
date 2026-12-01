"""平台适配器包：屏蔽 Amazon / Shopify / Shopee 的异构 API 差异。

导入各平台模块以触发 register_adapter()，使 ``import app.adapters`` 即可完成注册。
"""

from app.adapters import amazon_mock, shopee_mock, shopify  # noqa: F401
