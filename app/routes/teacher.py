"""教师：任教班级、学生名单与绑定码、考试全流程（建卷、答题卡、批改、复核、发布、分析）。
学校管理员可以只读访问本校的考试和成绩。"""
from __future__ import annotations

import csv
import io
import math
import time

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from .. import assigned, auth, campus, candidates, db, gradework, multirule, people, pipeline, scoring, snapshot, stats, subjects, sysconf, worker
from ..vision import sheet as SH
from .common import body, class_students, csv_cell, import_students, internal_csv, me, ok, pint, save_uploads, store_pages

_VALID_REGION_KINDS = {"student_id", "name", "choice", "fill", "solve"}
_VALID_QTYPES = {"choice", "multi", "fill", "solve"}


def _clean_qno(raw) -> str:
    qno = str(raw or "").strip()[:20]
    if any(ch in qno for ch in ("<", ">", '"', "'")):
        raise ValueError("题号不能包含特殊 HTML 字符")
    return qno


# ---------------------------------------------------------------- 班级

def _subject_fields(school_id: int, text) -> dict:
    """考试学科：必须是本校学科表里的学科（别名自动归到标准学科）。"""
    sj = subjects.require(school_id, str(text or ""))
    return {"subject": sj["name"], "subject_id": sj["id"]}

@auth.require("teacher")
async def my_classes(request: Request):
    u = me(request)
    rows = db.q("""SELECT c.*, ct.subject, ct.is_head,
                   (SELECT COUNT(*) FROM students s WHERE s.class_id=c.id AND COALESCE(s.enroll_status,'active')='active') AS students,
                   (SELECT COUNT(*) FROM students s WHERE s.class_id=c.id AND s.user_id IS NOT NULL AND COALESCE(s.enroll_status,'active')='active') AS registered
                   FROM class_teachers ct JOIN classes c ON c.id=ct.class_id WHERE ct.user_id=? ORDER BY ct.is_head DESC, c.grade, c.name""", u["id"])
    if request.query_params.get("with_grade"):      # v1.1 T5：附上负责年级内的其他班级（只读）
        mine = {r["id"] for r in rows}
        peers = [cid for cid in auth.teacher_grade_class_ids(u) if cid not in mine]
        extra = db.q(f"""SELECT c.*, '' AS subject, 0 AS is_head, 1 AS grade_peer,
                   (SELECT COUNT(*) FROM students s WHERE s.class_id=c.id AND COALESCE(s.enroll_status,'active')='active') AS students,
                   (SELECT COUNT(*) FROM students s WHERE s.class_id=c.id AND s.user_id IS NOT NULL AND COALESCE(s.enroll_status,'active')='active') AS registered
                   FROM classes c WHERE c.id IN ({','.join('?' * len(peers)) or 'NULL'}) ORDER BY c.grade_no, c.name""", *peers)
        for r in extra:
            r["invite_code"] = ""
        return ok({"mine": rows, "grade_peers": extra})
    return ok(rows)


@auth.require("teacher")
async def leave_class(request: Request):
    # 任教变动只由校长、学部负责人办理（权限跟岗位走，老师不能自行带走或放弃岗位）
    raise PermissionError("任教班级由学校管理员（校长或学部负责人）调整，请联系他们办理")


@auth.require("teacher", "admin")
async def class_student_patch(request: Request):
    """班主任（及校长、本学部负责人）修改本班学生：姓名、学籍状态（在读 / 退学 / 毕业）。学号、转班仍由学校管理员处理。"""
    c = auth.check_class(me(request), pint(request), manage=True)
    st = db.one("SELECT * FROM students WHERE id=? AND class_id=?", pint(request, "sid"), c["id"])
    if not st:
        raise LookupError("学生不在这个班级")
    b = await body(request)
    if not any(k in b for k in ("name", "enroll_status", "id_no", "clear_id_no", "cohort", "category")):
        raise ValueError("没有要修改的内容")
    if ("id_no" in b or "clear_id_no" in b) and not people.can_see_sensitive(me(request), c["id"]):
        raise PermissionError("当前账号无权查看或修改学生证件号")
    notes = []
    pf, pn = people.profile_changes(st, b)        # 证件号、届别、类别（本接口只有班主任及以上能调用）
    if pf:
        db.update("students", "id=?", (st["id"],), **pf)
        notes += pn
    if "name" in b:
        name = str(b.get("name", "")).strip()[:30]
        if not name:
            raise ValueError("请填写姓名")
        if name != st["name"]:
            db.update("students", "id=?", (st["id"],), name=name)
            if st["user_id"]:
                db.update("users", "id=?", (st["user_id"],), name=name)
            notes.append(f"姓名改为 {name}")
    if "enroll_status" in b:
        new = str(b.get("enroll_status") or "")
        if new not in campus.ENROLL_STATUSES:
            raise ValueError("学籍状态只能是 在读、退学、毕业")
        old = st.get("enroll_status") or "active"
        if new != old:
            if new == "active" and c.get("archived"):
                raise ValueError("班级已归档，不能把学生恢复为在读，请先由学校管理员把学生转到在读班级")
            remark = str(b.get("remark") or "").strip()[:60]
            label = campus.ENROLL_STATUSES[new]
            db.update("students", "id=?", (st["id"],), enroll_status=new, **people.status_time_fields(old, new))
            campus.record_class_history(st["id"], st["school_id"], c["id"], st["student_no"],
                                        f"学籍改为{label}" + (f"：{remark}" if remark else ""))
            notes.append(f"学籍 {campus.ENROLL_STATUSES.get(old, old)} → {label}")
    if notes:
        sysconf.audit(request, "student_update", f"{st['name']}（{st['student_no']}）", f"{c['name']}：" + "；".join(notes))
    return ok({"enroll_status": db.one("SELECT enroll_status FROM students WHERE id=?", st["id"])["enroll_status"]})


@auth.require("teacher", "admin")
async def class_student_create(request: Request):
    """班主任（及校长、本学部负责人）给本班新增学生：新生入学或临时插班。可同时开通学生账号，初始密码只显示一次。"""
    u = me(request)
    c = auth.check_class(u, pint(request), manage=True)
    if c.get("archived"):
        raise ValueError("班级已归档 / 毕业，不能再新增学生")
    b = await body(request)
    no, name = str(b.get("student_no", "")).strip()[:30], str(b.get("name", "")).strip()[:30]
    if not no or not name:
        raise ValueError("请填写学号和姓名")
    kind = "插班" if b.get("kind") == "transfer" else "新生入学"
    remark = str(b.get("remark") or "").strip()[:60]
    if db.one("SELECT id FROM students WHERE school_id=? AND student_no=?", c["school_id"], no):
        raise ValueError(f"学号 {no} 在本校已经存在（学号永不复用）。如果是转班，请联系学校管理员在“学生与家长”中转班")
    extra = people.new_student_fields(c["school_id"], c, b)
    account = None
    with db.tx():
        uid = None
        if b.get("create_account"):
            login = str(b.get("login") or "").strip() or f"s{no}"
            pw = auth.random_password()
            uid = auth.create_user("student", login, pw, name, c["school_id"])
            db.update("users", "id=?", (uid,), must_change_password=1)
            account = {"login": login, "password": pw}
        stid = db.insert("students", school_id=c["school_id"], class_id=c["id"], user_id=uid, student_no=no, name=name,
                         bind_code=auth.new_code(8, "students", "bind_code"),
                         activation_code="" if uid else auth.new_code(6, "students", "activation_code"),
                         enroll_status="active", **extra)
        campus.record_class_history(stid, c["school_id"], c["id"], no, kind + (f"：{remark}" if remark else ""))
    sysconf.audit(request, "student_create", f"{name}（{no}）", f"{c['name']} · {kind}" + ("，已开通账号" if account else ""))
    return ok({"id": stid, "account": account})


@auth.require("teacher", "admin")
async def class_student_remove(request: Request):
    """移出误导入的学生：仅本班班主任或学校管理员可操作；只允许还没注册账号、也没有答卷的学生。"""
    c = auth.check_class(me(request), pint(request), manage=True)
    st = db.one("SELECT * FROM students WHERE id=? AND class_id=?", pint(request, "sid"), c["id"])
    if not st:
        raise LookupError("学生不在这个班级")
    if st["user_id"] or db.one("SELECT id FROM submissions WHERE student_id=?", st["id"]):
        raise ValueError(f"{st['name']} 已注册账号或已有答卷，不能直接移出，请联系学校管理员转班或处理")
    db.run("DELETE FROM parent_links WHERE student_id=?", st["id"])
    db.run("DELETE FROM student_class_history WHERE student_id=?", st["id"])
    db.run("DELETE FROM students WHERE id=?", st["id"])
    return ok()


