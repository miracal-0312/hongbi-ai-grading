"""HTTP 服务入口：组装各身份的接口、静态页面和图片文件。

    routes/account.py   登录、注册（邀请码）、个人账号
    routes/platform.py  平台管理员：学校、模型、全平台概览
    routes/school.py    学校管理员：班级、教师、学生与家长、全校概览
    routes/teacher.py   教师：班级、考试全流程（学校管理员只读）
    routes/family.py    学生端、家长端
"""
from __future__ import annotations

import contextlib
import logging
import urllib.parse

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, RedirectResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import auth, db, worker
from .ai import gateway as gw
from .config import ROOT, settings
from .routes import account, campus as campus_routes, family, platform, school, teacher

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("hongbi")


_NO_STORE = {"Cache-Control": "no-store, no-cache, must-revalidate, max-age=0", "Pragma": "no-cache"}


async def page_login(request: Request):
    reason = request.query_params.get("reason", "")
    resp = FileResponse(ROOT / "static" / "login.html", headers=_NO_STORE)
    if reason != "conflict":
        old_tok = request.cookies.get("hb_token", "").strip()
        if old_tok:
            db.run("DELETE FROM sessions WHERE token=?", old_tok)
        auth.clear_auth_cookie(resp)
        auth.clear_app_entry_cookie(resp)
    return resp


async def page_app(request: Request):
    tok = request.cookies.get("hb_token", "").strip()
    entry = request.cookies.get("hb_app_entry", "").strip()
    if entry == "1" and tok and auth.user_from_token(tok):
        resp = FileResponse(ROOT / "static" / "app.html", headers=_NO_STORE)
        auth.clear_app_entry_cookie(resp)
        return resp
    if tok:
        db.run("DELETE FROM sessions WHERE token=?", tok)
    target = "/login?reason=refresh" if tok else "/login"
    resp = RedirectResponse(target, status_code=302, headers=_NO_STORE)
    auth.clear_auth_cookie(resp)
    auth.clear_app_entry_cookie(resp)
    return resp


async def root(request: Request):
    return RedirectResponse("/app")


async def healthz(request: Request):
    from starlette.responses import JSONResponse

    return JSONResponse({"ok": True})


@auth.require()
async def serve_file(request: Request):
    """受鉴权保护的文件代理（C-1）：校验登录与资源归属权限后再返回 data/files 内图片。"""
    sub = request.path_params.get("path", "").lstrip("/")
    if not sub or ".." in sub.split("/"):
        return auth.err(404, "文件不存在")
    files_root = (settings.data_dir / "files").resolve()
    fp = (files_root / sub).resolve()
    if files_root not in fp.parents or not fp.is_file():
        return auth.err(404, "文件不存在")
    u = request.state.user
    if not auth.check_file_access(u, f"files/{sub}"):
        return auth.err(403, "没有权限访问该文件")
    return FileResponse(fp, headers={"Cache-Control": "private, max-age=300"})


routes = [
    Route("/", root), Route("/login", page_login), Route("/app", page_app), Route("/healthz", healthz),
    Route("/student", root), Route("/parent", root),
    *account.routes, *platform.routes, *school.routes, *teacher.routes, *family.routes, *campus_routes.routes,
    Route("/files/{path:path}", serve_file),
    Mount("/static", app=StaticFiles(directory=str(ROOT / "static")), name="static"),
]


@contextlib.asynccontextmanager
async def lifespan(app):
    db.conn()
    auth.ensure_super_admin()
    worker.start()
    g = gw.reload()   # 数据库就绪后重新加载，优先使用网页上保存的模型配置
    log.info("模型配置：%s；批改：%s；解题：%s；数据目录：%s", g.source, g.routes.get("grade") or "离线",
             g.routes.get("solve") or "无", settings.data_dir)
    yield


_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline'; "
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com data:; "
    "img-src 'self' data: blob:; "
    "connect-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "frame-ancestors 'none'; "
    "form-action 'self'"
)
_WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


class SecurityMiddleware(BaseHTTPMiddleware):
    """统一安全响应头与基于 Cookie 会话的跨站写请求（CSRF）校验。"""

    async def dispatch(self, request: Request, call_next):
        if request.method in _WRITE_METHODS:
            has_cookie = bool(request.cookies.get("hb_token"))
            has_bearer = bool(request.headers.get("authorization") or request.headers.get("x-token"))
            if has_cookie and not has_bearer:
                sfs = request.headers.get("sec-fetch-site", "").lower()
                if sfs == "cross-site":
                    return auth.err(403, "跨站请求被拒绝")
                host = request.headers.get("host", "").lower()
                origin = request.headers.get("origin", "").strip()
                referer = request.headers.get("referer", "").strip()
                if origin:
                    if urllib.parse.urlparse(origin).netloc.lower() != host:
                        return auth.err(403, "跨站请求被拒绝")
                elif referer:
                    if urllib.parse.urlparse(referer).netloc.lower() != host:
                        return auth.err(403, "跨站请求被拒绝")
        resp = await call_next(request)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        resp.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        resp.headers.setdefault("Content-Security-Policy", _CSP)
        return resp


app = Starlette(routes=routes, lifespan=lifespan, middleware=[Middleware(SecurityMiddleware)])
