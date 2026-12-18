"""模型网关：业务代码调用大模型的唯一入口。

    from app.ai.gateway import gateway
    result = gateway.ask_json("grade", prompt, image_b64, text_fallback=lambda: "OCR 文本")

负责：
- 读取模型配置（models.json，或兼容旧的 LLM_* 环境变量）
- 按任务路由：不同任务用不同模型（如 solve 用强模型、grade 用便宜模型）
- 失败处理：可重试错误（限流、5xx、网络）先重试，仍失败则按顺序切换到下一个模型
- 不支持图片的模型：自动改为发送 OCR 文本
- 解析 JSON：解析失败自动重问一次
- 记录每次调用的耗时、token 用量和错误（llm_calls 表），用于成本统计
"""
from __future__ import annotations

import contextvars
import json
import logging
import os
import re
import threading
import time
from dataclasses import fields
from pathlib import Path
from typing import Callable

from ..config import ROOT
from .providers import ModelConfig, Provider, ProviderError, create, image_part, text_part

log = logging.getLogger("hongbi.gateway")

TASKS = {
    "solve": "建卷：读题、解题、生成答案和解析",
    "grade": "批改：识别学生作答并判分",
}


current_school: contextvars.ContextVar = contextvars.ContextVar("current_school", default=None)  # 用于按学校统计用量
current_division: contextvars.ContextVar = contextvars.ContextVar("current_division", default=None)  # v1.1 T14：按学部统计用量


def school_blocks_overseas(school_id: int) -> bool:
    try:
        from .. import db
        r = db.one("SELECT no_overseas_ai FROM schools WHERE id=?", school_id)
        return bool(r and r.get("no_overseas_ai"))
    except Exception:  # noqa: BLE001
        # 数据库瞬时异常时按安全默认 fail-closed，避免误将答卷发往境外模型
        log.warning("检查学校 %s 的境外模型开关失败，按安全默认阻止境外模型", school_id)
        return True


class LLMError(RuntimeError):
    pass


_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")
_BLOCKED_EXPAND_VARS = frozenset({
    "SECRET_KEY", "SUPER_ADMIN_PASSWORD", "SUPER_ADMIN_LOGIN", "DATA_DIR",
    "COOKIE_SECURE", "TRUSTED_PROXY_IPS", "FORWARDED_ALLOW_IPS", "MFA_ENFORCE",
    "SCHEDULER", "ALLOW_PRIVATE_LLM_URL", "ALLOW_PRIVATE_BACKUP_URL",
})


def _expand_env(v):
    """把配置中的 ${VAR} 或 ${VAR:-默认值} 替换成环境变量，避免把密钥写进配置文件。"""
    if isinstance(v, str):
        def _sub(m):
            name = m.group(1)
            if name.upper() in _BLOCKED_EXPAND_VARS:
                return ""
            return os.getenv(name, m.group(2) or "")
        return _ENV_RE.sub(_sub, v)
    if isinstance(v, dict):
        return {k: _expand_env(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_expand_env(x) for x in v]
    return v


def _bool(v, default: bool) -> bool:
    if v is None or v == "":
        return default
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in {"1", "true", "yes", "on"}


def parse_json(text: str) -> dict:
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip(), flags=re.I)
    a, b = t.find("{"), t.rfind("}")
    if a < 0 or b <= a:
        raise ValueError("模型没有返回 JSON")
    obj = json.loads(t[a:b + 1])
    if not isinstance(obj, dict):
        raise ValueError("模型返回的不是 JSON 对象")
    return obj


