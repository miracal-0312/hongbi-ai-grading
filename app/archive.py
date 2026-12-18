"""毕业、归档与个人数据下载包（v1.1 T10）。

- 升学结转把毕业生记为 graduated、写入 graduated_at（v1.1 T4 已有）。
- 每日任务：毕业满一年的学生自动归档；同一届（届别相同）的退学学生一并归档。
- 归档后：学生账号不能登录，家长看不到这个孩子的数据；数据保留，校长、学部负责人可以取消归档或删除。
- 删除：只有校长、本学部负责人可以删除已归档学生（二次确认、写日志），连同答卷、图片、家长绑定、学生账号一起删除。
- 个人数据包：学生本人和家长都可以申请（家长申请孩子的）。后台生成 zip（批改试卷 PDF 带查看人水印、成绩单 CSV、错题本 PDF），
  完成后站内通知；下载链接 7 天内有效，过期自动删除文件。
"""
from __future__ import annotations

import csv
import io
import logging
import secrets
import time
import zipfile

from . import db

log = logging.getLogger("hongbi")
YEAR = 365 * 86400
PACK_DAYS = 7


def migrate(conn) -> None:
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS export_jobs (
        id INTEGER PRIMARY KEY, school_id INTEGER, user_id INTEGER, student_id INTEGER, status TEXT DEFAULT 'pending',
        file TEXT DEFAULT '', token TEXT, error TEXT DEFAULT '', created_at REAL, done_at REAL, expires_at REAL, size INTEGER DEFAULT 0);
    CREATE INDEX IF NOT EXISTS idx_export_user ON export_jobs(user_id);
    """)


# ---------------------------------------------------------------- 归档
def is_archived(student: dict | None) -> bool:
    return bool(student and (student.get("archived_at") or 0))


def archive_students(ids: list[int], now: float | None = None) -> int:
    now = now or db.now()
    n = 0
    for sid in ids:
        st = db.one("SELECT id, user_id, archived_at FROM students WHERE id=?", sid)
        if not st or st["archived_at"]:
            continue
        db.update("students", "id=?", (sid,), archived_at=now)
        if st["user_id"]:                                   # 学生账号立即下线
            db.run("DELETE FROM sessions WHERE user_id=?", st["user_id"])
        n += 1
    return n


def unarchive(sid: int) -> None:
    db.update("students", "id=?", (sid,), archived_at=0)


def auto_archive(now: float | None = None) -> dict:
    """毕业满一年的学生自动归档，同届退学学生一并归档。返回各类数量。"""
    now = now or db.now()
    grads = db.q("""SELECT id, school_id, cohort FROM students WHERE enroll_status='graduated' AND COALESCE(graduated_at,0)>0
                    AND graduated_at<=? AND COALESCE(archived_at,0)=0""", now - YEAR)
    n1 = archive_students([g["id"] for g in grads], now)
    cohorts = {(g["school_id"], g["cohort"]) for g in grads if g.get("cohort")}
    # 已归档毕业生所在届别（包括往年归档的），同届退学学生一并归档
    cohorts |= {(r["school_id"], r["cohort"]) for r in db.q(
        """SELECT DISTINCT school_id, cohort FROM students WHERE enroll_status='graduated' AND COALESCE(archived_at,0)>0
           AND COALESCE(cohort,'')!=''""")}
    n2 = 0
    for sch, coh in cohorts:
        ids = [r["id"] for r in db.q("""SELECT id FROM students WHERE school_id=? AND cohort=? AND enroll_status='withdrawn'
                                        AND COALESCE(archived_at,0)=0""", sch, coh)]
        n2 += archive_students(ids, now)
    if n1 or n2:
        log.info("自动归档：毕业满一年 %d 人，同届退学 %d 人", n1, n2)
    return {"graduated": n1, "withdrawn": n2}


def purge_student(sid: int) -> dict:
    """彻底删除一名学生的全部数据（答卷、图片、错题掌握、家长绑定、学生账号）。"""
    st = db.one("SELECT * FROM students WHERE id=?", sid)
    if not st:
        raise LookupError("学生不存在")
    subs = [r["id"] for r in db.q("SELECT id FROM submissions WHERE student_id=?", sid)]
    files: set[str] = set()
    if subs:
        marks = ",".join("?" * len(subs))
        for s in db.q(f"SELECT pages, raw FROM submissions WHERE id IN ({marks})", *subs):
            files |= {p["image"] for p in (s.get("pages") or []) if isinstance(p, dict) and p.get("image")}
            files |= {r for r in (s.get("raw") or []) if isinstance(r, str) and r}
        files |= {r["crop"] for r in db.q(f"SELECT crop FROM items WHERE submission_id IN ({marks}) AND COALESCE(crop,'')!=''", *subs)}
    exp_files = {r["file"] for r in db.q("SELECT file FROM export_jobs WHERE student_id=? AND COALESCE(file,'')!=''", sid)}
    files |= exp_files
    with db.tx():
        if subs:
            marks = ",".join("?" * len(subs))
            db.run(f"DELETE FROM wrong_mastery WHERE item_id IN (SELECT id FROM items WHERE submission_id IN ({marks}))", *subs)
            for t in ("items", "grading_assignments", "problem_items", "regrade_requests"):
                db.run(f"DELETE FROM {t} WHERE submission_id IN ({marks})", *subs)
            db.run(f"DELETE FROM submissions WHERE id IN ({marks})", *subs)
        db.run("DELETE FROM export_jobs WHERE student_id=?", sid)
        db.run("DELETE FROM wrong_mastery WHERE student_id=?", sid)
        db.run("DELETE FROM parent_links WHERE student_id=?", sid)
        db.run("DELETE FROM student_class_history WHERE student_id=?", sid)
        db.run("DELETE FROM exam_candidates WHERE student_id=?", sid)
        if st.get("user_id"):
            db.run("DELETE FROM sessions WHERE user_id=?", st["user_id"])
            db.run("DELETE FROM users WHERE id=? AND role='student'", st["user_id"])
        db.run("DELETE FROM students WHERE id=?", sid)
    db.cleanup_files(files)
    return {"submissions": len(subs), "files": len(files)}


# ---------------------------------------------------------------- 个人数据下载包
def request_pack(user: dict, student_id: int) -> int:
    running = db.one("SELECT id FROM export_jobs WHERE user_id=? AND student_id=? AND status IN ('pending','running')", user["id"], student_id)
    if running:
        raise ValueError("下载包正在生成，完成后会通知你")
    st = db.one("SELECT school_id FROM students WHERE id=?", student_id)
    jid = db.insert("export_jobs", school_id=st["school_id"] if st else None, user_id=user["id"], student_id=student_id, status="pending",
                    token=secrets.token_urlsafe(24), created_at=db.now())
    from . import worker
    worker.enqueue(build_pack, jid)
    return jid


def invalidate_student_packs(student_id: int, user_id: int | None = None) -> int:
    """撤回成绩、改分或家长解绑后立即作废已有个人数据下载包，避免继续下载旧版或越权数据。"""
    cond = "student_id=? AND status IN ('pending','running','done')"
    args: list = [student_id]
    if user_id is not None:
        cond += " AND user_id=?"
        args.append(user_id)
    rows = db.q(f"SELECT id, file FROM export_jobs WHERE {cond}", *args)
    if not rows:
        return 0
    files = {r["file"] for r in rows if r.get("file")}
    ids = [r["id"] for r in rows]
    marks = ",".join("?" * len(ids))
    db.run(f"UPDATE export_jobs SET status='expired', file='', expires_at=0 WHERE id IN ({marks})", *ids)
    if files:
        db.cleanup_files(files)
    return len(ids)


def build_pack(jid: int) -> None:
    from . import auth, campus, render, stats
    with db.tx() as c:
        job = db.one("SELECT * FROM export_jobs WHERE id=?", jid)
        if not job or job.get("status") != "pending":
            return
        cur = c.execute("UPDATE export_jobs SET status='running' WHERE id=? AND status='pending'", (jid,))
        if cur.rowcount != 1:
            return
    try:
        viewer_u = db.one("SELECT * FROM users WHERE id=?", job["user_id"])
        if not viewer_u:
            db.update("export_jobs", "id=?", (jid,), status="expired", error="申请账号已失效", done_at=db.now())
            return
        try:
            auth.check_student(viewer_u, job["student_id"])
        except (PermissionError, LookupError):
            db.update("export_jobs", "id=?", (jid,), status="expired", error="访问权限已撤销", done_at=db.now())
            return
        st = db.one("SELECT * FROM students WHERE id=?", job["student_id"])
        viewer = viewer_u or {}
        wm = f"{viewer.get('name') or viewer.get('login') or ''} {time.strftime('%Y-%m-%d')}"
        subs = db.q("""SELECT s.id, s.total, s.max_total, s.created_at, e.title, e.subject FROM submissions s JOIN exams e ON e.id=s.exam_id
                       WHERE s.student_id=? AND s.published=1 AND s.status='done' ORDER BY s.created_at""", st["id"])
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            rep = io.StringIO()
            w = csv.writer(rep)
            w.writerow(["考试", "学科", "日期", "得分", "满分"])
            for s in subs:
                w.writerow([s["title"], s["subject"] or "", time.strftime("%Y-%m-%d", time.localtime(s["created_at"] or 0)), s["total"], s["max_total"]])
                try:
                    pdf = render.submission_pdf(s["id"], wm)
                    safe = "".join(ch for ch in f"{s['title']}" if ch not in '\\/:*?"<>|')[:40]
                    z.writestr(f"批改试卷/{time.strftime('%Y%m%d', time.localtime(s['created_at'] or 0))}_{safe}_{s['id']}.pdf", pdf)
                except Exception as e:  # noqa: BLE001  个别答卷没有图片时跳过
                    log.warning("下载包：答卷 %s 生成 PDF 失败：%s", s["id"], e)
            z.writestr("成绩单.csv", "﻿" + rep.getvalue())
            prof = stats.student_profile(st["id"], published_only=True)
            wrong = prof.get("wrong") or []
            if wrong:
                enriched = []
                for x in wrong[:200]:
                    q = db.one("SELECT stem, answer, solution, thinking, pitfalls FROM questions WHERE exam_id=? AND qno=?", x["exam_id"], x["qno"]) or {}
                    enriched.append({**x, "stem": q.get("stem") or x.get("stem") or "", "answer": q.get("answer") or "",
                                     "solution": q.get("solution") or [], "thinking": q.get("thinking") or "", "pitfalls": q.get("pitfalls") or "",
                                     "student_answer": "", "feedback": ""})
                z.writestr("错题本（含解析）.pdf", render.wrong_book_pdf(f"{st['name']} 错题本", f"学号：{st['student_no']} · 共 {len(enriched)} 题", enriched, True))
            z.writestr("说明.txt", f"{st['name']}（学号 {st['student_no']}）的个人数据\n生成时间：{time.strftime('%Y-%m-%d %H:%M')}\n"
                                   f"包含：已发布的批改试卷 {len(subs)} 份、成绩单、错题本。\n本文件仅供本人和家长保存，请勿外传。\n")
        path, rel = db.new_file("exports", "zip")
        path.write_bytes(buf.getvalue())
        try:
            auth.check_student(viewer_u, job["student_id"])
            still_ok = True
        except (PermissionError, LookupError):
            still_ok = False
        with db.tx() as c:
            if still_ok:
                cur = c.execute(
                    "UPDATE export_jobs SET status='done', file=?, done_at=?, expires_at=?, size=? WHERE id=? AND status='running'",
                    (rel, db.now(), db.now() + PACK_DAYS * 86400, len(buf.getvalue()), jid),
                )
                committed = cur.rowcount == 1
            else:
                committed = False
        if not committed:
            db.cleanup_files({rel})
            return
        campus.notify(job["user_id"], "export_ready", f"下载包已生成：{st['name']}", f"{PACK_DAYS} 天内可以下载。", "#/account", st["school_id"])
    except Exception as e:  # noqa: BLE001
        log.exception("生成下载包失败")
        db.update("export_jobs", "id=?", (jid,), status="error", error=str(e)[:300], done_at=db.now())


def cleanup_packs(now: float | None = None) -> int:
    now = now or db.now()
    rows = db.q("SELECT id, file FROM export_jobs WHERE status='done' AND expires_at<?", now)
    for r in rows:
        db.cleanup_files({r["file"]} if r["file"] else set())
        db.update("export_jobs", "id=?", (r["id"],), status="expired", file="")
    return len(rows)
