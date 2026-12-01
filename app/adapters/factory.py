"""平台适配器工厂。

业务层拿到平台标识（枚举或字符串）后，只需调用 get_adapter() 即可得到对应适配器，
无需关心具体实现类，也无需写 if platform == ... 分支。
新增平台时只需调用 register_adapter() 注册，业务代码零改动。
"""

from app.adapters.base import AdapterError, BasePlatformAdapter
from app.schemas.unified import Platform


class UnsupportedPlatformError(AdapterError):
    """平台标识非法，或该平台的适配器尚未注册。"""


# 注册表：平台标识 -> 适配器类
_REGISTRY: dict[Platform, type[BasePlatformAdapter]] = {}


def register_adapter(
    platform: Platform,
    adapter_cls: type[BasePlatformAdapter],
) -> None:
    """注册平台适配器。

    在注册阶段校验契约，把错误提前到启动期，而不是等请求进来才失败：
      - adapter_cls 必须是 BasePlatformAdapter 的子类；
      - adapter_cls 声明的 platform 必须与注册键一致。

    Raises:
        TypeError: adapter_cls 不是适配器基类的子类。
        ValueError: 类上声明的 platform 与注册键不一致。
    """
    if not (isinstance(adapter_cls, type) and issubclass(adapter_cls, BasePlatformAdapter)):
        raise TypeError(f"{adapter_cls!r} 必须继承 BasePlatformAdapter")

    declared = getattr(adapter_cls, "platform", None)
    if declared != platform:
        raise ValueError(
            f"适配器 {adapter_cls.__name__} 声明的 platform={declared!r} "
            f"与注册键 {platform!r} 不一致"
        )

    _REGISTRY[platform] = adapter_cls


def get_adapter(platform: Platform | str) -> BasePlatformAdapter:
    """按平台标识获取适配器实例。

    Args:
        platform: Platform 枚举，或其字符串值（如 "amazon"）。

    Raises:
        UnsupportedPlatformError: 平台标识非法，或该平台尚未注册适配器。
    """
    try:
        key = Platform(platform)
    except ValueError as exc:
        raise UnsupportedPlatformError(f"未知平台标识: {platform!r}") from exc

    adapter_cls = _REGISTRY.get(key)
    if adapter_cls is None:
        raise UnsupportedPlatformError(f"平台 {key.value} 尚未注册适配器")

    return adapter_cls()


def registered_platforms() -> set[Platform]:
    """返回已注册的平台集合（供健康检查或调试使用）。"""
    return set(_REGISTRY)