class Gateway:
    def __init__(self, models: dict[str, ModelConfig], routes: dict[str, list[str]], source: str = ""):
        self.models = models
        self.routes = {t: [n for n in names if n in models] for t, names in routes.items()}
        self.source = source
        self._providers: dict[str, Provider] = {}
        self._lock = threading.Lock()
        self._down: dict[str, tuple[float, str]] = {}   # 熔断：模型名 → (恢复时间, 原因)

    # ------------------------------------------------------------ 加载配置
    @classmethod
    def from_dict(cls, data: dict, source: str = "") -> "Gateway":
        data = _expand_env(data)
        allowed = {f.name for f in fields(ModelConfig)}
        models = {}
        for name, raw in (data.get("models") or {}).items():
            if not isinstance(raw, dict) or raw.get("enabled") is False:
                continue
            kw = {k: v for k, v in raw.items() if k in allowed and k != "name"}
            for k in ("vision", "json_mode"):
                if k in kw:
                    kw[k] = _bool(kw[k], True if k == "vision" else False)
            for k in ("timeout", "max_tokens"):
                if k in kw and kw[k] not in (None, ""):
                    kw[k] = int(kw[k])
            for k in ("temperature", "price_in", "price_out"):
                if k in kw and kw[k] not in (None, ""):
                    kw[k] = float(kw[k])
            if not kw.get("region"):
                from .catalog import default_region
                kw["region"] = default_region(str(kw.get("provider", "")), str(kw.get("base_url", "")))
            models[name] = ModelConfig(name=name, **kw)
        routes = data.get("routes") or {}
        default = data.get("default") or (next(iter(models)) if models else None)
        out_routes = {}
        for task in TASKS:
            r = routes.get(task, default)
            out_routes[task] = [r] if isinstance(r, str) else list(r or [])
        return cls(models, out_routes, source)

    @classmethod
    def from_env(cls) -> "Gateway":
        """兼容 v0.2 的单模型环境变量配置。"""
        provider = os.getenv("LLM_PROVIDER", "offline").strip().lower()
        if provider in ("", "offline", "none"):
            return cls({}, {t: [] for t in TASKS}, "离线模式（未配置模型）")
        base = {"provider": provider, "api_key": os.getenv("LLM_API_KEY", ""), "base_url": os.getenv("LLM_BASE_URL", ""),
                "model": os.getenv("LLM_MODEL", "") or {"anthropic": "claude-sonnet-5-5", "openai": "gpt-4o"}.get(provider, ""),
                "vision": os.getenv("LLM_VISION", "true"), "timeout": os.getenv("LLM_TIMEOUT", "120"),
                "max_tokens": os.getenv("LLM_MAX_TOKENS", "4096")}
        models = {"default": base}
        routes = {"grade": ["default"], "solve": ["default"]}
        if os.getenv("LLM_MODEL_SOLVE"):
            models["solve"] = {**base, "model": os.getenv("LLM_MODEL_SOLVE")}
            routes["solve"] = ["solve", "default"]
        return cls.from_dict({"models": models, "routes": routes}, "环境变量 LLM_*")

    @classmethod
    def load(cls) -> "Gateway":
        stored = stored_config()
        if stored is not None:
            try:
                g = cls.from_dict(runtime_config(stored), "网页配置")
                log.info("模型配置：网页配置（%d 个模型）", len(g.models))
                return g
            except (TypeError, ValueError) as e:
                log.error("网页保存的模型配置无法使用：%s，改用 models.json / 环境变量", e)
        path = models_file()
        if path.is_file():
            try:
                g = cls.from_dict(json.loads(path.read_text(encoding="utf-8")), str(path))
                log.info("模型配置：%s（%d 个模型）", path, len(g.models))
                return g
            except (json.JSONDecodeError, TypeError, ValueError) as e:
                log.error("模型配置文件 %s 无法解析：%s，改用环境变量配置", path, e)
        return cls.from_env()

    # ------------------------------------------------------------ 查询
    def names_for(self, task: str) -> list[str]:
        """任务可用的模型：当前学校设置了“不使用境外模型”时仅允许国内或本地模型（白名单，v1.1 T12）。"""
        names = self.routes.get(task) or []
        sid = current_school.get()
        if sid and names and school_blocks_overseas(sid):
            names = [n for n in names if self.models[n].region in ("domestic", "local")]
        return names

    def enabled(self, task: str) -> bool:
        return bool(self.names_for(task))

    def provider(self, name: str) -> Provider:
        with self._lock:
            if name not in self._providers:
                self._providers[name] = create(self.models[name])
            return self._providers[name]

    def describe(self) -> dict:
        models = []
        for name, cfg in self.models.items():
            info = cfg.public()
            try:
                info["problems"] = self.provider(name).check()
            except ProviderError as e:
                info["problems"] = [str(e)]
            info["tasks"] = [t for t, names in self.routes.items() if name in names]
            with self._lock:
                until, why = self._down.get(name, (0, ""))
            info["paused"] = why if until > time.monotonic() else ""
            models.append(info)
        return {"source": self.source, "models": models,
                "routes": [{"task": t, "desc": TASKS[t], "models": self.routes.get(t, [])} for t in TASKS]}

    def _assert_region_allowed(self, cfg: ModelConfig) -> None:
        """每次实际外发及重试前再次核验当前学校的境外模型策略，避免切换策略后重试或降级绕过。"""
        sid = current_school.get()
        if sid and school_blocks_overseas(sid) and cfg.region not in ("domestic", "local"):
            raise ProviderError(
                f"学校已设置不使用境外模型，拒绝调用模型 {cfg.name}（地区：{cfg.region or '未标注'}）",
                "policy",
            )

    # ------------------------------------------------------------ 调用
    def chat(self, name: str, parts: list[dict], json_mode: bool = False, task: str = "") -> str:
        cfg = self.models[name]
        prov = self.provider(name)
        delays = [1.5, 4.0]
        for attempt in range(len(delays) + 1):
            self._assert_region_allowed(cfg)
            t0 = time.monotonic()
            try:
                res = prov.chat(parts, json_mode=json_mode)
                _record(task, name, cfg, True, t0, res.input_tokens, res.output_tokens, "")
                return res.text
            except ProviderError as e:
                _record(task, name, cfg, False, t0, 0, 0, f"{e.kind}: {e}")
                if not e.retryable or attempt == len(delays):
                    raise
                log.warning("模型 %s 调用失败（%s），%.1fs 后重试", name, e, delays[attempt])
                time.sleep(delays[attempt])
        raise LLMError("unreachable")

    def ask_json(self, task: str, prompt: str, image_b64: str | None = None,
                 text_fallback: str | Callable[[], str] | None = None) -> dict:
        names = self.names_for(task)
        if not names:
            if self.routes.get(task):
                raise LLMError("学校已设置不使用境外模型，当前没有可用的国内或本地模型")
            raise LLMError(f"任务 {task} 没有配置可用的模型")
        errors = []
        now = time.monotonic()
        with self._lock:
            down_snap = dict(self._down)
        alive = [n for n in names if down_snap.get(n, (0, ""))[0] <= now]
        for n in names:
            if n not in alive:
                errors.append(f"{n}：暂停使用中（{down_snap[n][1]}）")
        for name in alive or names[-1:]:   # 全部熔断时仍尝试最后一个
            cfg = self.models[name]
            parts = []
            if image_b64 and cfg.vision:
                parts.append(image_part(image_b64))
                parts.append(text_part(prompt))
            elif image_b64:
                fb = text_fallback() if callable(text_fallback) else (text_fallback or "")
                parts.append(text_part(prompt + "\n\n【说明】当前模型不能看图。以下是 OCR 识别出的学生手写内容（可能有识别错误，"
                                                "看不清的地方请如实标注并把 confidence 设为 low）：\n" + (fb or "（OCR 未识别到内容）")))
            else:
                parts.append(text_part(prompt))
            try:
                for k in range(2):  # JSON 解析失败时重问一次
                    text = self.chat(name, parts, json_mode=True, task=task)
                    try:
                        return parse_json(text)
                    except (ValueError, json.JSONDecodeError) as e:
                        if k == 1:
                            raise ProviderError(f"模型返回的内容不是有效 JSON：{e}", "bad_response") from e
            except ProviderError as e:
                errors.append(f"{name}：{e}")
                if e.kind in ("network", "auth", "rate", "server") and len(names) > 1:
                    pause = {"auth": 600, "network": 60, "rate": 60, "server": 30}[e.kind]
                    with self._lock:
                        self._down[name] = (time.monotonic() + pause, f"{e.kind}，{pause} 秒后恢复")
                    log.warning("模型 %s 暂停使用 %d 秒（%s）", name, pause, e.kind)
                log.warning("任务 %s 使用模型 %s 失败：%s%s", task, name, e, "，切换到下一个模型" if name != names[-1] else "")
        raise LLMError("；".join(errors))

    def test(self, name: str, with_image: bool = True) -> dict:
        """连通性测试：发一条很短的请求（模型支持图片时附带一张小图）。"""
        cfg = self.models.get(name)
        if not cfg:
            return {"ok": False, "error": "模型不存在"}
        parts = []
        if with_image and cfg.vision:
            parts.append(image_part(_tiny_test_image()))
            prompt = '图片中写的是什么数字？只输出 JSON：{"answer":"数字"}'
        else:
            prompt = '1+1 等于几？只输出 JSON：{"answer":"数字"}'
        parts.append(text_part(prompt))
        t0 = time.monotonic()
        try:
            text = self.chat(name, parts, json_mode=True, task="test")
            ans = ""
            try:
                ans = str(parse_json(text).get("answer", ""))
            except (ValueError, json.JSONDecodeError):
                pass
            return {"ok": True, "latency_ms": int((time.monotonic() - t0) * 1000), "reply": text[:200], "answer": ans,
                    "expected": "7" if (with_image and cfg.vision) else "2"}
        except ProviderError as e:
            return {"ok": False, "kind": e.kind, "error": str(e), "latency_ms": int((time.monotonic() - t0) * 1000)}


