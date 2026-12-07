"""考号名单（v1.1 T6）。

- 统考批次的各科共用一份考号名单（group_id）；单科考试也可以单独导入（exam_id），单科名单优先。
- 答题卡上涂的 / 二维码里的号码先在考号名单里找学生，找不到再当学号找（没有考号名单的考试与以前一样）。
- 成绩、档案、统计一律按学生档案归集，考号只用于识别。
"""
from __future__ import annotations

import re

from . import db

MAX_ROWS = 5000


def migrate(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS exam_candidates (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        school_id INTEGER NOT NULL,
        group_id INTEGER, exam_id INTEGER,
        exam_no TEXT NOT NULL,
        student_id INTEGER NOT NULL,
        room TEXT DEFAULT '', seat TEXT DEFAULT '',
        created_at REAL, created_by INTEGER)""")
    for name, cols, cond in (("idx_cand_g_no", "group_id, exam_no", "group_id IS NOT NULL"),
                             ("idx_cand_g_st", "group_id, student_id", "group_id IS NOT NULL"),
                             ("idx_cand_e_no", "exam_id, exam_no", "exam_id IS NOT NULL"),
                             ("idx_cand_e_st", "exam_id, student_id", "exam_id IS NOT NULL")):
        conn.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS {name} ON exam_candidates({cols}) WHERE {cond}")


def _scope(exam: dict) -> tuple[str, int] | None:
    """这场考试用哪份考号名单：单科名单 → 所属统考批次的名单 → 没有。"""
    if db.one("SELECT 1 AS x FROM exam_candidates WHERE exam_id=? LIMIT 1", exam["id"]):
        return "exam_id", exam["id"]
    if exam.get("group_id") and db.one("SELECT 1 AS x FROM exam_candidates WHERE group_id=? LIMIT 1", exam["group_id"]):
        return "group_id", exam["group_id"]
    return None


def lookup(exam: dict, number: str) -> int | None:
    """按考号找学生；这场考试没有考号名单或号码不在名单里时返回 None。"""
    sc = _scope(exam)
    if not sc or not number:
        return None
    r = db.one(f"SELECT student_id FROM exam_candidates WHERE {sc[0]}=? AND exam_no=?", sc[1], str(number).strip())
    return r["student_id"] if r else None


def listing(col: str, val: int) -> list[dict]:
    return db.q(f"""SELECT c.exam_no, c.room, c.seat, c.student_id, s.student_no, s.name, cl.name AS class_name
                    FROM exam_candidates c JOIN students s ON s.id=c.student_id LEFT JOIN classes cl ON cl.id=s.class_id
                    WHERE c.{col}=? ORDER BY c.exam_no""", val)


def import_text(school_id: int, col: str, val: int, text: str, user_id: int | None,
                allowed_student_ids: set[int] | None = None) -> dict:
    """导入考号名单（整份替换）：每行 考号,学号[,考场[,座位]]。有任何一行出错就整份不导入，返回出错的行。"""
    rows, errors = [], []
    seen_no, seen_st = {}, {}
    lines = [ln for ln in str(text or "").splitlines() if ln.strip()]
    if len(lines) > MAX_ROWS:
        raise ValueError(f"一次最多导入 {MAX_ROWS} 行")
    for idx, raw in enumerate(lines, 1):
        parts = [p.strip() for p in re.split(r"[,，\t]", raw)]
        if parts[0] in ("考号", "准考证号") or (len(parts) > 1 and parts[1] == "学号"):
            continue
        if len(parts) < 2 or not parts[0] or not parts[1]:
            errors.append({"line": idx, "text": raw.strip()[:60], "reason": "至少需要 考号,学号"})
            continue
        no, sno = parts[0][:30], parts[1][:30]
        if not re.fullmatch(r"[0-9A-Za-z\-]+", no):
            errors.append({"line": idx, "text": raw.strip()[:60], "reason": "考号只能包含数字、字母和短横线"})
            continue
        st = db.one("SELECT id, name, enroll_status FROM students WHERE school_id=? AND student_no=?", school_id, sno)
        if not st:
            errors.append({"line": idx, "text": raw.strip()[:60], "reason": f"学号 {sno} 不存在"})
            continue
        if allowed_student_ids is not None and st["id"] not in allowed_student_ids:
            errors.append({"line": idx, "text": raw.strip()[:60], "reason": f"学号 {sno}（{st['name']}）不在这场考试的班级里"})
            continue
        if no in seen_no:
            errors.append({"line": idx, "text": raw.strip()[:60], "reason": f"考号 {no} 与第 {seen_no[no]} 行重复"})
            continue
        if st["id"] in seen_st:
            errors.append({"line": idx, "text": raw.strip()[:60], "reason": f"学号 {sno} 与第 {seen_st[st['id']]} 行重复"})
            continue
        seen_no[no], seen_st[st["id"]] = idx, idx
        rows.append((no, st["id"], parts[2][:20] if len(parts) > 2 else "", parts[3][:20] if len(parts) > 3 else ""))
    if errors:
        return {"imported": 0, "errors": errors[:50], "error_count": len(errors)}
    if not rows:
        raise ValueError("没有可导入的行")
    now = db.now()
    with db.tx():
        db.run(f"DELETE FROM exam_candidates WHERE {col}=?", val)
        for no, stid, room, seat in rows:
            db.insert("exam_candidates", school_id=school_id, **{col: val}, exam_no=no, student_id=stid, room=room, seat=seat,
                      created_at=now, created_by=user_id)
    return {"imported": len(rows), "errors": [], "error_count": 0, "max_len": max(len(r[0]) for r in rows)}
