"""学校管理：校长（全校）、学部负责人（本学部管理+看成绩）、年级负责人（本年级只读）、备课组长（本年级本学科只读）。

平台管理员带 X-School 头时以该校校长（principal）身份行事，见 auth.acting_admin。
"""
from __future__ import annotations

import csv
import io
import time

from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from .. import auth, campus, db, org, people, scoring, snapshot, staffing, subjects, sysconf
from .common import body, class_students, csv_cell, import_students, internal_csv, me, ok, pint


def _sid(request: Request) -> int:
    return me(request)["school_id"]


def _cap(request: Request) -> dict:
    return auth.staff_capabilities(me(request))


def _require_principal(request: Request) -> None:
    if not _cap(request)["is_principal"]:
        raise PermissionError("仅校长或平台管理员可执行此操作")


def _require_manage(request: Request) -> dict:
    cap = _cap(request)
    if not cap["can_manage_classes"]:
        raise PermissionError("年级负责人和备课组长仅支持查看数据，不可执行管理修改")
    return cap


def _scope_sql(cids: list[int] | None, col: str) -> tuple[str, list]:
    if cids is None:
        return "", []
    if not cids:
        return " AND 1=0", []
    return f" AND {col} IN ({','.join('?' * len(cids))})", list(cids)


def _own_class(request: Request, class_id, manage: bool = False) -> dict:
    u = me(request)
    c = db.one("SELECT * FROM classes WHERE id=? AND school_id=?", int(class_id or 0), _sid(request))
    if not c:
        raise LookupError("班级不存在")
    auth.tag_division(c.get("division_id"))
    allowed = auth.admin_manage_class_ids(u) if manage else auth.school_panel_class_ids(u)
    if allowed is not None and c["id"] not in allowed:
        raise PermissionError("没有权限操作或查看该学部/年级的班级")
    return c


def _require_student_manage(request: Request) -> dict:
    """修改学生信息：校长、学部负责人、年级负责人（v1.1 T5：年级主任可以修改本年级学生）。"""
    cap = _cap(request)
    if not (cap["can_manage_classes"] or cap["grade_scope_ids"]):
        raise PermissionError("备课组长仅支持查看数据，不可修改学生信息")
    return cap


def _own_class_for_students(request: Request, class_id) -> dict:
    c = db.one("SELECT * FROM classes WHERE id=? AND school_id=?", int(class_id or 0), _sid(request))
    if not c:
        raise LookupError("班级不存在")
    auth.tag_division(c.get("division_id"))
    allowed = auth.student_manage_class_ids(me(request))
    if allowed is not None and c["id"] not in allowed:
        raise PermissionError("只能操作自己负责的学部 / 年级的班级")
    return c


def _own_student(request: Request, student_id, manage: bool = False) -> dict:
    u = me(request)
    st = db.one("SELECT * FROM students WHERE id=? AND school_id=?", int(student_id or 0), _sid(request))
    if st and st.get("class_id"):
        auth.tag_division((db.one("SELECT division_id FROM classes WHERE id=?", st["class_id"]) or {}).get("division_id"))
    if not st:
        raise LookupError("学生不存在")
    allowed = auth.student_manage_class_ids(u) if manage else auth.school_panel_class_ids(u)
    if allowed is not None and st["class_id"] not in allowed:
        raise PermissionError("没有权限操作或查看其他学部/年级的学生")
    return st


def staff_scope(u: dict, t: dict) -> str:
    """当前管理者对某位教职工的管理范围。

    full：可以修改账号（停用、改名、重置密码、移交考试）——校长；或对方的任课班级和职务全部在自己负责的学部内，
          或对方是尚未分配任何班级和职务的新教师。
    partial：对方部分任课或职务在自己学部内——只能调整本学部内的任课和职务，不能改账号本身。
    ""：与自己负责的学部无关，或对方是校长 / 学部负责人。
    """
    cap = auth.staff_capabilities(u)
    if cap["is_principal"]:
        return "full"
    divs = cap["manage_divisions"]
    if not divs:
        return ""
    tcap = auth.staff_capabilities(t)
    if tcap["is_principal"] or tcap["manage_divisions"]:
        return ""
    cls_divs = [r["division"] or "" for r in db.q(
        "SELECT c.division FROM class_teachers ct JOIN classes c ON c.id=ct.class_id WHERE ct.user_id=?", t["id"])]
    role_divs = [r.get("division") or "" for r in tcap["roles"]]
    all_divs = cls_divs + role_divs
    if not all_divs:
        return "full"                      # 新教师：还没有任何班级和职务，便于学部负责人分配
    inside = [d for d in all_divs if d in divs]
    if not inside:
        return ""
    return "full" if len(inside) == len(all_divs) else "partial"


def _own_staff(request: Request, uid, manage: bool = False, need: str = "partial") -> dict:
    """获取本校教职工（教师或管理员）。manage=True 时校验管理范围（见 staff_scope）。"""
    u = me(request)
    t = db.one("SELECT * FROM users WHERE id=? AND school_id=? AND role IN ('teacher','admin')", int(uid or 0), _sid(request))
    if not t:
        raise LookupError("教职工不存在")
    if manage:
        _require_manage(request)
        scope = staff_scope(u, t)
        if not scope:
            raise PermissionError("只能管理自己负责学部内的教职工（不能修改校长、其他学部负责人或其他学部的教师）")
        if need == "full" and scope != "full":
            raise PermissionError("这位教师同时在其他学部任课或任职，账号本身（停用、改名、重置密码、移交考试）请由校长处理")
    return t


def _own_teacher(request: Request, uid) -> dict:
    t = _own_staff(request, uid, manage=True)
    if t["role"] != "teacher" and not auth.staff_capabilities(t)["can_teach"]:
        raise ValueError("该账号未开启教师权限")
    return t


def _check_division_value(div: str, cap: dict, sid: int) -> str:
    d = str(div or "").strip()
    names = org.division_names(sid)
    if d and d not in names:
        raise ValueError(f"本校开设的学部只有：{' / '.join(names) or '（未开通）'}")
    if not d and len(names) == 1:      # 单学部学校：不用选学部
        d = names[0]
    if not cap["is_principal"]:
        if not d:
            if len(cap["manage_divisions"]) == 1:
                d = next(iter(cap["manage_divisions"]))
            else:
                raise ValueError("请选择所属学部")
        if d not in cap["manage_divisions"]:
            raise PermissionError("只能在自己负责的学部内操作班级")
    return d


# ---------------------------------------------------------------- 概览
def _filters(request: Request, alias_exam: str = "e") -> tuple[str, list]:
    """概览筛选：学期、时间范围（天）、学科。"""
    p = request.query_params
    conds, args = [], []
    if p.get("term_id"):
        conds.append(f"{alias_exam}.term_id=?")
        args.append(int(p["term_id"]))
    days = int(p.get("days") or 0)
    if days > 0:
        conds.append(f"{alias_exam}.created_at>=?")
        args.append(db.now() - days * 86400)
    if p.get("subject"):
        conds.append(f"{alias_exam}.subject=?")
        args.append(p["subject"])
    return ("".join(" AND " + c for c in conds), args)