def _tiny_test_image() -> str:
    import base64

    import cv2
    import numpy as np

    img = np.full((120, 120, 3), 255, np.uint8)
    cv2.putText(img, "7", (30, 95), cv2.FONT_HERSHEY_SIMPLEX, 3.2, (0, 0, 0), 8)
    ok, buf = cv2.imencode(".jpg", img)
    return base64.b64encode(buf.tobytes()).decode()


def _record(task: str, name: str, cfg: ModelConfig, ok: bool, t0: float, tin: int, tout: int, error: str) -> None:
    try:
        from .. import db

        cost = (tin * cfg.price_in + tout * cfg.price_out) / 1_000_000
        db.insert("llm_calls", ts=db.now(), school_id=current_school.get(), task=task, model_name=name, model=cfg.model, ok=int(ok), region=cfg.region,
                  division_id=current_division.get(),
                  latency_ms=int((time.monotonic() - t0) * 1000), input_tokens=tin, output_tokens=tout,
                  cost=round(cost, 6), error=error[:500])
    except Exception as e:  # noqa: BLE001  统计失败不影响批改
        log.debug("record llm call failed: %s", e)


# ---------------------------------------------------------------- 网页配置（保存在数据库 settings 表）
CONFIG_FIELDS = ("provider", "model", "api_key", "base_url", "vision", "json_mode", "timeout", "max_tokens", "temperature",
                 "api_version", "headers", "extra_body", "price_in", "price_out", "response_path", "enabled", "note", "region")


