"""二次验证（v1.1 T17）：验证器 App 动态码（TOTP，RFC 6238，30 秒、6 位）+ 10 个一次性恢复码。

- 平台管理员和校长必须开启（首次登录后引导绑定，绑定前只能访问绑定页面）；其他教职工可选。
- 动态码输错计入登录限流；恢复码用过即作废；平台管理员可以为他人重置（写操作日志），重置后需要重新绑定。
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import secrets
import struct
import time

from . import db, sysconf

ISSUER = "红笔阅卷"
STEP = 30


class MfaRequired(PermissionError):
    """密码正确，但还需要动态码（wrong=True 表示输入了但不正确）。"""

    def __init__(self, msg: str, wrong: bool = False):
        super().__init__(msg)
        self.wrong = wrong


def enforced() -> bool:
    """是否强制必须开启的账号先绑定（部署时默认强制；环境变量 MFA_ENFORCE=0 可关闭，仅供测试和应急）。"""
    import os
    return os.getenv("MFA_ENFORCE", "1") not in ("0", "false", "no")


def setup_pending(u: dict) -> bool:
    return enforced() and not u.get("totp_enabled") and u.get("role") in ("super", "admin", "teacher") and required(u)


def required(u: dict) -> bool:
    """必须开启二次验证的账号：平台管理员、校长。"""
    if u.get("role") == "super":
        return True
    if u.get("role") in ("admin", "teacher"):
        from . import auth
        if u.get("school_id"):
            s = db.one("SELECT name FROM schools WHERE id=?", u["school_id"])
            if s and str(s["name"]).startswith("【演示】"):       # 演示学校的体验账号不强制
                return False
        return any(r["role_type"] == "principal" for r in auth.user_staff_roles(u))
    return False


def can_use(u: dict) -> bool:
    return u.get("role") in ("super", "admin", "teacher")


def new_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _code(secret: str, counter: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    h = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = h[-1] & 0x0F
    return f"{(struct.unpack('>I', h[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000:06d}"


def totp(secret: str, t: float | None = None) -> str:
    return _code(secret, int((t if t is not None else time.time()) // STEP))


def verify_code_step(secret: str, code: str, t: float | None = None) -> int | None:
    code = "".join(ch for ch in str(code or "") if ch.isdigit())
    if len(code) != 6 or not secret:
        return None
    now = int((t if t is not None else time.time()) // STEP)
    for d in (-1, 0, 1):
        if hmac.compare_digest(_code(secret, now + d), code):
            return now + d
    return None


def verify_code(secret: str, code: str, t: float | None = None) -> bool:
    return verify_code_step(secret, code, t) is not None


def _legacy_hash(code: str) -> str:
    return hashlib.sha256(("hb-recovery:" + code.strip().upper().replace("-", "")).encode()).hexdigest()


def _hash(code: str) -> str:
    norm = code.strip().upper().replace("-", "")
    return "kh:" + sysconf.keyed_hash("mfa_recovery", norm)


def new_recovery() -> tuple[list[str], list[str]]:
    plain = [f"{secrets.token_hex(4).upper()}-{secrets.token_hex(4).upper()}" for _ in range(10)]
    return plain, [_hash(c) for c in plain]


def uri(login: str, secret: str) -> str:
    from urllib.parse import quote
    return f"otpauth://totp/{quote(ISSUER)}:{quote(login)}?secret={secret}&issuer={quote(ISSUER)}&digits=6&period={STEP}"


def qr_png_b64(text: str) -> str:
    import cv2
    q = cv2.QRCodeEncoder.create().encode(text)
    q = cv2.resize(q, (q.shape[1] * 6, q.shape[0] * 6), interpolation=cv2.INTER_NEAREST)
    q = cv2.copyMakeBorder(q, 24, 24, 24, 24, cv2.BORDER_CONSTANT, value=255)
    ok, buf = cv2.imencode(".png", q)
    return base64.b64encode(buf.tobytes()).decode()


def check(u: dict, otp: str | None) -> None:
    """登录时校验：账号已开启二次验证时必须提供动态码或恢复码（防同窗口动态码重放 + 事务内消耗恢复码）。"""
    if not u.get("totp_enabled"):
        return
    otp = str(otp or "").strip()
    if not otp:
        raise MfaRequired("请输入验证器 App 里的 6 位动态码（或一个恢复码）")
    secret = sysconf.decrypt(u.get("totp_secret") or "")
    step = verify_code_step(secret, otp)
    if step is not None:
        with db.tx() as c:
            cur = c.execute(
                "UPDATE users SET totp_last_step=? WHERE id=? AND COALESCE(totp_last_step,0) < ?",
                (step, u["id"], step),
            )
            if cur.rowcount != 1:
                raise MfaRequired("该动态码已使用，请等待下一组动态码后重试", wrong=True)
        return
    h_new = _hash(otp)
    h_old = _legacy_hash(otp)
    with db.tx():
        row = db.one("SELECT totp_recovery FROM users WHERE id=?", u["id"]) or {}
        codes = row.get("totp_recovery")
        codes = json.loads(codes) if isinstance(codes, str) else list(codes or [])
        matched = h_new if h_new in codes else (h_old if h_old in codes else None)
        if matched:
            codes.remove(matched)
            db.update("users", "id=?", (u["id"],), totp_recovery=json.dumps(codes))
            sysconf.audit(u, "mfa_recovery_used", u["login"], f"剩余 {len(codes)} 个恢复码")
            return
    raise MfaRequired("动态码不正确，请核对手机时间后重试", wrong=True)


def start_setup(u: dict) -> dict:
    """生成待确认的新密钥，确认前保持原有二次验证状态不变，避免中途放弃导致降级关闭。"""
    secret = new_secret()
    db.update("users", "id=?", (u["id"],), totp_pending_secret=sysconf.encrypt(secret))
    link = uri(u["login"], secret)
    return {"secret": secret, "uri": link, "qr": qr_png_b64(link)}


def finish_setup(u: dict, code: str) -> list[str]:
    row = db.one("SELECT totp_pending_secret, totp_secret FROM users WHERE id=?", u["id"]) or {}
    raw_enc = row.get("totp_pending_secret") or row.get("totp_secret") or ""
    secret = sysconf.decrypt(raw_enc)
    if not secret:
        raise ValueError("请先生成二维码")
    if not verify_code(secret, code):
        raise ValueError("动态码不正确，请核对手机时间后重试")
    plain, hashed = new_recovery()
    db.update("users", "id=?", (u["id"],), totp_secret=raw_enc, totp_pending_secret="", totp_enabled=1,
              totp_recovery=json.dumps(hashed), totp_bound_at=db.now(), totp_last_step=0)
    return plain


def reset(uid: int) -> None:
    db.update("users", "id=?", (uid,), totp_enabled=0, totp_secret="", totp_pending_secret="",
              totp_recovery="[]", totp_bound_at=None, totp_last_step=0)


def status(u: dict) -> dict:
    row = db.one("SELECT totp_enabled, totp_recovery, totp_bound_at FROM users WHERE id=?", u["id"]) or {}
    codes = row.get("totp_recovery")
    codes = json.loads(codes) if isinstance(codes, str) else (codes or [])
    return {"enabled": bool(row.get("totp_enabled")), "required": required(u), "available": can_use(u),
            "recovery_left": len(codes), "bound_at": row.get("totp_bound_at")}
