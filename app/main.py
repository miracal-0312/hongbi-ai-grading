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

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import FileResponse, RedirectResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import auth, db, worker
from .ai import gateway as gw
from .config import ROOT, settings
from .routes import account, family, platform, school, teacher

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("hongbi")


async def page_login(request: Request):
    return FileResponse(ROOT / "static" / "login.html")


async def page_app(request: Request):
    return FileResponse(ROOT / "static" / "app.html")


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
    *account.routes, *platform.routes, *school.routes, *teacher.routes, *family.routes,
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


app = Starlette(routes=routes, lifespan=lifespan)