def models_file() -> Path:
    return Path(os.getenv("MODELS_FILE", str(ROOT / "models.json")))


def stored_config() -> dict | None:
    """网页上保存的模型配置；还没保存过时返回 None（继续使用 models.json 或环境变量）。"""
    from ..config import settings
    if not (settings.data_dir / "hongbi.db").exists():
        return None
    from .. import sysconf
    data = sysconf.get("models")
    return data if isinstance(data, dict) and isinstance(data.get("models"), dict) else None


def runtime_config(stored: dict) -> dict:
    """解密 API Key，得到可交给 Gateway.from_dict 的配置。"""
    from .. import sysconf
    models = {}
    for name, m in stored.get("models", {}).items():
        m = dict(m)
        m["api_key"] = sysconf.decrypt(m.get("api_key", ""))
        if isinstance(m.get("headers"), dict):
            m["headers"] = {k: sysconf.decrypt(str(v)) for k, v in m["headers"].items()}
        m.pop("note", None)
        models[name] = m
    return {"models": models, "routes": stored.get("routes") or {}}


def current_raw_config() -> dict:
    """当前生效的配置（来自 models.json 或环境变量，密钥为明文或 ${ENV} 引用），用于导入网页配置。"""
    path = models_file()
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return {"models": data.get("models") or {}, "routes": {t: (lambda r: [r] if isinstance(r, str) else list(r or []))(
                (data.get("routes") or {}).get(t, data.get("default"))) for t in TASKS}}
        except (json.JSONDecodeError, TypeError, ValueError):
            pass
    g = Gateway.from_env()
    return {"models": {n: {f: getattr(c, f) for f in CONFIG_FIELDS if hasattr(c, f)} for n, c in g.models.items()},
            "routes": dict(g.routes)}


gateway = Gateway.load()


def reload() -> Gateway:
    global gateway
    gateway = Gateway.load()
    return gateway