@auth.require("admin")
async def overview(request: Request):
    u = me(request)
    sid = _sid(request)
    cap = _cap(request)
    division = request.query_params.get("division", "")
    grade = request.query_params.get("grade", "")
    school = db.one("SELECT * FROM schools WHERE id=?", sid)
    panel_cids = auth.school_panel_class_ids(u)
    ccond, cargs = _scope_sql(panel_cids, "c.id")
    scond, sargs = _scope_sql(panel_cids, "s.class_id")

    fcond, fargs = _filters(request)
    dcond, dargs = (" AND c.division=?", [division]) if division else ("", [])
    gcond, gargs = (" AND c.grade=?", [grade]) if grade else ("", [])

    # 备课组长仅统计所负责学科的答卷；校长/学部/年级负责人统计全科
    sl_cond, sl_args = "", []
    if not cap["is_principal"] and not cap["manage_divisions"] and not cap["grade_scopes"] and cap["subject_lead_scopes"]:
        subjs = sorted({s for _, _, ss in cap["subject_lead_scopes"] for s in auth.parse_subjects(ss)})
        if subjs:
            sl_cond = f" AND e.subject IN ({','.join('?' * len(subjs))})"
            sl_args = subjs
        else:
            sl_cond = " AND 1=0"

    ex_fcond = fcond + sl_cond
    ex_fargs = fargs + sl_args

    classes = db.q(f"""SELECT c.id, c.division, c.name, c.grade, c.archived,
                      (SELECT COUNT(*) FROM students s WHERE s.class_id=c.id) AS students,
                      (SELECT COUNT(*) FROM submissions x JOIN students s ON s.id=x.student_id JOIN exams e ON e.id=x.exam_id
                       WHERE COALESCE(x.class_id_snapshot, s.class_id)=c.id AND x.status='done'{ex_fcond}) AS graded,
                      (SELECT AVG(x.total / NULLIF(x.max_total, 0)) FROM submissions x JOIN students s ON s.id=x.student_id JOIN exams e ON e.id=x.exam_id
                       WHERE COALESCE(x.class_id_snapshot, s.class_id)=c.id AND x.status='done'{ex_fcond}) AS rate
                      FROM classes c WHERE c.school_id=? AND COALESCE(c.archived,0)=0{ccond}{dcond}{gcond} ORDER BY c.division, c.grade, c.name""",
                   *ex_fargs, *ex_fargs, sid, *cargs, *dargs, *gargs)
    overall = db.one(f"""SELECT AVG(x.total / NULLIF(x.max_total, 0)) AS rate, COUNT(*) AS n FROM submissions x
                        JOIN students s ON s.id=x.student_id JOIN exams e ON e.id=x.exam_id LEFT JOIN classes c ON c.id=COALESCE(x.class_id_snapshot, s.class_id)
                        WHERE s.school_id=? AND x.status='done'{scond.replace('s.class_id', 'COALESCE(x.class_id_snapshot, s.class_id)')}{ex_fcond}{dcond}{gcond}""",
                     sid, *sargs, *ex_fargs, *dargs, *gargs)
    by_division = db.q(f"""SELECT COALESCE(NULLIF(c.division,''), '未分学部') AS division,
                          COUNT(DISTINCT c.id) AS classes,
                          (SELECT COUNT(*) FROM students st JOIN classes c2 ON c2.id=st.class_id
                           WHERE c2.school_id=? AND COALESCE(c2.archived,0)=0 AND COALESCE(NULLIF(c2.division,''), '未分学部')=COALESCE(NULLIF(c.division,''), '未分学部'){ccond.replace('c.id', 'c2.id')}) AS students,
                          COUNT(x.id) AS graded,
                          AVG(x.total / NULLIF(x.max_total, 0)) AS rate,
                          AVG(CASE WHEN x.max_total > 0 AND x.total >= 0.6 * x.max_total THEN 1.0 WHEN x.id IS NOT NULL THEN 0.0 END) AS pass_rate,
                          AVG(CASE WHEN x.max_total > 0 AND x.total >= 0.85 * x.max_total THEN 1.0 WHEN x.id IS NOT NULL THEN 0.0 END) AS excellent_rate
                          FROM classes c
                          LEFT JOIN submissions x ON x.class_id_snapshot=c.id AND x.status='done'
                            AND x.exam_id IN (SELECT e.id FROM exams e WHERE e.school_id=?{ex_fcond})
                          WHERE c.school_id=? AND COALESCE(c.archived,0)=0{ccond}
                          GROUP BY COALESCE(NULLIF(c.division,''), '未分学部')
                          ORDER BY division""",
                       sid, *cargs, sid, *ex_fargs, sid, *cargs)
    by_grade = db.q(f"""SELECT COALESCE(NULLIF(c.division,''), '') AS division,
                       COALESCE(NULLIF(c.grade,''), '未标注') AS grade,
                       COUNT(DISTINCT c.id) AS classes,
                       (SELECT COUNT(*) FROM students s2 JOIN classes c3 ON c3.id=s2.class_id WHERE c3.school_id=c.school_id
                        AND COALESCE(c3.archived,0)=0 AND COALESCE(NULLIF(c3.division,''), '')=COALESCE(NULLIF(c.division,''), '')
                        AND COALESCE(NULLIF(c3.grade,''), '未标注')=COALESCE(NULLIF(c.grade,''), '未标注'){ccond.replace('c.id', 'c3.id')}) AS students,
                       COUNT(x.id) AS graded,
                       AVG(x.total / NULLIF(x.max_total, 0)) AS rate,
                       AVG(CASE WHEN x.max_total > 0 AND x.total >= 0.6 * x.max_total THEN 1.0 WHEN x.id IS NOT NULL THEN 0.0 END) AS pass_rate,
                       AVG(CASE WHEN x.max_total > 0 AND x.total >= 0.85 * x.max_total THEN 1.0 WHEN x.id IS NOT NULL THEN 0.0 END) AS excellent_rate
                       FROM classes c
                       LEFT JOIN submissions x ON x.class_id_snapshot=c.id AND x.status='done'
                         AND x.exam_id IN (SELECT e.id FROM exams e WHERE e.school_id=?{ex_fcond})
                       WHERE c.school_id=? AND COALESCE(c.archived,0)=0{ccond}{dcond}
                       GROUP BY COALESCE(NULLIF(c.division,''), ''), COALESCE(NULLIF(c.grade,''), '未标注')
                       ORDER BY division, grade""",
                    *cargs, sid, *ex_fargs, sid, *cargs, *dargs)
    archived_cnt = db.one(f"SELECT COUNT(*) AS n FROM classes c WHERE c.school_id=? AND COALESCE(c.archived,0)=1{ccond}", sid, *cargs)["n"]

    # 近期考试：仅展示当前用户权限可见的考试，并按可见班级统计已批改与得分率
    all_exams = db.q(f"""SELECT e.id, e.school_id, e.title, e.subject, e.created_at, e.class_ids, e.owner_id,
                        u.name AS teacher, u.status AS teacher_status
                        FROM exams e LEFT JOIN users u ON u.id=e.owner_id
                        WHERE e.school_id=?{ex_fcond} ORDER BY e.id DESC LIMIT 60""", sid, *ex_fargs)
    recent_exams = []
    exam_count = 0
    for e in all_exams:
        vis = auth.exam_visible_class_ids(u, e)
        if vis is not None and not vis:
            continue
        exam_count += 1
        if len(recent_exams) >= 10:
            continue
        if vis is None:
            st_row = db.one("""SELECT COUNT(*) AS graded,
                               SUM(CASE WHEN needs_review=1 AND published=0 THEN 1 ELSE 0 END) AS review,
                               AVG(CASE WHEN student_id IS NOT NULL THEN total / NULLIF(max_total, 0) END) AS rate
                               FROM submissions WHERE exam_id=? AND status='done'""", e["id"])
        else:
            vc, va = _scope_sql(vis, "COALESCE(s.class_id_snapshot, st.class_id)")
            st_row = db.one(f"""SELECT COUNT(*) AS graded,
                                SUM(CASE WHEN s.needs_review=1 AND s.published=0 THEN 1 ELSE 0 END) AS review,
                                AVG(s.total / NULLIF(s.max_total, 0)) AS rate
                                FROM submissions s JOIN students st ON st.id=s.student_id
                                WHERE s.exam_id=? AND s.status='done'{vc}""", e["id"], *va)
        recent_exams.append({
            "id": e["id"], "title": e["title"], "subject": e["subject"], "created_at": e["created_at"],
            "teacher": e["teacher"], "teacher_status": e["teacher_status"],
            "graded": st_row["graded"] or 0, "review": st_row["review"] or 0, "rate": st_row["rate"],
        })

    if cap["is_principal"]:
        teacher_cnt = db.one("SELECT COUNT(*) AS n FROM users WHERE school_id=? AND role='teacher'", sid)["n"]
        admin_cnt = db.one("SELECT COUNT(*) AS n FROM users WHERE school_id=? AND role='admin'", sid)["n"]
        student_cnt = db.one("SELECT COUNT(*) AS n FROM students WHERE school_id=?", sid)["n"]
        stu_acc_cnt = db.one("SELECT COUNT(*) AS n FROM users WHERE school_id=? AND role='student'", sid)["n"]
        parents = db.one("SELECT COUNT(DISTINCT p.parent_id) AS n FROM parent_links p JOIN students s ON s.id=p.student_id WHERE s.school_id=?", sid)["n"]
        exam_count = db.one("SELECT COUNT(*) AS n FROM exams WHERE school_id=?", sid)["n"]
        todo = {
            "unassigned": db.one("SELECT COUNT(*) AS n FROM students WHERE school_id=? AND class_id IS NULL", sid)["n"],
            "unregistered": db.one("SELECT COUNT(*) AS n FROM students WHERE school_id=? AND user_id IS NULL", sid)["n"],
            "orphan_exams": db.one("SELECT COUNT(*) AS n FROM exams e LEFT JOIN users u ON u.id=e.owner_id WHERE e.school_id=? AND (u.id IS NULL OR u.status!='active')", sid)["n"],
            "classes_without_head": db.one("""SELECT COUNT(*) AS n FROM classes c WHERE c.school_id=? AND COALESCE(c.archived,0)=0
                                              AND NOT EXISTS (SELECT 1 FROM class_teachers ct JOIN users u ON u.id=ct.user_id
                                                              WHERE ct.class_id=c.id AND ct.is_head=1 AND u.status='active')""", sid)["n"],
            "classes_without_teacher": db.one("SELECT COUNT(*) AS n FROM classes c WHERE c.school_id=? AND NOT EXISTS (SELECT 1 FROM class_teachers ct WHERE ct.class_id=c.id)", sid)["n"],
            "to_review": db.one("SELECT COUNT(*) AS n FROM submissions x JOIN exams e ON e.id=x.exam_id WHERE e.school_id=? AND x.status='done' AND x.needs_review=1 AND x.published=0", sid)["n"],
            "failed": db.one("SELECT COUNT(*) AS n FROM submissions x JOIN exams e ON e.id=x.exam_id WHERE e.school_id=? AND x.status='error'", sid)["n"],
        }
    else:
        tc, ta = _scope_sql(panel_cids, "ct.class_id")
        teacher_cnt = db.one(f"SELECT COUNT(DISTINCT ct.user_id) AS n FROM class_teachers ct JOIN classes c ON c.id=ct.class_id WHERE c.school_id=?{tc}", sid, *ta)["n"]
        admin_cnt = 0
        student_cnt = db.one(f"SELECT COUNT(*) AS n FROM students s WHERE s.school_id=?{scond}", sid, *sargs)["n"]
        stu_acc_cnt = db.one(f"SELECT COUNT(*) AS n FROM students s WHERE s.school_id=? AND s.user_id IS NOT NULL{scond}", sid, *sargs)["n"]
        parents = db.one(f"SELECT COUNT(DISTINCT p.parent_id) AS n FROM parent_links p JOIN students s ON s.id=p.student_id WHERE s.school_id=?{scond}", sid, *sargs)["n"]
        todo = {
            "unassigned": 0,
            "unregistered": db.one(f"SELECT COUNT(*) AS n FROM students s WHERE s.school_id=? AND s.user_id IS NULL{scond}", sid, *sargs)["n"],
            "orphan_exams": 0,
            "classes_without_teacher": db.one(f"SELECT COUNT(*) AS n FROM classes c WHERE c.school_id=?{ccond} AND NOT EXISTS (SELECT 1 FROM class_teachers ct WHERE ct.class_id=c.id)", sid, *cargs)["n"],
            "to_review": db.one(f"SELECT COUNT(*) AS n FROM submissions x JOIN students s ON s.id=x.student_id WHERE s.school_id=?{scond} AND x.status='done' AND x.needs_review=1 AND x.published=0", sid, *sargs)["n"],
            "failed": 0,
        }

    return ok({
        "school": {"id": school["id"], "name": school["name"], "teacher_code": school["teacher_code"] if cap["is_principal"] else ""},
        "scope_level": cap["admin_level"],
        "can_manage_school": cap["can_manage_school"], "is_principal": cap["is_principal"],
        "can_backup": _can_backup(request),
        "can_manage_classes": cap["can_manage_classes"],
        "teachers": teacher_cnt, "admins": admin_cnt,
        "students": student_cnt, "student_accounts": stu_acc_cnt, "parents": parents,
        "exam_count": exam_count,
        "avg_rate": round(overall["rate"], 3) if overall and overall["rate"] is not None else None,
        "graded": overall["n"] if overall else 0,
        "recent_exams": recent_exams, "classes": classes, "todo": todo,
        "by_division": by_division, "by_grade": by_grade, "archived_classes": archived_cnt, "snapshot_uncertain": snapshot.report(sid)["uncertain"] if cap["is_principal"] else 0,
        "divisions": [r["division"] for r in db.q(f"SELECT DISTINCT c.division FROM classes c WHERE c.school_id=? AND COALESCE(c.archived,0)=0{ccond} AND COALESCE(c.division,'')!='' ORDER BY c.division", sid, *cargs)],
        "grades": [r["grade"] for r in db.q(f"SELECT DISTINCT c.grade FROM classes c WHERE c.school_id=? AND COALESCE(c.archived,0)=0{ccond} AND c.grade!='' ORDER BY c.grade", sid, *cargs)],
        "subjects": [r["subject"] for r in db.q("SELECT DISTINCT subject FROM exams WHERE school_id=? AND subject!='' ORDER BY subject", sid)],
        "terms": campus.list_terms(sid),
        "policy": campus.school_policy(sid),
    })