@auth.require("teacher")
async def join_class(request: Request):
    # 班级邀请码是发给学生的；老师凭邀请码自行加入班级会绕过学校的任教安排，因此关闭，统一由学校管理员分配
    raise PermissionError("老师不能凭班级邀请码自行加入班级，请联系学校管理员（校长或学部负责人）分配任教班级")


@auth.require("teacher", "admin")
async def class_detail(request: Request):
    u = me(request)
    c = auth.check_class(u, pint(request))
    can_manage = auth.is_class_manager(u, c["id"])
    ct = db.one("SELECT subject, is_head FROM class_teachers WHERE class_id=? AND user_id=?", c["id"], u["id"]) if (not u.get("acting_super") and u["role"] in ("teacher", "admin")) else None
    students = class_students(c["id"])
    see = people.can_see_sensitive(u, c["id"])
    for s in students:
        people.apply_student_view(s, see)
        if s["registered"]:
            s["activation_code"] = ""
        if not see:
            s["bind_code"] = ""
            s["activation_code"] = ""
        elif can_manage:   # 班级管理者且有敏感信息权限（排除代管超管）可以看到并解除家长绑定
            s["parent_list"] = [{**p, "phone": (p["phone"][:3] + "****" + p["phone"][-4:]) if len(p.get("phone") or "") >= 7 else (p.get("phone") or "")}
                                for p in db.q("""SELECT u.id, u.name, u.phone, p.relation, p.created_at, p.is_primary, p.bind_method FROM parent_links p
                                                 JOIN users u ON u.id=p.parent_id WHERE p.student_id=? ORDER BY p.is_primary DESC, p.created_at""", s["id"])]
    return ok({"class": c, "students": students, "can_manage": can_manage, "can_see_sensitive": see,
               "is_head": bool(ct and ct.get("is_head")), "subject": (ct["subject"] if ct else "")})


@auth.require("teacher", "admin")
async def class_import(request: Request):
    """班主任、年级负责人（v1.1 T5）等班级管理者导入名单（不跨班转入）。"""
    c = auth.check_class(me(request), pint(request), manage=True)
    b = await body(request)
    r = import_students(c["school_id"], c["id"], b.get("text", ""))
    sysconf.audit(request, "students_import", c["name"], f'新增 {r["added"]}，更新 {r["updated"]}，冲突 {len(r["conflicts"])}', school_id=c["school_id"])
    return ok(r)


@auth.require("teacher", "admin")
async def reset_bind_code(request: Request):
    u = me(request)
    st = auth.check_student(u, pint(request))
    if not st.get("class_id"):
        if not auth.staff_capabilities(u)["is_principal"]:
            raise PermissionError("只有本班班主任或学校管理员可以重置家长绑定码")
    else:
        auth.check_class(u, st["class_id"], manage=True)
    db.update("students", "id=?", (st["id"],), bind_code=auth.new_code(8, "students", "bind_code"))
    return ok()


@auth.require("teacher", "admin")
async def reset_activation_code(request: Request):
    u = me(request)
    st = auth.check_student(u, pint(request))
    if st["user_id"]:
        raise ValueError("这名学生已经注册，不需要激活码")
    if not st.get("class_id"):
        raise ValueError("学生还没有班级")
    auth.check_class(u, st["class_id"], manage=True)
    code = auth.new_code(6, "students", "activation_code")
    db.update("students", "id=?", (st["id"],), activation_code=code)
    return ok({"activation_code": code})


@auth.require("teacher", "admin")
async def student_id_reveal(request: Request):
    """查看学生完整证件号：班主任及以上（校长、本学部负责人、本年级负责人、本班班主任）；每次查看写操作日志。"""
    u = me(request)
    c = auth.check_class(u, pint(request))
    st = db.one("SELECT * FROM students WHERE id=? AND class_id=?", pint(request, "sid"), c["id"])
    if not st:
        raise LookupError("学生不在这个班级")
    if not people.can_see_sensitive(u, c["id"]):
        raise PermissionError("只有班主任及以上可以查看完整证件号")
    if not st.get("id_no_last4"):
        raise LookupError("这位学生还没有登记证件号")
    sysconf.audit(request, "student_id_view", f"{st['name']}（{st['student_no']}）", f"{c['name']}，查看完整证件号", school_id=c["school_id"])
    return ok({"id_type": st["id_type"], "id_type_name": people.ID_TYPES.get(st["id_type"], ""), "id_no": people.reveal(st)})


@auth.require("teacher", "admin")
async def class_parent_primary(request: Request):
    """班主任（及校长、本学部负责人）设置本班学生的主联系人。"""
    u = me(request)
    c = auth.check_class(u, pint(request), manage=True)
    b = await body(request)
    st = db.one("SELECT * FROM students WHERE id=? AND class_id=?", int(b.get("student_id") or 0), c["id"])
    if not st:
        raise LookupError("学生不在这个班级")
    pid = int(b.get("parent_id") or 0)
    people.set_primary(st["id"], pid)
    parent = db.one("SELECT name FROM users WHERE id=?", pid) or {"name": "?"}
    sysconf.audit(request, "parent_primary", st["name"], f"{c['name']}：主联系人改为 {parent['name']}", school_id=c["school_id"])
    return ok()


@auth.require("teacher", "admin")
async def class_unlink_parent(request: Request):
    """班级管理者（校长、本学部负责人、班主任）解除本班学生与家长的绑定（绑定码泄露、陌生人冒绑时使用）。"""
    u = me(request)
    c = auth.check_class(u, pint(request), manage=True)
    b = await body(request)
    st = db.one("SELECT * FROM students WHERE id=? AND class_id=?", int(b.get("student_id") or 0), c["id"])
    if not st:
        raise LookupError("学生不在这个班级")
    parent = db.one("SELECT name FROM users WHERE id=?", int(b.get("parent_id") or 0)) or {"name": "?"}
    people.unlink_parent(int(b.get("parent_id") or 0), st["id"])
    # 解绑后顺便更换绑定码，避免泄露的旧码被再次使用
    db.update("students", "id=?", (st["id"],), bind_code=auth.new_code(8, "students", "bind_code"))
    sysconf.audit(request, "parent_unlink", f'{st["name"]} ↔ {parent["name"]}', f"{c['name']}，已同时更换绑定码", school_id=c["school_id"])
    return ok()


@auth.require("teacher", "admin", "student", "parent")
async def student_profile(request: Request):
    u = me(request)
    st = auth.check_student(u, pint(request))
    scope = auth.student_profile_scope(u, st)
    term_id = int(request.query_params["term_id"]) if request.query_params.get("term_id") else None
    prof = stats.student_profile(st["id"], published_only=scope["published_only"],
                                 subjects=scope["subjects"], owner_id=scope["owner_id"], term_id=term_id)
    prof["is_head"] = scope["is_head"]
    prof["scope_label"] = scope.get("scope_label", "")
    if u["role"] in ("student", "parent"):
        campus.apply_family_policy(prof, st["school_id"], st["id"])
    return ok(prof)


