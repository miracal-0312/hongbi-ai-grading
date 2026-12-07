"""备份与恢复接口（v1.1 T11）。设置只有平台管理员能改；立即备份、查看记录、恢复：平台管理员，以及“每校一套”部署（系统里只有一所学校）时的校长。"""
from __future__ import annotations

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.routing import Route

from .. import auth, backup, db, sysconf
from .common import body, me, ok


def _can_operate(request: Request) -> None:
    check_operator(request.state.real_user)


def can_operate(u: dict) -> bool:
    try:
        check_operator(u)
        return True
    except PermissionError:
        return False


def check_operator(u: dict) -> None:
    if u["role"] == "super":
        return
    if u["role"] in ("admin", "teacher") and auth.staff_capabilities(u)["is_principal"]:
        if not u.get("school_id"):
            raise PermissionError("仅平台管理员或校长可以操作备份")
        sch = db.one("SELECT id, name, status FROM schools WHERE id=?", u["school_id"])
        if not sch or sch["status"] != "active" or str(sch["name"] or "").startswith("【演示】"):
            raise PermissionError("演示学校或停用学校不能操作平台备份与恢复")
        # 只要服务器中存在多所学校（含停用学校或演示学校），即视为多校部署，仅平台管理员可操作
        n = db.one("SELECT COUNT(*) AS n FROM schools")["n"]
        if n <= 1:
            return
        raise PermissionError("这台服务器上有多所学校，备份与恢复由平台管理员操作")
    raise PermissionError("仅平台管理员或校长可以操作备份")


@auth.require("super")
async def settings_get(request: Request):
    return ok(backup.public_settings())


@auth.require("super")
async def settings_put(request: Request):
    b = await body(request)
    s = backup.save_settings(b, me(request)["id"])
    sysconf.audit(request, "backup_settings", s.get("target", ""), f"{'开启' if s['enabled'] else '关闭'}定时备份 · {s['frequency']} · 保留 {s['keep']} 份")
    return ok(s)


@auth.require("super")
async def settings_test(request: Request):
    """测试存储位置：写入、读回、删除一个小文件，并校验备份密码。"""
    def _t():
        s = backup.settings()
        t = backup.make_target(s)
        t.put("hongbi-test.txt", b"ok")
        assert t.get("hongbi-test.txt") == b"ok"
        t.delete("hongbi-test.txt")
        backup._cipher_for(t, s["backup_password"], create=True)
        return t.label
    try:
        label = await run_in_threadpool(_t)
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"测试失败：{e}") from e
    return ok({"ok": True, "target": label})


@auth.require("super", "admin", "teacher")
async def overview(request: Request):
    _can_operate(request)
    s = backup.public_settings()
    rows = db.q("SELECT * FROM backups ORDER BY id DESC LIMIT 30")
    return ok({"settings": {k: s[k] for k in ("enabled", "frequency", "hour", "keep", "target")}, "configured": s["has_backup_password"],
               "history": rows, "can_configure": request.state.real_user["role"] == "super"})


@auth.require("super", "admin", "teacher")
async def run_now(request: Request):
    _can_operate(request)
    r = await run_in_threadpool(backup.run_backup, "manual", request.state.real_user["id"])
    sysconf.audit(request, "backup_run", r["stamp"], f"图片 {r['files_total']} 个（新增 {r['files_new']}）")
    return ok(r)


@auth.require("super", "admin", "teacher")
async def snapshots(request: Request):
    _can_operate(request)
    try:
        return ok(await run_in_threadpool(backup.list_snapshots))
    except Exception as e:  # noqa: BLE001
        raise ValueError(f"读取备份列表失败：{e}") from e


@auth.require("super", "admin", "teacher")
async def restore(request: Request):
    _can_operate(request)
    b = await body(request)
    if str(b.get("confirm") or "").strip() != "确认恢复":
        raise ValueError("请输入“确认恢复”")
    u = request.state.real_user
    r = await run_in_threadpool(backup.restore, str(b.get("stamp") or ""), u["id"])
    # 数据库已经换成快照里的内容：补记恢复前的自动备份和这次恢复
    db.insert("backups", kind="pre_restore", status="done", stamp=r["pre_backup"], started_at=db.now(), finished_at=db.now(), by_user=u["id"])
    sysconf.audit(request, "backup_restore", r["stamp"], f"恢复前已自动备份 {r['pre_backup']}；写回图片 {r['files_written']} 个{('；' + r['note']) if r['note'] else ''}")
    return ok(r)


routes = [
    Route("/api/platform/backup/settings", settings_get), Route("/api/platform/backup/settings", settings_put, methods=["PUT"]),
    Route("/api/platform/backup/test", settings_test, methods=["POST"]),
    Route("/api/backup", overview), Route("/api/backup/run", run_now, methods=["POST"]),
    Route("/api/backup/snapshots", snapshots), Route("/api/backup/restore", restore, methods=["POST"]),
]
