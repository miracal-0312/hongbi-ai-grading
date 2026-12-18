"""模型厂商目录：给平台管理员的“添加模型”表单用。

provider 对应 app/ai/providers 里注册的接口类型；base_url 留空时使用接口自带的默认地址。
models 只是填写示例，具体型号以厂商控制台为准。
"""
from __future__ import annotations

from .providers import PROVIDERS

CATALOG = [
    {"id": "qwen", "label": "通义千问（阿里云百炼）", "group": "国内", "key_env": "DASHSCOPE_API_KEY",
     "models": ["qwen-vl-max", "qwen-vl-plus", "qwen-max"], "vision_hint": "名字带 vl 的型号能看图",
     "help": "在阿里云百炼控制台创建 API Key。"},
    {"id": "doubao", "label": "豆包（火山方舟）", "group": "国内", "key_env": "ARK_API_KEY",
     "models": ["ep-xxxxxxxx（推理接入点 ID）"], "vision_hint": "选择带视觉理解能力的模型创建接入点",
     "help": "模型名填火山方舟里创建的推理接入点 ID（ep- 开头）。"},
    {"id": "zhipu", "label": "智谱 GLM", "group": "国内", "key_env": "ZHIPU_API_KEY",
     "models": ["glm-4v-plus", "glm-4-plus"], "vision_hint": "名字带 v 的型号能看图", "help": "在智谱开放平台创建 API Key。"},
    {"id": "moonshot", "label": "Kimi（月之暗面）", "group": "国内", "key_env": "MOONSHOT_API_KEY",
     "models": ["moonshot-v1-32k-vision-preview", "moonshot-v1-32k"], "vision_hint": "带 vision 的型号能看图", "help": ""},
    {"id": "deepseek", "label": "DeepSeek", "group": "国内", "key_env": "DEEPSEEK_API_KEY",
     "models": ["deepseek-chat", "deepseek-reasoner"], "vision_hint": "目前只支持文本，系统会自动改为发送 OCR 文字",
     "help": "适合做解题；批改需要看图时请搭配一个能看图的模型。", "vision_default": False},
    {"id": "siliconflow", "label": "硅基流动", "group": "国内", "key_env": "SILICONFLOW_API_KEY",
     "models": ["Qwen/Qwen2.5-VL-72B-Instruct"], "vision_hint": "按所选开源模型而定", "help": "聚合了多种开源模型。"},
    {"id": "openai", "label": "OpenAI / OpenAI 兼容接口", "group": "海外", "key_env": "OPENAI_API_KEY",
     "models": ["gpt-4o", "gpt-4o-mini"], "vision_hint": "", "help": "任何兼容 OpenAI Chat Completions 的服务都可以用这一项，改接口地址即可。"},
    {"id": "azure", "label": "Azure OpenAI", "group": "海外", "key_env": "AZURE_OPENAI_API_KEY",
     "models": ["部署名"], "vision_hint": "", "help": "接口地址填 https://<资源名>.openai.azure.com，模型名填部署名。",
     "extra": ["api_version"]},
    {"id": "anthropic", "label": "Claude（Anthropic）", "group": "海外", "key_env": "ANTHROPIC_API_KEY",
     "models": ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"], "vision_hint": "全部型号都能看图", "help": ""},
    {"id": "gemini", "label": "Gemini（Google）", "group": "海外", "key_env": "GEMINI_API_KEY",
     "models": ["gemini-2.5-pro", "gemini-2.5-flash"], "vision_hint": "", "help": ""},
    {"id": "ollama", "label": "Ollama（本地部署）", "group": "本地", "key_env": "",
     "models": ["qwen2.5vl:7b"], "vision_hint": "按本地模型而定", "help": "接口地址默认 http://localhost:11434/v1，不需要密钥。"},
    {"id": "vllm", "label": "vLLM / LM Studio（本地部署）", "group": "本地", "key_env": "",
     "models": [], "vision_hint": "按本地模型而定", "help": "填写本地服务的 OpenAI 兼容地址。"},
    {"id": "http", "label": "自定义 HTTP 网关", "group": "其他", "key_env": "",
     "models": [], "vision_hint": "", "help": "学校或公司自建的模型网关，请求格式见 docs/接入新模型.md。",
     "extra": ["response_path"]},
]


REGION_OF_GROUP = {"国内": "domestic", "海外": "overseas", "本地": "local"}
REGION_LABELS = {"domestic": "国内", "overseas": "境外", "local": "本地部署", "": "未标注"}


_PROVIDER_ALIASES = {
    "dashscope": "qwen",
    "ark": "doubao",
    "volcengine": "doubao",
    "glm": "zhipu",
    "bigmodel": "zhipu",
    "kimi": "moonshot",
    "claude": "anthropic",
    "google": "gemini",
    "local": "ollama",
    "lmstudio": "vllm",
    "openai-compatible": "openai",
    "azure-openai": "azure",
}


def default_region(provider: str, base_url: str = "") -> str:
    """按厂商目录分组带出模型所在地区（v1.1 T12）。

    若填写了与厂商官方默认域名不同的自定义 base_url 且未显式标注 region，返回空字符串（未标注），
    在学校开启“不使用境外模型”时默认拒绝，防止借国内厂商预设配境外代理绕过策略。
    """
    pid = _PROVIDER_ALIASES.get(str(provider or "").strip().lower(), str(provider or "").strip().lower())
    if base_url:
        import urllib.parse
        cls = PROVIDERS.get(pid)
        def_url = getattr(cls, "default_base_url", "") or ""
        custom_host = (urllib.parse.urlparse(base_url).hostname or "").lower()
        def_host = (urllib.parse.urlparse(def_url).hostname or "").lower()
        if custom_host and custom_host != def_host and custom_host not in ("localhost", "127.0.0.1", "::1"):
            return ""
    for c in CATALOG:
        if c["id"] == pid:
            return REGION_OF_GROUP.get(c["group"], "")
    return ""


def catalog() -> list[dict]:
    out = []
    for c in CATALOG:
        cls = PROVIDERS.get(c["id"])
        if not cls:
            continue
        out.append({**c, "default_region": REGION_OF_GROUP.get(c["group"], ""), "default_base_url": getattr(cls, "default_base_url", "") or "",
                    "needs_key": bool(getattr(cls, "requires_key", True)), "vision_default": c.get("vision_default", True)})
    known = {c["id"] for c in out}
    # 自定义接口（放在 app/ai/providers/ 下的插件）也列出来
    for pid, cls in sorted(PROVIDERS.items()):
        if cls not in {PROVIDERS.get(k) for k in known}:
            out.append({"id": pid, "label": pid, "group": "插件", "models": [], "help": cls.__doc__ or "",
                        "default_base_url": getattr(cls, "default_base_url", "") or "",
                        "needs_key": bool(getattr(cls, "requires_key", True)), "vision_default": True, "key_env": ""})
            known.add(pid)
    return out