# ---------------------------------------------------------------- 考试
@auth.require("teacher", "admin")
async def exams_list(request: Request):
    u = me(request)
    p = request.query_params
    conds, args = ["e.school_id=?"], [u["school_id"]]
    if p.get("term_id"):
        conds.append("e.term_id=?")
        args.append(int(p["term_id"]))
    if p.get("group_id"):
        conds.append("e.group_id=?")
        args.append(int(p["group_id"]))
    rows = db.q(f"""SELECT e.id, e.school_id, e.title, e.subject, e.kind, e.rule, e.status, e.status_msg, e.created_at, e.class_ids, e.owner_id,
                   e.term_id, e.group_id, COALESCE(e.blind_review,0) AS blind_review,
                   COALESCE(t.name,'') AS term_name, COALESCE(g.title,'') AS group_title,
                   u.name AS owner_name, u.status AS owner_status,
                   (SELECT COUNT(*) FROM questions q WHERE q.exam_id=e.id) AS nq,
                   (SELECT COUNT(*) FROM submissions s WHERE s.exam_id=e.id) AS nsub,
                   (SELECT COUNT(*) FROM submissions s WHERE s.exam_id=e.id AND s.status='done') AS ndone,
                   (SELECT COUNT(*) FROM submissions s WHERE s.exam_id=e.id AND s.status='error') AS nerr,
                   (SELECT COUNT(*) FROM submissions s WHERE s.exam_id=e.id AND s.needs_review=1 AND s.status='done') AS nreview,
                   (SELECT COUNT(*) FROM submissions s WHERE s.exam_id=e.id AND s.published=1) AS npub
                   FROM exams e LEFT JOIN users u ON u.id=e.owner_id
                   LEFT JOIN terms t ON t.id=e.term_id
                   LEFT JOIN exam_groups g ON g.id=e.group_id
                   WHERE {' AND '.join(conds)} ORDER BY e.id DESC""", *args)
    names = {c["id"]: c["name"] for c in db.q("SELECT id, name FROM classes WHERE school_id=?", u["school_id"])}
    out = []
    for r in rows:
        allowed = auth.exam_visible_class_ids(u, r)
        if allowed is not None and not allowed and not campus.is_exam_grader(u, r):
            continue
        # 升学结转改过名的班级，按考试时间显示当时的班名
        r["class_names"] = [db.class_name_at(c, r.get("created_at") or 0, names.get(c, "已删除的班级"))
                            for c in (r["class_ids"] or []) if allowed is None or c in allowed]
        r["is_grader"] = campus.is_exam_grader(u, r)
        out.append(r)
    return ok(out)


def _check_group(school_id: int, group_id: int, class_ids: list) -> None:
    """挂入统考批次：考试的班级必须都属于该批次的学部（和年级），防止把考试挂进别的学部的联考（M2）。"""
    g = db.one("SELECT * FROM exam_groups WHERE id=? AND school_id=?", group_id, school_id)
    if not g:
        raise ValueError("所选统考批次不存在")
    for cid in class_ids or []:
        c = db.one("SELECT name, division, grade FROM classes WHERE id=?", cid)
        if not c:
            continue
        if g.get("division") and (c.get("division") or "") != g["division"]:
            raise ValueError(f"{c['name']} 不属于{g['division']}，不能挂入统考《{g['title']}》")
        if g.get("grade") and (c.get("grade") or "") != g["grade"]:
            raise ValueError(f"{c['name']} 不是{g['grade']}的班级，不能挂入统考《{g['title']}》")


@auth.require("teacher")
async def exams_create(request: Request):
    u = me(request)
    b = await body(request)
    kind = b.get("kind")
    if kind not in ("A", "B"):
        raise ValueError("请选择试卷类型")
    mine = set(auth.teacher_class_ids(u["id"]))
    cids = [int(c) for c in b.get("class_ids") or [] if int(c) in mine]
    if not cids:
        raise ValueError("请至少选择一个任教班级（没有班级时，先在“我的班级”里用班级邀请码加入）")
    term_id = int(b["term_id"]) if b.get("term_id") else campus.current_term_id(u["school_id"])
    if term_id and not db.one("SELECT id FROM terms WHERE id=? AND school_id=?", term_id, u["school_id"]):
        raise ValueError("所选学期不存在")
    group_id = int(b["group_id"]) if b.get("group_id") else None
    if group_id:
        _check_group(u["school_id"], group_id, cids)
    subj = _subject_fields(u["school_id"], b.get("subject") or "数学")
    mode = assigned.mode_fields({"school_id": u["school_id"], **subj}, b)      # v1.1 T7：原始分 / 赋分
    gm = b.get("grading_mode") or "teacher_only"                                # v1.1 T9：是否双评
    if gm not in scoring.GRADING_MODES:
        raise ValueError("阅卷方式只能是老师打分或双评")
    mode["grading_mode"] = gm
    mode["multi_partial_rule"] = multirule.normalize(b.get("multi_partial_rule") or "ratio")   # v1.1 T21
    mode["score_step"] = _score_step(b.get("score_step", 1))                                    # v1.1 T18
    eid = db.insert("exams", school_id=u["school_id"], owner_id=u["id"], class_ids=cids,
                    term_id=term_id, group_id=group_id, blind_review=1 if b.get("blind_review") else 0,
                    title=str(b.get("title") or "").strip() or "未命名考试", kind=kind,
                    **subj, **mode,
                    rule=b.get("rule") if b.get("rule") in ("answer_first", "steps") else "answer_first", created_at=db.now())
    if kind == "A":
        await run_in_threadpool(pipeline.setup_sheet, eid, b.get("layout") or {})
    return ok({"id": eid})


@auth.require("teacher", "admin")
async def exam_get(request: Request):
    u = me(request)
    e = auth.check_exam_for_grading(u, pint(request))   # 盲评协批老师也能打开考试（题目与评分标准，不含学生身份）
    out = pipeline.load_exam(e["id"])
    out["can_edit"] = (not u.get("acting_super")) and e["owner_id"] == u["id"] and auth.staff_capabilities(u)["can_teach"]
    out["is_grader"] = campus.is_exam_grader(u, e)
    out["can_grade"] = out["can_edit"] or out["is_grader"]
    # 只因盲评协批身份进入的老师：只能用“按题复核”，答卷列表和成绩分析不开放
    out["blind_grader_only"] = bool(out["is_grader"] and not out["can_edit"] and auth.exam_visible_class_ids(u, e) == [])
    out["grading_mode"] = e.get("grading_mode") or "teacher_only"
    out["can_assign"] = auth.can_assign_grading(u, e)              # 能否安排阅卷任务
    out["multi_partial_rule"] = e.get("multi_partial_rule") or "ratio"
    out["score_step"] = float(e.get("score_step") or 1)
    out["score_mode"] = e.get("score_mode") or "raw"
    out["score_rule_id"], out["score_rule_version"], out["assigned_at"] = e.get("score_rule_id"), e.get("score_rule_version"), e.get("assigned_at") or 0
    if out["score_mode"] == "assigned":
        r = db.one("SELECT name, version FROM score_rules WHERE id=?", e["score_rule_id"])
        out["score_rule_name"] = r["name"] if r else ""
        out["score_rule_outdated"] = bool(r and r["version"] != e.get("score_rule_version"))
    return ok(out)


@auth.require("teacher")
async def exam_patch(request: Request):
    u = me(request)
    e = auth.check_exam(u, pint(request), write=True)
    b = await body(request)
    fields = {k: b[k] for k in ("title",) if k in b}
    if "subject" in b:
        fields.update(_subject_fields(u["school_id"], b["subject"]))
    if b.get("rule") in ("answer_first", "steps"):
        fields["rule"] = b["rule"]
    if "blind_review" in b:
        fields["blind_review"] = 1 if b["blind_review"] else 0
    if "grading_mode" in b:
        if b["grading_mode"] not in scoring.GRADING_MODES:
            raise ValueError("阅卷方式只能是老师打分或双评")
        if b["grading_mode"] != (e.get("grading_mode") or "teacher_only"):
            fields["grading_mode"] = b["grading_mode"]
            sysconf.audit(request, "exam_score_mode", e["title"], "阅卷方式改为" + scoring.GRADING_MODES[b["grading_mode"]] + "（已批改的答卷不变，重新批改后生效）")
    if "term_id" in b:
        tid = int(b["term_id"]) if b["term_id"] else None
        if tid and not db.one("SELECT id FROM terms WHERE id=? AND school_id=?", tid, u["school_id"]):
            raise ValueError("所选学期不存在")
        fields["term_id"] = tid
    if "group_id" in b:
        gid = int(b["group_id"]) if b["group_id"] else None
        fields["group_id"] = gid
    if isinstance(b.get("class_ids"), list):
        mine = set(auth.teacher_class_ids(u["id"]))
        cids = [int(c) for c in b["class_ids"] if int(c) in mine]
        if cids:
            fields["class_ids"] = cids
    if "score_mode" in b or "score_rule_id" in b or "subject" in b:
        mf = assigned.mode_fields({**e, **fields}, {"score_mode": b.get("score_mode", e.get("score_mode") or "raw"), **{k: b[k] for k in ("score_rule_id", "refresh_rule_version") if k in b}})
        if mf.get("score_mode") != (e.get("score_mode") or "raw") or mf.get("score_rule_version"):
            sysconf.audit(request, "exam_score_mode", e["title"], assigned.SCORE_MODES[mf["score_mode"]] + (f"（规则版本 {mf['score_rule_version']}）" if mf.get("score_rule_version") else ""))
        fields.update(mf)
    if "score_step" in b:
        fields["score_step"] = _score_step(b["score_step"])
    multi_changed = False
    if "multi_partial_rule" in b:
        mr = multirule.normalize(b["multi_partial_rule"])
        if mr != (e.get("multi_partial_rule") or "ratio"):
            fields["multi_partial_rule"] = mr
            multi_changed = True
            sysconf.audit(request, "exam_multi_rule", e["title"], "多选题少选规则改为" + multirule.label(mr))
    eff_group = fields.get("group_id", e.get("group_id"))
    if eff_group and ("group_id" in fields or "class_ids" in fields):
        _check_group(u["school_id"], eff_group, fields.get("class_ids", e.get("class_ids") or []))
    db.update("exams", "id=?", (e["id"],), **fields)
    if "layout" in b:
        await run_in_threadpool(pipeline.setup_sheet, e["id"], b["layout"])
    if multi_changed:     # 未发布的答卷自动重算；已发布的等出卷人确认
        return ok({"ok": True, **multirule.rescore(e["id"])})
    return ok()


