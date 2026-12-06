"""模型接入层测试：各接口的请求格式、网关的路由/重试/切换/看图降级/配置解析。不访问网络。"""
import json

import pytest

from app.ai import gateway as G
from app.ai.providers import PROVIDERS, ChatResult, ModelConfig, Provider, ProviderError, create, register
from app.ai.providers import base as B


class FakeHTTP:
    def __init__(self, response):
        self.response, self.calls = response, []

    def __call__(self, url, body, headers, timeout):
        self.calls.append({"url": url, "body": body, "headers": headers})
        if isinstance(self.response, Exception):
            raise self.response
        return self.response


@pytest.fixture
def http(monkeypatch):
    def make(resp):
        f = FakeHTTP(resp)
        monkeypatch.setattr(B, "http_post_json", f)
        return f
    return make


IMG = [{"type": "image", "data": "QUJD", "mime": "image/jpeg"}, {"type": "text", "text": "hi"}]


def test_openai_compatible_payload(http):
    f = http({"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 2}})
    r = create(ModelConfig(name="m", provider="openai", model="gpt", api_key="k", json_mode=True)).chat(IMG, json_mode=True)
    c = f.calls[0]
    assert c["url"] == "https://api.openai.com/v1/chat/completions"
    assert c["headers"]["Authorization"] == "Bearer k"
    assert c["body"]["messages"][0]["content"][0]["image_url"]["url"] == "data:image/jpeg;base64,QUJD"
    assert c["body"]["response_format"] == {"type": "json_object"}
    assert (r.text, r.input_tokens, r.output_tokens) == ("ok", 5, 2)


def test_aliases_have_default_urls(http):
    f = http({"choices": [{"message": {"content": "x"}}]})
    for prov, url in [("qwen", "dashscope.aliyuncs.com"), ("doubao", "volces.com"), ("zhipu", "bigmodel.cn"),
                      ("moonshot", "moonshot.cn"), ("deepseek", "deepseek.com"), ("ollama", "localhost:11434")]:
        create(ModelConfig(name="m", provider=prov, model="x", api_key="k")).chat([{"type": "text", "text": "t"}])
        assert url in f.calls[-1]["url"]
    # 纯文本时 content 为字符串，兼容不支持数组的接口
    assert isinstance(f.calls[-1]["body"]["messages"][0]["content"], str)


def test_azure(http):
    f = http({"choices": [{"message": {"content": "x"}}]})
    create(ModelConfig(name="m", provider="azure", model="dep1", api_key="k", base_url="https://r.openai.azure.com")).chat(IMG)
    c = f.calls[0]
    assert c["url"].startswith("https://r.openai.azure.com/openai/deployments/dep1/chat/completions?api-version=")
    assert c["headers"]["api-key"] == "k" and "model" not in c["body"]


def test_anthropic(http):
    f = http({"content": [{"type": "text", "text": "ok"}], "usage": {"input_tokens": 3, "output_tokens": 1}})
    r = create(ModelConfig(name="m", provider="anthropic", model="claude-sonnet-5-5", api_key="k")).chat(IMG)
    c = f.calls[0]
    assert c["url"] == "https://api.anthropic.com/v1/messages"
    assert c["headers"]["x-api-key"] == "k" and c["body"]["messages"][0]["content"][0]["type"] == "image"
    assert r.text == "ok" and r.input_tokens == 3


def test_gemini(http):
    f = http({"candidates": [{"content": {"parts": [{"text": "ok"}]}}], "usageMetadata": {"promptTokenCount": 4}})
    r = create(ModelConfig(name="m", provider="gemini", model="gemini-x", api_key="k", json_mode=True)).chat(IMG, json_mode=True)
    c = f.calls[0]
    assert c["url"].endswith("/v1beta/models/gemini-x:generateContent") and c["headers"]["x-goog-api-key"] == "k"
    assert c["body"]["contents"][0]["parts"][0]["inline_data"]["data"] == "QUJD"
    assert c["body"]["generationConfig"]["responseMimeType"] == "application/json"
    assert r.text == "ok"


def test_http_gateway_with_response_path(http):
    f = http({"data": {"text": "ok"}})
    cfg = ModelConfig(name="m", provider="http", base_url="https://gw/api", response_path="data.text", headers={"X-App": "a"},
                      extra_body={"tenant": "t1"})
    r = create(cfg).chat(IMG)
    c = f.calls[0]
    assert c["url"] == "https://gw/api" and c["body"]["images"] == ["QUJD"] and c["body"]["prompt"] == "hi"
    assert c["body"]["tenant"] == "t1" and c["headers"]["X-App"] == "a"
    assert r.text == "ok"


def test_unknown_provider():
    with pytest.raises(ProviderError):
        create(ModelConfig(name="m", provider="nope"))


# ---------------------------------------------------------------- 网关
class Scripted(Provider):
    """按脚本返回结果的测试接口。"""
    requires_key = False
    scripts: dict = {}

    def chat(self, parts, json_mode=False):
        self.scripts.setdefault("seen", []).append((self.cfg.name, parts))
        item = self.scripts[self.cfg.name].pop(0)
        if isinstance(item, Exception):
            raise item
        return ChatResult(item)


register("scripted")(Scripted)


@pytest.fixture
def gw(monkeypatch):
    monkeypatch.setattr(G.time, "sleep", lambda s: None)
    monkeypatch.setattr(G, "_record", lambda *a, **k: None)
    Scripted.scripts = {}

    def make(models, routes):
        return G.Gateway.from_dict({"models": {n: {"provider": "scripted", "model": n, **m} for n, m in models.items()}, "routes": routes})
    return make


def test_retry_then_success(gw):
    g = gw({"a": {}}, {"grade": ["a"]})
    Scripted.scripts = {"a": [ProviderError("busy", "rate"), '{"x": 1}']}
    assert g.ask_json("grade", "p") == {"x": 1}


def test_fallback_to_next_model(gw):
    g = gw({"a": {}, "b": {}}, {"grade": ["a", "b"]})
    Scripted.scripts = {"a": [ProviderError("bad key", "auth")], "b": ['```json\n{"x": 2}\n```']}
    assert g.ask_json("grade", "p") == {"x": 2}


def test_json_reask_then_fallback(gw):
    g = gw({"a": {}, "b": {}}, {"grade": ["a", "b"]})
    Scripted.scripts = {"a": ["not json", "still not"], "b": ['{"ok": true}']}
    assert g.ask_json("grade", "p") == {"ok": True}


def test_all_fail_raises(gw):
    g = gw({"a": {}}, {"grade": ["a"]})
    Scripted.scripts = {"a": [ProviderError("x", "server")] * 3}
    with pytest.raises(G.LLMError):
        g.ask_json("grade", "p")


def test_text_only_model_gets_ocr_fallback(gw):
    g = gw({"t": {"vision": False}}, {"grade": ["t"]})
    Scripted.scripts = {"t": ['{"a": 1}']}
    g.ask_json("grade", "PROMPT", "QUJD", text_fallback=lambda: "x = 7")
    _, parts = Scripted.scripts["seen"][0]
    assert all(p["type"] == "text" for p in parts) and "x = 7" in parts[0]["text"]


def test_task_routing_and_disabled_models(gw, monkeypatch):
    monkeypatch.setenv("MY_KEY", "secret123456789")
    g = G.Gateway.from_dict({"models": {"cheap": {"provider": "qwen", "model": "q", "api_key": "${MY_KEY}"},
                                        "strong": {"provider": "anthropic", "model": "c", "api_key": "${NOPE:-dflt}"},
                                        "off": {"provider": "openai", "enabled": False}},
                             "routes": {"grade": ["cheap", "off"], "solve": ["strong", "cheap"]}})
    assert g.routes == {"solve": ["strong", "cheap"], "grade": ["cheap"]}
    assert g.models["cheap"].api_key == "secret123456789" and g.models["strong"].api_key == "dflt"
    pub = {m["name"]: m for m in g.describe()["models"]}
    assert "secret" not in json.dumps(pub)


def test_from_env_offline_and_single(monkeypatch):
    monkeypatch.setenv("LLM_PROVIDER", "offline")
    assert not G.Gateway.from_env().enabled("grade")
    monkeypatch.setenv("LLM_PROVIDER", "qwen")
    monkeypatch.setenv("LLM_MODEL", "qwen-vl-max")
    monkeypatch.setenv("LLM_MODEL_SOLVE", "qwen-vl-max-latest")
    g = G.Gateway.from_env()
    assert g.routes["grade"] == ["default"] and g.routes["solve"] == ["solve", "default"]
    assert g.models["solve"].model == "qwen-vl-max-latest"


def test_builtin_registry_complete():
    for name in ["openai", "qwen", "doubao", "zhipu", "moonshot", "deepseek", "ollama", "vllm", "azure", "anthropic", "gemini", "http"]:
        assert name in PROVIDERS


def test_circuit_breaker_skips_failed_model(gw):
    g = gw({"a": {}, "b": {}}, {"grade": ["a", "b"]})
    Scripted.scripts = {"a": [ProviderError("down", "network")] * 3, "b": ['{"n": 1}', '{"n": 2}']}
    assert g.ask_json("grade", "p") == {"n": 1}
    assert g.ask_json("grade", "p") == {"n": 2}          # 第二次直接跳过 a
    assert [n for n, _ in Scripted.scripts["seen"]].count("a") == 3
    assert g.describe()["models"][0]["paused"]
