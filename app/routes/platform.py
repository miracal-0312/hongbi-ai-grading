"""平台管理员（最高权限）：全平台概览、学校、全局用户、模型厂商与模型配置、系统设置、操作日志、系统状态。

平台管理员还可以带上 X-School 请求头，以任意学校管理员的身份使用学校管理员的全部接口（见 auth.acting_admin）。
学校管理员可查看本校的模型用量。
"""
from __future__ import annotations

import platform as _pf
import re
import shutil
import sys
import threading
import time

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.routing import Route

from .. import auth, db, org, sysconf, worker
from ..ai import catalog as cat
from ..ai import gateway as gw
from ..ai.providers.base import validate_outbound_url
from ..config import settings
from .common import body, me, ok, pint

STARTED = time.time()
_MODELS_LOCK = threading.Lock()
_ENV_KEY_RE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")
_ALLOWED_ENV_SUFFIXES = ("_API_KEY", "_TOKEN", "_ENDPOINT_ID")
_BLOCKED_ENV_NAMES = {"SECRET_KEY", "SUPER_ADMIN_PASSWORD", "SUPER_ADMIN_LOGIN", "DATA_DIR"}


def _validate_base_url(raw: str) -> str:
    return validate_outbound_url(raw, resolve_dns=True)


def _validate_env_ref(key: str) -> str:
    m = _ENV_KEY_RE.fullmatch(key)
    if not m:
        raise ValueError("环境变量引用格式必须为 ${VAR_NAME}")
    var = m.group(1)
    if var in _BLOCKED_ENV_NAMES or not var.endswith(_ALLOWED_ENV_SUFFIXES):
        raise ValueError("仅允许引用以 _API_KEY / _TOKEN / _ENDPOINT_ID 结尾的模型密钥环境变量")
    return key


def _reject_env_in_value(val, field: str) -> None:
    if isinstance(val, str):
        if "${" in val:
            raise ValueError(f"{field} 不允许包含环境变量占位符 ${{...}}")
    elif isinstance(val, dict):
        for k, v in val.items():
            _reject_env_in_value(k, field)
            _reject_env_in_value(v, field)
    elif isinstance(val, list):
        for v in val:
            _reject_env_in_value(v, field)