def _score_step(v) -> float:
    try:
        v = float(v)
    except (TypeError, ValueError):
        v = 0
    if v not in (0.5, 1):
        raise ValueError("给分步长只能是 1 分或 0.5 分")
    return v


@auth.require("teacher")
async def exam_rescore_multi(request: Request):
    """按当前多选题规则重算已发布答卷（出卷人确认后），逐题留痕并通知学生家长。"""
    e = auth.check_exam(me(request), pint(request), write=True)
    b = await body(request)
    if not b.get("confirm"):
        return ok(multirule.affected(e["id"]))
    from .campus import _log_grade_change
    subs = {}

    def log(it, old, new):
        sub = subs.get(it["submission_id"]) or db.one("SELECT * FROM submissions WHERE id=?", it["submission_id"])
        subs[it["submission_id"]] = sub
        _log_grade_change(request, e, sub, it, old, new, "多选题规则重算")
    return ok(multirule.rescore(e["id"], include_published=True, on_change=log))


def _collect_sub_files(sub_ids: list[int]) -> set[str]:
    paths: set[str] = set()
    if not sub_ids:
        return paths
    marks = ",".join("?" * len(sub_ids))
    for s in db.q(f"SELECT pages, raw FROM submissions WHERE id IN ({marks})", *sub_ids):
        for p in s.get("pages") or []:
            if isinstance(p, dict) and p.get("image"):
                paths.add(p["image"])
        for r in s.get("raw") or []:
            if isinstance(r, str) and r:
                paths.add(r)
    for it in db.q(f"SELECT crop FROM items WHERE submission_id IN ({marks}) AND COALESCE(crop,'')!=''", *sub_ids):
        paths.add(it["crop"])
    return paths


@auth.require("teacher")
async def exam_delete(request: Request):
    e = auth.check_exam(me(request), pint(request), write=True)
    sub_ids = [r["id"] for r in db.q("SELECT id FROM submissions WHERE exam_id=?", e["id"])]
    files = _collect_sub_files(sub_ids)
    for tp in db.q("SELECT image FROM template_pages WHERE exam_id=? AND COALESCE(image,'')!=''", e["id"]):
        files.add(tp["image"])
    with db.tx():
        if sub_ids:
            marks = ",".join("?" * len(sub_ids))
            db.run(f"DELETE FROM wrong_mastery WHERE item_id IN (SELECT id FROM items WHERE submission_id IN ({marks}))", *sub_ids)
        for t, col in (("regrade_requests", "exam_id=?"), ("exam_graders", "exam_id=?"), ("grading_assignments", "exam_id=?"), ("problem_items", "exam_id=?"),
                       ("items", "submission_id IN (SELECT id FROM submissions WHERE exam_id=?)"), ("submissions", "exam_id=?"),
                       ("questions", "exam_id=?"), ("regions", "exam_id=?"), ("template_pages", "exam_id=?"), ("exams", "id=?")):
            db.run(f"DELETE FROM {t} WHERE {col}", e["id"])
    db.cleanup_files(files)
    sysconf.audit(request, "exam_delete", e["title"], school_id=e["school_id"])
    return ok()


@auth.require("teacher")
async def questions_put(request: Request):
    e = auth.check_exam(me(request), pint(request), write=True)
    b = await body(request)
    qs = b.get("questions")
    if not isinstance(qs, list) or len(qs) > 200:
        raise ValueError("题目格式错误或数量超过上限（200）")
    cleaned = []
    for q in qs:
        if not isinstance(q, dict):
            raise ValueError("题目格式错误")
        qno = _clean_qno(q.get("qno"))
        if not qno:
            raise ValueError("题号不能为空")
        qtype = str(q.get("qtype") or "solve")
        if qtype not in _VALID_QTYPES:
            raise ValueError(f"不支持的题型：{qtype}")
        cleaned.append({**q, "qno": qno, "qtype": qtype})
    old = {q["qno"]: q for q in db.q("SELECT qno, multi_rule, score_step FROM questions WHERE exam_id=?", e["id"])}
    for q in cleaned:   # 没有传的“少选规则、给分步长”沿用原值
        o = old.get(q["qno"]) or {}
        q["multi_rule"] = multirule.normalize(q["multi_rule"], allow_empty=True) if "multi_rule" in q else (o.get("multi_rule") or "")
        if q.get("score_step") not in (None, "", 0):
            q["score_step"] = _score_step(q["score_step"])
        else:
            q["score_step"] = 0 if "score_step" in q else (o.get("score_step") or 0)
    pipeline.save_questions(e["id"], cleaned, keep_existing=False)
    # 同步已有答卷题目的 subjective 标记，防止修改题型后绕过主观题禁止 AI 直接出分规则（v1.1 T9）
    with db.tx():
        touched: set[int] = set()
        for q in cleaned:
            is_sub = 1 if scoring.is_subjective(q["qtype"]) else 0
            sids_q = [r["submission_id"] for r in db.q(
                "SELECT DISTINCT i.submission_id FROM items i JOIN submissions s ON s.id=i.submission_id WHERE s.exam_id=? AND i.qno=? AND COALESCE(i.subjective,0)!=?",
                e["id"], q["qno"], is_sub,
            )]
            if sids_q:
                touched.update(sids_q)
                if is_sub:
                    db.run(
                        """UPDATE items SET subjective=1,
                               ai_ref_score=COALESCE(ai_ref_score, score),
                               score=CASE WHEN score_source IN ('teacher','ai_legacy') THEN score ELSE NULL END,
                               score_source=CASE WHEN score_source IN ('teacher','ai_legacy') THEN score_source ELSE '' END,
                               needs_review=CASE WHEN score_source IN ('teacher','ai_legacy') THEN needs_review ELSE 1 END
                           WHERE qno=? AND submission_id IN (SELECT id FROM submissions WHERE exam_id=?)""",
                        q["qno"], e["id"],
                    )
                else:
                    db.run(
                        "UPDATE items SET subjective=0 WHERE qno=? AND submission_id IN (SELECT id FROM submissions WHERE exam_id=?)",
                        q["qno"], e["id"],
                    )
        for s_id in touched:
            pipeline.recompute_total(s_id)
    return ok({"ok": True, **multirule.rescore(e["id"])})


@auth.require("teacher")
async def regions_put(request: Request):
    e = auth.check_exam(me(request), pint(request), write=True)
    b = await body(request)
    raw = b.get("regions")
    if not isinstance(raw, list) or len(raw) > 500:
        raise ValueError("区域格式错误或数量超过上限（500）")
    cleaned = []
    for r in raw:
        if not isinstance(r, dict) or not r.get("bbox") or not r.get("kind"):
            continue
        kind = str(r.get("kind")).strip()
        if kind not in _VALID_REGION_KINDS:
            raise ValueError(f"不支持的区域类型：{kind}")
        try:
            page_no = int(r.get("page_no") or 1)
        except (TypeError, ValueError):
            raise ValueError("页码必须为整数")
        if not (1 <= page_no <= 500):
            raise ValueError("页码超出范围")
        bbox = r.get("bbox")
        if not isinstance(bbox, list) or len(bbox) != 4:
            raise ValueError("区域坐标必须为 4 个数值")
        coords = [float(x) for x in bbox]
        if not all(math.isfinite(x) and -0.1 <= x <= 1.5 for x in coords):
            raise ValueError("区域坐标超出合法范围")
        qno = _clean_qno(r.get("qno"))
        extra = r.get("extra") if isinstance(r.get("extra"), dict) else {}
        cleaned.append({"page_no": page_no, "qno": qno, "kind": kind, "bbox": coords, "extra": extra})
    pipeline.save_regions(e["id"], cleaned)
    return ok()


