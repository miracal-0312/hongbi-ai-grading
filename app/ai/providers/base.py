"""模型接入层的基础定义。

业务代码只和三样东西打交道：
- ModelConfig：一个模型的配置（用哪个接口、地址、密钥、模型名、是否能看图……）
- Provider.chat(parts, json_mode) -> ChatResult：发一条多模态消息，拿回文本
- ProviderError：统一的错误类型（带 kind 和 retryable，网关据此决定重试还是切换模型）

新增一种接口：继承 Provider，实现 chat()，用 @register("名字") 注册即可。见 docs/接入新模型.md。
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

# ---------------------------------------------------------------- 消息
# 一条用户消息由若干片段组成：{"type": "text", "text": ...} 或 {"type": "image", "data": base64, "mime": "image/jpeg"}
Part = dict


def text_part(text: str) -> Part:
    return {"type": "text", "text": text}


def image_part(b64: str, mime: str = "image/jpeg") -> Part:
    return {"type": "image", "data": b64, "mime": mime}


@dataclass
class ModelConfig:
    name: str                              # 配置里的名字，如 "qwen"、"claude-strong"
    provider: str                          # 接口类型，如 "openai"、"anthropic"、"gemini"、"http"
    model: str = ""                        # 接口上的模型名（Azure 为部署名）
    api_key: str = ""
    base_url: str = ""
    vision: bool = True                    # 是否支持图片输入；不支持时网关会改为发送 OCR 文本
    json_mode: bool = False                # 接口支持时强制 JSON 输出（OpenAI response_format / Gemini responseMimeType）
    timeout: int = 120
    max_tokens: int = 4096
    temperature: float = 0.0
    api_version: str = ""                  # Azure OpenAI 等需要
    headers: dict = field(default_factory=dict)       # 额外请求头
    extra_body: dict = field(default_factory=dict)    # 额外请求参数（合并进请求体）
    response_path: str = ""                # http 网关：响应 JSON 中文本字段的路径，如 "data.text"
    price_in: float = 0.0                  # 每百万输入 token 价格（用于成本估算，可不填）
    price_out: float = 0.0                 # 每百万输出 token 价格

    def public(self) -> dict:
        """给前端展示的信息（不含密钥）。"""
        key = self.api_key
        masked = (key[:4] + "…" + key[-4:]) if len(key) > 12 else ("已设置" if key else "未设置")
        return {"name": self.name, "provider": self.provider, "model": self.model, "base_url": self.base_url,
                "vision": self.vision, "json_mode": self.json_mode, "api_key": masked, "timeout": self.timeout}


@dataclass
class ChatResult:
    text: str
    input_tokens: int = 0
    output_tokens: int = 0
    raw: Any = None


class ProviderError(RuntimeError):
    """kind：auth（密钥/权限）、rate（限流/额度）、server（服务端 5xx）、network（连接/超时）、
    bad_request（参数错误，如模型名不存在）、bad_response（返回格式无法识别）。"""

    def __init__(self, message: str, kind: str = "server", status: int = 0):
        super().__init__(message)
        self.kind = kind
        self.status = status

    @property
    def retryable(self) -> bool:
        return self.kind in {"rate", "server", "network"}


# ---------------------------------------------------------------- 接口基类与注册表
class Provider:
    """所有接口的基类。子类只需实现 chat()。"""

    default_base_url: str = ""
    requires_key: bool = True

    def __init__(self, cfg: ModelConfig):
        self.cfg = cfg

    @property
    def base_url(self) -> str:
        return (self.cfg.base_url or self.default_base_url).rstrip("/")

    def check(self) -> list[str]:
        """配置检查，返回问题列表。"""
        probs = []
        if self.requires_key and not self.cfg.api_key:
            probs.append("未设置 api_key")
        if not self.base_url:
            probs.append("未设置 base_url")
        if not self.cfg.model and self.cfg.provider != "http":
            probs.append("未设置 model")
        return probs

    def chat(self, parts: list[Part], json_mode: bool = False) -> ChatResult:  # pragma: no cover - 抽象方法
        raise NotImplementedError

    # 子类可用的 HTTP 工具
    def post_json(self, url: str, body: dict, headers: dict | None = None) -> dict:
        body = {**body, **(self.cfg.extra_body or {})}
        h = {"Content-Type": "application/json", **(headers or {}), **(self.cfg.headers or {})}
        return http_post_json(url, body, h, self.cfg.timeout)


PROVIDERS: dict[str, type[Provider]] = {}


def register(*names: str) -> Callable[[type[Provider]], type[Provider]]:
    def deco(cls: type[Provider]) -> type[Provider]:
        for n in names:
            PROVIDERS[n.lower()] = cls
        return cls
    return deco


def create(cfg: ModelConfig) -> Provider:
    cls = PROVIDERS.get(cfg.provider.lower())
    if cls is None:
        raise ProviderError(f"不支持的接口类型 provider={cfg.provider!r}，可选：{', '.join(sorted(PROVIDERS))}", "bad_request")
    return cls(cfg)


# ---------------------------------------------------------------- HTTP
def http_post_json(url: str, body: dict, headers: dict, timeout: int) -> dict:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    hdrs = dict(headers)
    if not any(k.lower() == "user-agent" for k in hdrs):
        hdrs["User-Agent"] = "hongbi-yuejuan/0.4"
    req = urllib.request.Request(url, data=data, method="POST", headers=hdrs)
    t0 = time.monotonic()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:400]
        if e.code in (401, 403):
            raise ProviderError(f"接口拒绝访问（{e.code}），请检查 api_key：{detail}", "auth", e.code) from e
        if e.code == 429:
            raise ProviderError(f"接口限流或额度不足（429）：{detail}", "rate", e.code) from e
        if e.code >= 500:
            raise ProviderError(f"接口服务端错误（{e.code}）：{detail}", "server", e.code) from e
        raise ProviderError(f"接口请求错误（{e.code}）：{detail}", "bad_request", e.code) from e
    except urllib.error.URLError as e:
        raise ProviderError(f"无法连接接口：{e.reason}", "network") from e
    except (TimeoutError, OSError) as e:
        raise ProviderError(f"接口超时或网络错误（{time.monotonic() - t0:.0f}s）：{e}", "network") from e
    except json.JSONDecodeError as e:
        raise ProviderError("接口返回的不是 JSON", "bad_response") from e


def dig(obj: Any, path: str) -> Any:
    """按 "a.b.0.c" 路径取值。"""
    cur = obj
    for key in [p for p in path.split(".") if p]:
        if isinstance(cur, list):
            cur = cur[int(key)]
        elif isinstance(cur, dict):
            cur = cur[key]
        else:
            raise KeyError(path)
    return cur
