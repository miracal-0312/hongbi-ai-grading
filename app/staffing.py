"""教师任教岗位：权限跟着岗位走，不跟着人走（v1.0.3）。

岗位 = 某个班级的「班主任」或「某学科任课」。班级的管理权限、学生数据和考试，都挂在岗位上：
- 岗位换人时，接任者立即拥有该岗位的全部权限，原任者当场失去，什么都带不走；
- 原任者给这个班出的考试随岗位移交：只考这一个班的考试，所有权移交给接任者（暂无接任者时变为“待接手”，
  由学校管理员指定，或在有人接手该岗位时自动交给他）；跨多个班的考试，原任者只保留仍在任教的班级，
  被调离班级的答卷交给该班新任课老师处理（以协同阅卷方式授权）；
- 每次变化都写入任教履历（谁、哪个班、什么岗位、起止时间、原因、操作人）。

所有修改 class_teachers 的地方都要用 `track()` 包起来：先拍快照，改完后比对差异，统一处理履历、考试移交和通知。
"""
from __future__ import annotations

import contextlib
import json

from . import auth, campus, db, subjects


def _positions(rows: list[dict]) -> set[tuple]:
    """把 class_teachers 行展开成岗位集合：('head', class_id, user_id, '') / ('subject', class_id, user_id, 学科)。"""
    out: set[tuple] = set()
    for r in rows:
        if r.get("is_head"):
            out.add(("head", r["class_id"], r["user_id"], ""))
        for s in auth.parse_subjects(r.get("subject")):
            out.add(("subject", r["class_id"], r["user_id"], s))
    return out


def snapshot(class_ids: list[int] | None = None, user_ids: list[int] | None = None) -> dict:
    conds, args = [], []
    if class_ids is not None:
        if not class_ids:
            return {"rows": [], "class_ids": [], "user_ids": user_ids}
        conds.append(f"class_id IN ({','.join('?' * len(class_ids))})")
        args += list(class_ids)
    if user_ids is not None:
        if not user_ids:
            return {"rows": [], "class_ids": class_ids, "user_ids": []}
        conds.append(f"user_id IN ({','.join('?' * len(user_ids))})")
        args += list(user_ids)
    where = " WHERE " + " AND ".join(conds) if conds else ""
    return {"rows": db.q(f"SELECT class_id, user_id, subject, is_head FROM class_teachers{where}", *args),
            "class_ids": class_ids, "user_ids": user_ids}


def _rows_like(snap: dict) -> list[dict]:
    """按同样的范围重新读取当前任教关系。"""
    return snapshot(snap["class_ids"], snap["user_ids"])["rows"]


def _excluded(e: dict) -> set[int]:
    raw = e.get("owner_exclude") or []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "[]")
        except ValueError:
            raw = []
    return {int(x) for x in raw}


def _holder(class_id: int, subject: str, exclude_uid: int | None = None) -> int | None:
    """当前担任 (班级, 学科) 岗位的在职老师；学科为空时取班主任。"""
    for r in db.q("""SELECT ct.user_id, ct.subject, ct.is_head FROM class_teachers ct JOIN users u ON u.id=ct.user_id
                     WHERE ct.class_id=? AND u.status='active' ORDER BY ct.is_head DESC, ct.user_id""", class_id):
        if r["user_id"] == exclude_uid:
            continue
        if subject and subject in auth.parse_subjects(r.get("subject")):
            return r["user_id"]
        if not subject and r.get("is_head"):
            return r["user_id"]
    return None


def _grant_class(exam_id: int, uid: int, class_id: int) -> None:
    """跨班考试：让该班新任课老师以“按班级协同阅卷”的方式处理这个班的答卷。"""
    for g in db.q("SELECT id, scope_values FROM exam_graders WHERE exam_id=? AND user_id=? AND scope_type='classes'", exam_id, uid):
        vals = g.get("scope_values") or []
        if class_id not in vals:
            db.update("exam_graders", "id=?", (g["id"],), scope_values=sorted({*vals, class_id}))
        return
    db.insert("exam_graders", exam_id=exam_id, user_id=uid, scope_type="classes", scope_values=[class_id], created_at=db.now())