@auth.require("admin")
async def scores_csv(request: Request):
    """按当前管辖范围和筛选条件（学部/年级/学科/时间）导出学生成绩汇总 CSV。"""
    u = me(request)
    sid = _sid(request)
    cap = _cap(request)
    p = request.query_params
    panel_cids = auth.school_panel_class_ids(u)
    ccond, cargs = _scope_sql(panel_cids, "c.id")
    fcond, fargs = _filters(request)
    sl_cond, sl_args = "", []
    if not cap["is_principal"] and not cap["manage_divisions"] and not cap["grade_scopes"] and cap["subject_lead_scopes"]:
        subjs = sorted({s for _, _, ss in cap["subject_lead_scopes"] for s in auth.parse_subjects(ss)})
        if subjs:
            sl_cond = f" AND e.subject IN ({','.join('?' * len(subjs))})"
            sl_args = subjs
        else:
            sl_cond = " AND 1=0"
    ex_fcond, ex_fargs = fcond + sl_cond, fargs + sl_args
    dcond, dargs = (" AND c.division=?", [p["division"]]) if p.get("division") else ("", [])
    gcond, gargs = (" AND c.grade=?", [p["grade"]]) if p.get("grade") else ("", [])
    acond = "" if p.get("include_archived") == "1" else " AND COALESCE(c.archived,0)=0"

    rows = db.q(f"""SELECT s.id, s.student_no, s.name, COALESCE(c.division,'') AS division, COALESCE(c.grade,'') AS grade,
                   COALESCE(c.name,'未分班') AS class_name,
                   COUNT(x.id) AS cnt,
                   AVG(x.total / NULLIF(x.max_total, 0)) AS avg_rate,
                   MAX(x.total / NULLIF(x.max_total, 0)) AS max_rate,
                   MIN(x.total / NULLIF(x.max_total, 0)) AS min_rate
                   FROM students s
                   LEFT JOIN classes c ON c.id=s.class_id
                   LEFT JOIN submissions x ON x.student_id=s.id AND x.status='done'
                     AND x.exam_id IN (SELECT e.id FROM exams e WHERE e.school_id=?{ex_fcond})
                   WHERE s.school_id=?{ccond}{dcond}{gcond}{acond}
                   GROUP BY s.id
                   ORDER BY division, grade, class_name, s.student_no""",
                sid, *ex_fargs, sid, *cargs, *dargs, *gargs)
    buf = io.StringIO()
    buf.write("\ufeff")
    w = csv.writer(buf)
    w.writerow(["学部", "年级", "班级", "学号", "姓名", "参考场次", "平均得分率", "最高得分率", "最低得分率", "最近考试", "最近得分", "最近满分"])
    for r in rows:
        last = db.one(f"""SELECT e.title, x.total, x.max_total FROM submissions x JOIN exams e ON e.id=x.exam_id
                          WHERE x.student_id=? AND x.status='done' AND e.school_id=?{ex_fcond}
                          ORDER BY x.id DESC LIMIT 1""", r["id"], sid, *ex_fargs)
        w.writerow([
            csv_cell(r["division"]), csv_cell(r["grade"]), csv_cell(r["class_name"]), csv_cell(r["student_no"]), csv_cell(r["name"]), r["cnt"] or 0,
            f"{round(r['avg_rate'] * 100, 1)}%" if r["avg_rate"] is not None else "",
            f"{round(r['max_rate'] * 100, 1)}%" if r["max_rate"] is not None else "",
            f"{round(r['min_rate'] * 100, 1)}%" if r["min_rate"] is not None else "",
            csv_cell(last["title"]) if last else "",
            last["total"] if last else "",
            last["max_total"] if last else "",
        ])
    sysconf.audit(request, "score_export", "全校成绩汇总", f"{len(rows)} 行")       # v1.1 T22
    return Response(internal_csv(buf.getvalue(), me(request)).encode("utf-8"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="school_scores.csv"'})


@auth.require("admin")
async def reset_teacher_code(request: Request):
    _require_principal(request)
    db.update("schools", "id=?", (_sid(request),), teacher_code=auth.new_code(6, "schools", "teacher_code"))
    sysconf.audit(request, "school_update", "教师邀请码", "重置")
    return ok()


# ---------------------------------------------------------------- 班级
@auth.require("admin")
async def classes_list(request: Request):
    u = me(request)
    panel_cids = auth.school_panel_class_ids(u)
    ccond, cargs = _scope_sql(panel_cids, "c.id")
    arch_param = request.query_params.get("archived", "0")
    acond = "" if arch_param == "all" else (" AND COALESCE(c.archived,0)=1" if arch_param == "1" else " AND COALESCE(c.archived,0)=0")
    rows = db.q(f"""SELECT c.*, (SELECT COUNT(*) FROM students s WHERE s.class_id=c.id AND COALESCE(s.enroll_status,'active')='active') AS students,
                   (SELECT COUNT(*) FROM students s WHERE s.class_id=c.id AND s.user_id IS NOT NULL AND COALESCE(s.enroll_status,'active')='active') AS registered
                   FROM classes c WHERE c.school_id=?{acond}{ccond} ORDER BY COALESCE(c.archived,0), CASE WHEN COALESCE(c.grade_no,0)>0 THEN c.grade_no ELSE 99 END, c.division, c.name""", _sid(request), *cargs)
    can_mgr = _cap(request)["can_manage_classes"]
    for r in rows:
        r["teachers"] = db.q("""SELECT u.id, u.name, u.status, ct.subject, ct.is_head FROM class_teachers ct JOIN users u ON u.id=ct.user_id
                                WHERE ct.class_id=? ORDER BY ct.is_head DESC, u.id""", r["id"])
        r["head_teacher"] = next((t for t in r["teachers"] if t["is_head"]), None)
        if not can_mgr:
            r["invite_code"] = ""
    return ok(rows)


def _check_class_name(sid: int, name: str, exclude: int = 0) -> str:
    name = name.strip()[:30]
    if not name:
        raise ValueError("请填写班级名称")
    if db.one("SELECT id FROM classes WHERE school_id=? AND lower(trim(name))=lower(?) AND id!=?", sid, name, exclude):
        raise ValueError(f"本校已经有名为“{name}”的班级")
    return name


@auth.require("admin", "teacher")
async def org_summary(request: Request):
    """本校学制、已开通学部和年级选项（建班、设置职务、统考等下拉框用）。"""
    return ok(org.summary(me(request)["school_id"]))


# ---------------------------------------------------------------- 学科设置（v1.1 T15）
def _require_principal_subjects(request: Request) -> dict:
    cap = _cap(request)
    if not cap["is_principal"]:
        raise PermissionError("只有校长可以修改全校学科表")
    return cap


@auth.require("admin")
async def subjects_list(request: Request):
    sid = _sid(request)
    return ok({"subjects": subjects.listing(sid, with_usage=True), "report": subjects.migration_report(sid),
               "can_edit": _cap(request)["is_principal"]})


@auth.require("admin")
async def subjects_create(request: Request):
    _require_principal_subjects(request)
    b = await body(request)
    sid = _sid(request)
    nid = subjects.create(sid, str(b.get("name", "")), b.get("stages") if isinstance(b.get("stages"), list) else [], bool(b.get("is_elective")))
    sysconf.audit(request, "subject_create", str(b.get("name", "")).strip()[:20])
    return ok({"id": nid})


@auth.require("admin")
async def subjects_patch(request: Request):
    _require_principal_subjects(request)
    sid = _sid(request)
    s = db.one("SELECT * FROM subjects WHERE id=? AND school_id=?", pint(request), sid)
    if not s:
        raise LookupError("学科不存在")
    b = await body(request)
    notes = []
    if "name" in b and str(b["name"]).strip() != s["name"]:
        subjects.rename(sid, s["id"], str(b["name"]))
        notes.append(f"改名为 {str(b['name']).strip()}")
    fields = {}
    if "stages" in b and isinstance(b["stages"], list):
        fields["stages"] = ",".join(x for x in ("primary", "junior", "senior") if x in set(b["stages"]))
    if "is_elective" in b:
        fields["is_elective"] = 1 if b["is_elective"] else 0
        notes.append("标为再选科目" if fields["is_elective"] else "取消再选科目")
    if "enabled" in b:
        fields["enabled"] = 1 if b["enabled"] else 0
        notes.append("启用" if fields["enabled"] else "停用")
    if "sort" in b:
        fields["sort"] = int(b["sort"] or 0)
    if b.get("confirm"):            # 迁移时自动新建的学科：确认保留
        fields["needs_review"] = 0
        notes.append("确认保留")
    if fields:
        db.update("subjects", "id=?", (s["id"],), **fields)
    if notes:
        sysconf.audit(request, "subject_update", s["name"], "；".join(notes))
    return ok()


@auth.require("admin")
async def subjects_reorder(request: Request):
    _require_principal_subjects(request)
    sid = _sid(request)
    b = await body(request)
    with db.tx():
        for i, x in enumerate(b.get("ids") or []):
            db.run("UPDATE subjects SET sort=? WHERE id=? AND school_id=?", i, int(x), sid)
    return ok()


@auth.require("admin")
async def subjects_merge(request: Request):
    _require_principal_subjects(request)
    sid = _sid(request)
    b = await body(request)
    src = db.one("SELECT name FROM subjects WHERE id=? AND school_id=?", pint(request), sid)
    dst = subjects.merge(sid, pint(request), int(b.get("into") or 0))
    sysconf.audit(request, "subject_merge", (src or {}).get("name", ""), f"合并到 {dst['name']}")
    return ok()


@auth.require("admin")
async def subjects_delete(request: Request):
    _require_principal_subjects(request)
    sid = _sid(request)
    s = db.one("SELECT name FROM subjects WHERE id=? AND school_id=?", pint(request), sid)
    subjects.delete(sid, pint(request))
    sysconf.audit(request, "subject_delete", (s or {}).get("name", ""))
    return ok()


@auth.require("admin")
async def classes_create(request: Request):
    cap = _require_manage(request)
    b = await body(request)
    sid = _sid(request)
    name = _check_class_name(sid, str(b.get("name", "")))
    gf = org.class_fields(sid, grade=str(b.get("grade", "")), grade_no=b.get("grade_no"), division=str(b.get("division") or ""))
    division = _check_division_value(gf.get("division") or str(b.get("division", "")).strip() or db.infer_division(gf["grade"]), cap, sid)
    gf["division"] = division
    if not gf.get("division_id"):
        dd = org.division_by_name(sid, division)
        gf["division_id"] = dd["id"] if dd else None
    strict = 1 if b.get("strict_roster") else 0
    import re as _re
    m = _re.search(r"[（(]?(\d{1,2})[）)]?\s*班", name)
    cid = db.insert("classes", school_id=sid, name=name, invite_code=auth.new_code(6, "classes", "invite_code"),
                    strict_roster=strict, archived=0, created_at=db.now(), class_no=int(m.group(1)) if m else 0,
                    cohort=people.cohort_of_class({"school_id": sid, **gf}), **gf)
    sysconf.audit(request, "class_create", name, f"{division} {gf['grade']}".strip(), division_id=gf.get("division_id"))
    return ok({"id": cid})


@auth.require("admin")
async def classes_patch(request: Request):
    cap = _require_manage(request)
    c = _own_class(request, pint(request), manage=True)
    b = await body(request)
    fields, notes = {}, []
    if "name" in b:
        fields["name"] = _check_class_name(c["school_id"], str(b["name"]), c["id"])
        notes.append(f"name={fields['name']}")
    if "grade" in b or "grade_no" in b:     # 允许清空年级（清空后学部保持不变）
        gf = org.class_fields(c["school_id"], grade=str(b.get("grade") or ""), grade_no=b.get("grade_no"),
                              division=str(b["division"]) if "division" in b else None)
        if gf.get("division") and gf["division"] != (c.get("division") or ""):
            _check_division_value(gf["division"], cap, c["school_id"])
        fields.update(gf)
        if gf.get("grade_no"):
            fields["cohort"] = people.cohort_of_class({"school_id": c["school_id"], **gf})
        notes.append(f"grade={fields['grade']}")
    if "division" in b and "division" not in fields:
        fields["division"] = _check_division_value(b.get("division", ""), cap, c["school_id"])
        dd = org.division_by_name(c["school_id"], fields["division"])
        fields["division_id"] = dd["id"] if dd else None
        if c.get("grade_no") and dd and not dd["grade_min"] <= c["grade_no"] <= dd["grade_max"]:
            raise ValueError(f"{c.get('grade')}不属于{dd['name']}，请同时修改年级")
        notes.append(f"division={fields['division']}")
    if "strict_roster" in b:
        fields["strict_roster"] = 1 if b["strict_roster"] else 0
        notes.append("仅限名单内注册" if fields["strict_roster"] else "开放班级码自助注册")
    if "archived" in b:
        fields["archived"] = 1 if b["archived"] else 0
        notes.append("归档/毕业" if fields["archived"] else "恢复为在读班级")
    if b.get("reset_code"):
        fields["invite_code"] = auth.new_code(6, "classes", "invite_code")
        notes.append("重置邀请码")
    with db.tx():
        if fields:
            db.update("classes", "id=?", (c["id"],), **fields)
        if "head_teacher_id" in b:
            # 更换班主任：权限留在岗位上交给新班主任；原班主任只保留他在本班的学科任课（选择 leave 时完全离开本班）
            changes: list[str] = []
            with staffing.track(c["school_id"], me(request)["id"], str(b.get("reason") or "更换班主任"), class_ids=[c["id"]], out=changes):
                old_heads = [r["user_id"] for r in db.q("SELECT user_id FROM class_teachers WHERE class_id=? AND is_head=1", c["id"])]
                htid = b.get("head_teacher_id")
                t = None
                if htid:
                    t = _own_staff(request, htid, manage=False)
                    if t["status"] != "active":
                        raise ValueError("这位老师已离职，不能指派为班主任")
                    if t["role"] != "teacher" and not auth.staff_capabilities(t)["can_teach"]:
                        raise ValueError("请先为该负责人开启兼任教师权限，再指派为班主任")
                db.run("UPDATE class_teachers SET is_head=0 WHERE class_id=?", c["id"])
                for oh in old_heads:
                    if t and oh == t["id"]:
                        continue
                    row = db.one("SELECT subject FROM class_teachers WHERE class_id=? AND user_id=?", c["id"], oh)
                    if b.get("old_head_action") == "leave" or not (row and auth.parse_subjects(row["subject"])):
                        db.run("DELETE FROM class_teachers WHERE class_id=? AND user_id=?", c["id"], oh)
                if t:
                    if db.one("SELECT 1 AS x FROM class_teachers WHERE class_id=? AND user_id=?", c["id"], t["id"]):
                        db.run("UPDATE class_teachers SET is_head=1 WHERE class_id=? AND user_id=?", c["id"], t["id"])
                    else:
                        db.insert("class_teachers", class_id=c["id"], user_id=t["id"], subject="", is_head=1)
            notes.append((f"班主任设为 {t['name']}" if t else "取消班主任") + (f"（{'；'.join(changes)}）" if changes else ""))
    if notes:
        sysconf.audit(request, "class_update", c["name"], "；".join(notes))
    return ok()


@auth.require("admin")
async def classes_delete(request: Request):
    """删除班级。班里还有学生时，必须指定 move_to（转入的班级），避免学生变成无人能管的“孤儿”。"""
    _require_manage(request)
    c = _own_class(request, pint(request), manage=True)
    b = {}
    try:
        b = await body(request)
    except ValueError:
        pass
    n = db.one("SELECT COUNT(*) AS n FROM students WHERE class_id=?", c["id"])["n"]
    target = None
    if n:
        if not b.get("move_to"):
            raise ValueError(f"{c['name']} 还有 {n} 名学生，请先选择把他们转入哪个班级")
        target = _own_class(request, b["move_to"], manage=True)
        if target["id"] == c["id"]:
            raise ValueError("不能转入被删除的班级本身")
    with db.tx():
        if target:
            db.run("UPDATE students SET class_id=? WHERE class_id=?", target["id"], c["id"])
        staffing.close_class(c["id"], me(request)["id"])
        db.run("DELETE FROM class_teachers WHERE class_id=?", c["id"])
        db.run("DELETE FROM classes WHERE id=?", c["id"])
    sysconf.audit(request, "class_delete", c["name"], f"{n} 名学生转入 {target['name']}" if target else "空班")
    return ok({"moved": n})


@auth.require("admin")
async def classes_promote(request: Request):
    """学年升学结转：按数字年级把所辖在读班级升入下一年级；到达学部最高年级的班级毕业归档（保留学生与历史成绩）。

    continue_next=true 时，学部最高年级的班级若本校开有下一学部（如初三 → 高一），整班直升，不毕业。
    """
    cap = _require_manage(request)
    sid = _sid(request)
    b = {}
    try:
        b = await body(request)
    except ValueError:
        pass
    dry_run = bool(b.get("dry_run"))
    continue_next = bool(b.get("continue_next"))
    div_filter = str(b.get("division") or "").strip()
    if div_filter:
        div_filter = _check_division_value(div_filter, cap, sid)
    grad_year = str(b.get("grad_year") or time.strftime("%Y")).strip()[:10]
    managed = auth.admin_manage_class_ids(me(request))
    mcond, margs = _scope_sql(managed, "id")
    dcond, dargs = (" AND division=?", [div_filter]) if div_filter else ("", [])
    rows = db.q(f"SELECT * FROM classes WHERE school_id=? AND COALESCE(archived,0)=0{mcond}{dcond} ORDER BY id", sid, *margs, *dargs)

    # 按年级从高到低执行：先毕业归档、再高二升高三、再高一升高二，避免同校班名冲突
    plan = []
    for c in rows:
        gr = (c.get("grade") or "").strip()
        base = {"id": c["id"], "division": c.get("division") or "", "old_grade": gr, "old_name": c["name"]}
        step = org.next_step(sid, c, continue_next)
        if step["action"] == "skip":
            plan.append({**base, "action": "skip", "new_grade": gr, "new_name": c["name"], "order": -1})
        elif step["action"] == "graduate":
            new_name = c["name"] if c["name"].startswith(f"{grad_year}届") else f"{grad_year}届 {c['name']}"
            plan.append({**base, "action": "archive", "new_grade": f"{grad_year}届毕业", "new_name": new_name[:30],
                         "new_grade_no": int(c.get("grade_no") or 0), "new_division": c.get("division") or "",
                         "new_division_id": c.get("division_id"), "order": int(c["grade_no"]) + 100})
        else:
            new_name = c["name"].replace(gr, step["grade"], 1) if gr and gr in c["name"] else c["name"]
            if step["action"] == "advance" and not cap["is_principal"] and step["division"] not in (cap.get("manage_divisions") or set()):
                raise PermissionError(f"无权将班级跨学部直升至 {step['division']}，请联系校长操作")
            plan.append({**base, "action": "promote" if step["action"] == "promote" else "advance",
                         "new_grade": step["grade"], "new_name": new_name[:30], "new_grade_no": step["grade_no"],
                         "new_division": step["division"], "new_division_id": step["division_id"], "order": int(c["grade_no"])})

    exec_list = sorted([p for p in plan if p["action"] != "skip"], key=lambda x: -x["order"])
    # 防重复：同一学年、范围重叠（全校 / 同一学部）的结转只能执行一次，否则班级会被连升两级
    prev = db.one("""SELECT p.*, u.name AS user_name FROM promotions p LEFT JOIN users u ON u.id=p.user_id
                     WHERE p.school_id=? AND p.grad_year=? AND p.undone_at=0 AND (p.division='' OR ?='' OR p.division=?)
                     ORDER BY p.id DESC LIMIT 1""", sid, grad_year, div_filter, div_filter)
    warning = ""
    if prev:
        warning = (f"{grad_year} 学年已于 {time.strftime('%Y-%m-%d %H:%M', time.localtime(prev['created_at']))} "
                   f"由 {prev['user_name'] or '—'} 执行过{('（' + prev['division'] + '）') if prev['division'] else ''}升学结转，"
                   "再次执行会让班级再升一级。")
        if not dry_run and not b.get("force"):
            raise ValueError(warning + "如确需再次执行，请先撤销上一次结转，或勾选“强制执行”。")
    promoted, archived = 0, 0
    pid = None
    if not dry_run and exec_list:
        now = db.now()
        before = {c["id"]: {"name": c["name"], "grade": c.get("grade") or "", "archived": int(c.get("archived") or 0),
                            "grade_no": int(c.get("grade_no") or 0), "division": c.get("division") or "",
                            "division_id": c.get("division_id"), "cohort": int(c.get("cohort") or 0)} for c in rows}
        with db.tx():
            dd = org.division_by_name(sid, div_filter) if div_filter else None
            pid = db.insert("promotions", school_id=sid, division=div_filter, division_id=dd["id"] if dd else None,
                            grad_year=grad_year, snapshot="{}", user_id=me(request)["id"], created_at=now)
            for item in exec_list:
                # 若同校已有重名，自动附加后缀避免冲突
                target_name = item["new_name"]
                suffix = 2
                while db.one("SELECT id FROM classes WHERE school_id=? AND lower(trim(name))=lower(?) AND id!=?", sid, target_name, item["id"]):
                    target_name = f"{item['new_name'][:26]}-{suffix}"
                    suffix += 1
                item["new_name"] = target_name
                old = before[item["id"]]
                db.insert("class_history", class_id=item["id"], name=old["name"], grade=old["grade"], until_ts=now,
                          reason=f"promote:{pid}")
                if item["action"] == "archive":
                    db.update("classes", "id=?", (item["id"],), name=target_name, grade=item["new_grade"], archived=1)
                    grads = db.q("SELECT id, student_no FROM students WHERE class_id=? AND COALESCE(enroll_status,'active')='active'", item["id"])
                    db.run("UPDATE students SET enroll_status='graduated', graduated_at=? WHERE class_id=? AND COALESCE(enroll_status,'active')='active'",
                           now, item["id"])
                    item["graduated_ids"] = [g["id"] for g in grads]
                    item["history_ids"] = [campus.record_class_history(g["id"], sid, item["id"], g["student_no"], "毕业") for g in grads]
                    archived += 1
                else:
                    db.update("classes", "id=?", (item["id"],), name=target_name, grade=item["new_grade"],
                              grade_no=item["new_grade_no"], division=item["new_division"], division_id=item["new_division_id"])
                    if item["action"] == "advance":   # 直升下一学部：届别改为新学部的毕业年份，学生届别同步
                        old_coh = before[item["id"]]["cohort"]
                        new_coh = people.cohort_of_class({"school_id": sid, "grade_no": item["new_grade_no"]})
                        db.run("UPDATE classes SET cohort=? WHERE id=?", new_coh, item["id"])
                        db.run("UPDATE students SET cohort=? WHERE class_id=? AND COALESCE(cohort,0) IN (0, ?)", new_coh, item["id"], old_coh)
                    item["history_ids"] = [campus.record_class_history(st_row["id"], sid, item["id"], st_row["student_no"], f"升学至 {target_name}")
                                           for st_row in db.q("SELECT id, student_no FROM students WHERE class_id=?", item["id"])]
                    promoted += 1
            snap = {str(i["id"]): {"before": before[i["id"]],
                                   "after": {"name": i["new_name"], "grade": i["new_grade"], "archived": 1 if i["action"] == "archive" else before[i["id"]]["archived"],
                                             "grade_no": i["new_grade_no"], "division": i["new_division"]},
                                   "graduated_ids": i.get("graduated_ids", []), "history_ids": i.get("history_ids", [])}
                    for i in exec_list}
            db.update("promotions", "id=?", (pid,), snapshot=snap)
        advanced = sum(1 for p in exec_list if p["action"] == "advance")
        sysconf.audit(request, "class_promote", div_filter or "全校", f"{grad_year} 学年：升学 {promoted} 班（其中直升下一学部 {advanced} 班），毕业归档 {archived} 班")
    else:
        promoted = sum(1 for p in plan if p["action"] in ("promote", "advance"))
        archived = sum(1 for p in plan if p["action"] == "archive")

    skipped = sum(1 for p in plan if p["action"] == "skip")
    return ok({"dry_run": dry_run, "promoted": promoted, "archived": archived, "skipped": skipped, "warning": warning,
               "advanced": sum(1 for p in plan if p["action"] == "advance"),
               "promotion_id": pid, "plan": [{k: v for k, v in p.items() if k != "order"} for p in plan]})


@auth.require("admin")
async def classes_promote_undo(request: Request):
    """撤销最近一次升学结转：把班级名称、年级、归档状态恢复到结转前。结转后被手动改过的班级不动，并在结果里列出。"""
    cap = _require_manage(request)
    sid = _sid(request)
    if cap["is_principal"]:
        p = db.one("SELECT * FROM promotions WHERE school_id=? AND undone_at=0 ORDER BY id DESC LIMIT 1", sid)
    else:
        divs = sorted(cap["manage_divisions"])
        marks = ",".join("?" * len(divs))
        p = db.one(f"SELECT * FROM promotions WHERE school_id=? AND undone_at=0 AND division IN ({marks}) ORDER BY id DESC LIMIT 1", sid, *divs)
    if not p:
        raise LookupError("没有可以撤销的升学结转")
    snap = p["snapshot"] if isinstance(p["snapshot"], dict) else __import__("json").loads(p["snapshot"] or "{}")
    restored, changed = 0, []
    es = org.edu_system(sid)

    def _orig_grade(item):
        bf = item[1]["before"]
        return int(bf.get("grade_no") or org.parse_grade(bf.get("grade"), es) or 0)

    # 与执行顺序相反：先恢复原来年级低的班级（如先把“初一”恢复成“六年级”，再把“初二”恢复成“初一”），避免恢复时重名
    with db.tx():
        for cid, st in sorted(snap.items(), key=_orig_grade):
            c = db.one("SELECT * FROM classes WHERE id=? AND school_id=?", int(cid), sid)
            if not c:
                continue
            a = st["after"]
            if (c["name"] != a["name"] or (c.get("grade") or "") != a["grade"] or int(c.get("archived") or 0) != int(a["archived"])
                    or ("division" in a and (c.get("division") or "") != a["division"])):
                changed.append(c["name"])
                continue
            bf = st["before"]
            name = bf["name"]
            if db.one("SELECT id FROM classes WHERE school_id=? AND lower(trim(name))=lower(?) AND id!=?", sid, name, c["id"]):
                name = f"{name[:26]}-恢复"
            extra = {k: bf[k] for k in ("grade_no", "division", "division_id", "cohort") if k in bf}
            if "cohort" in bf and int(c.get("cohort") or 0) != bf["cohort"]:   # 撤销直升：学生届别同步恢复
                db.run("UPDATE students SET cohort=? WHERE class_id=? AND cohort=?", bf["cohort"], c["id"], int(c.get("cohort") or 0))
            db.update("classes", "id=?", (c["id"],), name=name, grade=bf["grade"], archived=bf["archived"], **extra)
            # 学籍同步撤回：结转时被设为毕业、之后没被手动改过的学生恢复为在读；删除这次结转写入的学籍履历
            for gid in st.get("graduated_ids") or []:
                db.run("UPDATE students SET enroll_status='active', graduated_at=0 WHERE id=? AND enroll_status='graduated'", gid)
            for hid in st.get("history_ids") or []:
                db.run("DELETE FROM student_class_history WHERE id=?", hid)
            restored += 1
        db.run("DELETE FROM class_history WHERE reason=?", f"promote:{p['id']}")
        db.update("promotions", "id=?", (p["id"],), undone_at=db.now())
    sysconf.audit(request, "class_promote_undo", p["division"] or "全校", f"{p['grad_year']} 学年：恢复 {restored} 班" + (f"，{len(changed)} 班结转后被修改未恢复" if changed else ""))
    return ok({"restored": restored, "changed": changed, "grad_year": p["grad_year"]})


def _mask_phone(phone: str | None) -> str:
    p = str(phone or "").strip()
    if len(p) >= 7:
        return p[:3] + "****" + p[-4:]
    return p


@auth.require("admin")
async def class_students_list(request: Request):
    c = _own_class(request, pint(request), manage=False)
    can_mgr = auth.is_class_manager(me(request), c["id"])
    rows = class_students(c["id"])
    see = people.can_see_sensitive(me(request), c["id"])
    for r in rows:
        people.apply_student_view(r, see)
        if not (can_mgr and see):
            r["bind_code"] = ""
            r["activation_code"] = ""
        plist = db.q("""SELECT u.id, u.name, u.phone, p.relation, p.is_primary, p.bind_method FROM parent_links p JOIN users u ON u.id=p.parent_id
                        WHERE p.student_id=? ORDER BY p.is_primary DESC, p.created_at""", r["id"]) if see else []
        for p in plist:
            p["phone"] = _mask_phone(p.get("phone"))
        r["parent_list"] = plist
    return ok(rows)


@auth.require("admin")
async def class_students_import(request: Request):
    cap = _require_student_manage(request)
    c = _own_class_for_students(request, pint(request))
    b = await body(request)
    # 学部负责人仅允许在自己负责的学部内转班，不能跨学部抢学生
    move = bool(b.get("move")) and cap["is_principal"]
    r = import_students(c["school_id"], c["id"], b.get("text", ""), move=move)
    sysconf.audit(request, "students_import", c["name"], f'新增 {r["added"]}，更新 {r["updated"]}，转入 {r["moved"]}，冲突 {len(r["conflicts"])}')
    return ok(r)


# ---------------------------------------------------------------- 学生与家长
@auth.require("admin")
async def students_list(request: Request):
    u = me(request)
    sid, p = _sid(request), request.query_params
    cap = _cap(request)
    panel_cids = auth.school_panel_class_ids(u)
    conds, args = ["s.school_id=?"], [sid]
    if panel_cids is not None:
        if not panel_cids:
            return ok({"rows": [], "total": 0, "page": 1, "size": 50, "unassigned": 0})
        conds.append(f"s.class_id IN ({','.join('?' * len(panel_cids))})")
        args += list(panel_cids)
    if p.get("q"):
        conds.append("(s.student_no LIKE ? OR s.name LIKE ? OR u.login LIKE ?)")
        args += [f"%{p['q'].strip()}%"] * 3
    if p.get("class_id") == "none":
        conds.append("s.class_id IS NULL")
    elif p.get("class_id"):
        conds.append("s.class_id=?")
        args.append(int(p["class_id"]))
    if p.get("registered") == "1":
        conds.append("s.user_id IS NOT NULL")
    elif p.get("registered") == "0":
        conds.append("s.user_id IS NULL")
    if p.get("status") == "disabled":
        conds.append("u.status='disabled'")
    if p.get("enroll_status") in campus.ENROLL_STATUSES:
        conds.append("COALESCE(s.enroll_status,'active')=?")
        args.append(p["enroll_status"])
    if p.get("archived") == "1":                  # v1.1 T10：已归档的学生单独查看
        conds.append("COALESCE(s.archived_at,0)>0")
    elif p.get("archived") != "all":
        conds.append("COALESCE(s.archived_at,0)=0")
    where = " AND ".join(conds)
    size, page = 50, max(1, int(p.get("page") or 1))
    total = db.one(f"SELECT COUNT(*) AS n FROM students s LEFT JOIN users u ON u.id=s.user_id WHERE {where}", *args)["n"]
    rows = db.q(f"""SELECT s.id, s.student_no, s.name, s.class_id, c.name AS class_name, c.division, c.strict_roster, s.bind_code,
                   CASE WHEN s.user_id IS NULL THEN s.activation_code ELSE '' END AS activation_code, s.user_id,
                   COALESCE(s.enroll_status,'active') AS enroll_status, s.id_type, s.id_no_last4, s.cohort, s.category,
                   s.entry_year, s.withdrawn_at, s.graduated_at, s.former_nos, COALESCE(s.archived_at,0) AS archived_at,
                   u.login, u.status AS account_status,
                   (SELECT MAX(created_at) FROM sessions x WHERE x.user_id=s.user_id) AS last_login,
                   (SELECT COUNT(*) FROM submissions x WHERE x.student_id=s.id) AS exams
                   FROM students s LEFT JOIN classes c ON c.id=s.class_id LEFT JOIN users u ON u.id=s.user_id
                   WHERE {where} ORDER BY c.name IS NULL DESC, c.division, c.grade, c.name, s.student_no LIMIT ? OFFSET ?""",
                *args, size, (page - 1) * size)
    for r in rows:
        see = people.can_see_sensitive(u, r["class_id"])
        people.apply_student_view(r, see)
        if not see:                   # 敏感字段（绑定码、激活码、家长手机号）只给班主任及以上
            r["bind_code"] = ""
            r["activation_code"] = ""
            r["activation_code"] = ""
        plist = db.q("""SELECT u.id, u.name, u.phone, u.status, p.relation, p.created_at, p.is_primary, p.bind_method FROM parent_links p
                        JOIN users u ON u.id=p.parent_id WHERE p.student_id=? ORDER BY p.is_primary DESC, p.created_at""", r["id"])
        for pr in plist:
            pr["phone"] = _mask_phone(pr.get("phone")) if see else ""
        r["parents"] = plist
    unassigned = db.one("SELECT COUNT(*) AS n FROM students WHERE school_id=? AND class_id IS NULL", sid)["n"] if cap["is_principal"] else 0
    return ok({"rows": rows, "total": total, "page": page, "size": size, "unassigned": unassigned,
               "can_manage": cap["can_manage_classes"] or bool(cap["grade_scope_ids"])})


@auth.require("admin")
async def students_create(request: Request):
    _require_student_manage(request)
    b = await body(request)
    c = _own_class_for_students(request, b.get("class_id"))
    no, name = str(b.get("student_no", "")).strip()[:30], str(b.get("name", "")).strip()[:30]
    if not no or not name:
        raise ValueError("请填写学号和姓名")
    if db.one("SELECT id FROM students WHERE school_id=? AND student_no=?", c["school_id"], no):
        raise ValueError(f"学号 {no} 已经存在（学号永不复用，毕业、退学学生的学号也不能再分配）")
    extra = people.new_student_fields(c["school_id"], c, b)
    stid = db.insert("students", school_id=c["school_id"], class_id=c["id"], student_no=no, name=name,
                     bind_code=auth.new_code(8, "students", "bind_code"),
                     activation_code=auth.new_code(6, "students", "activation_code"),
                     enroll_status="active", **extra)
    campus.record_class_history(stid, c["school_id"], c["id"], no, "入学建档")
    sysconf.audit(request, "student_create", f"{name}（{no}）", c["name"])
    return ok({"id": stid})


@auth.require("admin")
async def student_patch(request: Request):
    _require_student_manage(request)
    st = _own_student(request, pint(request), manage=True)
    b = await body(request)
    fields, notes = {}, []
    moved_cls = None
    if b.get("class_id"):
        c = _own_class_for_students(request, b["class_id"])
        if c["id"] != st["class_id"]:
            fields["class_id"] = c["id"]
            moved_cls = c
            notes.append(f"转入 {c['name']}")
    status_changed = None
    if b.get("enroll_status") and b["enroll_status"] not in campus.ENROLL_STATUSES:
        raise ValueError("学籍状态只能是 在读、退学、毕业")
    if b.get("enroll_status") in campus.ENROLL_STATUSES and b["enroll_status"] != (st.get("enroll_status") or "active"):
        fields["enroll_status"] = b["enroll_status"]
        fields.update(people.status_time_fields(st.get("enroll_status") or "active", b["enroll_status"]))
        status_changed = campus.ENROLL_STATUSES[b["enroll_status"]]
        notes.append(f"学籍状态改为 {status_changed}")
    if str(b.get("name", "")).strip() and str(b["name"]).strip() != st["name"]:
        fields["name"] = str(b["name"]).strip()[:30]
        notes.append(f"姓名改为 {fields['name']}")
    if str(b.get("student_no", "")).strip() and str(b["student_no"]).strip() != st["student_no"]:
        no = str(b["student_no"]).strip()[:30]
        if db.one("SELECT id FROM students WHERE school_id=? AND student_no=? AND id!=?", st["school_id"], no, st["id"]):
            raise ValueError(f"学号 {no} 已经存在")
        if any(no in (r.get("former_nos") or []) for r in db.q("SELECT former_nos FROM students WHERE school_id=? AND id!=?", st["school_id"], st["id"])):
            raise ValueError(f"学号 {no} 曾经被其他学生使用过，学号不能复用")
        fields["student_no"] = no
        fields["former_nos"] = [*(st.get("former_nos") or []), st["student_no"]][-10:]   # 曾用学号
        notes.append(f"学号改为 {no}（原学号 {st['student_no']} 保留为曾用学号）")
    if b.get("reset_bind_code"):
        fields["bind_code"] = auth.new_code(8, "students", "bind_code")
        notes.append("重置家长绑定码")
    if any(k in b for k in ("id_no", "clear_id_no", "cohort", "category")):
        if not people.can_see_sensitive(me(request), st["class_id"]):
            raise PermissionError("证件号、届别、类别只有班主任及以上可以修改")
        pf, pn = people.profile_changes(st, b)
        fields.update(pf)
        notes += pn
    if b.get("reset_activation_code") and not st["user_id"]:
        fields["activation_code"] = auth.new_code(6, "students", "activation_code")
        notes.append("重置注册激活码")
    with db.tx():
        db.update("students", "id=?", (st["id"],), **fields)
        if moved_cls:
            # 转班时：已发布答卷保留历史班级快照，未发布答卷跟随学生迁入新班
            db.run("UPDATE submissions SET class_id_snapshot=? WHERE student_id=? AND COALESCE(published,0)=0", moved_cls["id"], st["id"])
            campus.record_class_history(st["id"], st["school_id"], moved_cls["id"], fields.get("student_no", st["student_no"]), f"转班至 {moved_cls['name']}")
        if status_changed:
            campus.record_class_history(st["id"], st["school_id"], fields.get("class_id", st["class_id"]), fields.get("student_no", st["student_no"]), f"学籍改为{status_changed}")
        if st["user_id"]:
            if "name" in fields:
                db.update("users", "id=?", (st["user_id"],), name=fields["name"])
            if b.get("account_status") in ("active", "disabled"):
                db.update("users", "id=?", (st["user_id"],), status=b["account_status"])
                if b["account_status"] == "disabled":
                    db.run("DELETE FROM sessions WHERE user_id=?", st["user_id"])
                notes.append("停用学生账号" if b["account_status"] == "disabled" else "启用学生账号")
    if notes:
        sysconf.audit(request, "student_update", f'{st["name"]}（{st["student_no"]}）', "；".join(notes))
    return ok()


@auth.require("admin")
async def students_move(request: Request):
    _require_student_manage(request)
    b = await body(request)
    c = _own_class_for_students(request, b.get("class_id"))
    raw_ids = b.get("ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise ValueError("请选择学生")
    ids = [int(i) for i in raw_ids][:500]
    allowed_src = auth.student_manage_class_ids(me(request))
    n = 0
    with db.tx():
        for i in ids:
            st = db.one("SELECT id, class_id FROM students WHERE id=? AND school_id=?", i, c["school_id"])
            if st and (allowed_src is None or st["class_id"] in allowed_src):
                db.run("UPDATE students SET class_id=? WHERE id=?", c["id"], i)
                db.run("UPDATE submissions SET class_id_snapshot=? WHERE student_id=? AND COALESCE(published,0)=0", c["id"], i)
                n += 1
    sysconf.audit(request, "student_update", f"{n} 名学生", f"批量转入 {c['name']}")
    return ok({"moved": n})


@auth.require("admin")
async def student_delete(request: Request):
    """删除误导入的学生档案（连同学生账号和家长绑定）。已经有答卷的学生不能删除，只能转班或停用账号。"""
    _require_manage(request)
    st = _own_student(request, pint(request), manage=True)
    n = db.one("SELECT COUNT(*) AS n FROM submissions WHERE student_id=?", st["id"])["n"]
    if n:
        raise ValueError(f"{st['name']} 已有 {n} 份答卷，不能删除；可以转班或停用账号")
    with db.tx():
        db.run("DELETE FROM parent_links WHERE student_id=?", st["id"])
        if st["user_id"]:
            db.run("DELETE FROM sessions WHERE user_id=?", st["user_id"])
            db.run("DELETE FROM users WHERE id=?", st["user_id"])
        db.run("DELETE FROM students WHERE id=?", st["id"])
    sysconf.audit(request, "student_delete", f'{st["name"]}（{st["student_no"]}）')
    return ok()


@auth.require("admin")
async def unlink_parent(request: Request):
    _require_student_manage(request)
    b = await body(request)
    st = _own_student(request, b.get("student_id"), manage=True)
    parent = db.one("SELECT name FROM users WHERE id=?", int(b.get("parent_id", 0))) or {"name": "?"}
    people.unlink_parent(int(b.get("parent_id", 0)), st["id"])
    sysconf.audit(request, "parent_unlink", f'{st["name"]} ↔ {parent["name"]}')
    return ok()


@auth.require("admin")
async def student_id_reveal(request: Request):
    """查看学生完整证件号（班主任及以上，写操作日志）。"""
    u = me(request)
    st = _own_student(request, pint(request), manage=False)
    if not people.can_see_sensitive(u, st["class_id"]):
        raise PermissionError("只有班主任及以上可以查看完整证件号")
    if not st.get("id_no_last4"):
        raise LookupError("这位学生还没有登记证件号")
    sysconf.audit(request, "student_id_view", f"{st['name']}（{st['student_no']}）", "查看完整证件号")
    return ok({"id_type": st["id_type"], "id_type_name": people.ID_TYPES.get(st["id_type"], ""), "id_no": people.reveal(st)})


@auth.require("admin")
async def students_csv(request: Request):
    """导出学生名单。默认只含证件号后 4 位（仅有权限时）；include_id=1 导出完整证件号，只导出自己能查看敏感信息的班级，并写操作日志。"""
    u = me(request)
    sid, p = _sid(request), request.query_params
    panel = auth.school_panel_class_ids(u)
    conds, args = ["s.school_id=?"], [sid]
    if panel is not None:
        conds.append(f"s.class_id IN ({','.join('?' * len(panel)) or 'NULL'})")
        args += list(panel)
    if p.get("class_id"):
        conds.append("s.class_id=?")
        args.append(int(p["class_id"]))
    if p.get("enroll_status") in campus.ENROLL_STATUSES:
        conds.append("COALESCE(s.enroll_status,'active')=?")
        args.append(p["enroll_status"])
    full = p.get("include_id") == "1"
    rows = db.q(f"""SELECT s.*, c.name AS class_name, c.division, c.grade FROM students s LEFT JOIN classes c ON c.id=s.class_id
                    WHERE {' AND '.join(conds)} ORDER BY c.grade_no, c.name, s.student_no""", *args)
    see_cache: dict = {}

    def see(cid):
        if cid not in see_cache:
            see_cache[cid] = people.can_see_sensitive(u, cid)
        return see_cache[cid]

    if full:
        if not any(see(r["class_id"]) for r in rows):
            raise PermissionError("只有班主任及以上可以导出完整证件号")
        rows = [r for r in rows if see(r["class_id"])]
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["学部", "年级", "班级", "学号", "姓名", "学籍状态", "届别", "类别", "证件类型", "证件号"])
    for r in rows:
        idv = ""
        if see(r["class_id"]) and r.get("id_no_last4"):
            idv = people.reveal(r) if full else people.masked(r)
        w.writerow([csv_cell(r["division"]), csv_cell(r["grade"]), csv_cell(r["class_name"]), csv_cell(r["student_no"]), csv_cell(r["name"]),
                    campus.ENROLL_STATUSES.get(r.get("enroll_status") or "active", ""), r.get("cohort") or "",
                    people.CATEGORIES.get(r.get("category") or "regular", ""),
                    people.ID_TYPES.get(r.get("id_type") or "id_card", "") if idv else "", csv_cell(idv)])
    sysconf.audit(request, "student_export", f"{len(rows)} 名学生", "含完整证件号" if full else "证件号仅后 4 位")
    return Response(buf.getvalue().encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": 'attachment; filename="students.csv"'})


@auth.require("admin")
async def parent_set_primary(request: Request):
    """设置学生的主联系人（重要通知优先发给他）。"""
    _require_student_manage(request)
    b = await body(request)
    st = _own_student(request, b.get("student_id"), manage=True)
    pid = int(b.get("parent_id") or 0)
    people.set_primary(st["id"], pid)
    parent = db.one("SELECT name FROM users WHERE id=?", pid) or {"name": "?"}
    sysconf.audit(request, "parent_primary", f'{st["name"]}', f"主联系人改为 {parent['name']}")
    return ok()


# ---------------------------------------------------------------- 教师与校内负责人
@auth.require("admin")
async def teachers_list(request: Request):
    u = me(request)
    sid = _sid(request)
    cap = _cap(request)
    panel_cids = auth.school_panel_class_ids(u)
    rows = db.q("""SELECT id, role, login, name, phone, status, can_teach, created_at, employee_no, email, left_at, left_reason,
                   (SELECT MAX(created_at) FROM sessions x WHERE x.user_id=users.id) AS last_login
                   FROM users WHERE school_id=? AND role IN ('teacher','admin') ORDER BY role, status, id""", sid)
    out = []
    for r in rows:
        r["school_id"] = sid
        tcap = auth.staff_capabilities(r)
        r["staff_roles"] = tcap["roles"]
        r["admin_level"] = tcap["admin_level"]
        r["can_teach"] = tcap["can_teach"]
        r["classes"] = db.q("""SELECT c.id, c.division, c.grade, c.name, ct.subject, ct.is_head FROM class_teachers ct
                               JOIN classes c ON c.id=ct.class_id
                               WHERE ct.user_id=? ORDER BY ct.is_head DESC, c.division, c.name""", r["id"])
        r["exams"] = db.one("SELECT COUNT(*) AS n FROM exams WHERE owner_id=?", r["id"])["n"]
        if panel_cids is not None:
            # 非校长：展示与本学部/本年级相关的教职工（在本范围任课、或在范围持有职务、或无任何班级的本校教师便于分配）
            in_cls = any(c["id"] in panel_cids for c in r["classes"])
            in_div = bool(cap["manage_divisions"] and any(sr.get("division") in cap["manage_divisions"] for sr in r["staff_roles"]))
            no_cls_teacher = cap["can_manage_classes"] and r["role"] == "teacher" and not r["classes"]
            if not (in_cls or in_div or no_cls_teacher or r["id"] == u["id"]):
                continue
        out.append(r)
    return ok(out)


def _school_class_ids(sid: int) -> list[int]:
    return [r["id"] for r in db.q("SELECT id FROM classes WHERE school_id=?", sid)]


def _set_classes(request: Request, tid: int, items: list, reason: str = "调整任教", notes: list | None = None) -> None:
    u = me(request)
    sid = _sid(request)
    with staffing.track(sid, me(request)["id"], reason, class_ids=_school_class_ids(sid), out=notes):
        _set_classes_raw(request, tid, items)


def _set_classes_raw(request: Request, tid: int, items: list) -> None:
    u = me(request)
    managed = auth.admin_manage_class_ids(u)
    t = db.one("SELECT status FROM users WHERE id=?", tid)
    if items and t and t["status"] != "active":
        raise ValueError("这位老师已离职，不能分配班级")
    seen = {}
    for it in items:
        cid = int(it.get("class_id", 0))
        c = db.one("SELECT id FROM classes WHERE id=? AND school_id=?", cid, _sid(request))
        if not c or c["id"] in seen:
            continue
        if managed is not None and c["id"] not in managed:
            raise PermissionError("只能为自己负责的学部内班级分配任课教师")
        seen[c["id"]] = (subjects.normalize_multi(_sid(request), str(it.get("subject", ""))[:60]), 1 if it.get("is_head") else 0)
    # 学部负责人仅替换自己所管学部内的任教关系，保留该教师在其他学部的任课记录
    if managed is None:
        db.run("DELETE FROM class_teachers WHERE user_id=?", tid)
    elif managed:
        marks = ",".join("?" * len(managed))
        db.run(f"DELETE FROM class_teachers WHERE user_id=? AND class_id IN ({marks})", tid, *managed)
    for cid, (subj, is_head) in seen.items():
        if is_head:                                         # 每班最多 1 位班主任：指派新班主任自动替换原班主任
            db.run("UPDATE class_teachers SET is_head=0 WHERE class_id=?", cid)
        db.insert("class_teachers", class_id=cid, user_id=tid, subject=subj, is_head=is_head)
    if seen:
        db.run("UPDATE users SET can_teach=1 WHERE id=?", tid)


@auth.require("admin")
async def teachers_create(request: Request):
    """校长或学部负责人直接创建教师账号（不必等教师用邀请码注册）。"""
    _require_manage(request)
    b = await body(request)
    extra = people.staff_fields(_sid(request), b)
    with db.tx():
        uid = auth.create_user("teacher", b.get("login"), b.get("password"), str(b.get("name", "")).strip(), _sid(request), b.get("phone", ""))
        if extra:
            db.update("users", "id=?", (uid,), **extra)
        if isinstance(b.get("classes"), list):
            _set_classes(request, uid, b["classes"])
    sysconf.audit(request, "teacher_create", f'{b.get("name")}（{b.get("login")}）')
    return ok({"id": uid})


@auth.require("admin")
async def teachers_import(request: Request):
    """批量导入教职工账号：每行「登录名,姓名[,初始密码[,手机号[,工号[,邮箱]]]]」。"""
    _require_manage(request)
    sid = _sid(request)
    b = await body(request)
    text = str(b.get("text") or "")
    def_pw = str(b.get("default_password") or "").strip()      # 不填时为每人随机生成初始密码
    if def_pw and len(def_pw) < 6:
        raise ValueError("统一初始密码至少 6 位")
    added, skipped, bad, accounts = 0, [], [], []
    with db.tx():
        for idx, raw in enumerate(text.splitlines(), 1):
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            parts = [x.strip() for x in line.replace("，", ",").replace("\t", ",").split(",")]
            if len(parts) < 2 or not parts[0] or not parts[1]:
                bad.append({"line": idx, "text": line, "reason": "至少需要 登录名,姓名"})
                continue
            login_name, name = parts[0], parts[1]
            if login_name.lower() in ("login", "登录名", "账号") and name in ("name", "姓名"):
                continue
            pw = parts[2] if len(parts) >= 3 and parts[2] else (def_pw or auth.random_password())
            phone = parts[3][:20] if len(parts) >= 4 else ""
            try:
                extra = people.staff_fields(sid, {"employee_no": parts[4] if len(parts) >= 5 else "",
                                                  "email": parts[5] if len(parts) >= 6 else ""})
            except ValueError as e:
                bad.append({"line": idx, "text": line, "reason": str(e)})
                continue
            if db.one("SELECT id FROM users WHERE login=?", login_name):
                skipped.append({"line": idx, "login": login_name, "name": name, "reason": "登录名已存在"})
                continue
            try:
                uid = auth.create_user("teacher", login_name, pw, name, sid, phone)
                db.update("users", "id=?", (uid,), must_change_password=1, **extra)     # 首次登录必须改密码
                accounts.append({"login": login_name, "name": name, "password": pw})
                added += 1
            except ValueError as e:
                bad.append({"line": idx, "text": line, "reason": str(e)})
    if added:
        sysconf.audit(request, "teacher_import", f"{added} 名教职工", f"跳过 {len(skipped)}，错误 {len(bad)}")
    # accounts 只在这次返回里出现一次，用于分发初始密码；系统不会再显示
    return ok({"added": added, "skipped": skipped, "bad": bad, "accounts": accounts})


@auth.require("admin")
async def teachers_patch(request: Request):
    cap = _require_manage(request)
    b = await body(request)
    account_change = (b.get("status") in ("active", "disabled") or str(b.get("name", "")).strip() or "phone" in b
                      or "employee_no" in b or "email" in b or ("can_teach" in b and cap["is_principal"]))
    t = _own_staff(request, pint(request), manage=True, need="full" if account_change else "partial")
    notes = []
    with db.tx():
        if b.get("status") in ("active", "disabled") and b["status"] != t["status"]:
            if t["id"] == me(request)["id"] and b["status"] == "disabled":
                raise ValueError("不能停用自己的账号")
            if b["status"] == "disabled" and auth.staff_capabilities(t)["is_principal"]:
                n = db.one(
                    "SELECT COUNT(DISTINCT sr.user_id) AS n FROM staff_roles sr JOIN users u ON u.id=sr.user_id "
                    "WHERE sr.school_id=? AND sr.role_type='principal' AND u.status='active' AND u.id!=?",
                    _sid(request), t["id"],
                )["n"]
                if n == 0:
                    raise ValueError("学校至少要保留一名启用的校长")
            if b["status"] == "disabled":
                notes += _offboard(request, t, b.get("successors") or {}, str(b.get("reason") or "离职"))
            else:
                db.update("users", "id=?", (t["id"],), status="active", left_at=0, left_reason="")
                notes.append("复职（恢复在职）")
        if str(b.get("name", "")).strip() and str(b["name"]).strip() != t["name"]:
            db.update("users", "id=?", (t["id"],), name=str(b["name"]).strip()[:40])
            notes.append(f"姓名改为 {b['name'].strip()}")
        if "phone" in b and str(b["phone"] or "").strip() != (t["phone"] or ""):
            db.update("users", "id=?", (t["id"],), phone=str(b["phone"] or "").strip()[:20])
            notes.append("修改手机号")
        sf = {k: v for k, v in people.staff_fields(_sid(request), b, t["id"]).items() if v != (t.get(k) or "")}
        if sf:
            db.update("users", "id=?", (t["id"],), **sf)
            notes += [("工号改为 " + (sf["employee_no"] or "（空）")) if k == "employee_no" else "修改邮箱" for k in sf]
        if "can_teach" in b and cap["is_principal"]:
            ct_val = 1 if b["can_teach"] else 0
            if t["role"] == "teacher":
                ct_val = 1
            if ct_val != int(t.get("can_teach") or 0):
                db.update("users", "id=?", (t["id"],), can_teach=ct_val)
                notes.append("开启兼任教师权限" if ct_val else "关闭兼任教师权限")
        if isinstance(b.get("classes"), list):
            changes: list[str] = []
            _set_classes(request, t["id"], b["classes"], str(b.get("reason") or "调整任教"), changes)
            notes.append("调整任教班级" + (f"（{'；'.join(changes)}）" if changes else ""))
    if notes:
        sysconf.audit(request, "teacher_update", f'{t["name"]}（{t["login"]}）', "；".join(notes))
    return ok()


def _offboard(request: Request, t: dict, successors: dict, reason: str) -> list[str]:
    """办理离职：逐个岗位交给接任者（未指定的岗位空出、考试待接手）→ 撤销职务与协同阅卷 → 停用账号并下线。

    successors：{"<班级ID>:head": 接任班主任ID, "<班级ID>:<学科>": 接任任课老师ID}
    """
    sid = _sid(request)
    if t["id"] == me(request)["id"]:
        raise ValueError("不能为自己办理离职")
    if auth.staff_capabilities(t)["is_principal"]:
        n = db.one("SELECT COUNT(DISTINCT sr.user_id) AS n FROM staff_roles sr JOIN users u ON u.id=sr.user_id "
                   "WHERE sr.school_id=? AND sr.role_type='principal' AND u.status='active' AND u.id!=?", sid, t["id"])["n"]
        if n == 0:
            raise ValueError("学校至少要保留一名在职的校长")
    rows = db.q("SELECT class_id, subject, is_head FROM class_teachers WHERE user_id=?", t["id"])
    plan = []   # (班级ID, 'head' 或学科, 接任者ID)
    for r in rows:
        keys = (["head"] if r["is_head"] else []) + sorted(auth.parse_subjects(r["subject"]))
        for k in keys:
            to = successors.get(f"{r['class_id']}:{k}")
            if to:
                st = _own_staff(request, to, manage=False)
                if st["status"] != "active" or st["id"] == t["id"]:
                    raise ValueError(f"接任者 {st['name']} 不可用（已离职或就是本人）")
                if st["role"] != "teacher" and not auth.staff_capabilities(st)["can_teach"]:
                    raise ValueError(f"请先为 {st['name']} 开启兼任教师权限")
                plan.append((r["class_id"], k, st["id"]))
    notes: list[str] = []
    with staffing.track(sid, me(request)["id"], reason[:60] or "离职", class_ids=_school_class_ids(sid), out=notes):
        for cid, k, to in plan:   # 先让接任者上岗，原任者离岗时考试即可直接移交
            row = db.one("SELECT subject, is_head FROM class_teachers WHERE class_id=? AND user_id=?", cid, to)
            if k == "head":
                db.run("UPDATE class_teachers SET is_head=0 WHERE class_id=?", cid)
                if row:
                    db.run("UPDATE class_teachers SET is_head=1 WHERE class_id=? AND user_id=?", cid, to)
                else:
                    db.insert("class_teachers", class_id=cid, user_id=to, subject="", is_head=1)
            else:
                if row:
                    subs = auth.parse_subjects(row["subject"]) | {k}
                    db.run("UPDATE class_teachers SET subject=? WHERE class_id=? AND user_id=?", "、".join(sorted(subs)), cid, to)
                else:
                    db.insert("class_teachers", class_id=cid, user_id=to, subject=k, is_head=0)
            db.run("UPDATE users SET can_teach=1 WHERE id=?", to)
        db.run("DELETE FROM class_teachers WHERE user_id=?", t["id"])
    db.run("DELETE FROM exam_graders WHERE user_id=?", t["id"])
    before_roles = people.roles_snapshot(t["school_id"], t["id"])
    db.run("DELETE FROM staff_roles WHERE user_id=?", t["id"])
    people.record_roles(t["school_id"], t["id"], before_roles, me(request)["id"], f"离职：{reason}" if reason else "离职")
    # 他名下其余考试（不涉及任何班级岗位的，如班级已删除）也变为待接手，由学校管理员指定
    left = db.q("SELECT id FROM exams WHERE owner_id=?", t["id"])
    if left:
        db.run("UPDATE exams SET owner_id=NULL, owner_exclude='[]' WHERE owner_id=?", t["id"])
        notes.append(f"其余 {len(left)} 场考试待接手")
    db.update("users", "id=?", (t["id"],), status="disabled", left_at=db.now(), left_reason=(reason or "离职")[:60])
    db.run("DELETE FROM sessions WHERE user_id=?", t["id"])
    return ["办理离职" + (f"：{reason}" if reason and reason != "离职" else "")] + notes


@auth.require("admin")
async def teacher_offboard(request: Request):
    """办理离职（向导提交）：body = {successors: {"班级ID:head"|"班级ID:学科": 接任者ID}, reason}"""
    _require_manage(request)
    t = _own_staff(request, pint(request), manage=True, need="full")
    if t["status"] != "active":
        raise ValueError("这位老师已经是离职状态")
    b = await body(request)
    with db.tx():
        notes = _offboard(request, t, b.get("successors") or {}, str(b.get("reason") or "离职").strip()[:60])
    sysconf.audit(request, "teacher_update", f'{t["name"]}（{t["login"]}）', "；".join(notes))
    return ok({"notes": notes})


@auth.require("admin")
async def teacher_positions(request: Request):
    """教师当前岗位（离职向导用）与任教履历。"""
    t = _own_staff(request, pint(request), manage=True)
    rows = db.q("""SELECT ct.class_id, ct.subject, ct.is_head, c.name AS class_name, c.division FROM class_teachers ct
                   JOIN classes c ON c.id=ct.class_id WHERE ct.user_id=? ORDER BY c.name""", t["id"])
    positions = []
    for r in rows:
        if r["is_head"]:
            positions.append({"key": f"{r['class_id']}:head", "class_id": r["class_id"], "class_name": r["class_name"], "role": "班主任"})
        for s in sorted(auth.parse_subjects(r["subject"])):
            positions.append({"key": f"{r['class_id']}:{s}", "class_id": r["class_id"], "class_name": r["class_name"], "role": f"{s}任课"})
    return ok({"positions": positions, "history": staffing.history(_sid(request), user_id=t["id"]),
               "role_history": people.role_history(_sid(request), user_id=t["id"]),
               "exams": db.one("SELECT COUNT(*) AS n FROM exams WHERE owner_id=?", t["id"])["n"]})


@auth.require("admin")
async def class_positions_history(request: Request):
    c = _own_class(request, pint(request), manage=False)
    return ok(staffing.history(_sid(request), class_id=c["id"]))


@auth.require("admin")
async def exam_assign_owner(request: Request):
    """给待接手（出卷人已离职或调离）的考试指定负责老师。"""
    _require_manage(request)
    sid = _sid(request)
    e = db.one("SELECT * FROM exams WHERE id=? AND school_id=?", pint(request), sid)
    if not e:
        raise LookupError("考试不存在")
    managed = auth.admin_manage_class_ids(me(request))
    ecids = e.get("class_ids") or []
    if managed is not None and (not ecids or not set(ecids).issubset(set(managed))):
        raise PermissionError("只能处理本学部范围内的考试")
    owner = db.one("SELECT status FROM users WHERE id=?", e["owner_id"]) if e["owner_id"] else None
    if owner and owner["status"] == "active":
        raise ValueError("这场考试的出卷人在职，请用“移交考试”")
    b = await body(request)
    to = _own_teacher(request, b.get("to"))
    if to["status"] != "active":
        raise ValueError("只能指定在职老师")
    db.update("exams", "id=?", (e["id"],), owner_id=to["id"], owner_exclude=[])
    db.run("DELETE FROM exam_graders WHERE exam_id=? AND user_id=?", e["id"], to["id"])
    campus.notify(to["id"], "exam_handover", f"考试已移交给你：{e['title']}", "学校管理员指定你负责这场考试的答卷、成绩和复核申请。",
                  f"#/exam/{e['id']}/subs", sid)
    sysconf.audit(request, "exam_transfer", e["title"], f"指定 {to['name']} 接手")
    return ok()


@auth.require("admin")
async def staff_roles_put(request: Request):
    """设置教职工的校内管理职务（校长 / 学部负责人 / 年级负责人 / 备课组长）及兼任教师开关。"""
    cap = _require_manage(request)
    sid = _sid(request)
    target = _own_staff(request, pint(request), manage=True)
    b = await body(request)
    raw_roles = b.get("roles")
    if not isinstance(raw_roles, list):
        raise ValueError("请提供职务列表 roles")

    cleaned = []
    seen = set()
    for r in raw_roles:
        if not isinstance(r, dict):
            continue
        rt = str(r.get("role_type", "")).strip()
        if rt not in auth.STAFF_ROLES:
            raise ValueError(f"不支持的职务类型：{rt}")
        div = str(r.get("division", "")).strip()
        gr = str(r.get("grade", "")).strip()[:20]
        subj = str(r.get("subject", "")).strip()[:20]
        if rt == "principal":
            div, gr, subj = "", "", ""
        elif rt == "division_head":
            if not org.capabilities(sid)["division_head_role"] and not any(
                    r["role_type"] == "division_head" for r in auth.user_staff_roles(target)):
                raise ValueError("本校只开设一个学部，不设学部负责人，请任命为校长或年级负责人")
            if div not in org.division_names(sid):
                raise ValueError(f"学部负责人必须指定本校开设的学部（{' / '.join(org.division_names(sid))}）")
            gr, subj = "", ""
        elif rt == "grade_head":
            if not gr:
                raise ValueError("年级负责人必须填写年级（如 高三）")
            div = div or org.ids_for_name(sid, gr) or db.infer_division(gr)
            if div and div not in org.division_names(sid):
                raise ValueError(f"本校开设的学部只有：{' / '.join(org.division_names(sid))}")
            subj = ""
        elif rt == "subject_lead":
            if not subj:
                raise ValueError("备课组长必须填写学科（如 数学）")
            subj = subjects.require(sid, subj)["name"]
            if not gr and not div:
                only = org.capabilities(sid)["single_division"]
                if not only:
                    raise ValueError("备课组长至少需指定学部或年级")
                div = only              # 单学部学校：界面不显示学部，默认本校唯一学部
            div = div or org.ids_for_name(sid, gr) or db.infer_division(gr)
            if div and div not in org.division_names(sid):
                raise ValueError(f"本校开设的学部只有：{' / '.join(org.division_names(sid))}")

        if not cap["is_principal"]:
            if rt in ("principal", "division_head"):
                raise PermissionError("仅校长或平台管理员可以任命校长或学部负责人")
            if not div or div not in cap["manage_divisions"]:
                raise PermissionError("学部负责人只能在自己负责的学部内任命年级负责人或备课组长")

        key = (rt, div, gr, subj)
        if key not in seen:
            seen.add(key)
            cleaned.append(key)

    with db.tx():
        before_roles = people.roles_snapshot(sid, target["id"])
        if cap["is_principal"]:
            # 保护：学校至少保留 1 名启用的校长
            had_p = any(r["role_type"] == "principal" for r in auth.user_staff_roles(target))
            has_p = any(k[0] == "principal" for k in cleaned)
            if had_p and not has_p:
                others = db.one(
                    "SELECT COUNT(DISTINCT sr.user_id) AS n FROM staff_roles sr JOIN users u ON u.id=sr.user_id "
                    "WHERE sr.school_id=? AND sr.role_type='principal' AND u.status='active' AND u.id!=?",
                    sid, target["id"],
                )["n"]
                if others == 0:
                    raise ValueError("学校至少要保留一名启用的校长")
            db.run("DELETE FROM staff_roles WHERE school_id=? AND user_id=?", sid, target["id"])
        else:
            # 学部负责人仅更新本学部下的年级负责人/备课组长记录，保留对方在其他学部的职务
            divs = sorted(cap["manage_divisions"])
            marks = ",".join("?" * len(divs))
            db.run(
                f"DELETE FROM staff_roles WHERE school_id=? AND user_id=? AND role_type IN ('grade_head','subject_lead') AND division IN ({marks})",
                sid, target["id"], *divs,
            )
        now = db.now()
        for rt, div, gr, subj in cleaned:
            db.insert("staff_roles", school_id=sid, user_id=target["id"], role_type=rt,
                      division=div, grade=gr, subject=subj, created_at=now, subject_id=subjects.id_of(sid, subj) if subj else None,
                      **org.ids_for(sid, div, gr))
        if "can_teach" in b and cap["is_principal"]:
            ct_val = 1 if (b["can_teach"] or target["role"] == "teacher") else 0
            db.update("users", "id=?", (target["id"],), can_teach=ct_val)
        # 防止撤销 admin 账号全部职务后触发 user_staff_roles 的旧版校长回退逻辑
        if cap["is_principal"] and not cleaned and target["role"] == "admin":
            db.update("users", "id=?", (target["id"],), role="teacher")
            target = {**target, "role": "teacher"}
        people.record_roles(sid, target["id"], before_roles, me(request)["id"], str(b.get("reason") or "")[:60])

    desc = "、".join(
        f"{auth.STAFF_ROLES[rt]}" + (f"({''.join([div, gr, subj])})" if (div or gr or subj) else "")
        for rt, div, gr, subj in cleaned
    ) or "无管理职务"
    sysconf.audit(request, "staff_roles_update", f'{target["name"]}（{target["login"]}）', desc)
    return ok({"roles": auth.user_staff_roles(target)})


@auth.require("admin")
async def teachers_transfer(request: Request):
    """把一位教师名下的考试移交给本校另一位在职教师（用于离职、调岗）。"""
    cap = _require_manage(request)
    u = me(request)
    src = _own_staff(request, pint(request), manage=True, need="full")
    b = await body(request)
    dst = _own_teacher(request, b.get("to"))
    if dst["id"] == src["id"]:
        raise ValueError("请选择另一位教师")
    if dst["status"] != "active":
        raise ValueError("只能移交给在职（未停用）的教师")
    managed = auth.admin_manage_class_ids(u)
    ids = b.get("exam_ids")
    if "exam_ids" in b and ids is not None:
        if not isinstance(ids, list) or not ids:
            raise ValueError("请至少选择一场考试")
        ids = [int(i) for i in ids]
        marks = ",".join("?" * len(ids))
        target_exams = db.q(f"SELECT id, class_ids FROM exams WHERE owner_id=? AND id IN ({marks})", src["id"], *ids)
    else:
        target_exams = db.q("SELECT id, class_ids FROM exams WHERE owner_id=?", src["id"])
    if not cap["is_principal"]:
        allow_set = set(managed or [])
        for ex in target_exams:
            ecids = set(ex.get("class_ids") or [])
            if not ecids or not ecids.issubset(allow_set):
                raise PermissionError("学部负责人只能移交本学部范围内的考试")
    move_ids = [ex["id"] for ex in target_exams]
    if move_ids:
        mmarks = ",".join("?" * len(move_ids))
        db.run(f"UPDATE exams SET owner_id=?, owner_exclude='[]' WHERE owner_id=? AND id IN ({mmarks})", dst["id"], src["id"], *move_ids)
    n = len(move_ids)
    sysconf.audit(request, "exam_transfer", f'{src["name"]} → {dst["name"]}', f"{n} 场考试")
    return ok({"moved": n})


@auth.require("admin")
async def teacher_exams(request: Request):
    u = me(request)
    t = _own_staff(request, pint(request), manage=False)
    if not _cap(request)["is_principal"] and not staff_scope(me(request), t):
        raise PermissionError("只能查看自己负责学部内教职工的考试")
    rows = db.q("""SELECT e.id, e.school_id, e.title, e.subject, e.created_at, e.class_ids, e.owner_id,
                   (SELECT COUNT(*) FROM submissions s WHERE s.exam_id=e.id) AS nsub
                   FROM exams e WHERE e.owner_id=? ORDER BY e.id DESC""", t["id"])
    out = []
    for e in rows:
        vis = auth.exam_visible_class_ids(u, e)
        if vis is not None and not vis:
            continue
        out.append({"id": e["id"], "title": e["title"], "subject": e["subject"], "created_at": e["created_at"], "nsub": e["nsub"]})
    return ok(out)


@auth.require("admin")
async def reset_password(request: Request):
    """重置本校教师或学生的密码。"""
    cap = _require_manage(request)
    uid = pint(request)
    u = db.one("SELECT * FROM users WHERE id=? AND school_id=? AND role IN ('teacher','student','admin')", uid, _sid(request))
    if not u:
        raise LookupError("账号不存在")
    if u["role"] == "admin":
        if not cap["is_principal"]:
            raise PermissionError("仅校长或平台管理员可以重置学校管理员密码")
    elif u["role"] == "teacher" and not cap["is_principal"]:
        if staff_scope(me(request), u) != "full":
            raise PermissionError("只能重置自己负责学部内教师的密码（跨学部任课的教师请由校长处理）")
    elif u["role"] == "student" and not cap["is_principal"]:
        st = db.one("SELECT class_id FROM students WHERE user_id=?", u["id"])
        managed = auth.admin_manage_class_ids(me(request)) or []
        if not st or st["class_id"] not in managed:
            raise PermissionError("只能重置自己负责学部内学生的密码")
    b = await body(request)
    auth.validate_password(b.get("password", ""))
    db.update("users", "id=?", (uid,), password_hash=auth.hash_password(b["password"]), token_version=u["token_version"] + 1,
              must_change_password=1)
    sysconf.audit(request, "user_password_reset", f'{u["name"]}（{u["login"]}）')
    return ok()


# ---------------------------------------------------------------- 本校操作日志
_PLATFORM_ONLY_AUDIT = (
    "model_save", "model_delete", "routes_save", "models_import", "system_update", "super_create",
    "school_create", "school_admin_add", "demo_create", "school_enter",
)


@auth.require("admin")
async def audit_list(request: Request):
    divs = auth.log_division_scope(me(request))   # v1.1 T14：学部负责人只看本学部；无法归属学部的只有校长可见
    p = request.query_params
    marks = ",".join("?" * len(_PLATFORM_ONLY_AUDIT))
    conds, args = ["a.school_id=?", f"a.action NOT IN ({marks})"], [_sid(request), *_PLATFORM_ONLY_AUDIT]
    if divs is not None:
        conds.append(f"a.division_id IN ({','.join('?' * len(divs))})")
        args += divs
    if p.get("action"):
        conds.append("a.action=?")
        args.append(p["action"])
    if p.get("q"):
        conds.append("(a.user_name LIKE ? OR a.target LIKE ? OR a.detail LIKE ?)")
        args += [f"%{p['q'].strip()}%"] * 3
    where = " AND ".join(conds)
    size, page = 50, max(1, int(p.get("page") or 1))
    total = db.one(f"SELECT COUNT(*) AS n FROM audit_logs a WHERE {where}", *args)["n"]
    rows = db.q(f"SELECT a.* FROM audit_logs a WHERE {where} ORDER BY a.id DESC LIMIT ? OFFSET ?", *args, size, (page - 1) * size)
    for r in rows:
        r["action_name"] = sysconf.ACTIONS.get(r["action"], r["action"])
        if r.get("role") == "super":          # 平台运营方的 IP 不对学校展示
            r["ip"] = ""
    return ok({"rows": rows, "total": total, "page": page, "size": size, "division_only": divs is not None,
               "actions": {k: v for k, v in sysconf.ACTIONS.items() if k not in _PLATFORM_ONLY_AUDIT}})


def _can_backup(request: Request) -> bool:
    from .backups import can_operate
    return can_operate(request.state.real_user)


# ---------------------------------------------------------------- 归档与删除（v1.1 T10）
def _archive_target(request: Request, student_id: int) -> dict:
    """校长：全校；学部负责人：仅本学部的学生。"""
    u = me(request)
    divs = auth.log_division_scope(u)
    st = db.one("SELECT s.*, c.division_id FROM students s LEFT JOIN classes c ON c.id=s.class_id WHERE s.id=? AND s.school_id=?",
                int(student_id), _sid(request))
    if not st:
        raise LookupError("学生不存在")
    if divs is not None and st.get("division_id") not in divs:
        raise PermissionError("只能处理本学部的学生")
    auth.tag_division(st.get("division_id"))
    return st


@auth.require("admin")
async def student_archive(request: Request):
    from .. import archive
    st = _archive_target(request, pint(request))
    b = await body(request)
    if b.get("archive", True):
        if archive.is_archived(st):
            raise ValueError("这名学生已经归档")
        archive.archive_students([st["id"]])
        sysconf.audit(request, "student_archive", f"{st['name']}（{st['student_no']}）", "手动归档：学生不能登录，家长看不到")
    else:
        archive.unarchive(st["id"])
        sysconf.audit(request, "student_unarchive", f"{st['name']}（{st['student_no']}）", "取消归档")
    return ok()


@auth.require("admin")
async def student_purge(request: Request):
    """删除已归档学生的全部数据；须输入学生姓名确认。"""
    from .. import archive
    st = _archive_target(request, pint(request))
    b = await body(request)
    if not archive.is_archived(st):
        raise ValueError("只能删除已归档的学生；请先归档")
    if str(b.get("confirm_name") or "").strip() != st["name"]:
        raise ValueError("请输入学生姓名确认删除")
    r = archive.purge_student(st["id"])
    sysconf.audit(request, "student_purge", f"{st['name']}（{st['student_no']}）", f"删除答卷 {r['submissions']} 份、图片 {r['files']} 个")
    return ok(r)


@auth.require("admin")
async def scoring_report(request: Request):
    """阅卷改造（v1.1 T9）：升级前 AI 给分的处理统计 + 全校 AI 参考分偏差（按学科、题型）。校长可见。"""
    _require_principal(request)
    sid = _sid(request)
    s = db.one("SELECT no_overseas_ai FROM schools WHERE id=?", sid)
    from ..ai import gateway as gw
    models = [{"name": n, "region": c.region} for n, c in gw.gateway.models.items()]
    return ok({"legacy": scoring.legacy_report(sid), "deviation": scoring.deviation(school_id=sid),
               "no_overseas_ai": bool(s and s.get("no_overseas_ai")), "models": models,
               "usable": {t: [n for n in names if not (s and s.get("no_overseas_ai")) or gw.gateway.models[n].region in ("domestic", "local")]
                          for t, names in gw.gateway.routes.items()}})


@auth.require("admin")
async def ai_settings(request: Request):
    """学校 AI 设置（v1.1 T12）：不使用境外模型。校长可改。"""
    _require_principal(request)
    b = await body(request)
    v = 1 if b.get("no_overseas_ai") else 0
    db.update("schools", "id=?", (_sid(request),), no_overseas_ai=v)
    sysconf.audit(request, "school_ai_region", "", "不使用境外模型" if v else "允许使用境外模型")
    return ok()


@auth.require("admin")
async def scoring_clear_pending(request: Request):
    """把升级前 AI 给分、未复核、未发布的主观题分数清空，等老师重新打分（AI 分数保留为参考分）。"""
    _require_principal(request)
    n = scoring.clear_legacy_pending(_sid(request))
    sysconf.audit(request, "scoring_clear_pending", "", f"清空 {n} 道题的升级前 AI 分数")
    return ok({"cleared": n})


routes = [
    Route("/api/school/overview", overview),
    Route("/api/school/scoring", scoring_report),
    Route("/api/school/students/{id:int}/archive", student_archive, methods=["POST"]),
    Route("/api/school/students/{id:int}/purge", student_purge, methods=["POST"]),
    Route("/api/school/ai-settings", ai_settings, methods=["PUT"]),
    Route("/api/school/scoring/clear-pending", scoring_clear_pending, methods=["POST"]),
    Route("/api/school/org", org_summary),
    Route("/api/school/subjects", subjects_list), Route("/api/school/subjects", subjects_create, methods=["POST"]),
    Route("/api/school/subjects/order", subjects_reorder, methods=["PUT"]),
    Route("/api/school/subjects/{id:int}", subjects_patch, methods=["PATCH"]),
    Route("/api/school/subjects/{id:int}", subjects_delete, methods=["DELETE"]),
    Route("/api/school/subjects/{id:int}/merge", subjects_merge, methods=["POST"]),
    Route("/api/school/scores.csv", scores_csv),
    Route("/api/school/teacher-code/reset", reset_teacher_code, methods=["POST"]),
    Route("/api/school/classes", classes_list), Route("/api/school/classes", classes_create, methods=["POST"]),
    Route("/api/school/classes/promote", classes_promote, methods=["POST"]),
    Route("/api/school/classes/promote/undo", classes_promote_undo, methods=["POST"]),
    Route("/api/school/classes/{id:int}", classes_patch, methods=["PATCH"]),
    Route("/api/school/classes/{id:int}", classes_delete, methods=["DELETE"]),
    Route("/api/school/classes/{id:int}/students", class_students_list),
    Route("/api/school/classes/{id:int}/students/import", class_students_import, methods=["POST"]),
    Route("/api/school/students", students_list), Route("/api/school/students", students_create, methods=["POST"]),
    Route("/api/school/students/move", students_move, methods=["POST"]),
    Route("/api/school/students/{id:int}", student_patch, methods=["PATCH"]),
    Route("/api/school/students/{id:int}", student_delete, methods=["DELETE"]),
    Route("/api/school/parent-links/delete", unlink_parent, methods=["POST"]),
    Route("/api/school/parent-links/primary", parent_set_primary, methods=["POST"]),
    Route("/api/school/students/{id:int}/id-no", student_id_reveal),
    Route("/api/school/students.csv", students_csv),
    Route("/api/school/teachers", teachers_list), Route("/api/school/teachers", teachers_create, methods=["POST"]),
    Route("/api/school/teachers/import", teachers_import, methods=["POST"]),
    Route("/api/school/teachers/{id:int}", teachers_patch, methods=["PATCH"]),
    Route("/api/school/teachers/{id:int}/exams", teacher_exams),
    Route("/api/school/teachers/{id:int}/transfer", teachers_transfer, methods=["POST"]),
    Route("/api/school/teachers/{id:int}/offboard", teacher_offboard, methods=["POST"]),
    Route("/api/school/teachers/{id:int}/positions", teacher_positions),
    Route("/api/school/classes/{id:int}/positions", class_positions_history),
    Route("/api/school/exams/{id:int}/owner", exam_assign_owner, methods=["POST"]),
    Route("/api/school/staff/{id:int}/roles", staff_roles_put, methods=["PUT"]),
    Route("/api/school/users/{id:int}/password", reset_password, methods=["POST"]),
    Route("/api/school/audit", audit_list),
]
