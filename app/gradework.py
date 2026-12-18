"""阅卷协作：按份数分配任务与进度看板（v1.1 T19）、问题卷（v1.1 T20）。

任务分配
- 原有的“按题 × 班级”分配（exam_graders）保持不变。
- 新增“按份数平均分配”：同一道题的答卷平均分给几位老师，每份答卷固定给一位老师（grading_assignments）。
  某道题一旦有按份数的分配，协批老师在这道题上只能看到、只能打分分给自己的答卷；出卷人不受限制。
- 收回：把某位老师还没完成的部分收回，平均分给其他老师；已经打好的分数和归属保留。

问题卷
- 阅卷时可以把某份答卷的某道题标记为问题卷（看不清、扫描错位、疑似雷同、其他），出卷人收到站内消息。
- 出卷人处理：重新上传该生答卷、直接打分、或写明原因后关闭。所有标记和处理写操作日志。
- 有未处理的问题卷时，这份答卷不能发布。
"""
from __future__ import annotations

from . import db, scoring

REASONS = {"blurry": "看不清", "misaligned": "扫描错位", "similar": "疑似雷同", "other": "其他"}
ACTIONS = {"reupload": "重新上传答卷", "graded": "已直接打分", "closed": "关闭"}


def migrate(conn) -> None:
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS grading_assignments (
        id INTEGER PRIMARY KEY, exam_id INTEGER NOT NULL, qno TEXT NOT NULL, submission_id INTEGER NOT NULL,
        grader_id INTEGER NOT NULL, assigned_at REAL, assigned_by INTEGER,
        UNIQUE (exam_id, qno, submission_id));
    CREATE INDEX IF NOT EXISTS idx_ga_grader ON grading_assignments(exam_id, grader_id);
    CREATE TABLE IF NOT EXISTS problem_items (
        id INTEGER PRIMARY KEY, exam_id INTEGER NOT NULL, submission_id INTEGER NOT NULL, item_id INTEGER, qno TEXT,
        reason TEXT, note TEXT DEFAULT '', marked_by INTEGER, marked_at REAL,
        status TEXT DEFAULT 'open', handler_id INTEGER, handled_at REAL, action TEXT DEFAULT '', handle_note TEXT DEFAULT '');
    CREATE INDEX IF NOT EXISTS idx_problem_exam ON problem_items(exam_id, status);
    CREATE INDEX IF NOT EXISTS idx_problem_sub ON problem_items(submission_id, status);
    """)


# ---------------------------------------------------------------- 完成状态
def item_done(it: dict) -> bool:
    """这道题“已打分”：有正式分（主观题须老师打分），并且不在待复核状态。"""
    return scoring.official_score(it) is not None and not (it.get("needs_review") and not it.get("reviewed"))


# ---------------------------------------------------------------- 按份数分配
def assigned_subs(exam_id: int, qno: str, grader_id: int) -> set[int] | None:
    """协批老师在这道题上被分到的答卷；这道题没有按份数分配时返回 None（按原有范围）。"""
    rows = db.q("SELECT submission_id, grader_id FROM grading_assignments WHERE exam_id=? AND qno=?", exam_id, str(qno))
    if not rows:
        return None
    return {r["submission_id"] for r in rows if r["grader_id"] == grader_id}


def _ensure_grader(exam_id: int, uid: int, qno: str) -> None:
    rows = db.q("SELECT id, scope_type, scope_values FROM exam_graders WHERE exam_id=? AND user_id=?", exam_id, uid)
    if any((r["scope_type"] or "all") == "all" for r in rows):
        return
    for r in rows:
        if r["scope_type"] == "questions":
            vals = [str(v) for v in (r["scope_values"] or [])]
            if str(qno) not in vals:
                db.update("exam_graders", "id=?", (r["id"],), scope_values=vals + [str(qno)])
            return
    db.insert("exam_graders", exam_id=exam_id, user_id=uid, scope_type="questions", scope_values=[str(qno)], created_at=db.now())


def _prune_stale_graders(exam_id: int, qno: str, candidate_uids: set[int]) -> None:
    """当老师在这道题上已无任何按份数分配的任务时，从其 exam_graders(scope_type='questions') 中收回该题权限，避免取消或收回后越权。"""
    qn = str(qno)
    for uid in candidate_uids:
        left = db.one("SELECT 1 FROM grading_assignments WHERE exam_id=? AND qno=? AND grader_id=? LIMIT 1", exam_id, qn, uid)
        if left:
            continue
        for r in db.q("SELECT id, scope_type, scope_values FROM exam_graders WHERE exam_id=? AND user_id=?", exam_id, uid):
            if r["scope_type"] == "questions":
                vals = [str(v) for v in (r["scope_values"] or []) if str(v) != qn]
                if vals:
                    db.update("exam_graders", "id=?", (r["id"],), scope_values=vals)
                else:
                    db.run("DELETE FROM exam_graders WHERE id=?", r["id"])


def _split(ids: list[int], graders: list[int]) -> dict[int, list[int]]:
    """按顺序切成连续的几段，份数尽量平均（前面的老师最多多 1 份）。"""
    n, k = len(ids), len(graders)
    out, pos = {}, 0
    for i, g in enumerate(graders):
        size = n // k + (1 if i < n % k else 0)
        out[g] = ids[pos:pos + size]
        pos += size
    return out


LOCK_MSG = "答卷已经分配过，不能再次分配；需要调整时请学科组长重新分配"


def distribute(exam: dict, qno: str, grader_ids: list[int], by: int, reassign: bool = False) -> dict:
    """按份数平均分配一道题的答卷。

    每份答卷只能分配一次（2026-12-08 规则）：reassign=False 时只分配还没分配过的答卷（例如后来补传的），
    已分配的保持不动；全部分配过时报错。reassign=True（学科组长重新分配）时，已打分的保持原归属，其余重新平均。
    """
    graders = list(dict.fromkeys(int(g) for g in grader_ids))
    if not graders:
        raise ValueError("请至少选择一位阅卷老师")
    _check_teachers(exam, graders)
    items = db.q("""SELECT i.*, i.submission_id AS sid FROM items i JOIN submissions s ON s.id=i.submission_id
                    WHERE s.exam_id=? AND s.status='done' AND i.qno=? ORDER BY s.id""", exam["id"], str(qno))
    if not items:
        raise ValueError(f"第 {qno} 题还没有可分配的答卷")
    old = {r["submission_id"]: r["grader_id"] for r in db.q(
        "SELECT submission_id, grader_id FROM grading_assignments WHERE exam_id=? AND qno=?", exam["id"], str(qno))}
    if not reassign:
        fresh = [it["sid"] for it in items if it["sid"] not in old]
        if not fresh:
            raise PermissionError(LOCK_MSG)
        plan = _split(fresh, graders)
        with db.tx():
            for g, sids in plan.items():
                for sid in sids:
                    db.insert("grading_assignments", exam_id=exam["id"], qno=str(qno), submission_id=sid, grader_id=g,
                              assigned_at=db.now(), assigned_by=by)
            for g in graders:
                if g != exam["owner_id"]:
                    _ensure_grader(exam["id"], g, qno)
        return {g: len(s) for g, s in plan.items()}
    keep = {it["sid"]: old[it["sid"]] for it in items if it["sid"] in old and item_done(it)}
    todo = [it["sid"] for it in items if it["sid"] not in keep]
    # 目标：每人总份数尽量相等（已完成的计入各自份数）
    total = len(items)
    target = {g: total // len(graders) + (1 if i < total % len(graders) else 0) for i, g in enumerate(graders)}
    have = {g: sum(1 for v in keep.values() if v == g) for g in graders}
    plan: dict[int, list[int]] = {g: [] for g in graders}
    pos = 0
    for g in graders:
        need = max(0, target[g] - have[g])
        plan[g] = todo[pos:pos + need]
        pos += need
    rest = todo[pos:]
    for i, sid in enumerate(rest):
        plan[graders[i % len(graders)]].append(sid)
    with db.tx():
        # 注意：keep 为空时不能写成 NOT IN (NULL)（结果为 NULL，一行都不删，重新分配会撞唯一约束）
        if keep:
            db.run(f"DELETE FROM grading_assignments WHERE exam_id=? AND qno=? AND submission_id NOT IN ({','.join('?' * len(keep))})",
                   exam["id"], str(qno), *keep)
        else:
            db.run("DELETE FROM grading_assignments WHERE exam_id=? AND qno=?", exam["id"], str(qno))
        for g, sids in plan.items():
            for sid in sids:
                db.insert("grading_assignments", exam_id=exam["id"], qno=str(qno), submission_id=sid, grader_id=g, assigned_at=db.now(), assigned_by=by)
        for g in graders:
            if g != exam["owner_id"]:
                _ensure_grader(exam["id"], g, qno)
        removed_uids = {uid for uid in old.values() if uid != exam["owner_id"]} - set(graders)
        if removed_uids:
            _prune_stale_graders(exam["id"], qno, removed_uids)
    return {g: have[g] + len(plan[g]) for g in graders}


def reclaim(exam: dict, qno: str, from_id: int, to_ids: list[int], by: int) -> dict:
    """收回某位老师在这道题上没完成的答卷，平均分给其他老师；已打的分数保留。"""
    to = [int(t) for t in dict.fromkeys(to_ids) if int(t) != int(from_id)]
    if not to:
        raise ValueError("请选择接手的老师")
    _check_teachers(exam, to)
    rows = db.q("""SELECT g.submission_id, i.score, i.subjective, i.score_source, i.needs_review, i.reviewed FROM grading_assignments g
                   JOIN items i ON i.submission_id=g.submission_id AND i.qno=g.qno
                   WHERE g.exam_id=? AND g.qno=? AND g.grader_id=? ORDER BY g.submission_id""", exam["id"], str(qno), int(from_id))
    undone = [r["submission_id"] for r in rows if not item_done(r)]
    plan = _split(undone, to)
    with db.tx():
        for g, sids in plan.items():
            for sid in sids:
                db.run("UPDATE grading_assignments SET grader_id=?, assigned_at=?, assigned_by=? WHERE exam_id=? AND qno=? AND submission_id=?",
                       g, db.now(), by, exam["id"], str(qno), sid)
        for g in to:
            if g != exam["owner_id"]:
                _ensure_grader(exam["id"], g, qno)
        if int(from_id) != exam["owner_id"]:
            _prune_stale_graders(exam["id"], qno, {int(from_id)})
    return {"moved": len(undone), "kept": len(rows) - len(undone), "to": {g: len(s) for g, s in plan.items()}}


def clear(exam_id: int, qno: str) -> int:
    ex = db.one("SELECT owner_id FROM exams WHERE id=?", exam_id) or {}
    old_uids = {r["grader_id"] for r in db.q(
        "SELECT DISTINCT grader_id FROM grading_assignments WHERE exam_id=? AND qno=?", exam_id, str(qno)
    ) if r["grader_id"] != ex.get("owner_id")}
    with db.tx():
        n = db.one("SELECT COUNT(*) AS n FROM grading_assignments WHERE exam_id=? AND qno=?", exam_id, str(qno))["n"]
        db.run("DELETE FROM grading_assignments WHERE exam_id=? AND qno=?", exam_id, str(qno))
        if old_uids:
            _prune_stale_graders(exam_id, str(qno), old_uids)
    return n


def _check_teachers(exam: dict, ids: list[int]) -> None:
    ok = {r["id"] for r in db.q(f"""SELECT id FROM users WHERE school_id=? AND (role='teacher' OR can_teach=1) AND COALESCE(status,'active')='active'
                                   AND id IN ({','.join('?' * len(ids))})""", exam["school_id"], *ids)}
    bad = [i for i in ids if i not in ok]
    if bad:
        raise ValueError("只能分配给本校在职的老师")


# ---------------------------------------------------------------- 进度看板
def progress(exam: dict, only_grader: int | None = None) -> dict:
    """按题、按阅卷老师统计“已打分 / 应打分”。only_grader：只看这位老师自己的任务。"""
    qs = db.q("SELECT qno, qtype FROM questions WHERE exam_id=? ORDER BY sort, CAST(qno AS INTEGER)", exam["id"])
    items = db.q("""SELECT i.submission_id, i.qno, i.score, i.subjective, i.score_source, i.needs_review, i.reviewed
                    FROM items i JOIN submissions s ON s.id=i.submission_id WHERE s.exam_id=? AND s.status='done'""", exam["id"])
    asg = {(r["qno"], r["submission_id"]): r["grader_id"] for r in db.q(
        "SELECT qno, submission_id, grader_id FROM grading_assignments WHERE exam_id=?", exam["id"])}
    names = {r["id"]: r["name"] for r in db.q("SELECT id, name FROM users WHERE school_id=?", exam["school_id"])}
    by_q: dict[str, dict] = {str(q["qno"]): {"qno": str(q["qno"]), "qtype": q["qtype"], "total": 0, "done": 0,
                                             "ungraded": 0, "split": False} for q in qs}
    by_g: dict[tuple, dict] = {}
    for it in items:
        qn = str(it["qno"])
        if qn not in by_q:
            continue
        g = asg.get((qn, it["submission_id"]))
        if only_grader is not None and g != only_grader:
            continue
        d = item_done(it)
        row = by_q[qn]
        row["total"] += 1
        row["done"] += int(d)
        row["ungraded"] += int(scoring.official_score(it) is None)
        if g is not None:
            row["split"] = True
            row["assigned"] = row.get("assigned", 0) + 1
            k = (g, qn)
            x = by_g.setdefault(k, {"grader_id": g, "name": names.get(g, f"#{g}"), "qno": qn, "total": 0, "done": 0})
            x["total"] += 1
            x["done"] += int(d)
    open_p = db.q("SELECT qno, COUNT(*) AS n FROM problem_items WHERE exam_id=? AND status='open' GROUP BY qno", exam["id"])
    pmap = {str(r["qno"]): r["n"] for r in open_p}
    for qn, row in by_q.items():
        row["problems"] = pmap.get(qn, 0)
        row["unassigned"] = row["total"] - row.get("assigned", 0) if row["split"] else row["total"]
    rows = [r for r in by_q.values() if r["total"]]
    return {"questions": rows, "graders": sorted(by_g.values(), key=lambda x: (x["qno"], x["name"])),
            "total": sum(r["total"] for r in rows), "done": sum(r["done"] for r in rows),
            "ungraded": sum(r["ungraded"] for r in rows), "problems": sum(pmap.values()) if only_grader is None else
            sum(pmap.get(r["qno"], 0) for r in rows)}


# ---------------------------------------------------------------- 问题卷
def open_count(submission_id: int) -> int:
    return db.one("SELECT COUNT(*) AS n FROM problem_items WHERE submission_id=? AND status='open'", submission_id)["n"]


def open_by_submission(exam_id: int) -> dict[int, int]:
    return {r["submission_id"]: r["n"] for r in db.q(
        "SELECT submission_id, COUNT(*) AS n FROM problem_items WHERE exam_id=? AND status='open' GROUP BY submission_id", exam_id)}


def mark(exam: dict, item: dict, reason: str, note: str, uid: int) -> int:
    if reason not in REASONS:
        raise ValueError("请选择问题原因")
    note = str(note or "").strip()[:500]
    if reason == "other" and not note:
        raise ValueError("原因选“其他”时请填写说明")
    if db.one("SELECT id FROM problem_items WHERE item_id=? AND status='open'", item["id"]):
        raise ValueError("这道题已经标记为问题卷，等待出卷人处理")
    return db.insert("problem_items", exam_id=exam["id"], submission_id=item["submission_id"], item_id=item["id"], qno=str(item["qno"]),
                     reason=reason, note=note, marked_by=uid, marked_at=db.now(), status="open")


def resolve(problem: dict, action: str, note: str, uid: int) -> None:
    if action not in ACTIONS:
        raise ValueError("处理方式只能是重新上传答卷、直接打分或关闭")
    note = str(note or "").strip()[:500]
    if action == "closed" and not note:
        raise ValueError("关闭问题卷时请写明原因")
    if action == "graded":
        it = db.one("SELECT * FROM items WHERE id=?", problem["item_id"])
        if not it or scoring.official_score(it) is None:
            raise ValueError("这道题还没有老师打分，请先打分再选“已直接打分”")
    db.update("problem_items", "id=?", (problem["id"],), status="resolved", action=action, handle_note=note, handler_id=uid, handled_at=db.now())


def list_problems(exam_id: int, status: str | None = None, marked_by: int | None = None) -> list[dict]:
    cond, args = "p.exam_id=?", [exam_id]
    if status:
        cond += " AND p.status=?"
        args.append(status)
    if marked_by is not None:
        cond += " AND p.marked_by=?"
        args.append(marked_by)
    rows = db.q(f"""SELECT p.*, st.name AS student_name, st.student_no, mu.name AS marked_name, hu.name AS handler_name
                    FROM problem_items p JOIN submissions s ON s.id=p.submission_id LEFT JOIN students st ON st.id=s.student_id
                    LEFT JOIN users mu ON mu.id=p.marked_by LEFT JOIN users hu ON hu.id=p.handler_id
                    WHERE {cond} ORDER BY p.status='open' DESC, p.id DESC""", *args)
    for r in rows:
        r["reason_label"] = REASONS.get(r["reason"], r["reason"])
        r["action_label"] = ACTIONS.get(r["action"] or "", "")
    return rows