@auth.require("teacher")
async def exam_original(request: Request):
    e = auth.check_exam(me(request), pint(request), write=True)
    if e.get("status") == "building":
        raise auth.ConflictError("原卷正在识别处理中，请等待完成后再上传")
    rels = []
    for name, data in await save_uploads(request):
        rels += await run_in_threadpool(store_pages, data, name)
    with db.tx() as c:
        cur = c.execute("UPDATE exams SET status='building', status_msg='已上传，排队处理中…' WHERE id=? AND status!='building'", (e["id"],))
        if cur.rowcount != 1:
            db.cleanup_files(rels)
            raise auth.ConflictError("原卷正在识别处理中，请勿重复上传")
    worker.enqueue(pipeline.build_from_original, e["id"], rels)
    return ok({"pages": len(rels)})


@auth.require("teacher", "admin")
async def exam_candidates_get(request: Request):
    """考号名单：本场考试单独的名单；没有时显示所属统考批次的名单（只读）。"""
    u = me(request)
    e = auth.check_exam(u, pint(request))
    own = candidates.listing("exam_id", e["id"])
    grp = candidates.listing("group_id", e["group_id"]) if e.get("group_id") and not own else []
    allowed = auth.exam_visible_class_ids(u, e)
    if allowed is not None:                     # 只读查看者只看到可见班级的学生
        vis = {s["id"] for s in db.q(f"SELECT id FROM students WHERE class_id IN ({','.join('?' * len(allowed)) or 'NULL'})", *allowed)}
        own, grp = [r for r in own if r["student_id"] in vis], [r for r in grp if r["student_id"] in vis]
    idr = db.one("SELECT extra FROM regions WHERE exam_id=? AND kind='student_id' LIMIT 1", e["id"])
    digits = len((idr.get("extra") or {}).get("digits") or []) if idr else 0
    return ok({"source": "exam" if own else ("group" if grp else ""), "rows": own or grp, "sheet_digits": digits,
               "can_edit": e["owner_id"] == u["id"] and not u.get("acting_super")})


@auth.require("teacher")
async def exam_candidates_import(request: Request):
    """出卷人导入本场考试单独的考号名单（整份替换）：每行 考号,学号[,考场[,座位]]。"""
    u = me(request)
    e = auth.check_exam(u, pint(request), write=True)
    b = await body(request)
    r = candidates.import_text(e["school_id"], "exam_id", e["id"], b.get("text", ""), u["id"],
                               allowed_student_ids={s["id"] for s in exam_students(e)})
    if r["imported"]:
        sysconf.audit(request, "exam_candidates_import", e["title"], f"导入考号 {r['imported']} 个")
    return ok(r)


@auth.require("teacher")
async def exam_candidates_clear(request: Request):
    u = me(request)
    e = auth.check_exam(u, pint(request), write=True)
    db.run("DELETE FROM exam_candidates WHERE exam_id=?", e["id"])
    sysconf.audit(request, "exam_candidates_import", e["title"], "清空考号名单")
    return ok()


def exam_students(e: dict) -> list[dict]:
    cids = e["class_ids"] or []
    if not cids:
        return []
    return db.q(f"""SELECT s.id, s.student_no, s.name, s.class_id, c.name AS class_name FROM students s LEFT JOIN classes c ON c.id=s.class_id
                    WHERE s.class_id IN ({','.join('?' * len(cids))}) AND COALESCE(s.enroll_status,'active')='active'
                    ORDER BY c.name, s.student_no""", *cids)


@auth.require("teacher")
async def sheet_pdf(request: Request):
    u = me(request)
    e = auth.check_exam(u, pint(request))
    if e["kind"] != "A":
        raise ValueError("只有答题卡类考试可以下载答题卡")
    lay = SH.Layout.from_dict(e["layout"] or {})
    allowed = auth.exam_visible_class_ids(u, e)

    def build():
        pages = []
        if request.query_params.get("students"):
            sts = exam_students(e)
            if allowed is not None:
                allow_set = set(allowed)
                sts = [s for s in sts if s["class_id"] in allow_set]
            if not sts:
                raise ValueError("参加考试的班级里还没有学生名单，无法生成每人一份的答题卡。请先导入名单，或下载空白答题卡")
            for st in sts:
                pages += SH.render_pages(lay, e["id"], student=st)
        return SH.pages_to_pdf(pages or SH.render_pages(lay, e["id"]))

    pdf = await run_in_threadpool(build)
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="answer_sheet_{e["id"]}.pdf"'})


@auth.require("teacher", "admin")
async def exam_roster(request: Request):
    u = me(request)
    e = auth.check_exam(u, pint(request))
    allowed = auth.exam_visible_class_ids(u, e)
    rows = exam_students(e)
    if allowed is not None:
        allow_set = set(allowed)
        rows = [r for r in rows if r["class_id"] in allow_set]
    return ok(rows)


# ---------------------------------------------------------------- 答卷
@auth.require("teacher")
async def submissions_upload(request: Request):
    e = auth.check_exam(me(request), pint(request), write=True)
    exam = pipeline.load_exam(e["id"])
    if not exam["pages"]:
        raise ValueError("请先准备模板（答题卡类自动生成；试卷作答类需要先上传原卷）")
    npages = len(exam["pages"])
    created = []
    uploads = await save_uploads(request)
    single = (await request.form()).get("split") == "single"      # 老师确认“整个文件就是一名学生”
    plan = []
    for name, data in uploads:
        rels = await run_in_threadpool(store_pages, data, name)
        n = len(rels)
        if single or n <= npages:
            groups = [rels]
        elif n % npages == 0:
            groups = [rels[i:i + npages] for i in range(0, n, npages)]
        else:
            raise ValueError(f"“{name}”共 {n} 页，本场考试每份答卷 {npages} 页，不能整除，可能多扫或漏扫了页。"
                             f"请检查后重新上传；如果这个文件确实是同一名学生的答卷，请选择“整个文件算一份”再上传")
        plan.append((name, groups))
    for name, groups in plan:
        for gi, g in enumerate(groups):
            sid = db.insert("submissions", exam_id=e["id"], source_name=name if len(groups) == 1 else f"{name}#{gi + 1}", raw=g, created_at=db.now())
            worker.enqueue(pipeline.process_submission, sid)
            created.append(sid)
    return ok({"created": created})


@auth.require("teacher", "admin")
async def submissions_list(request: Request):
    u = me(request)
    e = auth.check_exam(u, pint(request))
    allowed = auth.exam_visible_class_ids(u, e)
    rows = db.q("""SELECT s.id, s.source_name, s.status, s.status_msg, s.total, s.max_total, s.needs_review, s.published,
                   s.student_read_at, s.parent_ack_at, s.parent_ack_by, s.parent_ack_note,
                   s.identify, s.issues, s.student_id, s.created_at, st.name, st.student_no, COALESCE(s.class_id_snapshot, st.class_id) AS class_id, c.name AS class_name
                   FROM submissions s LEFT JOIN students st ON st.id=s.student_id LEFT JOIN classes c ON c.id=COALESCE(s.class_id_snapshot, st.class_id)
                   WHERE s.exam_id=? ORDER BY s.id""", e["id"])
    if allowed is not None:
        allow_set = set(allowed)
        rows = [r for r in rows if r["class_id"] in allow_set]
    latest = {}
    for r in rows:
        if r["student_id"]:
            latest[r["student_id"]] = r["id"]
    counts: dict = {}
    for r in rows:
        if r["student_id"]:
            counts[r["student_id"]] = counts.get(r["student_id"], 0) + 1
    asg = assigned.ensure(e)          # v1.1 T7：赋分考试附上赋分（只对已发布答卷计算）
    pend = scoring.pending_by_submission(e["id"])   # v1.1 T9：待老师打分的主观题数
    probs = gradework.open_by_submission(e["id"])  # v1.1 T20：未处理问题卷
    for r in rows:
        r["ungraded"] = pend.get(r["id"], 0)
        r["problems"] = probs.get(r["id"], 0)
        r["dup"] = counts.get(r["student_id"], 0) > 1
        r["dup_old"] = r["dup"] and latest[r["student_id"]] != r["id"]      # 重复答卷中较早的一份（统计不计入）
        a = asg.get(r["student_id"]) if r["student_id"] and r["published"] and not r["dup_old"] else None
        r["assigned"], r["assigned_level"] = (a["assigned"], a["level"]) if a else (None, "")
    return ok(rows)