def _revoke_class(exam_id: int, uid: int, class_id: int) -> None:
    for g in db.q("SELECT id, scope_type, scope_values FROM exam_graders WHERE exam_id=? AND user_id=?", exam_id, uid):
        if g["scope_type"] == "classes":
            vals = [v for v in (g.get("scope_values") or []) if v != class_id]
            if vals:
                db.update("exam_graders", "id=?", (g["id"],), scope_values=vals)
            else:
                db.run("DELETE FROM exam_graders WHERE id=?", g["id"])


def _hand_over(uid: int, class_id: int, subject: str | None, notes: list[str]) -> None:
    """原任者离开 (班级, 学科) 岗位：他出的、涉及这个班的考试随岗位移交。subject=None 表示他已完全离开这个班。"""
    exams = db.q("SELECT id, title, subject, class_ids, owner_exclude FROM exams WHERE owner_id=? AND school_id=(SELECT school_id FROM classes WHERE id=?)",
                 uid, class_id)
    for e in exams:
        cids = [int(c) for c in (e.get("class_ids") or [])]
        if class_id not in cids:
            continue
        esubj = (e.get("subject") or "").strip()
        if subject is not None and esubj != subject:
            continue
        succ = _holder(class_id, esubj, exclude_uid=uid)
        if len(cids) == 1:
            db.update("exams", "id=?", (e["id"],), owner_id=succ, owner_exclude=[])
            db.run("DELETE FROM exam_graders WHERE exam_id=? AND user_id=?", e["id"], succ or -1)
            notes.append(f"《{e['title']}》移交给 {_name(succ)}" if succ else f"《{e['title']}》待接手")
            if succ:
                campus.notify(succ, "exam_handover", f"考试已移交给你：{e['title']}",
                              "原任课老师已调离，这场考试的答卷、成绩和复核申请现在由你负责。", f"#/exam/{e['id']}/subs", None)
        else:
            ex = _excluded(e) | {class_id}
            remaining = [c for c in cids if c not in ex]
            if not remaining:   # 原任者已离开这场考试的所有班级：整场移交
                new_owner = succ
                # 接任者只拥有他自己任教的班级，其余班级的答卷仍由各班现任老师处理
                taught = {r["class_id"] for r in db.q("SELECT class_id FROM class_teachers WHERE user_id=?", new_owner or -1)}
                db.update("exams", "id=?", (e["id"],), owner_id=new_owner, owner_exclude=sorted(c for c in cids if c not in taught) if new_owner else [])
                if new_owner:
                    db.run("DELETE FROM exam_graders WHERE exam_id=? AND user_id=?", e["id"], new_owner)
                notes.append(f"《{e['title']}》移交给 {_name(new_owner)}" if new_owner else f"《{e['title']}》待接手")
                continue
            db.update("exams", "id=?", (e["id"],), owner_exclude=sorted(ex))
            if succ:
                _grant_class(e["id"], succ, class_id)
            notes.append(f"《{e['title']}》中该班答卷交给 {_name(succ)}" if succ else f"《{e['title']}》中该班答卷待接手")


def _take_over(uid: int, class_id: int, subject: str, notes: list[str]) -> None:
    """有人接手 (班级, 学科) 岗位：该岗位上待接手的考试自动交给他。"""
    for e in db.q("SELECT id, title, subject, class_ids, owner_id, owner_exclude FROM exams WHERE school_id=(SELECT school_id FROM classes WHERE id=?)", class_id):
        cids = [int(c) for c in (e.get("class_ids") or [])]
        if class_id not in cids or (e.get("subject") or "").strip() != subject:
            continue
        if e["owner_id"] is None and len(cids) == 1:
            db.update("exams", "id=?", (e["id"],), owner_id=uid, owner_exclude=[])
            notes.append(f"《{e['title']}》由 {_name(uid)} 接手")
        elif e["owner_id"] not in (None, uid) and class_id in _excluded(e):
            _grant_class(e["id"], uid, class_id)


def _name(uid: int | None) -> str:
    if not uid:
        return "（无）"
    u = db.one("SELECT name FROM users WHERE id=?", uid)
    return u["name"] if u else "（无）"


