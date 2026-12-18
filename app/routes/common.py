"""接口公共工具。"""
from __future__ import annotations

from starlette.requests import Request
from starlette.responses import JSONResponse

from .. import auth, campus, db
from ..config import settings
from ..vision import io as vio


def ok(data=None, status: int = 200) -> JSONResponse:
    return JSONResponse(data if data is not None else {"ok": True}, status_code=status)


def pint(request: Request, name: str = "id") -> int:
    return int(request.path_params[name])


def internal_csv(text: str, u: dict | None = None) -> str:
    """成绩导出的防扩散标注（v1.1 T22）：表头和表尾加“内部资料，禁止公开”和导出人、时间。"""
    import time as _t
    who = (u or {}).get("name") or ""
    mark = f"内部资料，禁止公开（{who} 导出于 {_t.strftime('%Y-%m-%d %H:%M')}）"
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    return bom + mark + "\r\n" + text.lstrip("\ufeff") + mark + "\r\n"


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


_MAX_UPLOAD_FILES = 100


def csv_cell(v):
    """防止 CSV 公式注入（Excel/WPS 将 = + - @ 开头的单元格当公式执行）。"""
    if isinstance(v, str) and v and v.lstrip()[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + v
    return v


async def save_uploads(request: Request) -> list[tuple[str, bytes]]:
    max_part = settings.max_upload_mb * 1024 * 1024
    max_total = max_part * 4
    form = await request.form(max_files=_MAX_UPLOAD_FILES, max_part_size=max_part)
    files = []
    total = 0
    for f in form.getlist("files"):
        if hasattr(f, "read"):
            if len(files) >= _MAX_UPLOAD_FILES:
                raise ValueError(f"单次最多上传 {_MAX_UPLOAD_FILES} 个文件")
            data = await f.read()
            if len(data) > max_part:
                raise ValueError(f"单个文件不能超过 {settings.max_upload_mb} MB")
            total += len(data)
            if total > max_total:
                raise ValueError(f"单次上传总大小不能超过 {settings.max_upload_mb * 4} MB")
            files.append((f.filename or "upload", data))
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


def import_students(school_id: int, class_id: int, text: str, move: bool = False) -> dict:
    """导入名单：每行 学号,姓名[,证件号[,证件类型]]（证件类型：身份证 / 护照 / 港澳台 / 其他，默认身份证）。

    - 学号不存在：新建档案；
    - 已在本班或未分班：更新姓名、归入本班；
    - 已在别的班：默认不动，列入 conflicts 让操作人核对；move=True（仅学校管理员）时才转入本班。
    """
    from .. import people
    added, updated, moved, conflicts, bad = 0, 0, 0, [], []
    seen = set()
    cls = db.one("SELECT * FROM classes WHERE id=?", class_id)
    type_names = {"身份证": "id_card", "居民身份证": "id_card", "护照": "passport", "港澳台": "hk_mo_tw", "港澳台居民证件": "hk_mo_tw",
                  "其他": "other", **{k: k for k in people.ID_TYPES}}
    for raw in str(text or "").splitlines():
        parts = [p.strip() for p in raw.replace("，", ",").replace("\t", ",").split(",") if p.strip()]
        if not parts or parts[0] in ("学号",):
            continue
        if len(parts) < 2:
            bad.append(raw.strip()[:40])
            continue
        no, name = parts[0][:30], parts[1][:30]
        if no in seen:
            continue
        seen.add(no)
        old = db.one("""SELECT s.id, s.name, s.class_id, s.user_id, s.id_type, s.id_no_hmac, c.name AS class_name FROM students s
                        LEFT JOIN classes c ON c.id=s.class_id WHERE s.school_id=? AND s.student_no=?""", school_id, no)
        idf = {}
        if len(parts) >= 3 and parts[2]:
            id_type = type_names.get(parts[3], "") if len(parts) >= 4 and parts[3] else "id_card"
            if not id_type:
                bad.append(f"{no} {name}：证件类型“{parts[3][:10]}”不认识")
                continue
            try:
                idf = people.id_fields(school_id, id_type, parts[2], exclude_student=old["id"] if old else None)
            except ValueError as e:      # 证件号格式不对或已有档案：这一行不导入，其他行继续（提示里不带证件号）
                bad.append(f"{no} {name}：{e}")
                continue
            if old and idf["id_no_hmac"] == (old.get("id_no_hmac") or "") and idf["id_type"] == (old.get("id_type") or "id_card"):
                idf = {}
        if not old:
            stid = db.insert("students", school_id=school_id, class_id=class_id, student_no=no, name=name,
                             bind_code=auth.new_code(8, "students", "bind_code"),
                             activation_code=auth.new_code(6, "students", "activation_code"), enroll_status="active",
                             cohort=people.cohort_of_class(cls) if cls else 0, entry_year=int(__import__("time").localtime().tm_year), **idf)
            campus.record_class_history(stid, school_id, class_id, no, "入学建档（名单导入）")
            added += 1
        elif old["class_id"] in (None, class_id):
            db.update("students", "id=?", (old["id"],), name=name, class_id=class_id, **idf)
            if old["user_id"] and old["name"] != name:
                db.update("users", "id=?", (old["user_id"],), name=name)
            updated += 1
        elif move:
            db.update("students", "id=?", (old["id"],), name=name, class_id=class_id, **idf)
            db.run("UPDATE submissions SET class_id_snapshot=? WHERE student_id=? AND COALESCE(published,0)=0", class_id, old["id"])
            if old["user_id"] and old["name"] != name:
                db.update("users", "id=?", (old["user_id"],), name=name)
            moved += 1
        else:
            conflicts.append({"student_no": no, "name": name, "current_name": old["name"], "current_class": old["class_name"]})
    return {"added": added, "updated": updated, "moved": moved, "conflicts": conflicts, "bad": bad[:20]}


def class_students(class_id: int) -> list[dict]:
    return db.q("""SELECT s.id, s.student_no, s.name, s.bind_code, s.activation_code, s.user_id IS NOT NULL AS registered, u.login,
                   COALESCE(s.enroll_status,'active') AS enroll_status, s.id_type, s.id_no_last4, s.cohort, s.category, s.entry_year,
                   s.withdrawn_at, s.graduated_at,
                   (SELECT COUNT(*) FROM parent_links p WHERE p.student_id=s.id) AS parents,
                   (SELECT COUNT(*) FROM submissions x WHERE x.student_id=s.id AND x.status='done') AS exams
                   FROM students s LEFT JOIN users u ON u.id=s.user_id WHERE s.class_id=? ORDER BY s.student_no""", class_id)