@auth.require("teacher", "admin")
async def exam_coverage(request: Request):
    """应交 / 实交 / 缺考 / 重复：按当前用户可见班级的名单对照。"""
    u = me(request)
    e = auth.check_exam(u, pint(request))
    allowed = auth.exam_visible_class_ids(u, e)
    roster = exam_students(e)
    if allowed is not None:
        allow_set = set(allowed)
        roster = [st for st in roster if st["class_id"] in allow_set]
    roster_ids = {st["id"] for st in roster}
    subs = db.q("SELECT id, student_id FROM submissions WHERE exam_id=? AND student_id IS NOT NULL ORDER BY id", e["id"])
    got: dict = {}
    for x in subs:
        if allowed is None or x["student_id"] in roster_ids:
            got.setdefault(x["student_id"], []).append(x["id"])
    missing = [st for st in roster if st["id"] not in got]
    dups = [{"student": next((st for st in roster if st["id"] == k), {"id": k, "name": "?"}), "ids": v} for k, v in got.items() if len(v) > 1]
    unknown = 0 if allowed is not None else db.one("SELECT COUNT(*) AS n FROM submissions WHERE exam_id=? AND student_id IS NULL AND status='done'", e["id"])["n"]
    return ok({"expected": len(roster), "submitted": len([k for k in got if k in roster_ids]),
               "missing": missing, "duplicates": dups, "unidentified": unknown})


def submission_payload(sid: int, for_family: bool = False) -> dict:
    sub = db.one("SELECT * FROM submissions WHERE id=?", sid)
    exam = db.one("SELECT id, title, subject, kind, rule, owner_id, score_step FROM exams WHERE id=?", sub["exam_id"])
    items = db.q("SELECT * FROM items WHERE submission_id=? ORDER BY id", sid)
    qs = db.q("SELECT * FROM questions WHERE exam_id=? ORDER BY sort", sub["exam_id"])
    rgs = db.q("SELECT page_no, qno, kind, bbox FROM regions WHERE exam_id=? AND COALESCE(qno,'')!=''", sub["exam_id"])
    st = db.one("""SELECT s.id, s.name, s.student_no, c.name AS class_name FROM students s LEFT JOIN classes c ON c.id=s.class_id
                   WHERE s.id=?""", sub["student_id"]) if sub["student_id"] else None
    for it in items:
        it["ungraded"] = scoring.official_score(it) is None
        it["score_source_label"] = scoring.SOURCE_LABELS.get(it.get("score_source") or "", "")
    if for_family:
        for k in ("raw", "issues", "source_name"):
            sub.pop(k, None)
        for it in items:
            for k in ("crop", "ai_ref_score", "ai_ref_steps", "ai_ref_comment", "pending_marks", "graded_by", "score_source", "score_source_label"):
                it.pop(k, None)
    return {"submission": sub, "exam": exam, "items": items, "questions": qs, "regions": rgs, "student": st}


@auth.require("teacher", "admin", "student", "parent")
async def submission_get(request: Request):
    u = me(request)
    sub = auth.check_submission_view(u, pint(request))
    if u["role"] == "student" and sub.get("published") and not (sub.get("student_read_at") or 0):
        db.update("submissions", "id=?", (sub["id"],), student_read_at=db.now())
    if u["role"] == "parent" and sub.get("published") and not (sub.get("parent_read_at") or 0):     # v1.1 T22：家长首次查看
        db.update("submissions", "id=?", (sub["id"],), parent_read_at=db.now(), parent_read_by=u["id"])
    p = submission_payload(sub["id"], for_family=u["role"] in ("student", "parent"))
    p["can_edit"] = (not u.get("acting_super")) and p["exam"]["owner_id"] == u["id"] and auth.staff_capabilities(u)["can_teach"]
    if u["role"] in ("student", "parent"):
        from .. import policy
        e_row = db.one("SELECT school_id FROM exams WHERE id=?", sub["exam_id"])
        p["policy"] = policy.for_student(sub["student_id"]) if sub.get("student_id") else campus.school_policy(e_row["school_id"] if e_row else None)
        p["appeals"] = db.q("SELECT id, item_id, qno, reason, status, reply, created_at, handled_at FROM regrade_requests WHERE submission_id=? ORDER BY id DESC", sub["id"])
    else:
        p["problems"] = [x for x in gradework.list_problems(sub["exam_id"], "open") if x["submission_id"] == sub["id"]]   # v1.1 T20
    return ok(p)


@auth.require("teacher")
async def submission_patch(request: Request):
    u = me(request)
    sid = pint(request)
    sub = db.one("SELECT * FROM submissions WHERE id=?", sid)
    if not sub:
        raise LookupError("答卷不存在")
    e = auth.check_exam(u, sub["exam_id"], write=True)
    if auth.owner_blocked(u, e, sub.get("student_id")):
        raise PermissionError("你已调离这名学生所在的班级，这份答卷由该班现任老师处理")
    b = await body(request)
    warn = {}
    if "student_id" in b:
        stid = b["student_id"] or None
        if stid and stid not in {s["id"] for s in exam_students(e)}:
            raise ValueError("这名学生不在本场考试的班级里")
        db.update("submissions", "id=?", (sid,), student_id=stid, identify="manual", **snapshot.fields_for(sub, stid))
        if stid:
            others = [r["id"] for r in db.q("SELECT id FROM submissions WHERE exam_id=? AND student_id=? AND id!=?", e["id"], stid, sid)]
            if others:
                warn["duplicates"] = others
    if b.get("items") and sub.get("status") in ("queued", "processing"):
        raise ValueError("这份答卷正在批改中，请等待批改完成后再打分")
    qrub = {q["qno"]: q.get("rubric") or [] for q in db.q("SELECT qno, rubric FROM questions WHERE exam_id=?", e["id"])}
    grade_logs: list[tuple[dict, float, float]] = []
    notify_pub = False
    pub_action = None
    idem_hdr = (request.headers.get("idempotency-key") or b.get("idempotency_key") or "").strip()
    from .. import archive
    with db.tx():
        for idx, it in enumerate(b.get("items") or []):
            row = db.one("SELECT * FROM items WHERE id=? AND submission_id=?", it.get("id"), sid)
            if not row:
                continue
            item_idem = it.get("idempotency_key") or (f"{idem_hdr}:{row['id']}:{idx}" if idem_hdr else None)
            res = scoring.apply_item_grade(
                e, sub, row, it, u["id"],
                rubric=qrub.get(row["qno"]) or [],
                expected_version=it.get("expected_version"),
                idempotency_key=item_idem,
                idem_scope="submission_patch",
                recompute=False,
            )
            if res["score_changed"] and not res["replayed"] and sub.get("published"):
                grade_logs.append((row, res["old_score"], res["new_score"]))
        if b.get("review_all"):            # “全部确认”只确认客观题；主观题必须逐题打分（v1.1 T9）
            db.run("UPDATE items SET reviewed=1 WHERE submission_id=? AND COALESCE(subjective,0)=0", sid)
        pipeline.recompute_total(sid)
        if "published" in b:
            cur_sub = db.one("SELECT status, student_id, published, publish_version FROM submissions WHERE id=?", sid)
            if b["published"]:
                if cur_sub["status"] != "done":
                    raise ValueError("这份答卷尚未批改完成，不能发布")
                if not cur_sub["student_id"]:
                    raise ValueError("请先为这份答卷选择学生，再发布")
                scoring.check_publishable(sid)
            was_pub = bool(cur_sub.get("published"))
            now_pub = int(bool(b["published"]))
            if now_pub and not was_pub:
                db.update(
                    "submissions", "id=?", (sid,),
                    published=1, published_at=db.now(), published_by=u["id"],
                    publish_version=int(cur_sub.get("publish_version") or 0) + 1,
                )
                pub_action = "publish"
            elif not now_pub and was_pub:
                db.update("submissions", "id=?", (sid,), published=0)
                if cur_sub.get("student_id"):
                    archive.invalidate_student_packs(cur_sub["student_id"])
                pub_action = "unpublish"
            else:
                db.update("submissions", "id=?", (sid,), published=now_pub)
            notify_pub = bool(now_pub and not was_pub)
    if pub_action:
        sysconf.audit(request, f"submission_{pub_action}", f"{e['title']} · 答卷 #{sid}",
                      "单份发布成绩" if pub_action == "publish" else "单份撤回发布", school_id=e["school_id"])
    if grade_logs:
        from .campus import _log_grade_change
        for row, old_sc, new_sc in grade_logs:
            _log_grade_change(request, e, sub, row, old_sc, new_sc, "答卷复核页")
    if notify_pub:
        _notify_published(e, [sid])
    return ok({"ok": True, **warn})