def commit(before: dict, school_id: int, operator_id: int | None, reason: str = "") -> list[str]:
    """比对快照前后的任教岗位：写履历、移交考试、通知相关老师。返回给操作日志用的说明。"""
    after_rows = _rows_like(before)
    old, new = _positions(before["rows"]), _positions(after_rows)
    removed, added = old - new, new - old
    now = db.now()
    notes: list[str] = []
    for kind, cid, uid, subj in sorted(removed, key=str):
        db.run("""UPDATE teacher_positions SET end_ts=?, end_reason=?, end_by=?
                  WHERE user_id=? AND class_id=? AND position=? AND subject=? AND end_ts=0""",
               now, reason[:100], operator_id, uid, cid, kind, subj)
        if kind == "subject":
            _hand_over(uid, cid, subj, notes)
        elif kind == "head":
            c = db.one("SELECT name FROM classes WHERE id=?", cid)
            campus.notify(uid, "position", f"你已不再担任{(c or {}).get('name', '')}班主任",
                          "班主任权限已交给接任者。", "", school_id)
    # 完全离开某个班的老师：他出的、涉及这个班的其余考试也一并移交
    still_in = {(r["user_id"], r["class_id"]) for r in after_rows}
    for uid, cid in {(r["user_id"], r["class_id"]) for r in before["rows"]} - still_in:
        _hand_over(uid, cid, None, notes)
        for g in db.q("SELECT DISTINCT exam_id FROM exam_graders WHERE user_id=?", uid):
            _revoke_class(g["exam_id"], uid, cid)
    for kind, cid, uid, subj in sorted(added, key=str):
        db.insert("teacher_positions", school_id=school_id, user_id=uid, class_id=cid, position=kind, subject=subj,
                  subject_id=subjects.id_of(school_id, subj) if subj else None, start_ts=now, start_reason=reason[:100], start_by=operator_id, end_ts=0)
        if kind == "subject":
            _take_over(uid, cid, subj, notes)
        else:
            c = db.one("SELECT name FROM classes WHERE id=?", cid)
            campus.notify(uid, "position", f"你已被任命为{(c or {}).get('name', '')}班主任",
                          "可以在“我的班级”里管理本班名单、学籍和家长绑定。", f"#/class/{cid}", school_id)
    return notes


@contextlib.contextmanager
def track(school_id: int, operator_id: int | None, reason: str = "", class_ids: list[int] | None = None,
          user_ids: list[int] | None = None, out: list | None = None):
    """with staffing.track(...)：在块内修改 class_teachers，退出时统一处理岗位变化。"""
    before = snapshot(class_ids, user_ids)
    yield before
    notes = commit(before, school_id, operator_id, reason)
    if out is not None:
        out.extend(notes)


def close_class(class_id: int, operator_id: int | None, reason: str = "班级删除") -> None:
    """班级被删除：结束该班所有在任岗位的履历（不移交考试，考试仍归原出卷人）。"""
    db.run("UPDATE teacher_positions SET end_ts=?, end_reason=?, end_by=? WHERE class_id=? AND end_ts=0",
           db.now(), reason, operator_id, class_id)


def owner_excluded(e: dict) -> set[int]:
    """出卷人已调离、不能再访问的班级。"""
    return _excluded(e)


def history(school_id: int, user_id: int | None = None, class_id: int | None = None) -> list[dict]:
    conds, args = ["p.school_id=?"], [school_id]
    if user_id:
        conds.append("p.user_id=?")
        args.append(user_id)
    if class_id:
        conds.append("p.class_id=?")
        args.append(class_id)
    return db.q(f"""SELECT p.*, u.name AS teacher_name, c.name AS class_name, sb.name AS start_by_name, eb.name AS end_by_name
                    FROM teacher_positions p
                    LEFT JOIN users u ON u.id=p.user_id LEFT JOIN classes c ON c.id=p.class_id
                    LEFT JOIN users sb ON sb.id=p.start_by LEFT JOIN users eb ON eb.id=p.end_by
                    WHERE {' AND '.join(conds)} ORDER BY p.start_ts DESC, p.id DESC LIMIT 300""", *args)
