"""历史考试的班级快照（v1.1 T8）。

答卷关联学生时记下学生当时所在的班级（`submissions.class_id_snapshot`）。班均、班排、按班筛选都按快照班级算，
学生转班、升学后，旧考试的班级统计不变。

SQL 里统一用 `COALESCE(x.class_id_snapshot, st.class_id)`：快照为空（还没关联学生）时退回学生当前班级。
"""
from __future__ import annotations

from . import db


def class_now(student_id: int | None) -> int | None:
    if not student_id:
        return None
    r = db.one("SELECT class_id FROM students WHERE id=?", student_id)
    return r["class_id"] if r else None


def fields_for(sub: dict, student_id: int | None) -> dict:
    """答卷（重新）关联学生时要写入的快照字段：同一个学生已经有快照的保留，换了学生或第一次关联时取学生当前班级。"""
    if not student_id:
        return {"class_id_snapshot": None, "snapshot_uncertain": 0}
    if sub.get("student_id") == student_id and sub.get("class_id_snapshot"):
        return {}
    return {"class_id_snapshot": class_now(student_id), "snapshot_uncertain": 0}


def migrate(conn) -> None:
    """回填：按学籍履历找答卷上传时学生所在的班级；找不到履历的用当前班级并标记“不确定”。可重复执行。"""
    have = {r["name"] for r in conn.execute("PRAGMA table_info(submissions)")}
    if "class_id_snapshot" not in have:
        conn.execute("ALTER TABLE submissions ADD COLUMN class_id_snapshot INTEGER")
    if "snapshot_uncertain" not in have:
        conn.execute("ALTER TABLE submissions ADD COLUMN snapshot_uncertain INTEGER DEFAULT 0")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sub_snapshot ON submissions(class_id_snapshot)")
    rows = conn.execute("""SELECT x.id, x.student_id, x.created_at, st.class_id FROM submissions x JOIN students st ON st.id=x.student_id
                           WHERE x.class_id_snapshot IS NULL AND x.student_id IS NOT NULL""").fetchall()
    for r in rows:
        h = conn.execute("""SELECT class_id FROM student_class_history WHERE student_id=? AND created_at<=? AND class_id IS NOT NULL
                            ORDER BY created_at DESC, id DESC LIMIT 1""", (r["student_id"], r["created_at"] or 0)).fetchone()
        if h:
            conn.execute("UPDATE submissions SET class_id_snapshot=?, snapshot_uncertain=0 WHERE id=?", (h["class_id"], r["id"]))
        else:
            conn.execute("UPDATE submissions SET class_id_snapshot=?, snapshot_uncertain=1 WHERE id=?", (r["class_id"], r["id"]))


def report(school_id: int) -> dict:
    """迁移报告：快照班级不确定的答卷数量。"""
    n = db.one("""SELECT COUNT(*) AS n FROM submissions x JOIN exams e ON e.id=x.exam_id
                  WHERE e.school_id=? AND x.snapshot_uncertain=1""", school_id)["n"]
    return {"uncertain": n}