def _notify_published(exam: dict, sub_ids: list[int]) -> None:
    if not sub_ids:
        return
    marks = ",".join("?" * len(sub_ids))
    rows = db.q(
        f"""SELECT s.id, s.student_id, st.user_id, st.name
            FROM submissions s JOIN students st ON st.id=s.student_id
            WHERE s.id IN ({marks}) AND s.published=1""",
        *sub_ids,
    )
    for r in rows:
        if r.get("user_id"):
            campus.notify(r["user_id"], "score_pub", f"新成绩已发布：{exam['title']}",
                          "点击查看批改后的试卷与逐题解析。", f"#/paper/{r['id']}", exam.get("school_id"))
        pids = [p["parent_id"] for p in db.q("SELECT parent_id FROM parent_links WHERE student_id=?", r["student_id"])]
        if pids:
            campus.notify(pids, "score_pub", f"{r['name']} 新成绩已发布：{exam['title']}",
                          "点击查看试卷解析并签字确认。", f"#/kpaper/{r['student_id']}/{r['id']}", exam.get("school_id"))


@auth.require("teacher")
async def submission_regrade(request: Request):
    from .. import archive
    sub = db.one("SELECT * FROM submissions WHERE id=?", pint(request))
    if not sub:
        raise LookupError("答卷不存在")
    e = auth.check_exam(me(request), sub["exam_id"], write=True)
    if auth.owner_blocked(me(request), e, sub.get("student_id")):
        raise PermissionError("你已调离这名学生所在的班级，这份答卷由该班现任老师处理")
    with db.tx() as c:
        cur = c.execute(
            "UPDATE submissions SET status='queued', published=0, status_msg='重新批改排队中', "
            "pipeline_gen=COALESCE(pipeline_gen,1)+1 WHERE id=? AND status NOT IN ('queued','processing')",
            (sub["id"],),
        )
        if cur.rowcount != 1:
            raise ValueError("这份答卷正在排队或批改中，请勿重复提交")
        if sub.get("published") and sub.get("student_id"):
            archive.invalidate_student_packs(sub["student_id"])
    sysconf.audit(request, "submission_regrade", f"{e['title']} · 答卷 #{sub['id']}",
                  "重新批改" + ("（原已发布）" if sub.get("published") else ""), school_id=e["school_id"])
    worker.enqueue(pipeline.process_submission, sub["id"])
    return ok()


@auth.require("teacher")
async def submission_delete(request: Request):
    sub = db.one("SELECT * FROM submissions WHERE id=?", pint(request))
    if not sub:
        raise LookupError("答卷不存在")
    e = auth.check_exam(me(request), sub["exam_id"], write=True)
    if auth.owner_blocked(me(request), e, sub.get("student_id")):
        raise PermissionError("你已调离这名学生所在的班级，这份答卷由该班现任老师处理")
    files = _collect_sub_files([sub["id"]])
    with db.tx():
        db.run("DELETE FROM wrong_mastery WHERE item_id IN (SELECT id FROM items WHERE submission_id=?)", sub["id"])
        db.run("DELETE FROM items WHERE submission_id=?", sub["id"])
        db.run("DELETE FROM grading_assignments WHERE submission_id=?", sub["id"])
        db.run("UPDATE problem_items SET status='resolved', action='reupload', handle_note='答卷已删除', handled_at=? WHERE submission_id=? AND status='open'", db.now(), sub["id"])
        db.run("DELETE FROM submissions WHERE id=?", sub["id"])
    db.cleanup_files(files)
    return ok()


@auth.require("teacher")
async def exam_publish(request: Request):
    """批量发布（ids 为空时发布全部已复核答卷）或撤回（unpublish=true）。"""
    e = auth.check_exam(me(request), pint(request), write=True)
    b = await body(request)
    ids = [int(i) for i in (b.get("ids") or [])]
    idcond, idargs = (f" AND id IN ({','.join('?' * len(ids))})", ids) if ids else ("", [])
    xc, xa = auth.owner_excluded_sql(e)   # 已调离班级的答卷不受出卷人批量操作影响
    idcond, idargs = idcond + xc, idargs + xa
    if ids:
        ids = [r["id"] for r in db.q(f"SELECT id FROM submissions WHERE exam_id=?{idcond}", e["id"], *idargs)]
        idcond, idargs = (f" AND id IN ({','.join('?' * len(ids))})", ids) if ids else (" AND 0", [])
    if b.get("unpublish"):
        from .. import archive
        with db.tx():
            affected = db.q(f"SELECT id, student_id FROM submissions WHERE exam_id=? AND published=1{idcond}", e["id"], *idargs)
            n = len(affected)
            db.run(f"UPDATE submissions SET published=0 WHERE exam_id=?{idcond}", e["id"], *idargs)
            for st_id in {r["student_id"] for r in affected if r.get("student_id")}:
                archive.invalidate_student_packs(st_id)
        if n:
            sysconf.audit(request, "exam_unpublish", e["title"], f"撤回发布 {n} 份答卷", school_id=e["school_id"])
        return ok({"unpublished": n, "published": db.one("SELECT COUNT(*) AS c FROM submissions WHERE exam_id=? AND published=1", e["id"])["c"]})
    cond = "" if (b.get("include_review") or ids) else " AND needs_review=0"
    if ids:   # 选中发布即视为老师已复核（仅限本场考试下的答卷，防止跨考试重算）
        valid_ids = [
            r["id"] for r in db.q(
                f"SELECT id FROM submissions WHERE exam_id=? AND id IN ({','.join('?' * len(ids))})",
                e["id"], *ids,
            )
        ]
        if valid_ids:
            vmarks = ",".join("?" * len(valid_ids))
            db.run(f"UPDATE items SET reviewed=1 WHERE submission_id IN ({vmarks}) AND COALESCE(subjective,0)=0", *valid_ids)
            for i in valid_ids:
                pipeline.recompute_total(i)
    # v1.1 T9：还有主观题没有老师打分的答卷不发布；v1.1 T20：有未处理问题卷的也不发布
    with db.tx():
        pend = scoring.pending_by_submission(e["id"])
        probs = gradework.open_by_submission(e["id"])
        cand = [r["id"] for r in db.q(
            f"SELECT id FROM submissions WHERE exam_id=? AND status='done' AND student_id IS NOT NULL AND published=0{cond}{idcond}",
            e["id"], *idargs)]
        newly_pub = [i for i in cand if not pend.get(i) and not probs.get(i)]
        # 提示：有多少份因为主观题待老师打分而没有发布（包括“发布全部已复核”时被跳过的）
        skipped = sum(1 for r in db.q(f"SELECT id FROM submissions WHERE exam_id=? AND status='done' AND student_id IS NOT NULL AND published=0{idcond}",
                                      e["id"], *idargs) if pend.get(r["id"]))
        skipped_p = sum(1 for i in cand if probs.get(i) and not pend.get(i))
        if newly_pub:
            now_ts = db.now()
            uid = me(request)["id"]
            db.run(
                f"UPDATE submissions SET published=1, published_at=?, published_by=?, "
                f"publish_version=COALESCE(publish_version,0)+1 WHERE id IN ({','.join('?' * len(newly_pub))})",
                now_ts, uid, *newly_pub,
            )
    if newly_pub:
        sysconf.audit(request, "exam_publish", e["title"], f"发布 {len(newly_pub)} 份答卷", school_id=e["school_id"])
        _notify_published(e, newly_pub)
    return ok({"published": db.one("SELECT COUNT(*) AS c FROM submissions WHERE exam_id=? AND published=1", e["id"])["c"],
               "skipped_ungraded": skipped, "skipped_problems": skipped_p})