# ---------------------------------------------------------------- 概览
@auth.require("super")
async def overview(request: Request):
    now = db.now()
    since = now - 30 * 86400
    roles = {r["role"]: r["n"] for r in db.q("SELECT role, COUNT(*) AS n FROM users GROUP BY role")}
    calls = db.one("SELECT COUNT(*) AS n, COALESCE(SUM(cost),0) AS cost FROM llm_calls WHERE ts>=? AND task!='test'", since)
    # 最近 14 天每天批改的答卷数
    day0 = int(now // 86400 - 13) * 86400
    per_day = {int(r["d"]): r["n"] for r in db.q(
        "SELECT CAST(created_at/86400 AS INTEGER) AS d, COUNT(*) AS n FROM submissions WHERE status='done' AND created_at>=? GROUP BY d", day0)}
    trend = [{"day": (day0 // 86400 + i) * 86400, "graded": per_day.get(int(day0 // 86400 + i), 0)} for i in range(14)]
    schools = db.q("""SELECT sc.id, sc.name, sc.status,
        (SELECT COUNT(*) FROM students s WHERE s.school_id=sc.id) AS students,
        (SELECT COUNT(*) FROM users u WHERE u.school_id=sc.id AND u.role='teacher') AS teachers,
        (SELECT COUNT(*) FROM exams e WHERE e.school_id=sc.id AND e.created_at>=?) AS exams_30d,
        (SELECT COUNT(*) FROM submissions x JOIN exams e ON e.id=x.exam_id WHERE e.school_id=sc.id AND x.status='done' AND x.created_at>=?) AS graded_30d,
        (SELECT COUNT(*) FROM llm_calls l WHERE l.school_id=sc.id AND l.ts>=? AND l.task!='test') AS calls_30d
        FROM schools sc ORDER BY graded_30d DESC, sc.id DESC LIMIT 20""", since, since, since)
    return ok({
        "schools": db.one("SELECT COUNT(*) AS n FROM schools")["n"],
        "users": roles,
        "students": db.one("SELECT COUNT(*) AS n FROM students")["n"],
        "exams": db.one("SELECT COUNT(*) AS n FROM exams")["n"],
        "graded": db.one("SELECT COUNT(*) AS n FROM submissions WHERE status='done'")["n"],
        "active_7d": db.one("SELECT COUNT(DISTINCT user_id) AS n FROM sessions WHERE created_at>=?", now - 7 * 86400)["n"],
        "calls_30d": calls["n"], "cost_30d": round(calls["cost"] or 0, 2),
        "queue": worker.pending(), "ai": gw.gateway.enabled("grade"),
        "trend": trend, "school_rows": schools,
    })


# ---------------------------------------------------------------- 学校
@auth.require("super")
async def schools_list(request: Request):
    rows = db.q("""SELECT sc.*,
        (SELECT COUNT(*) FROM classes c WHERE c.school_id=sc.id) AS classes,
        (SELECT COUNT(*) FROM users u WHERE u.school_id=sc.id AND u.role='teacher') AS teachers,
        (SELECT COUNT(*) FROM students s WHERE s.school_id=sc.id) AS students,
        (SELECT COUNT(*) FROM exams e WHERE e.school_id=sc.id) AS exams
        FROM schools sc ORDER BY sc.id DESC""")
    for r in rows:
        r["admins"] = db.q("SELECT id, login, name, status FROM users WHERE school_id=? AND role='admin'", r["id"])
        o = org.summary(r["id"])
        r["edu_system"], r["edu_system_name"] = o["edu_system"], o["edu_system_name"]
        r["divisions"] = [d["name"] for d in o["divisions"]]
    return ok(rows)


@auth.require("super")
async def schools_create(request: Request):
    b = await body(request)
    name = str(b.get("name", "")).strip()
    if not name:
        raise ValueError("请填写学校名称")
    with db.tx():
        sid = db.insert("schools", name=name, teacher_code=auth.new_code(6, "schools", "teacher_code"), created_at=db.now())
        stages = b.get("stages") if isinstance(b.get("stages"), list) else list(org.STAGES)
        org.configure(sid, [str(x) for x in stages], str(b.get("edu_system") or "63"))
        auth.create_user("admin", b.get("admin_login"), b.get("admin_password"), b.get("admin_name") or f"{name}管理员", sid)
        from .. import campus
        campus.ensure_current_term(sid)
    sysconf.audit(request, "school_create", name, f'管理员：{b.get("admin_login")}', school_id=sid)
    return ok({"id": sid})


@auth.require("super")
async def schools_patch(request: Request):
    sid = pint(request)
    b = await body(request)
    sch = db.one("SELECT * FROM schools WHERE id=?", sid)
    if not sch:
        raise LookupError("学校不存在")
    fields = {}
    if str(b.get("name", "")).strip():
        fields["name"] = str(b["name"]).strip()
    if b.get("status") in ("active", "disabled"):
        fields["status"] = b["status"]
    if b.get("reset_teacher_code"):
        fields["teacher_code"] = auth.new_code(6, "schools", "teacher_code")
    db.update("schools", "id=?", (sid,), **fields)
    detail = "；".join(f"{k}={'(新邀请码)' if k == 'teacher_code' else v}" for k, v in fields.items())
    sysconf.audit(request, "school_update", sch["name"], detail, school_id=sid)
    return ok()


@auth.require("super")
async def school_divisions_get(request: Request):
    sid = pint(request)
    if not db.one("SELECT id FROM schools WHERE id=?", sid):
        raise LookupError("学校不存在")
    return ok(org.summary(sid))


@auth.require("super")
async def school_divisions_put(request: Request):
    """开通学部、选择学制（平台管理员）。"""
    sid = pint(request)
    sch = db.one("SELECT * FROM schools WHERE id=?", sid)
    if not sch:
        raise LookupError("学校不存在")
    b = await body(request)
    stages = b.get("stages") if isinstance(b.get("stages"), list) else []
    es = str(b.get("edu_system") or org.edu_system(sid))
    before = org.summary(sid)
    org.configure(sid, [str(x) for x in stages], es)
    after = org.summary(sid)
    sysconf.audit(request, "school_divisions", sch["name"],
                  f"{before['edu_system_name']}［{'、'.join(d['name'] for d in before['divisions'])}］→ "
                  f"{after['edu_system_name']}［{'、'.join(d['name'] for d in after['divisions'])}］", school_id=sid)
    return ok(after)


@auth.require("super")
async def school_add_admin(request: Request):
    sid = pint(request)
    b = await body(request)
    sch = db.one("SELECT * FROM schools WHERE id=?", sid)
    if not sch:
        raise LookupError("学校不存在")
    auth.create_user("admin", b.get("login"), b.get("password"), b.get("name"), sid)
    sysconf.audit(request, "school_admin_add", sch["name"], str(b.get("login")), school_id=sid)
    return ok()


@auth.require("super")
async def school_enter(request: Request):
    """进入某所学校的管理视图（只记录日志，之后前端带 X-School 头调用学校管理员接口）。"""
    sch = db.one("SELECT id, name, status FROM schools WHERE id=?", pint(request))
    if not sch:
        raise LookupError("学校不存在")
    sysconf.audit(request, "school_enter", sch["name"], school_id=sch["id"])
    return ok(sch)


@auth.require("super")
async def demo_create(request: Request):
    from ..demo_data import create_demo

    r = await run_in_threadpool(create_demo)
    sysconf.audit(request, "demo_create", "【演示】红笔实验中学", school_id=r.get("school_id"))
    return ok(r)


# ---------------------------------------------------------------- 全局用户
def _user_row_sql(where: str) -> str:
    return f"""SELECT u.id, u.role, u.login, u.name, u.phone, u.status, u.created_at, COALESCE(u.totp_enabled,0) AS mfa, u.school_id, sc.name AS school_name,
               (SELECT MAX(created_at) FROM sessions s WHERE s.user_id=u.id) AS last_login,
               (SELECT c.name FROM students st LEFT JOIN classes c ON c.id=st.class_id WHERE st.user_id=u.id) AS class_name,
               (SELECT COUNT(*) FROM parent_links p WHERE p.parent_id=u.id) AS children
               FROM users u LEFT JOIN schools sc ON sc.id=u.school_id {where}"""


@auth.require("super")
async def users_list(request: Request):
    p = request.query_params
    conds, args = [], []
    if p.get("q"):
        conds.append("(u.login LIKE ? OR u.name LIKE ? OR u.phone LIKE ?)")
        args += [f"%{p['q'].strip()}%"] * 3
    if p.get("role") in auth.ROLES:
        conds.append("u.role=?")
        args.append(p["role"])
    if p.get("school_id"):
        conds.append("u.school_id=?")
        args.append(int(p["school_id"]))
    if p.get("status") in ("active", "disabled"):
        conds.append("u.status=?")
        args.append(p["status"])
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    size = 50
    page = max(1, int(p.get("page") or 1))
    total = db.one(f"SELECT COUNT(*) AS n FROM users u {where}", *args)["n"]
    rows = db.q(_user_row_sql(where) + " ORDER BY u.id DESC LIMIT ? OFFSET ?", *args, size, (page - 1) * size)
    return ok({"rows": rows, "total": total, "page": page, "size": size})


def _target_user(uid: int) -> dict:
    u = db.one("SELECT * FROM users WHERE id=?", uid)
    if not u:
        raise LookupError("账号不存在")
    return u


def _last_super_guard(u: dict, new_status: str | None = None) -> None:
    if u["role"] == "super" and new_status == "disabled":
        n = db.one("SELECT COUNT(*) AS n FROM users WHERE role='super' AND status='active' AND id!=?", u["id"])["n"]
        if n == 0:
            raise ValueError("至少要保留一个启用的平台管理员")


@auth.require("super")
async def users_patch(request: Request):
    u = _target_user(pint(request))
    b = await body(request)
    fields, notes = {}, []
    if b.get("status") in ("active", "disabled") and b["status"] != u["status"]:
        if u["id"] == me(request)["id"]:
            raise ValueError("不能停用自己的账号")
        _last_super_guard(u, b["status"])
        fields["status"] = b["status"]
        notes.append("停用" if b["status"] == "disabled" else "启用")
    if str(b.get("name", "")).strip() and str(b["name"]).strip() != u["name"]:
        fields["name"] = str(b["name"]).strip()[:40]
        notes.append(f"姓名改为 {fields['name']}")
    if "phone" in b and str(b["phone"]).strip() != (u["phone"] or ""):
        fields["phone"] = str(b["phone"]).strip()[:20]
        notes.append("修改手机号")
    if b.get("logout"):
        fields["token_version"] = u["token_version"] + 1
        notes.append("强制下线")
    if not fields:
        return ok()
    with db.tx():
        db.update("users", "id=?", (u["id"],), **fields)
        if "name" in fields and u["role"] == "student":
            db.run("UPDATE students SET name=? WHERE user_id=?", fields["name"], u["id"])
        if fields.get("status") == "disabled":
            db.run("DELETE FROM sessions WHERE user_id=?", u["id"])
    sysconf.audit(request, "user_update", f'{u["name"]}（{u["login"]}，{auth.ROLES[u["role"]]}）', "；".join(notes), school_id=u["school_id"])
    return ok()


@auth.require("super")
async def users_password(request: Request):
    u = _target_user(pint(request))
    b = await body(request)
    auth.validate_password(b.get("password", ""))
    db.update("users", "id=?", (u["id"],), password_hash=auth.hash_password(b["password"]), token_version=u["token_version"] + 1,
              must_change_password=1)
    sysconf.audit(request, "user_password_reset", f'{u["name"]}（{u["login"]}，{auth.ROLES[u["role"]]}）', school_id=u["school_id"])
    return ok()


@auth.require("super")
async def users_mfa_reset(request: Request):
    """平台管理员为他人重置二次验证（v1.1 T17）：对方下次登录后需要重新绑定。"""
    from .. import mfa
    u = _target_user(pint(request))
    mfa.reset(u["id"])
    db.update("users", "id=?", (u["id"],), token_version=u["token_version"] + 1)
    sysconf.audit(request, "mfa_reset", f'{u["name"]}（{u["login"]}，{auth.ROLES[u["role"]]}）', school_id=u["school_id"])
    return ok()


@auth.require("super")
async def supers_create(request: Request):
    b = await body(request)
    uid = auth.create_user("super", b.get("login"), b.get("password"), str(b.get("name", "")).strip() or "平台管理员", None, b.get("phone", ""))
    sysconf.audit(request, "super_create", str(b.get("login")))
    return ok({"id": uid})


# ---------------------------------------------------------------- 模型：厂商目录与网页配置
@auth.require("super")
async def providers(request: Request):
    return ok(cat.catalog())


@auth.require("super")
async def models_get(request: Request):
    return ok(gw.gateway.describe())


def _stored_or_empty() -> dict:
    return gw.stored_config() or {"models": {}, "routes": {t: [] for t in gw.TASKS}}


@auth.require("super")
async def models_config(request: Request):
    stored = gw.stored_config()
    data = stored or {"models": {}, "routes": {}}
    live = {m["name"]: m for m in gw.gateway.describe()["models"]}
    models = []
    for name, m in data["models"].items():
        key = sysconf.decrypt(m.get("api_key", ""))
        models.append({"name": name, **{k: m.get(k) for k in gw.CONFIG_FIELDS if k not in ("api_key", "headers")},
                       "headers": masked_headers(m.get("headers")),
                       "enabled": m.get("enabled", True), "api_key": sysconf.mask(key), "has_key": bool(key),
                       "key_is_env": key.startswith("${"), "live": live.get(name)})
    return ok({"stored": stored is not None, "source": gw.gateway.source, "file": str(gw.models_file()),
               "file_exists": gw.models_file().is_file(), "models": models,
               "routes": {t: (data.get("routes") or {}).get(t, []) for t in gw.TASKS},
               "tasks": [{"task": t, "desc": d} for t, d in gw.TASKS.items()], "describe": gw.gateway.describe()})


def _save(cfg: dict, request: Request, action: str, target: str, detail: str = "") -> None:
    names = set(cfg["models"])
    cfg["routes"] = {t: [n for n in (cfg.get("routes") or {}).get(t, []) if n in names] for t in gw.TASKS}
    sysconf.put("models", cfg, me(request)["id"])
    gw.reload()
    sysconf.audit(request, action, target, detail)


def _clean_model(b: dict, old: dict | None) -> dict:
    prov = str(b.get("provider", "")).strip().lower()
    from ..ai.providers import PROVIDERS
    if prov not in PROVIDERS:
        raise ValueError("请选择模型厂商")
    base_url = _validate_base_url(b.get("base_url", ""))
    m = {"provider": prov, "model": str(b.get("model", "")).strip(), "base_url": base_url,
         "vision": bool(b.get("vision", True)), "json_mode": bool(b.get("json_mode", False)),
         "enabled": bool(b.get("enabled", True)), "note": str(b.get("note", "")).strip()[:100],
         "api_version": str(b.get("api_version", "")).strip(), "response_path": str(b.get("response_path", "")).strip()}
    region = str(b.get("region", "") or "").strip()
    if region not in ("", "domestic", "overseas", "local"):
        raise ValueError("模型地区只能是国内、境外或本地部署")
    from ..ai.catalog import default_region
    m["region"] = region or default_region(prov, base_url)
    if not m["model"] and prov not in ("http",):
        raise ValueError("请填写模型名")
    for k, typ, lo, hi in (("timeout", int, 5, 600), ("max_tokens", int, 256, 65536), ("temperature", float, 0, 2),
                           ("price_in", float, 0, 10000), ("price_out", float, 0, 10000)):
        v = b.get(k, "")
        if v in ("", None):
            continue
        v = typ(v)
        if not lo <= v <= hi:
            raise ValueError(f"{k} 应在 {lo}~{hi} 之间")
        m[k] = v
    if "headers" in b:
        if b["headers"] not in (None, ""):
            if not isinstance(b["headers"], dict):
                raise ValueError("headers 必须是 JSON 对象")
            m["headers"] = _encrypt_headers(b["headers"], (old or {}).get("headers"))
    elif old and isinstance(old.get("headers"), dict):
        m["headers"] = dict(old["headers"])
    if "extra_body" in b:
        if b["extra_body"] not in (None, ""):
            if not isinstance(b["extra_body"], dict):
                raise ValueError("extra_body 必须是 JSON 对象")
            _reject_env_in_value(b["extra_body"], "extra_body")
            m["extra_body"] = dict(b["extra_body"])
    elif old and isinstance(old.get("extra_body"), dict):
        m["extra_body"] = dict(old["extra_body"])
    key = str(b.get("api_key", "")).strip()
    if b.get("clear_key"):
        m["api_key"] = ""
    elif key:
        m["api_key"] = _validate_env_ref(key) if key.startswith("${") else sysconf.encrypt(key)
    else:
        old_key = (old or {}).get("api_key", "")
        if old_key and old:
            old_base = str(old.get("base_url") or "").strip()
            old_prov = str(old.get("provider") or "").strip().lower()
            if base_url != old_base or prov != old_prov:
                raise ValueError("修改接口地址或厂商时，请重新填写 API Key")
        m["api_key"] = old_key   # 留空表示不修改
    return m


MASK_PREFIX = "已加密保存"


def _encrypt_headers(new: dict, old: dict | None) -> dict:
    """自定义请求头的值一律加密保存（常放 Authorization、api-key 等密钥）。

    值为空或等于界面上显示的脱敏占位符时，保留原来保存的值；${ENV} 引用原样保存。
    """
    old = old or {}
    out = {}
    for k, v in new.items():
        k, v = str(k).strip(), str(v if v is not None else "").strip()
        if not k:
            continue
        if (not v or v.startswith(MASK_PREFIX)) and k in old:
            out[k] = old[k]
        elif v.startswith("${"):
            out[k] = _validate_env_ref(v)
        elif v.startswith("enc:"):
            out[k] = old.get(k, "")
        else:
            if "${" in v:
                raise ValueError("headers 中仅允许完整填写 ${VAR_NAME} 格式的模型密钥环境变量")
            out[k] = sysconf.encrypt(v)
    return out


def masked_headers(h: dict | None) -> dict:
    """返回给前端的请求头：只显示是否已设置，不返回密钥内容。"""
    out = {}
    for k, v in (h or {}).items():
        v = str(v or "")
        out[k] = v if v.startswith("${") else (f"{MASK_PREFIX}（{sysconf.mask(sysconf.decrypt(v))}）" if v else "")
    return out


@auth.require("super")
async def models_config_save(request: Request):
    name = request.path_params["name"].strip()
    b = await body(request)
    if not re.fullmatch(r"[A-Za-z0-9_\-.]{1,40}", name):
        raise ValueError("模型名称只能用字母、数字、下划线、短横线和点，最多 40 个字符")
    with _MODELS_LOCK:
        cfg = _stored_or_empty()
        old = cfg["models"].get(name)
        cfg["models"][name] = _clean_model(b, old)
        if not old:   # 新模型：还没有任何任务使用模型时，自动加入解题和批改
            for t in gw.TASKS:
                if not cfg["routes"].get(t):
                    cfg["routes"][t] = [name]
        m = cfg["models"][name]
        _save(cfg, request, "model_save", name, f'{"新增" if not old else "修改"}：{m["provider"]} / {m["model"]}')
    return ok()


@auth.require("super")
async def models_config_delete(request: Request):
    name = request.path_params["name"]
    with _MODELS_LOCK:
        cfg = _stored_or_empty()
        if name not in cfg["models"]:
            raise LookupError("模型不存在")
        del cfg["models"][name]
        _save(cfg, request, "model_delete", name)
    return ok()


@auth.require("super")
async def models_routes_save(request: Request):
    b = await body(request)
    with _MODELS_LOCK:
        cfg = _stored_or_empty()
        for t in gw.TASKS:
            if isinstance(b.get(t), list):
                unknown = [n for n in b[t] if n not in cfg["models"]]
                if unknown:
                    raise ValueError(f"模型不存在：{', '.join(unknown)}")
                cfg["routes"][t] = list(dict.fromkeys(b[t]))
        _save(cfg, request, "routes_save", "任务路由", "；".join(f"{t}: {' → '.join(cfg['routes'][t]) or '离线'}" for t in gw.TASKS))
    return ok()


@auth.require("super")
async def models_import(request: Request):
    """把 models.json / 环境变量里的现有配置导入网页配置（之后以网页配置为准）。"""
    with _MODELS_LOCK:
        raw = gw.current_raw_config()
        cfg = {"models": {}, "routes": raw.get("routes") or {}}
        for name, m in (raw.get("models") or {}).items():
            if not isinstance(m, dict):
                continue
            m = {k: v for k, v in m.items() if k in gw.CONFIG_FIELDS}
            if m.get("base_url"):
                m["base_url"] = _validate_base_url(str(m["base_url"]))
            if isinstance(m.get("extra_body"), dict):
                _reject_env_in_value(m["extra_body"], "extra_body")
            key = str(m.get("api_key", "") or "").strip()
            if key.startswith("${"):
                m["api_key"] = _validate_env_ref(key)
            else:
                m["api_key"] = sysconf.encrypt(key) if key else ""
            if isinstance(m.get("headers"), dict):
                m["headers"] = _encrypt_headers(m["headers"], None)
            cfg["models"][name] = m
        _save(cfg, request, "models_import", "模型配置", f"导入 {len(cfg['models'])} 个模型")
    return ok({"models": len(cfg["models"])})


@auth.require("super")
async def models_test(request: Request):
    """测试已保存的模型（name），或测试表单里尚未保存的草稿（draft）。"""
    b = await body(request)
    image = bool(b.get("image", True))
    draft = b.get("draft")
    if isinstance(draft, dict):
        name = str(draft.get("name") or "draft")
        old = (gw.stored_config() or {"models": {}})["models"].get(name)
        m = _clean_model(draft, old)
        raw_key = m.get("api_key", "")
        old_base = str((old or {}).get("base_url") or "").strip()
        old_key = str((old or {}).get("api_key") or "").strip()
        old_hdrs = (old or {}).get("headers") if isinstance((old or {}).get("headers"), dict) else {}
        if m.get("base_url"):
            if isinstance(raw_key, str) and raw_key.startswith("${"):
                if not (old and old_base == m["base_url"] and old_key == raw_key):
                    raise ValueError("测试草稿时不允许将环境变量密钥发送到新的自定义地址，请先保存或留空使用默认地址")
            if isinstance(m.get("headers"), dict):
                for hk, hv in m["headers"].items():
                    if isinstance(hv, str) and hv.startswith("${"):
                        if not (old and old_base == m["base_url"] and old_hdrs.get(hk) == hv):
                            raise ValueError("测试草稿时不允许将环境变量请求头发送到新的自定义地址，请先保存或留空使用默认地址")
        m["api_key"] = sysconf.decrypt(raw_key)
        if isinstance(m.get("headers"), dict):
            m["headers"] = {k: sysconf.decrypt(str(v)) for k, v in m["headers"].items()}
        m.pop("note", None)
        m["enabled"] = True
        g = gw.Gateway.from_dict({"models": {name: m}, "routes": {}}, "草稿")
        return ok(await run_in_threadpool(g.test, name, image))
    return ok(await run_in_threadpool(gw.gateway.test, str(b.get("name", "")), image))


@auth.require("super")
async def models_reload(request: Request):
    sysconf.clear_cache()
    g = await run_in_threadpool(gw.reload)
    return ok({"models": len(g.models), "source": g.source})


@auth.require("super", "admin")
async def models_usage(request: Request):
    u = me(request)
    if u["role"] == "super":
        acting = auth.acting_admin(u, request)
        if acting:
            u = acting
    divs = None
    if u["role"] != "super":
        divs = auth.log_division_scope(u)          # v1.1 T14：学部负责人只看本学部的用量
    days = max(1, min(3650, int(request.query_params.get("days") or 30)))
    since = db.now() - 86400 * days
    cond, args = ("AND school_id=?", [u["school_id"]]) if u["role"] != "super" else ("", [])
    if divs is not None:
        cond += f" AND division_id IN ({','.join('?' * len(divs))})"
        args += divs
    rows = db.q(f"""SELECT model_name, task, COUNT(*) AS calls, SUM(ok) AS ok_calls, AVG(latency_ms) AS avg_ms,
                   SUM(input_tokens) AS tin, SUM(output_tokens) AS tout, SUM(cost) AS cost
                   FROM llm_calls WHERE ts>=? AND task!='test' {cond} GROUP BY model_name, task ORDER BY calls DESC""", since, *args)
    by_task = db.q(f"""SELECT task, COUNT(*) AS calls, SUM(ok) AS ok_calls,
                      SUM(input_tokens) AS tin, SUM(output_tokens) AS tout, SUM(cost) AS cost
                      FROM llm_calls WHERE ts>=? AND task!='test' {cond} GROUP BY task ORDER BY calls DESC""", since, *args)
    by_school = []
    if u["role"] == "super":
        by_school = db.q("""SELECT COALESCE(s.name, '未归属') AS school, COUNT(*) AS calls, SUM(l.cost) AS cost FROM llm_calls l
                            LEFT JOIN schools s ON s.id=l.school_id WHERE l.ts>=? AND l.task!='test' GROUP BY l.school_id ORDER BY calls DESC""", since)
    errors = db.q(f"SELECT ts, model_name, task, error FROM llm_calls WHERE ok=0 AND ts>=? {cond} ORDER BY id DESC LIMIT 20", since, *args)
    by_region = db.q(f"SELECT COALESCE(NULLIF(region,''),'未标注') AS region, COUNT(*) AS calls FROM llm_calls WHERE ts>=? AND task!='test' {cond} GROUP BY region", since, *args)
    return ok({"rows": rows, "by_task": by_task, "errors": errors, "by_school": by_school, "by_region": by_region, "division_only": divs is not None})


# ---------------------------------------------------------------- 系统设置、操作日志、系统状态
@auth.require("super")
async def system_get(request: Request):
    return ok(sysconf.system())


@auth.require("super")
async def system_put(request: Request):
    b = await body(request)
    before = sysconf.system()
    after = sysconf.update_system(b, me(request)["id"])
    changed = [k for k in after if after[k] != before.get(k)]
    sysconf.audit(request, "system_update", "系统设置", "、".join(changed) or "无变化")
    return ok(after)


@auth.require("super")
async def audit_list(request: Request):
    p = request.query_params
    conds, args = [], []
    if p.get("action"):
        conds.append("a.action=?")
        args.append(p["action"])
    if p.get("school_id"):
        conds.append("a.school_id=?")
        args.append(int(p["school_id"]))
    if p.get("q"):
        conds.append("(a.user_name LIKE ? OR a.target LIKE ? OR a.detail LIKE ? OR a.ip LIKE ?)")
        args += [f"%{p['q'].strip()}%"] * 4
    if p.get("failed"):
        conds.append("a.ok=0")
    where = ("WHERE " + " AND ".join(conds)) if conds else ""
    size, page = 50, max(1, int(p.get("page") or 1))
    total = db.one(f"SELECT COUNT(*) AS n FROM audit_logs a {where}", *args)["n"]
    rows = db.q(f"""SELECT a.*, s.name AS school_name FROM audit_logs a LEFT JOIN schools s ON s.id=a.school_id {where}
                    ORDER BY a.id DESC LIMIT ? OFFSET ?""", *args, size, (page - 1) * size)
    for r in rows:
        r["action_name"] = sysconf.ACTIONS.get(r["action"], r["action"])
    return ok({"rows": rows, "total": total, "page": page, "size": size, "actions": sysconf.ACTIONS})


def _dir_size(path) -> int:
    total = 0
    if path.exists():
        for f in path.rglob("*"):
            try:
                if f.is_file():
                    total += f.stat().st_size
            except OSError:
                pass
    return total


@auth.require("super")
async def status(request: Request):
    d = settings.data_dir

    def collect():
        dbf = d / "hongbi.db"
        size_db = sum((d / n).stat().st_size for n in ("hongbi.db", "hongbi.db-wal") if (d / n).exists())
        du = shutil.disk_usage(d)
        return {"db_bytes": size_db, "files_bytes": _dir_size(d / "files"), "disk_free": du.free, "disk_total": du.total,
                "db_path": str(dbf)}

    info = await run_in_threadpool(collect)
    import os
    info.update({
        "queue": worker.pending(), "workers": settings.workers, "uptime_s": int(time.time() - STARTED),
        "python": sys.version.split()[0], "os": f"{_pf.system()} {_pf.release()}",
        "data_dir": str(d), "model_source": gw.gateway.source, "models": len(gw.gateway.models),
        "secret_from_env": bool(os.getenv("SECRET_KEY", "").strip()),
        "sessions_active": db.one("SELECT COUNT(*) AS n FROM sessions WHERE expires_at>?", db.now())["n"],
        "submissions_failed": db.one("SELECT COUNT(*) AS n FROM submissions WHERE status='error'")["n"],
        "audit_count": db.one("SELECT COUNT(*) AS n FROM audit_logs")["n"],
    })
    return ok(info)


routes = [
    Route("/api/platform/overview", overview),
    Route("/api/platform/schools", schools_list), Route("/api/platform/schools", schools_create, methods=["POST"]),
    Route("/api/platform/schools/{id:int}", schools_patch, methods=["PATCH"]),
    Route("/api/platform/schools/{id:int}/admins", school_add_admin, methods=["POST"]),
    Route("/api/platform/schools/{id:int}/divisions", school_divisions_get),
    Route("/api/platform/schools/{id:int}/divisions", school_divisions_put, methods=["PUT"]),
    Route("/api/platform/schools/{id:int}/enter", school_enter, methods=["POST"]),
    Route("/api/platform/demo", demo_create, methods=["POST"]),
    Route("/api/platform/users", users_list),
    Route("/api/platform/users/{id:int}", users_patch, methods=["PATCH"]),
    Route("/api/platform/users/{id:int}/password", users_password, methods=["POST"]),
    Route("/api/platform/users/{id:int}/2fa/reset", users_mfa_reset, methods=["POST"]),
    Route("/api/platform/supers", supers_create, methods=["POST"]),
    Route("/api/platform/providers", providers),
    Route("/api/platform/system", system_get), Route("/api/platform/system", system_put, methods=["PUT"]),
    Route("/api/platform/audit", audit_list),
    Route("/api/platform/status", status),
    Route("/api/models", models_get), Route("/api/models/test", models_test, methods=["POST"]),
    Route("/api/models/reload", models_reload, methods=["POST"]), Route("/api/models/usage", models_usage),
    Route("/api/models/config", models_config),
    Route("/api/models/config/import", models_import, methods=["POST"]),
    Route("/api/models/config/routes", models_routes_save, methods=["PUT"]),
    Route("/api/models/config/models/{name}", models_config_save, methods=["PUT"]),
    Route("/api/models/config/models/{name}", models_config_delete, methods=["DELETE"]),
]
