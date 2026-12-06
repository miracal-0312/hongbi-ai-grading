"""接口公共工具。"""
from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse

from .. import auth, db
from ..config import settings
from ..vision import io as vio


def ok(data=None, status: int = 200) -> JSONResponse:
    return JSONResponse(data if data is not None else {"ok": True}, status_code=status)


def pint(request: Request, name: str = "id") -> int:
    return int(request.path_params[name])


def me(request: Request) -> dict:
    return request.state.user


async def body(request: Request) -> dict:
    try:
        b = await request.json()
    except Exception:  # noqa: BLE001
        raise ValueError("请求格式错误")
    if not isinstance(b, dict):
        raise ValueError("请求格式错误")
    return b


async def save_uploads(request: Request) -> list[tuple[str, bytes]]:
    form = await request.form(max_part_size=settings.max_upload_mb * 1024 * 1024)
    files = []
    for f in form.getlist("files"):
        if hasattr(f, "read"):
            files.append((f.filename or "upload", await f.read()))
    if not files:
        raise ValueError("请选择要上传的文件")
    return files


def store_pages(data: bytes, name: str) -> list[str]:
    rels = []
    for img in vio.load_pages(data, name):
        path, rel = db.new_file("raw", "jpg")
        vio.save_jpg(img, path)
        rels.append(rel)
    return rels


def import_students(school_id: int, class_id: int, text: str) -> dict:
    """导入名单：每行 学号,姓名。学号已存在则更新姓名并转入本班。"""
    added, updated = 0, 0
    for raw in str(text or "").splitlines():
        parts = [p.strip() for p in raw.replace("，", ",").replace("\t", ",").split(",") if p.strip()]
        if len(parts) < 2 or parts[0] in ("学号",):
            continue
        no, name = parts[0], parts[1]
        old = db.one("SELECT id FROM students WHERE school_id=? AND student_no=?", school_id, no)
        if old:
            db.update("students", "id=?", (old["id"],), name=name, class_id=class_id)
            updated += 1
        else:
            db.insert("students", school_id=school_id, class_id=class_id, student_no=no, name=name,
                      bind_code=auth.new_code(8, "students", "bind_code"))
            added += 1
    return {"added": added, "updated": updated}


def class_students(class_id: int) -> list[dict]:
    return db.q("""SELECT s.id, s.student_no, s.name, s.bind_code, s.user_id IS NOT NULL AS registered, u.login,
                   (SELECT COUNT(*) FROM parent_links p WHERE p.student_id=s.id) AS parents,
                   (SELECT COUNT(*) FROM submissions x WHERE x.student_id=s.id AND x.status='done') AS exams
                   FROM students s LEFT JOIN users u ON u.id=s.user_id WHERE s.class_id=? ORDER BY s.student_no""", class_id)