@auth.require("teacher")
async def exam_regrade(request: Request):
    """批量重新批改：ids 指定的答卷，或 scope=failed（全部失败的）/ all（全部）。会覆盖老师改过的分数。"""
    e = auth.check_exam(me(request), pint(request), write=True)
    b = await body(request)
    xc, xa = auth.owner_excluded_sql(e)
    if b.get("ids"):
        ids = [int(i) for i in b["ids"]]
        rows = db.q(f"SELECT id FROM submissions WHERE exam_id=? AND id IN ({','.join('?' * len(ids))}) AND status IN ('done','error'){xc}", e["id"], *ids, *xa)
    elif b.get("scope") == "all":
        rows = db.q(f"SELECT id FROM submissions WHERE exam_id=? AND status IN ('done','error'){xc}", e["id"], *xa)
    else:
        rows = db.q(f"SELECT id FROM submissions WHERE exam_id=? AND status='error'{xc}", e["id"], *xa)
    from .. import archive
    queued_ids: list[int] = []
    with db.tx() as c:
        for r in rows:
            sub_meta = db.one("SELECT published, student_id FROM submissions WHERE id=?", r["id"]) or {}
            cur = c.execute(
                "UPDATE submissions SET status='queued', status_msg='重新批改排队中', published=0, "
                "pipeline_gen=COALESCE(pipeline_gen,1)+1 WHERE id=? AND status NOT IN ('queued','processing')",
                (r["id"],),
            )
            if cur.rowcount == 1:
                queued_ids.append(r["id"])
                if sub_meta.get("published") and sub_meta.get("student_id"):
                    archive.invalidate_student_packs(sub_meta["student_id"])
    if queued_ids:
        sysconf.audit(request, "exam_regrade", e["title"], f"批量重新批改 {len(queued_ids)} 份答卷", school_id=e["school_id"])
    for sid_ in queued_ids:
        worker.enqueue(pipeline.process_submission, sid_)
    return ok({"queued": len(queued_ids)})


@auth.require("teacher", "admin", "student", "parent")
async def submission_pdf(request: Request):
    from .. import render

    u = me(request)
    sub = auth.check_submission_view(u, pint(request))
    if sub["status"] != "done":
        raise LookupError("答卷尚未批改完成")
    wm = ""
    if u["role"] in ("student", "parent"):           # v1.1 T22：学生、家长下载的批改试卷带查看人水印
        wm = f"{u.get('name') or u.get('login')} {time.strftime('%Y-%m-%d')}"
    pdf = await run_in_threadpool(render.submission_pdf, sub["id"], wm)
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'attachment; filename="marked_{sub["id"]}.pdf"'})


@auth.require("teacher", "admin")
async def exam_stats(request: Request):
    u = me(request)
    e = auth.check_exam(u, pint(request))
    allowed = auth.exam_visible_class_ids(u, e)
    cid = request.query_params.get("class_id")
    return ok(stats.exam_stats(e["id"], int(cid) if cid else None, allowed_class_ids=allowed))


@auth.require("teacher", "admin")
async def exam_ai_deviation(request: Request):
    """本场考试 AI 参考分与老师打分的偏差（逐题）。"""
    e = auth.check_exam(me(request), pint(request))
    return ok({"grading_mode": e.get("grading_mode") or "teacher_only", **scoring.deviation(exam_id=e["id"])})


@auth.require("teacher", "admin")
async def exam_csv(request: Request):
    u = me(request)
    e = auth.check_exam(u, pint(request))
    allowed = auth.exam_visible_class_ids(u, e)
    qs = db.q("SELECT qno, score FROM questions WHERE exam_id=? ORDER BY sort", e["id"])
    subs = db.q("""SELECT s.id, s.total, s.max_total, s.student_id, s.published, st.name, st.student_no, COALESCE(s.class_id_snapshot, st.class_id) AS class_id, c.name AS class_name FROM submissions s
                   LEFT JOIN students st ON st.id=s.student_id LEFT JOIN classes c ON c.id=COALESCE(s.class_id_snapshot, st.class_id)
                   WHERE s.exam_id=? AND s.status='done' ORDER BY st.student_no""", e["id"])
    if allowed is not None:
        allow_set = set(allowed)
        subs = [s for s in subs if s["class_id"] in allow_set]
    buf = io.StringIO()
    w = csv.writer(buf)
    asg = assigned.ensure(e)
    extra_h = ["赋分", "赋分等级"] if (e.get("score_mode") or "raw") == "assigned" else []
    w.writerow(["学号", "姓名", "班级", "原始分" if extra_h else "总分", "满分", *extra_h] + [csv_cell(f"第{q['qno']}题({q['score']:g})") for q in qs])
    for s in subs:
        sc = {i["qno"]: i["score"] for i in db.q("SELECT qno, score FROM items WHERE submission_id=?", s["id"])}
        a = asg.get(s["student_id"]) if s["published"] else None
        extra = ([a["assigned"], a["level"]] if a else ["", ""]) if extra_h else []
        w.writerow([csv_cell(s["student_no"] or ""), csv_cell(s["name"] or "未识别"), csv_cell(s["class_name"] or ""), s["total"], s["max_total"], *extra]
                   + [sc.get(q["qno"], "") for q in qs])
    sysconf.audit(request, "score_export", e["title"], f"导出 {len(subs)} 人成绩")
    return Response("﻿" + internal_csv(buf.getvalue(), u), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="scores_{e["id"]}.csv"'})


routes = [
    Route("/api/teacher/classes", my_classes), Route("/api/teacher/classes/join", join_class, methods=["POST"]),
    Route("/api/teacher/classes/{id:int}/leave", leave_class, methods=["POST"]),
    Route("/api/classes/{id:int}/students", class_student_create, methods=["POST"]),
    Route("/api/classes/{id:int}/students/{sid:int}", class_student_patch, methods=["PATCH"]),
    Route("/api/classes/{id:int}/students/{sid:int}", class_student_remove, methods=["DELETE"]),
    Route("/api/classes/{id:int}", class_detail),
    Route("/api/classes/{id:int}/students/import", class_import, methods=["POST"]),
    Route("/api/students/{id:int}/bind-code/reset", reset_bind_code, methods=["POST"]),
    Route("/api/students/{id:int}/activation-code/reset", reset_activation_code, methods=["POST"]),
    Route("/api/classes/{id:int}/parent-links/delete", class_unlink_parent, methods=["POST"]),
    Route("/api/classes/{id:int}/parent-links/primary", class_parent_primary, methods=["POST"]),
    Route("/api/classes/{id:int}/students/{sid:int}/id-no", student_id_reveal),
    Route("/api/students/{id:int}/profile", student_profile),
    Route("/api/exams", exams_list), Route("/api/exams", exams_create, methods=["POST"]),
    Route("/api/exams/{id:int}", exam_get), Route("/api/exams/{id:int}", exam_patch, methods=["PATCH"]),
    Route("/api/exams/{id:int}", exam_delete, methods=["DELETE"]),
    Route("/api/exams/{id:int}/questions", questions_put, methods=["PUT"]),
    Route("/api/exams/{id:int}/regions", regions_put, methods=["PUT"]),
    Route("/api/exams/{id:int}/original", exam_original, methods=["POST"]),
    Route("/api/exams/{id:int}/sheet.pdf", sheet_pdf),
    Route("/api/exams/{id:int}/roster", exam_roster),
    Route("/api/exams/{id:int}/candidates", exam_candidates_get),
    Route("/api/exams/{id:int}/candidates", exam_candidates_import, methods=["POST"]),
    Route("/api/exams/{id:int}/candidates", exam_candidates_clear, methods=["DELETE"]),
    Route("/api/exams/{id:int}/submissions", submissions_list),
    Route("/api/exams/{id:int}/submissions", submissions_upload, methods=["POST"]),
    Route("/api/exams/{id:int}/publish", exam_publish, methods=["POST"]),
    Route("/api/exams/{id:int}/rescore-multi", exam_rescore_multi, methods=["POST"]),
    Route("/api/exams/{id:int}/regrade", exam_regrade, methods=["POST"]),
    Route("/api/exams/{id:int}/coverage", exam_coverage),
    Route("/api/exams/{id:int}/stats", exam_stats), Route("/api/exams/{id:int}/ai-deviation", exam_ai_deviation), Route("/api/exams/{id:int}/scores.csv", exam_csv),
    Route("/api/submissions/{id:int}", submission_get), Route("/api/submissions/{id:int}", submission_patch, methods=["PATCH"]),
    Route("/api/submissions/{id:int}", submission_delete, methods=["DELETE"]),
    Route("/api/submissions/{id:int}/regrade", submission_regrade, methods=["POST"]),
    Route("/api/submissions/{id:int}/marked.pdf", submission_pdf),
]
