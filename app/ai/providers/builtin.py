"""内置接口实现。

| provider               | 说明                                                           |
|------------------------|----------------------------------------------------------------|
| openai                 | OpenAI 及所有 OpenAI 兼容接口（/chat/completions）              |
| qwen / dashscope       | 通义千问（OpenAI 兼容模式，已内置默认地址）                     |
| doubao / ark           | 豆包 · 火山方舟（OpenAI 兼容，model 填推理接入点 ID）           |
| zhipu / glm            | 智谱（OpenAI 兼容）                                             |
| moonshot / kimi        | Kimi（OpenAI 兼容）                                             |
| deepseek               | DeepSeek（OpenAI 兼容；目前不支持图片，需 vision=false）         |
| siliconflow            | 硅基流动（OpenAI 兼容）                                         |
| ollama / vllm / local  | 本地部署的模型（OpenAI 兼容，无需密钥）                         |
| azure                  | Azure OpenAI                                                    |
| anthropic / claude     | Anthropic Claude（Messages API）                                |
| gemini / google        | Google Gemini（generateContent）                                |
| http / custom          | 自定义网关：按约定格式转发给你自己的服务（见 docs）             |
"""
from __future__ import annotations

from .base import ChatResult, ModelConfig, Part, Provider, ProviderError, dig, register


def _texts(parts: list[Part]) -> str:
    return "\n\n".join(p["text"] for p in parts if p["type"] == "text")


def _images(parts: list[Part]) -> list[Part]:
    return [p for p in parts if p["type"] == "image"]


# ---------------------------------------------------------------- OpenAI 兼容
@register("openai", "openai-compatible")
class OpenAICompatible(Provider):
    default_base_url = "https://api.openai.com/v1"

    def url(self) -> str:
        return f"{self.base_url}/chat/completions"

    def auth_headers(self) -> dict:
        return {"Authorization": f"Bearer {self.cfg.api_key}"} if self.cfg.api_key else {}

    def build_body(self, parts: list[Part], json_mode: bool) -> dict:
        content: list[dict] = []
        for p in parts:
            if p["type"] == "text":
                content.append({"type": "text", "text": p["text"]})
            else:
                content.append({"type": "image_url", "image_url": {"url": f"data:{p['mime']};base64,{p['data']}"}})
        # 只有文本时用字符串，兼容不支持数组 content 的接口
        msg_content: list | str = content if any(c["type"] == "image_url" for c in content) else _texts(parts)
        body = {"model": self.cfg.model, "messages": [{"role": "user", "content": msg_content}],
                "max_tokens": self.cfg.max_tokens, "temperature": self.cfg.temperature}
        if json_mode and self.cfg.json_mode:
            body["response_format"] = {"type": "json_object"}
        return body

    def chat(self, parts: list[Part], json_mode: bool = False) -> ChatResult:
        out = self.post_json(self.url(), self.build_body(parts, json_mode), self.auth_headers())
        try:
            text = out["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as e:
            raise ProviderError(f"返回格式无法识别：{str(out)[:200]}", "bad_response") from e
        if isinstance(text, list):
            text = "".join(x.get("text", "") for x in text if isinstance(x, dict))
        usage = out.get("usage") or {}
        return ChatResult(text or "", int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0), out)


def _compat(names: tuple, base: str, needs_key: bool = True):
    cls = type(f"Compat_{names[0]}", (OpenAICompatible,), {"default_base_url": base, "requires_key": needs_key})
    register(*names)(cls)
    return cls


_compat(("qwen", "dashscope"), "https://dashscope.aliyuncs.com/compatible-mode/v1")
_compat(("doubao", "ark", "volcengine"), "https://ark.cn-beijing.volces.com/api/v3")
_compat(("zhipu", "glm", "bigmodel"), "https://open.bigmodel.cn/api/paas/v4")
_compat(("moonshot", "kimi"), "https://api.moonshot.cn/v1")
_compat(("deepseek",), "https://api.deepseek.com/v1")
_compat(("siliconflow",), "https://api.siliconflow.cn/v1")
_compat(("ollama",), "http://localhost:11434/v1", needs_key=False)
_compat(("vllm", "local", "lmstudio"), "http://localhost:8000/v1", needs_key=False)


