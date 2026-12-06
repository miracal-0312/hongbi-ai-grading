"""模型接口。导入本包即注册所有内置接口；自定义接口放在 app/ai/providers/ 下任意 .py 文件中会被自动加载。"""
import importlib
import pkgutil

from .base import PROVIDERS, ChatResult, ModelConfig, Provider, ProviderError, create, image_part, register, text_part
from . import builtin  # noqa: F401  注册内置接口

for _m in pkgutil.iter_modules(__path__):
    if _m.name not in {"base", "builtin"} and not _m.name.startswith("_"):
        importlib.import_module(f"{__name__}.{_m.name}")

__all__ = ["PROVIDERS", "ChatResult", "ModelConfig", "Provider", "ProviderError", "create", "image_part", "register", "text_part"]
