"""系统级配置与操作日志。

- 系统设置（站点名、注册开关、登录有效期）和模型配置存在 settings 表里，平台管理员在网页上修改。
- 模型 API Key 用 Fernet（AES）加密后入库。加密密钥取环境变量 SECRET_KEY；没有设置时自动生成，
  保存在数据目录的 secret.key 里（备份数据库时要一起备份这个文件，否则已保存的密钥无法解密）。
- 操作日志 audit_logs 记录登录、开通/停用学校、账号变更、模型和系统配置修改等关键操作。
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import threading

from . import db

log = logging.getLogger("hongbi.sysconf")

SYSTEM_DEFAULTS = {
    "site_name": "红笔 AI 阅卷",
    "allow_register_teacher": True,
    "allow_register_student": True,
    "allow_register_parent": True,
    "session_days": 14,
    "idle_minutes": 30,                # 未勾选“保持登录”时，闲置多久自动退出（分钟），0 表示不限
    "allow_remember": True,            # 登录页是否显示“保持登录”选项
    "notice": "",                      # 登录页公告，可留空
}

_cache: dict[str, object] = {}
_lock = threading.Lock()


# ---------------------------------------------------------------- settings 表
def get(key: str, default=None):
    with _lock:
        if key in _cache:
            return _cache[key]
    row = db.one("SELECT value FROM settings WHERE key=?", key)
    val = json.loads(row["value"]) if row else default
    with _lock:
        _cache[key] = val
    return val


def put(key: str, value, user_id: int | None = None) -> None:
    db.run("INSERT INTO settings (key, value, updated_at, updated_by) VALUES (?,?,?,?) "
           "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
           key, json.dumps(value, ensure_ascii=False), db.now(), user_id)
    with _lock:
        _cache[key] = value


def clear_cache() -> None:
    with _lock:
        _cache.clear()


def system() -> dict:
    return {**SYSTEM_DEFAULTS, **(get("system") or {})}


def update_system(changes: dict, user_id: int) -> dict:
    cur = system()
    for k, v in changes.items():
        if k not in SYSTEM_DEFAULTS:
            continue
        d = SYSTEM_DEFAULTS[k]
        if isinstance(d, bool):
            v = v in (True, 1, "1", "true", "on", "yes")
        elif isinstance(d, int):
            v = int(v)
            if k == "session_days" and not 1 <= v <= 90:
                raise ValueError("登录有效期请设为 1~90 天")
            if k == "idle_minutes" and not (v == 0 or 5 <= v <= 1440):
                raise ValueError("闲置自动退出时间请设为 5~1440 分钟，0 表示不限")
        else:
            v = str(v).strip()[:200 if k == "site_name" else 500]
        cur[k] = v
    if not cur["site_name"]:
        raise ValueError("站点名称不能为空")
    put("system", cur, user_id)
    return cur


# ---------------------------------------------------------------- 密钥加密
_fernet = None
_key_bytes: bytes | None = None
_cipher_lock = threading.Lock()


def _write_secret_file(path, text: str) -> None:
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.write(fd, text.encode("utf-8"))
    finally:
        os.close(fd)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def _cipher():
    global _fernet, _key_bytes
    if _fernet is not None:
        return _fernet
    with _cipher_lock:
        if _fernet is None:
            from cryptography.fernet import Fernet
            raw = os.getenv("SECRET_KEY", "").strip()
            if not raw:
                path = db.data_path("secret.key")
                if not path.exists():
                    _write_secret_file(path, Fernet.generate_key().decode())
                raw = path.read_text().strip()
            try:
                f = Fernet(raw.encode())
                kb = base64.urlsafe_b64decode(raw.encode())
            except ValueError:   # 任意字符串作为口令：派生成 Fernet 密钥
                kb = hashlib.sha256(raw.encode()).digest()
                f = Fernet(base64.urlsafe_b64encode(kb))
            _key_bytes = kb
            _fernet = f
        return _fernet


def reset_cipher() -> None:
    global _fernet, _key_bytes
    with _cipher_lock:
        _fernet = None
        _key_bytes = None


def keyed_hash(purpose: str, text: str) -> str:
    """带服务器密钥的哈希（HMAC-SHA256），用于证件号等敏感字段查重；没有密钥无法用字典反推原文。"""
    import hmac
    _cipher()
    # 兼容旧版 Fernet._signing_key（前 16 字节），同时避免访问 Rust cryptography 内部私有属性
    signing = (_key_bytes or b"")[:16]
    key = hashlib.sha256(b"hongbi-hmac|" + purpose.encode() + b"|" + signing).digest()
    return hmac.new(key, str(text or "").encode(), hashlib.sha256).hexdigest()


def encrypt(text: str) -> str:
    return "enc:" + _cipher().encrypt(text.encode()).decode() if text else ""


def decrypt(text: str) -> str:
    if not text or not text.startswith("enc:"):
        return text or ""
    try:
        return _cipher().decrypt(text[4:].encode()).decode()
    except Exception:   # 密钥文件丢失或被更换
        log.error("模型 API Key 无法解密：SECRET_KEY 或 secret.key 与保存时不一致")
        return ""


def mask(key: str) -> str:
    if not key:
        return ""
    if key.startswith("${"):
        return key                       # 环境变量引用，原样显示
    return (key[:4] + "…" + key[-4:]) if len(key) > 12 else "已设置"


# ---------------------------------------------------------------- 操作日志
ACTIONS = {
    "login": "登录", "login_failed": "登录失败", "password_change": "修改密码", "register": "注册",
    "school_create": "开通学校", "school_update": "修改学校", "school_admin_add": "添加学校管理员",
    "user_update": "修改账号", "user_password_reset": "重置密码", "super_create": "新增平台管理员",
    "model_save": "保存模型", "model_delete": "删除模型", "routes_save": "修改任务路由", "models_import": "导入模型配置",
    "system_update": "修改系统设置", "demo_create": "生成演示学校",
    "exam_candidates_import": "考号名单", "score_rule_update": "赋分规则", "exam_score_mode": "考试计分方式", "exam_multi_rule": "多选题少选规则", "grading_assign": "阅卷任务分配", "grading_reclaim": "收回阅卷任务", "grading_reassign": "学科组长重新分配阅卷", "problem_mark": "标记问题卷", "problem_resolve": "处理问题卷", "subject_create": "新增学科", "subject_update": "修改学科", "subject_merge": "合并学科", "subject_delete": "删除学科", "school_divisions": "学部与学制", "class_create": "新建班级", "class_update": "修改班级", "class_delete": "删除班级", "class_promote": "学年升学结转", "students_import": "导入名单",
    "scoring_clear_pending": "清空升级前 AI 主观题分数", "school_ai_region": "境外模型开关", "student_create": "新增学生", "student_update": "修改学生", "student_delete": "删除学生", "student_id_view": "查看学生证件号", "student_export": "导出学生名单", "score_export": "导出成绩", "backup_settings": "备份设置", "backup_run": "立即备份", "backup_restore": "恢复备份", "backup_failed": "备份失败", "student_archive": "归档学生", "student_unarchive": "取消归档", "student_purge": "删除学生数据", "export_request": "申请下载包", "export_download": "下载个人数据包", "mfa_enable": "开启二次验证", "mfa_disable": "关闭二次验证", "mfa_reset": "重置二次验证", "mfa_recovery_used": "使用恢复码登录", "mfa_recovery_reset": "重新生成恢复码", "score_remind": "提醒查看成绩", "parent_primary": "设置家长主联系人",
    "teacher_create": "新增教师", "teacher_import": "批量导入教职工", "exam_transfer": "移交考试", "class_promote_undo": "撤销升学结转", "parent_bind": "家长绑定", "teacher_update": "修改教师", "parent_unlink": "解除家长绑定",
    "staff_roles_update": "调整校内职务",
    "exam_delete": "删除考试", "school_enter": "进入学校管理",
    "term_create": "新建学期", "term_update": "修改学期",
    "school_settings_update": "修改学校策略",
    "exam_group_create": "新建统考批次", "exam_group_update": "修改统考批次", "exam_group_delete": "删除统考批次",
    "exam_graders_update": "分配协同阅卷", "regrade_request_handle": "处理判分申诉", "item_score_change": "修改题目分数", "kp_update": "维护知识点库",
}


_RATE_BUCKETS: dict[str, list[float]] = {}
_RATE_LOCK = threading.Lock()


def rate_limited(bucket: str, key: str, limit: int, window: float = 300.0) -> bool:
    import time as _time
    now = _time.monotonic()
    k = f"{bucket}:{key}"
    with _RATE_LOCK:
        ts = [t for t in _RATE_BUCKETS.get(k, ()) if now - t < window]
        if ts:
            _RATE_BUCKETS[k] = ts
        else:
            _RATE_BUCKETS.pop(k, None)
        return len(ts) >= limit


def record_rate(bucket: str, key: str, window: float = 300.0) -> None:
    import time as _time
    now = _time.monotonic()
    k = f"{bucket}:{key}"
    with _RATE_LOCK:
        if len(_RATE_BUCKETS) > 10_000:
            stale = [bk for bk, vals in _RATE_BUCKETS.items() if not vals or now - vals[-1] >= window]
            for bk in stale:
                _RATE_BUCKETS.pop(bk, None)
        _RATE_BUCKETS[k] = [t for t in _RATE_BUCKETS.get(k, ()) if now - t < window] + [now]


def clear_rate(bucket: str, key: str) -> None:
    with _RATE_LOCK:
        _RATE_BUCKETS.pop(f"{bucket}:{key}", None)


def _ip_trusted(ip: str) -> bool:
    """回环地址或 TRUSTED_PROXY_IPS（逗号分隔，可写网段）里的地址视为可信代理。"""
    import ipaddress
    try:
        addr = ipaddress.ip_address(str(ip).strip())
    except ValueError:
        return False
    if addr.is_loopback:
        return True
    for part in os.getenv("TRUSTED_PROXY_IPS", "").split(","):
        p = part.strip()
        if not p:
            continue
        try:
            if addr in ipaddress.ip_network(p, strict=False):
                return True
        except ValueError:
            continue
    return False


def is_trusted_proxy(req) -> bool:
    """仅当直连来源是回环地址或显式配置在 TRUSTED_PROXY_IPS 中的反代时才信任转发头。"""
    peer = req.client.host if getattr(req, "client", None) else ""
    return bool(peer) and _ip_trusted(peer)


def client_ip(req) -> str:
    """客户端真实 IP。

    两层把关，任何一层都不会信任公网直连伪造的 X-Forwarded-For：
    1. uvicorn（--proxy-headers）只对 FORWARDED_ALLOW_IPS 里的代理改写连接地址，默认只信任 127.0.0.1；
    2. 应用层只有在直连来源是回环地址或 TRUSTED_PROXY_IPS 里的代理时才读取 X-Forwarded-For，
       并从右往左跳过可信代理，取第一个不可信的地址（最左边的值可以被客户端随意伪造）。
    千万不要把两者设成 *。
    """
    peer = req.client.host if getattr(req, "client", None) else ""
    raw = req.headers.get("x-forwarded-for", "") if hasattr(req, "headers") else ""
    if raw and is_trusted_proxy(req):
        hops = [h.strip() for h in raw.split(",") if h.strip()]
        for h in reversed(hops):
            if not _ip_trusted(h):
                return h[:64]
        if hops:
            return hops[0][:64]
    return (peer or "")[:64]


import contextvars as _cv
# v1.1 T14：本次请求操作对象所属的学部（auth.check_exam / check_class / check_student 时自动记下）
audit_division: _cv.ContextVar = _cv.ContextVar("audit_division", default=None)


def audit(request_or_user, action: str, target: str = "", detail: str = "", school_id: int | None = None, ok: bool = True,
          division_id: int | None = None) -> None:
    """记录一条操作日志。第一个参数可以是 Request（取当前用户和 IP）或用户 dict。失败不影响业务。"""
    try:
        u, ip = request_or_user, ""
        if hasattr(request_or_user, "state"):
            req = request_or_user
            u = getattr(req.state, "real_user", None) or getattr(req.state, "user", None) or {}
            ip = client_ip(req)
            if school_id is None:
                cur = getattr(req.state, "user", None) or {}
                school_id = cur.get("school_id")
        u = u or {}
        db.insert("audit_logs", ts=db.now(), user_id=u.get("id"), user_name=u.get("name", ""), role=u.get("role", ""),
                  school_id=school_id if school_id is not None else u.get("school_id"),
                  action=action, target=str(target)[:200], detail=str(detail)[:1000], ip=ip, ok=1 if ok else 0,
                  division_id=division_id if division_id is not None else audit_division.get())
    except Exception as e:  # pragma: no cover
        log.warning("操作日志写入失败：%s", e)