@register("azure", "azure-openai")
class AzureOpenAI(OpenAICompatible):
    """base_url 填 https://<资源名>.openai.azure.com，model 填部署名。"""

    def url(self) -> str:
        return f"{self.base_url}/openai/deployments/{self.cfg.model}/chat/completions?api-version={self.cfg.api_version or '2024-10-21'}"

    def auth_headers(self) -> dict:
        return {"api-key": self.cfg.api_key}

    def build_body(self, parts: list[Part], json_mode: bool) -> dict:
        body = super().build_body(parts, json_mode)
        body.pop("model", None)
        return body


# ---------------------------------------------------------------- Anthropic
@register("anthropic", "claude")
class Anthropic(Provider):
    default_base_url = "https://api.anthropic.com"

    def chat(self, parts: list[Part], json_mode: bool = False) -> ChatResult:
        content = []
        for p in parts:
            if p["type"] == "image":
                content.append({"type": "image", "source": {"type": "base64", "media_type": p["mime"], "data": p["data"]}})
            else:
                content.append({"type": "text", "text": p["text"]})
        out = self.post_json(f"{self.base_url}/v1/messages",
                             {"model": self.cfg.model, "max_tokens": self.cfg.max_tokens, "temperature": self.cfg.temperature,
                              "messages": [{"role": "user", "content": content}]},
                             {"x-api-key": self.cfg.api_key, "anthropic-version": self.cfg.api_version or "2023-06-01"})
        text = "".join(c.get("text", "") for c in out.get("content", []) if c.get("type") == "text")
        if not text and not out.get("content"):
            raise ProviderError(f"返回格式无法识别：{str(out)[:200]}", "bad_response")
        usage = out.get("usage") or {}
        return ChatResult(text, int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0), out)


# ---------------------------------------------------------------- Google Gemini
@register("gemini", "google")
class Gemini(Provider):
    default_base_url = "https://generativelanguage.googleapis.com"

    def chat(self, parts: list[Part], json_mode: bool = False) -> ChatResult:
        gparts = []
        for p in parts:
            if p["type"] == "image":
                gparts.append({"inline_data": {"mime_type": p["mime"], "data": p["data"]}})
            else:
                gparts.append({"text": p["text"]})
        gen = {"temperature": self.cfg.temperature, "maxOutputTokens": self.cfg.max_tokens}
        if json_mode and self.cfg.json_mode:
            gen["responseMimeType"] = "application/json"
        out = self.post_json(f"{self.base_url}/v1beta/models/{self.cfg.model}:generateContent",
                             {"contents": [{"role": "user", "parts": gparts}], "generationConfig": gen},
                             {"x-goog-api-key": self.cfg.api_key})
        try:
            text = "".join(x.get("text", "") for x in out["candidates"][0]["content"]["parts"])
        except (KeyError, IndexError, TypeError) as e:
            raise ProviderError(f"返回格式无法识别：{str(out)[:200]}", "bad_response") from e
        usage = out.get("usageMetadata") or {}
        return ChatResult(text, int(usage.get("promptTokenCount") or 0), int(usage.get("candidatesTokenCount") or 0), out)


# ---------------------------------------------------------------- 自定义网关
@register("http", "custom")
class HTTPGateway(Provider):
    """把请求按固定格式 POST 到你自己的服务（公司内网网关、私有化模型等）：

    请求：{"model": "...", "prompt": "...", "images": ["<base64 jpeg>", ...], "max_tokens": 4096, "temperature": 0, "json": true}
    响应：{"text": "..."}（也可以用 response_path 指定其他字段，如 "data.output.text"），
          可选 {"usage": {"input_tokens": 0, "output_tokens": 0}}
    """

    requires_key = False

    def chat(self, parts: list[Part], json_mode: bool = False) -> ChatResult:
        headers = {"Authorization": f"Bearer {self.cfg.api_key}"} if self.cfg.api_key else {}
        out = self.post_json(self.base_url, {"model": self.cfg.model, "prompt": _texts(parts),
                                             "images": [p["data"] for p in _images(parts)],
                                             "max_tokens": self.cfg.max_tokens, "temperature": self.cfg.temperature,
                                             "json": json_mode}, headers)
        try:
            text = dig(out, self.cfg.response_path or "text")
        except (KeyError, IndexError, ValueError, TypeError) as e:
            raise ProviderError(f"响应中找不到文本字段 {self.cfg.response_path or 'text'}：{str(out)[:200]}", "bad_response") from e
        usage = (out.get("usage") or {}) if isinstance(out, dict) else {}
        return ChatResult(str(text), int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0), out)
