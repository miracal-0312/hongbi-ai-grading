"""学校管理进阶接口：学年学期、学校级合规策略、多科统考批次、协同阅卷/按题流水复核、判分申诉、站内通知、知识点词库与错题本 PDF。"""
from __future__ import annotations

import csv
import io

from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import Response
from starlette.routing import Route

from .. import assigned, auth, campus, candidates, db, gradework, org, pipeline, policy, render, scoring, stats, subjects, sysconf
from .common import body, csv_cell, internal_csv, me, ok, pint


def _require_principal(u: dict) -> None:
    if not auth.staff_capabilities(u)["is_principal"]:
        raise PermissionError("仅校长或平台管理员可执行此操作")


def _require_manage(u: dict) -> dict:
    cap = auth.staff_capabilities(u)
    if not cap["can_manage_classes"]:
        raise PermissionError("仅校长或学部负责人可执行此操作")
    return cap


# ---------------------------------------------------------------- 1. 学年学期
@auth.require("admin", "teacher")
async def terms_list(request: Request):
    return ok(campus.list_terms(me(request)["school_id"]))


@auth.require("admin")
async def terms_create(request: Request):
    u = me(request)
    _require_principal(u)
    sid = u["school_id"]
    b = await body(request)
    name = str(b.get("name") or "").strip()[:50]
    if not name:
        raise ValueError("请填写学期名称（如 2026-2027学年第一学期）")
    if db.one("SELECT id FROM terms WHERE school_id=? AND lower(trim(name))=lower(?)", sid, name):
        raise ValueError(f"学期“{name}”已存在")
    start_date = str(b.get("start_date") or "").strip()[:20]
    end_date = str(b.get("end_date") or "").strip()[:20]
    set_cur = bool(b.get("set_current"))
    with db.tx():
        if set_cur:
            db.run("UPDATE terms SET is_current=0 WHERE school_id=?", sid)
        tid = db.insert(
            "terms", school_id=sid, name=name, start_date=start_date, end_date=end_date,
            is_current=1 if set_cur else 0, archived=0, created_at=db.now(),
        )
    sysconf.audit(request, "term_create", name, "设为当前学期" if set_cur else "")
    return ok({"id": tid})


@auth.require("admin")
async def terms_patch(request: Request):
    u = me(request)
    _require_principal(u)
    sid = u["school_id"]
    tid = pint(request)
    t = db.one("SELECT * FROM terms WHERE id=? AND school_id=?", tid, sid)
    if not t:
        raise LookupError("学期不存在")
    b = await body(request)
    fields, notes = {}, []
    if "name" in b:
        nm = str(b.get("name") or "").strip()[:50]
        if not nm:
            raise ValueError("学期名称不能为空")
        if db.one("SELECT id FROM terms WHERE school_id=? AND lower(trim(name))=lower(?) AND id!=?", sid, nm, tid):
            raise ValueError(f"学期“{nm}”已存在")
        fields["name"] = nm
        notes.append(f"改名 {nm}")
    if "start_date" in b:
        fields["start_date"] = str(b.get("start_date") or "").strip()[:20]
    if "end_date" in b:
        fields["end_date"] = str(b.get("end_date") or "").strip()[:20]
    if "archived" in b:
        arch = 1 if b["archived"] else 0
        if arch and t.get("is_current") and not b.get("set_current"):
            raise ValueError("当前激活学期不能直接归档，请先切换其他学期为当前学期")
        fields["archived"] = arch
        notes.append("归档" if arch else "恢复")
    with db.tx():
        if b.get("set_current"):
            db.run("UPDATE terms SET is_current=0 WHERE school_id=?", sid)
            fields["is_current"] = 1
            fields["archived"] = 0
            notes.append("设为当前学期")
        if fields:
            db.update("terms", "id=?", (tid,), **fields)
    if notes:
        sysconf.audit(request, "term_update", fields.get("name", t["name"]), "；".join(notes))
    return ok()


# ---------------------------------------------------------------- 2. 学校级合规策略
def _policy_scope(u: dict, params: dict, write: bool = False) -> tuple[int, int]:
    """策略设置的层级：学校（0,0）/ 学部 / 年级。写入时：学校级仅校长；学部、年级级校长或该学部负责人。"""
    sid = u["school_id"]
    did = int(params.get("division_id") or 0)
    gno = int(params.get("grade_no") or 0)
    if did:
        d = db.one("SELECT * FROM school_divisions WHERE id=? AND school_id=? AND enabled=1", did, sid)
        if not d:
            raise ValueError("学部不存在")
        if gno and not d["grade_min"] <= gno <= d["grade_max"]:
            raise ValueError("该年级不属于所选学部")
    elif gno:
        did = (org.division_of_grade(sid, gno) or {}).get("id") or 0
        if not did:
            raise ValueError("本校没有开设该年级")
    if write:
        cap = auth.staff_capabilities(u)
        if not cap["is_principal"]:
            if not did:
                raise PermissionError("学校级策略只有校长可以修改")
            d = db.one("SELECT name FROM school_divisions WHERE id=?", did)
            if d["name"] not in cap["manage_divisions"]:
                raise PermissionError("只能修改自己负责学部的策略")
    return did, gno


@auth.require("admin", "teacher")
async def school_policy_get(request: Request):
    """不带参数：学校级生效策略（兼容旧接口）。带 division_id / grade_no：该级的设置详情（生效值、本级覆写、来源）。"""
    u = me(request)
    p = request.query_params
    if not p.get("division_id") and not p.get("grade_no") and not p.get("detail"):
        return ok(campus.school_policy(u["school_id"]))
    did, gno = _policy_scope(u, p)
    out = policy.scope_view(u["school_id"], did or None, gno or None)
    out["overrides"] = policy.overrides(u["school_id"])
    return ok(out)


@auth.require("admin")
async def school_policy_put(request: Request):
    u = me(request)
    b = await body(request)
    did, gno = _policy_scope(u, b, write=True)
    changes = {k: b[k] for k in policy.KEYS if k in b}
    reset = [k for k in (b.get("reset") or []) if k in policy.KEYS] if (did or gno) else []
    after = policy.save(u["school_id"], did, gno, changes, reset, u["id"])
    eff = after["effective"]
    scope = "学校" if not did else (db.one("SELECT name FROM school_divisions WHERE id=?", did)["name"] +
                                   (org.grade_name(gno, org.edu_system(u["school_id"])) if gno else ""))
    sysconf.audit(
        request, "school_settings_update", f"成绩展示策略（{scope}）",
        f"成绩={eff['score_display']}；排名={eff['rank_visibility']}；班均={eff['show_class_avg_to_family']}；申诉={eff['allow_regrade_request']}"
        + (f"；本级覆写={'、'.join(policy.LABELS[k] for k in after['own']) or '无（全部沿用上级）'}" if did else ""),
    )
    if not did and not b.get("detail"):
        return ok(eff)
    after["overrides"] = policy.overrides(u["school_id"])
    return ok(after)


# ---------------------------------------------------------------- 3. 学生班级历史
@auth.require("admin", "teacher")
async def student_history(request: Request):
    u = me(request)
    st = auth.check_student(u, pint(request))
    rows = db.q(
        """SELECT h.*, COALESCE(t.name, '') AS term_name
           FROM student_class_history h
           LEFT JOIN terms t ON t.id=h.term_id
           WHERE h.student_id=? ORDER BY h.id DESC""",
        st["id"],
    )
    return ok({"student": {"id": st["id"], "name": st["name"], "student_no": st["student_no"],
                           "enroll_status": st.get("enroll_status") or "active"}, "history": rows})


# ---------------------------------------------------------------- 4. 多科统考 / 联考批次
def _user_school_for_groups(u: dict, student_id: int | None = None) -> int | None:
    if u.get("school_id"):
        return u["school_id"]
    if u["role"] == "parent":
        if student_id:
            st = auth.check_student(u, student_id)
            return st["school_id"]
        cids = auth.child_ids(u["id"])
        if cids:
            st = db.one("SELECT school_id FROM students WHERE id=?", cids[0])
            return st["school_id"] if st else None
    return None


@auth.require("admin", "teacher", "student", "parent")
async def exam_groups_list(request: Request):
    u = me(request)
    p = request.query_params
    st_id = int(p["student_id"]) if p.get("student_id") else (auth.student_id_of(u["id"]) if u["role"] == "student" else None)
    sid = _user_school_for_groups(u, st_id)
    if not sid:
        return ok([])
    conds, args = ["g.school_id=?"], [sid]
    if p.get("term_id"):
        conds.append("g.term_id=?")
        args.append(int(p["term_id"]))
    rows = db.q(
        f"""SELECT g.*, COALESCE(t.name, '') AS term_name,
                   (SELECT COUNT(*) FROM exams e WHERE e.group_id=g.id) AS exam_count
            FROM exam_groups g
            LEFT JOIN terms t ON t.id=g.term_id
            WHERE {' AND '.join(conds)}
            ORDER BY g.id DESC""",
        *args,
    )
    if u["role"] in ("student", "parent"):
        # 学生 / 家长只看到包含自己（孩子）班级考试的统考批次
        my_cids = set()
        if st_id:
            st = auth.check_student(u, st_id)
            my_cids.add(st["class_id"])
        elif u["role"] == "parent":
            kids = auth.child_ids(u["id"])
            if kids:
                my_cids = {r["class_id"] for r in db.q(f"SELECT class_id FROM students WHERE id IN ({','.join('?' * len(kids))})", *kids)}
        keep = set()
        for r in rows:
            for e in db.q("SELECT class_ids FROM exams WHERE group_id=?", r["id"]):
                if set(e.get("class_ids") or []) & my_cids:
                    keep.add(r["id"])
                    break
        rows = [r for r in rows if r["id"] in keep]
    for r in rows:
        r["kind_name"] = campus.EXAM_GROUP_KINDS.get(r["kind"], r["kind"])
    return ok(rows)


@auth.require("admin")
async def exam_groups_create(request: Request):
    u = me(request)
    cap = _require_manage(u)
    sid = u["school_id"]
    b = await body(request)
    title = str(b.get("title") or "").strip()[:60]
    if not title:
        raise ValueError("请填写统考名称（如 2026上学期高三期中联考）")
    kind = str(b.get("kind") or "monthly").strip()
    if kind not in campus.EXAM_GROUP_KINDS:
        kind = "monthly"
    div = str(b.get("division") or "").strip()
    if div and div not in org.division_names(sid):
        raise ValueError("学部无效：本校没有开设该学部")
    if not cap["is_principal"]:
        if not div:
            div = next(iter(cap["manage_divisions"])) if len(cap["manage_divisions"]) == 1 else ""
        if not div or div not in cap["manage_divisions"]:
            raise PermissionError("学部负责人只能在自己负责的学部创建统考批次")
    grade = str(b.get("grade") or "").strip()[:20]
    tid = int(b["term_id"]) if b.get("term_id") else campus.current_term_id(sid)
    if tid and not db.one("SELECT id FROM terms WHERE id=? AND school_id=?", tid, sid):
        raise ValueError("所选学期不存在")
    gid = db.insert(
        "exam_groups", school_id=sid, term_id=tid, title=title, kind=kind,
        division=div, grade=grade, created_by=u["id"], created_at=db.now(), **org.ids_for(sid, div, grade),
    )
    sysconf.audit(request, "exam_group_create", title, campus.EXAM_GROUP_KINDS[kind])
    return ok({"id": gid})


def _group_for_manage(u: dict, gid: int) -> dict:
    cap = _require_manage(u)
    g = db.one("SELECT * FROM exam_groups WHERE id=? AND school_id=?", gid, u["school_id"])
    if not g:
        raise LookupError("统考批次不存在")
    if not cap["is_principal"] and (g.get("division") not in cap["manage_divisions"]):
        raise PermissionError("没有权限修改其他学部的统考批次")
    return g


@auth.require("admin")
async def exam_group_candidates_get(request: Request):
    u = me(request)
    g = _group_for_manage(u, pint(request))
    return ok({"rows": candidates.listing("group_id", g["id"])})


@auth.require("admin")
async def exam_group_candidates_import(request: Request):
    """统考批次的考号名单（各科共用，整份替换）：每行 考号,学号[,考场[,座位]]。"""
    u = me(request)
    g = _group_for_manage(u, pint(request))
    b = await body(request)
    r = candidates.import_text(u["school_id"], "group_id", g["id"], b.get("text", ""), u["id"])
    if r["imported"]:
        sysconf.audit(request, "exam_candidates_import", g["title"], f"统考考号 {r['imported']} 个")
    return ok(r)


@auth.require("admin")
async def exam_group_candidates_clear(request: Request):
    u = me(request)
    g = _group_for_manage(u, pint(request))
    db.run("DELETE FROM exam_candidates WHERE group_id=?", g["id"])
    sysconf.audit(request, "exam_candidates_import", g["title"], "清空统考考号名单")
    return ok()


# ---------------------------------------------------------------- 赋分规则（v1.1 T7）
@auth.require("admin", "teacher")
async def score_rules_list(request: Request):
    u = me(request)
    if not org.capabilities(u["school_id"])["assigned_scores"]:
        return ok({"rules": [], "available": False, "can_edit": False})
    return ok({"rules": assigned.rules(u["school_id"]), "available": True,
               "can_edit": auth.staff_capabilities(u)["is_principal"]})


@auth.require("admin")
async def score_rules_create(request: Request):
    u = me(request)
    _require_principal(u)
    if not org.capabilities(u["school_id"])["assigned_scores"]:
        raise ValueError("本校没有开设高中，不能使用赋分")
    b = await body(request)
    rid = assigned.create_rule(u["school_id"], b.get("name"), b.get("rule"), u["id"])
    sysconf.audit(request, "score_rule_update", str(b.get("name") or "")[:40], "新建赋分规则")
    return ok({"id": rid})


@auth.require("admin")
async def score_rules_patch(request: Request):
    u = me(request)
    _require_principal(u)
    b = await body(request)
    before = db.one("SELECT * FROM score_rules WHERE id=? AND school_id=?", pint(request), u["school_id"])
    if b.get("archive"):
        if not before:
            raise LookupError("赋分规则不存在")
        if db.one("SELECT COUNT(*) AS n FROM score_rules WHERE school_id=? AND archived=0", u["school_id"])["n"] <= 1:
            raise ValueError("至少保留一条赋分规则")
        db.update("score_rules", "id=?", (before["id"],), archived=1)
        sysconf.audit(request, "score_rule_update", before["name"], "停用（已选用的考试不受影响）")
        return ok()
    r = assigned.update_rule(u["school_id"], pint(request), b.get("name"), b.get("rule"), u["id"])
    if before and r["version"] != before["version"]:
        sysconf.audit(request, "score_rule_update", r["name"], f"修改为第 {r['version']} 版（已选用旧版本的考试不受影响）")
    return ok({"id": r["id"], "version": r["version"]})


@auth.require("admin")
async def exam_groups_patch(request: Request):
    u = me(request)
    cap = _require_manage(u)
    sid = u["school_id"]
    gid = pint(request)
    g = db.one("SELECT * FROM exam_groups WHERE id=? AND school_id=?", gid, sid)
    if not g:
        raise LookupError("统考批次不存在")
    if not cap["is_principal"] and (g.get("division") not in cap["manage_divisions"]):
        raise PermissionError("没有权限修改其他学部的统考批次")
    b = await body(request)
    fields = {}
    if str(b.get("title") or "").strip():
        fields["title"] = str(b["title"]).strip()[:60]
    if b.get("kind") in campus.EXAM_GROUP_KINDS:
        fields["kind"] = b["kind"]
    if "grade" in b:
        fields["grade"] = str(b.get("grade") or "").strip()[:20]
        fields["grade_no"] = org.ids_for(sid, g.get("division"), fields["grade"])["grade_no"]
    if b.get("term_id"):
        tid = int(b["term_id"])
        if not db.one("SELECT id FROM terms WHERE id=? AND school_id=?", tid, sid):
            raise ValueError("所选学期不存在")
        fields["term_id"] = tid
    if fields:
        db.update("exam_groups", "id=?", (gid,), **fields)
        sysconf.audit(request, "exam_group_update", fields.get("title", g["title"]))
    return ok()


@auth.require("admin")
async def exam_groups_delete(request: Request):
    u = me(request)
    cap = _require_manage(u)
    sid = u["school_id"]
    gid = pint(request)
    g = db.one("SELECT * FROM exam_groups WHERE id=? AND school_id=?", gid, sid)
    if not g:
        raise LookupError("统考批次不存在")
    if not cap["is_principal"] and (g.get("division") not in cap["manage_divisions"]):
        raise PermissionError("没有权限删除其他学部的统考批次")
    with db.tx():
        db.run("UPDATE exams SET group_id=NULL WHERE group_id=?", gid)
        db.run("DELETE FROM exam_groups WHERE id=?", gid)
    sysconf.audit(request, "exam_group_delete", g["title"])
    return ok()


def _group_student(u: dict, g: dict, request: Request) -> dict:
    if u["role"] == "student":
        st_id = auth.student_id_of(u["id"])
        if not st_id:
            raise PermissionError("没有学生档案")
    else:
        raw_sid = request.query_params.get("student_id")
        cids = auth.child_ids(u["id"])
        st_id = int(raw_sid) if raw_sid else (cids[0] if cids else 0)
        if not st_id:
            raise PermissionError("未绑定孩子")
    st = auth.check_student(u, st_id)
    if st["school_id"] != g["school_id"]:
        raise PermissionError("没有权限查看该统考")
    return st


def _staff_exam_access(u: dict, g: dict) -> dict[int, list[int] | None]:
    """教职工：每场考试按各自的查看权限过滤（科任老师只看本学科，班主任看本班全科，负责人看管辖范围）。"""
    if g["school_id"] != u.get("school_id"):
        raise PermissionError("没有权限查看该统考")
    access: dict[int, list[int] | None] = {}
    for e in db.q("SELECT * FROM exams WHERE group_id=?", g["id"]):
        vis = auth.exam_visible_class_ids(u, e)
        if vis is None or vis:
            access[e["id"]] = vis
    return access


def _family_view(res: dict, st: dict, pol: dict) -> dict:
    """学生 / 家长：排名在全体参考学生中计算，只返回本人一行；按学校策略隐藏排名、班均或精确分（M1、M4）。"""
    mine = next((s for s in res["students"] if s["student_id"] == st["id"]), None)
    total_n = len(res["students"])
    my_cid = mine["class_id"] if mine else st["class_id"]      # 考试时所在班级（班级快照）
    cls_n = sum(1 for s in res["students"] if s["class_id"] == my_cid)
    res["students"] = [mine] if mine else []
    res["class_summary"] = [c for c in res["class_summary"] if c["class_id"] == my_cid] if pol.get("show_class_avg_to_family", True) else []
    for c in res["class_summary"]:
        c.pop("max_total", None)
        c.pop("min_total", None)
    if mine:
        mine["rank_of"], mine["class_rank_of"] = total_n, cls_n
        rv = pol.get("rank_visibility", "exact")
        if rv == "hide":
            mine["rank"] = mine["class_rank"] = None
            mine["rank_of"] = mine["class_rank_of"] = None
        elif rv == "percentile":
            mine["rank_label"] = campus._percentile_label(mine["rank"], total_n)
            mine["class_rank_label"] = campus._percentile_label(mine["class_rank"], cls_n)
            mine["rank"] = mine["class_rank"] = None
        if pol.get("score_display") == "grade":
            for k in ("total", "max_total", "rate"):
                mine.pop(k, None)
            mine["scores"] = {eid: {"submission_id": v["submission_id"], "grade_level": campus.rate_to_grade(v["rate"], pol)}
                              for eid, v in mine["scores"].items()}
            for c in res["class_summary"]:
                c.pop("avg_total", None)
    res["policy"] = pol
    return res


@auth.require("admin", "teacher", "student", "parent")
async def exam_group_summary_get(request: Request):
    u = me(request)
    gid = pint(request)
    g = db.one("SELECT * FROM exam_groups WHERE id=?", gid)
    if not g:
        raise LookupError("统考批次不存在")
    if u["role"] in ("student", "parent"):
        st = _group_student(u, g, request)
        res = campus.exam_group_summary(gid, published_only=True)
        return ok(_family_view(res, st, policy.for_student(st["id"])))
    access = _staff_exam_access(u, g)
    res = campus.exam_group_summary(gid, exam_access=access)
    # 排名在当前老师可见的学生范围内计算；不是全部可见时提示前端改用“可见范围内排名”
    res["rank_scope"] = "all" if all(v is None for v in access.values()) and access else "visible"
    return ok(res)


@auth.require("admin", "teacher")
async def exam_group_scores_csv(request: Request):
    u = me(request)
    gid = pint(request)
    g = db.one("SELECT * FROM exam_groups WHERE id=?", gid)
    if not g:
        raise LookupError("统考批次不存在")
    res = campus.exam_group_summary(gid, exam_access=_staff_exam_access(u, g))
    exams = res["exams"]
    buf = io.StringIO()
    buf.write("\ufeff")
    w = csv.writer(buf)
    # 总分、排名按各科选定的计分方式；赋分科目同时导出原始分（v1.1 T7）
    heads = []
    for e in exams:
        nm = e["subject"] or e["title"]
        heads += [f"{nm}（赋分）", f"{nm}（原始分）"] if e.get("score_mode") == "assigned" else [nm]
    w.writerow(["总排名", "班排名", "班级", "学号", "姓名", "总分", "满分", "得分率", "等级", "偏科提示"] + [csv_cell(h) for h in heads])
    for s in res["students"]:
        cells = []
        for e in exams:
            v = s["scores"].get(str(e["id"]), {})
            cells += ([v.get("assigned", "") if v.get("assigned") is not None else "", v.get("raw_total", "")]
                      if e.get("score_mode") == "assigned" else [v.get("total", "")])
        w.writerow(
            [s["rank"], s["class_rank"], csv_cell(s["class_name"]), csv_cell(s["student_no"]), csv_cell(s["name"]),
             s["total"], s["max_total"], f"{round(s['rate'] * 100, 1)}%", s["grade_level"],
             csv_cell("、".join(s["weak_subjects"]))] + cells
        )
    sysconf.audit(request, "score_export", f"统考汇总 #{gid}", "含年级、班级排名")       # v1.1 T22
    return Response(
        internal_csv(buf.getvalue(), me(request)).encode("utf-8"),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="exam_group_{gid}.csv"'},
    )


# ---------------------------------------------------------------- 5. 协同阅卷 & 按题流水复核
@auth.require("teacher", "admin")
async def exam_graders_get(request: Request):
    u = me(request)
    e = auth.check_exam(u, pint(request))
    rows = db.q(
        """SELECT g.id, g.user_id, g.scope_type, g.scope_values, u.name, u.login
           FROM exam_graders g JOIN users u ON u.id=g.user_id
           WHERE g.exam_id=? ORDER BY g.id""",
        e["id"],
    )
    candidates = db.q(
        """SELECT id, name, login FROM users
           WHERE school_id=? AND status='active' AND (role='teacher' OR can_teach=1) AND id!=COALESCE(?, -1)
           ORDER BY name""",
        e["school_id"], e["owner_id"],
    )
    return ok({"graders": rows, "candidates": candidates, "blind_review": bool(e.get("blind_review")),
               "can_reassign": auth.is_subject_lead_for(me(request), e)})


@auth.require("teacher", "admin")
async def exam_graders_put(request: Request):
    u = me(request)
    e = auth.check_assign(u, pint(request))      # 出卷人、校长、学部负责人、年级主任都可以安排阅卷
    b = await body(request)
    raw = b.get("graders")
    if not isinstance(raw, list):
        raise ValueError("graders 必须是列表")
    cleaned = []
    assigned_uids = []
    for g in raw[:50]:
        if not isinstance(g, dict):
            continue
        uid = int(g.get("user_id") or 0)
        if not uid or uid == e["owner_id"]:
            continue
        tu = db.one("SELECT id, name FROM users WHERE id=? AND school_id=? AND status='active' AND (role='teacher' OR can_teach=1)", uid, e["school_id"])
        if not tu:
            raise ValueError("只能分配本校在职教师参与协同阅卷")
        st = str(g.get("scope_type") or "questions").strip()
        if st not in ("all", "questions", "classes"):
            raise ValueError("分配维度仅支持 all / questions / classes")
        vals = g.get("scope_values") or []
        if not isinstance(vals, list):
            raise ValueError("scope_values 必须是列表")
        if st == "questions":
            vals = [str(v).strip()[:20] for v in vals if str(v).strip()]
        elif st == "classes":
            vals = [int(v) for v in vals]
        else:
            vals = []
        cleaned.append((uid, st, vals))
        assigned_uids.append(uid)

    # 每份试卷只允许分配一次（2026-12-08）：已有的分配不能改、不能删，新增的分配不能和已有的重叠；学科组长可以重新分配
    key = lambda uid, st, vals: (int(uid), st, tuple(sorted(str(v) for v in (vals or []))))
    old = {key(r["user_id"], r["scope_type"] or "all", r["scope_values"]) for r in db.q(
        "SELECT user_id, scope_type, scope_values FROM exam_graders WHERE exam_id=?", e["id"])}
    new = {key(*c) for c in cleaned}
    lead = auth.is_subject_lead_for(u, e)
    if old != new and not lead:
        if not old <= new:
            raise PermissionError("已分配的阅卷任务不能修改或取消；需要调整时请学科组长重新分配")

        def overlap(a, b):
            if a[1] == "all" or b[1] == "all" or a[1] != b[1]:
                return True                    # 全卷、或“按题”与“按班”交叉，都会覆盖同一批试卷
            return bool(set(a[2]) & set(b[2]))
        for n_ in new - old:
            if any(overlap(n_, o) for o in old) or any(overlap(n_, m) for m in new - old - {n_}):
                raise PermissionError("这部分试卷已经分配给其他老师，每份试卷只能分配一次；需要调整时请学科组长重新分配")
    added = {k[0] for k in new - old}
    kept_uids = {uid for uid, _, _ in cleaned} | {e["owner_id"]}
    with db.tx():
        db.run("DELETE FROM exam_graders WHERE exam_id=?", e["id"])
        now = db.now()
        for uid, st, vals in cleaned:
            db.insert("exam_graders", exam_id=e["id"], user_id=uid, scope_type=st, scope_values=vals, created_at=now)
        # 清理已被移除的协批老师在 grading_assignments 中残留的按份数分配记录
        if kept_uids:
            db.run(
                f"DELETE FROM grading_assignments WHERE exam_id=? AND grader_id NOT IN ({','.join('?' * len(kept_uids))})",
                e["id"], *kept_uids,
            )
        if "blind_review" in b:
            db.update("exams", "id=?", (e["id"],), blind_review=1 if b["blind_review"] else 0)
    assigned_uids = [x for x in dict.fromkeys(assigned_uids) if x in added]     # 只通知新分配的老师
    if assigned_uids:
        campus.notify(
            assigned_uids, "co_grade", f"受邀协同阅卷：{e['title']}",
            f"{u['name']} 邀请你参与《{e['title']}》的协同复核，请前往按题复核页查看任务。",
            f"#/exam/{e['id']}/qgrade", e["school_id"],
        )
    sysconf.audit(request, "grading_reassign" if (lead and not old <= new) else "exam_graders_update", e["title"],
                  ("学科组长重新分配：" if (lead and not old <= new) else "") + f"共 {len(cleaned)} 条协同阅卷任务（新增 {len(new - old)} 条）")
    return ok({"count": len(cleaned)})


def _check_can_grade_item(u: dict, e: dict, item: dict, sub: dict) -> None:
    if not u.get("acting_super") and e["owner_id"] == u["id"] and auth.staff_capabilities(u)["can_teach"] \
            and not auth.owner_blocked(u, e, sub.get("student_id")):
        return
    if not campus.is_exam_grader(u, e):
        raise PermissionError("只有出卷人或受邀协批教师可以修改本题分数")
    qnos, cids = campus.grader_filter(u, e)
    if qnos is not None and str(item["qno"]) not in qnos:
        raise PermissionError(f"你未被分配批改第 {item['qno']} 题")
    mine = gradework.assigned_subs(e["id"], item["qno"], u["id"])     # v1.1 T19：按份数分配
    if mine is not None and sub["id"] not in mine:
        raise PermissionError(f"第 {item['qno']} 题的这份答卷分给了其他老师")
    if cids is not None:
        st = db.one("SELECT class_id FROM students WHERE id=?", sub["student_id"]) if sub.get("student_id") else None
        if not st or st["class_id"] not in cids:
            raise PermissionError("你未被分配批改该班级的答卷")


@auth.require("teacher", "admin")
async def exam_by_question(request: Request):
    """按题流水复核视图（Gradescope / 七天网络模式）：展示某题全班切图，支持匿名盲评。"""
    u = me(request)
    e = auth.check_exam_for_grading(u, pint(request))
    is_owner = (not u.get("acting_super")) and e["owner_id"] == u["id"] and auth.staff_capabilities(u)["can_teach"]
    is_grader = campus.is_exam_grader(u, e)
    qnos_allowed, cids_grader = campus.grader_filter(u, e) if (is_owner or is_grader) else (None, None)
    vis_cids = auth.exam_visible_class_ids(u, e)

    qs = db.q("SELECT * FROM questions WHERE exam_id=? ORDER BY sort, CAST(qno AS INTEGER)", e["id"])
    if not is_owner and is_grader and qnos_allowed is not None:
        qs = [q for q in qs if str(q["qno"]) in qnos_allowed]

    # 汇总每题待复核与总数
    subs = db.q(
        """SELECT s.id, s.student_id, s.source_name, s.published, st.name, st.student_no, COALESCE(s.class_id_snapshot, st.class_id) AS class_id, c.name AS class_name
           FROM submissions s
           LEFT JOIN students st ON st.id=s.student_id
           LEFT JOIN classes c ON c.id=COALESCE(s.class_id_snapshot, st.class_id)
           WHERE s.exam_id=? AND s.status='done' ORDER BY s.id""",
        e["id"],
    )
    if not is_owner and is_grader:
        vis_cids = None if cids_grader is None else sorted(cids_grader)   # 协批老师按分配范围（盲评同样适用）
    if vis_cids is not None:
        vset = set(vis_cids)
        subs = [s for s in subs if s["class_id"] in vset]
    if not is_owner and is_grader and cids_grader is not None:
        subs = [s for s in subs if s["class_id"] in cids_grader]

    sub_map = {s["id"]: s for s in subs}
    sub_ids = list(sub_map)
    q_counts: dict[str, dict] = {str(q["qno"]): {"qno": str(q["qno"]), "qtype": q["qtype"], "score": q["score"], "total": 0, "pending": 0,
                                                 "ungraded": 0, "subjective": scoring.is_subjective(q["qtype"])} for q in qs}
    if sub_ids:
        marks = ",".join("?" * len(sub_ids))
        for r in db.q(f"SELECT qno, needs_review, reviewed, subjective, score, score_source FROM items WHERE submission_id IN ({marks})", *sub_ids):
            qn = str(r["qno"])
            if qn in q_counts:
                q_counts[qn]["total"] += 1
                if r["needs_review"] and not r["reviewed"]:
                    q_counts[qn]["pending"] += 1
                if scoring.official_score(r) is None:
                    q_counts[qn]["ungraded"] += 1        # v1.1 T9：待老师打分

    target_qno = request.query_params.get("qno") or (str(qs[0]["qno"]) if qs else "")
    cur_q = next((q for q in qs if str(q["qno"]) == str(target_qno)), None)
    only_review = request.query_params.get("only_review") == "1"
    only_ungraded = request.query_params.get("only_ungraded") == "1"
    # 盲评：协批老师始终匿名（也不返回答卷编号以外的身份信息）；出卷人可选择显示姓名
    blind = bool(e.get("blind_review")) and not (is_owner and request.query_params.get("reveal") == "1")

    items_out = []
    if cur_q and sub_ids:
        marks = ",".join("?" * len(sub_ids))
        rows = db.q(
            f"SELECT * FROM items WHERE submission_id IN ({marks}) AND qno=? ORDER BY needs_review DESC, reviewed ASC, id ASC",
            *sub_ids, str(cur_q["qno"]),
        )
        mine = None if is_owner else gradework.assigned_subs(e["id"], cur_q["qno"], u["id"])   # v1.1 T19
        if mine is not None:
            rows = [r for r in rows if r["submission_id"] in mine]
        probs = {r["item_id"]: r for r in db.q("SELECT id, item_id, reason, note FROM problem_items WHERE exam_id=? AND status='open'", e["id"])}
        for idx, it in enumerate(rows, start=1):
            if only_review and not (it["needs_review"] and not it["reviewed"]):
                continue
            if only_ungraded and scoring.official_score(it) is not None:
                continue
            s = sub_map[it["submission_id"]]
            items_out.append({
                "id": it["id"], "submission_id": it["submission_id"], "qno": it["qno"],
                "crop": it.get("crop") or "",
                "recognized": it.get("recognized") or "",
                "student_answer": it.get("student_answer") or "",
                "score": scoring.official_score(it), "max_score": it.get("max_score") or 0,
                "ungraded": scoring.official_score(it) is None, "subjective": bool(it.get("subjective")),
                "ai_ref_score": it.get("ai_ref_score"), "ai_ref_steps": it.get("ai_ref_steps") or [], "ai_ref_comment": it.get("ai_ref_comment") or "",
                "score_source": it.get("score_source") or "", "score_source_label": scoring.SOURCE_LABELS.get(it.get("score_source") or "", ""),
                "correct": bool(it.get("correct")),
                "step_scores": it.get("step_scores") or [],
                "feedback": it.get("feedback") or "",
                "confidence": it.get("confidence") or "medium",
                "needs_review": bool(it.get("needs_review")),
                "reviewed": bool(it.get("reviewed")),
                "version": int(it.get("version") or 1),
                "published": bool(s.get("published")),
                "student_label": f"匿名答卷 #{idx}" if blind else (f"{s['name']}（{s['student_no']}）" if s.get("name") else f"未识别（{s['source_name']}）"),
                "class_name": "" if blind else (s.get("class_name") or ""),
                "problem": ({"id": probs[it["id"]]["id"], "reason": gradework.REASONS.get(probs[it["id"]]["reason"], ""), "note": probs[it["id"]]["note"]}
                            if it["id"] in probs else None),
            })

    return ok({
        "exam": {"id": e["id"], "title": e["title"], "subject": e["subject"], "blind_review": bool(e.get("blind_review")),
                 "score_step": float(e.get("score_step") or 1)},
        "blind": blind,
        "can_grade": is_owner or is_grader,
        "is_owner": is_owner,
        "can_assign": auth.can_assign_grading(u, e),
        "questions": list(q_counts.values()),
        "question": cur_q,
        "items": items_out,
    })


def _apply_item_grade(e: dict, sub: dict, row: dict, b: dict, grader_uid: int, idem_key: str | None = None) -> dict:
    return scoring.apply_item_grade(
        e, sub, row, b, grader_uid,
        expected_version=b.get("expected_version"),
        idempotency_key=idem_key,
        idem_scope="item_grade",
    )


def _log_grade_change(request: Request, e: dict, sub: dict, row: dict, old: float, new: float, via: str) -> None:
    """每次改分都留痕：操作日志记录改前分、改后分和操作人；已发布的答卷分数变化时通知学生和家长（H3）。"""
    if abs(old - new) < 1e-9:
        return
    st = db.one("SELECT id, name, student_no, user_id FROM students WHERE id=?", sub["student_id"]) if sub.get("student_id") else None
    who = f"{st['name']}（{st['student_no']}）" if st else f"答卷 #{sub['id']}"
    sysconf.audit(request, "item_score_change", f"{e['title']} 第{row['qno']}题 · {who}", f"{old:g} → {new:g} 分（{via}）",
                  school_id=e["school_id"])
    if sub.get("published") and st:
        title = f"成绩已更新：{e['title']} 第 {row['qno']} 题"
        body_ = f"老师复核后，这道题由 {old:g} 分调整为 {new:g} 分。"
        if st.get("user_id"):
            campus.notify(st["user_id"], "score_change", title, body_, f"#/paper/{sub['id']}/{row['qno']}", e["school_id"])
        pids = [p["parent_id"] for p in db.q("SELECT parent_id FROM parent_links WHERE student_id=?", st["id"])]
        campus.notify(pids, "score_change", f"{st['name']} {title}", body_, f"#/kpaper/{st['id']}/{sub['id']}/{row['qno']}", e["school_id"])


@auth.require("teacher")
async def exam_item_grade(request: Request):
    """按题复核快捷改分/确认（出卷人及受邀协批教师可用）。"""
    u = me(request)
    eid = pint(request)
    item_id = pint(request, "item_id")
    e = auth.check_exam_for_grading(u, eid)
    row = db.one("SELECT * FROM items WHERE id=?", item_id)
    if not row:
        raise LookupError("题目记录不存在")
    sub = db.one("SELECT * FROM submissions WHERE id=? AND exam_id=?", row["submission_id"], eid)
    if not sub:
        raise LookupError("答卷不属于本场考试")
    _check_can_grade_item(u, e, row, sub)
    is_owner = (not u.get("acting_super")) and e["owner_id"] == u["id"]
    if sub.get("published") and not is_owner:
        # 已发布的成绩只能由出卷老师修改，或通过学生 / 家长的复核申请修改（H3）
        raise PermissionError("这份答卷的成绩已经发布，协批老师不能直接修改；如需调整请联系出卷老师")
    b = await body(request)
    idem_key = (request.headers.get("idempotency-key") or b.get("idempotency_key") or "").strip() or None
    res = _apply_item_grade(e, sub, row, b, u["id"], idem_key=idem_key)
    if not res["replayed"]:
        _log_grade_change(request, e, sub, row, res["old_score"], res["new_score"], "按题复核")
    return ok(res["item"])


# ---------------------------------------------------------------- 6. 判分复核申诉
@auth.require("student", "parent")
async def appeal_create(request: Request):
    u = me(request)
    sid = pint(request)
    sub = auth.check_submission_view(u, sid)
    e = db.one("SELECT * FROM exams WHERE id=?", sub["exam_id"])
    if not e:
        raise LookupError("考试不存在")
    pol = policy.for_student(sub["student_id"]) if sub.get("student_id") else campus.school_policy(e["school_id"])
    if not pol.get("allow_regrade_request", True):
        raise PermissionError("学校当前已关闭线上判分复核申请")
    b = await body(request)
    item_id = int(b.get("item_id") or 0)
    reason = str(b.get("reason") or "").strip()[:400]
    if not reason:
        raise ValueError("请填写复核疑问说明")
    it = db.one("SELECT * FROM items WHERE id=? AND submission_id=?", item_id, sid)
    if not it:
        raise LookupError("题目不存在")
    if db.one("SELECT id FROM regrade_requests WHERE item_id=? AND status='pending'", item_id):
        raise ValueError("这道题已有待处理的复核申请，请等待老师反馈")
    rid = db.insert(
        "regrade_requests", school_id=e["school_id"], exam_id=e["id"], submission_id=sid,
        item_id=item_id, qno=it["qno"], requester_id=u["id"], requester_role=u["role"],
        reason=reason, status="pending", reply="", handler_id=None, created_at=db.now(), handled_at=0,
    )
    # 通知出卷教师及协批教师
    graders = [r["user_id"] for r in db.q("SELECT user_id FROM exam_graders WHERE exam_id=?", e["id"])]
    campus.notify(
        [e["owner_id"], *graders], "appeal", f"收到判分复核申请：{e['title']} 第 {it['qno']} 题",
        f"{u['name']} 提出复核：{reason[:120]}", "#/appeals", e["school_id"],
    )
    return ok({"id": rid})


@auth.require("teacher", "admin", "student", "parent")
async def appeals_list(request: Request):
    u = me(request)
    status = request.query_params.get("status", "")
    conds, args = [], []
    if status in ("pending", "approved", "rejected"):
        conds.append("r.status=?")
        args.append(status)

    if u["role"] in ("student", "parent"):
        conds.append("r.requester_id=?")
        args.append(u["id"])
        rows = db.q(
            f"""SELECT r.*, e.title AS exam_title, e.subject, i.score, i.max_score,
                       s.student_id, s.published AS sub_published, st.name AS student_name
                FROM regrade_requests r
                JOIN exams e ON e.id=r.exam_id
                LEFT JOIN items i ON i.id=r.item_id
                LEFT JOIN submissions s ON s.id=r.submission_id
                LEFT JOIN students st ON st.id=s.student_id
                WHERE {' AND '.join(conds)}
                ORDER BY CASE r.status WHEN 'pending' THEN 0 ELSE 1 END, r.id DESC LIMIT 100""",
            *args,
        )
        # 动态复核当前监护关系、归档状态与答卷发布状态：解绑/归档/撤回发布后不再暴露学生姓名与实时分数
        visible = []
        for r in rows:
            if not r.get("sub_published") or not r.get("student_id"):
                continue
            try:
                auth.check_student(u, r["student_id"])
            except (PermissionError, LookupError):
                continue
            r.pop("sub_published", None)
            visible.append(r)
        return ok(visible)

    conds.append("r.school_id=?")
    args.append(u["school_id"])
    rows = db.q(
        f"""SELECT r.*, e.title AS exam_title, e.subject, e.owner_id, e.school_id, e.class_ids,
                   e.blind_review, e.owner_exclude,
                   i.score, i.max_score, i.step_scores, i.feedback,
                   s.student_id, st.name AS student_name, st.student_no, COALESCE(s.class_id_snapshot, st.class_id) AS class_id, c.name AS class_name,
                   req_u.name AS requester_name, h_u.name AS handler_name
            FROM regrade_requests r
            JOIN exams e ON e.id=r.exam_id
            LEFT JOIN items i ON i.id=r.item_id
            LEFT JOIN submissions s ON s.id=r.submission_id
            LEFT JOIN students st ON st.id=s.student_id
            LEFT JOIN classes c ON c.id=COALESCE(s.class_id_snapshot, st.class_id)
            LEFT JOIN users req_u ON req_u.id=r.requester_id
            LEFT JOIN users h_u ON h_u.id=r.handler_id
            WHERE {' AND '.join(conds)}
            ORDER BY CASE r.status WHEN 'pending' THEN 0 ELSE 1 END, r.id DESC LIMIT 150""",
        *args,
    )
    out = []
    for r in rows:
        e_stub = {"id": r["exam_id"], "school_id": r["school_id"], "owner_id": r["owner_id"], "subject": r["subject"],
                  "class_ids": r["class_ids"], "blind_review": r.get("blind_review"), "owner_exclude": r.get("owner_exclude")}
        vis = auth.exam_visible_class_ids(u, e_stub)
        if vis is not None and (not vis or r.get("class_id") not in vis):
            continue
        is_owner = (not u.get("acting_super")) and r["owner_id"] == u["id"] and auth.staff_capabilities(u)["can_teach"]
        r["can_handle"] = is_owner or campus.is_exam_grader(u, e_stub)
        out.append(r)
    return ok(out)


@auth.require("teacher")
async def appeal_handle(request: Request):
    u = me(request)
    rid = pint(request)
    req_row = db.one("SELECT * FROM regrade_requests WHERE id=?", rid)
    if not req_row:
        raise LookupError("复核申请不存在")
    if req_row.get("status") != "pending":
        raise ValueError("该复核申请已处理，不能重复修改")
    e = auth.check_exam_for_grading(u, req_row["exam_id"])
    it = db.one("SELECT * FROM items WHERE id=?", req_row["item_id"])
    sub = db.one("SELECT * FROM submissions WHERE id=?", req_row["submission_id"])
    if not it or not sub:
        raise LookupError("关联答卷已不存在")
    _check_can_grade_item(u, e, it, sub)
    b = await body(request)
    decision = str(b.get("status") or "").strip()
    if decision not in ("approved", "rejected"):
        raise ValueError("处理结果必须是 approved 或 rejected")
    reply = str(b.get("reply") or "").strip()[:500]
    grade_res = None
    with db.tx() as c:
        cur = c.execute(
            "UPDATE regrade_requests SET status=?, reply=?, handler_id=?, handled_at=? WHERE id=? AND status='pending'",
            (decision, reply, u["id"], db.now(), rid),
        )
        if cur.rowcount != 1:
            raise ValueError("该复核申请已处理，不能重复修改")
        if decision == "approved" and ("score" in b or "step_scores" in b or "feedback" in b):
            grade_res = _apply_item_grade(e, sub, it, b, u["id"])
    if grade_res and not grade_res["replayed"]:
        _log_grade_change(request, e, sub, it, grade_res["old_score"], grade_res["new_score"], "处理复核申请")
    # 通知申请人
    link = f"#/paper/{sub['id']}/{req_row['qno']}" if req_row["requester_role"] == "student" else f"#/kpaper/{sub['student_id']}/{sub['id']}/{req_row['qno']}"
    campus.notify(
        req_row["requester_id"], "appeal_done",
        f"判分复核已处理：{e['title']} 第 {req_row['qno']} 题",
        f"处理结果：{'已采纳并更新分数' if decision == 'approved' else '维持原判'}{' · ' + reply if reply else ''}",
        link, e["school_id"],
    )
    sysconf.audit(request, "regrade_request_handle", f"{e['title']} 第{req_row['qno']}题", decision)
    return ok()


# ---------------------------------------------------------------- 7. 站内通知中心
@auth.require()
async def notifications_list(request: Request):
    u = me(request)
    rows = db.q("SELECT * FROM notifications WHERE user_id=? ORDER BY id DESC LIMIT 50", u["id"])
    unread = db.one("SELECT COUNT(*) AS n FROM notifications WHERE user_id=? AND COALESCE(read_at,0)=0", u["id"])["n"]
    return ok({"unread": unread, "rows": rows})


@auth.require()
async def notifications_read(request: Request):
    u = me(request)
    b = {}
    try:
        b = await body(request)
    except ValueError:
        pass
    now = db.now()
    if b.get("id"):
        db.run("UPDATE notifications SET read_at=? WHERE id=? AND user_id=?", now, int(b["id"]), u["id"])
    else:
        db.run("UPDATE notifications SET read_at=? WHERE user_id=? AND COALESCE(read_at,0)=0", now, u["id"])
    return ok()


# ---------------------------------------------------------------- 8. 标准知识点词库
@auth.require("admin", "teacher")
async def kp_list(request: Request):
    u = me(request)
    sid = u["school_id"]
    p = request.query_params
    conds, args = ["school_id=?"], [sid]
    if p.get("subject"):
        conds.append("subject=?")
        args.append(p["subject"])
    if p.get("division"):
        conds.append("division=?")
        args.append(p["division"])
    rows = db.q(f"SELECT * FROM knowledge_points WHERE {' AND '.join(conds)} ORDER BY subject, division, name", *args)
    return ok(rows)


@auth.require("admin", "teacher")
async def kp_create(request: Request):
    u = me(request)
    sid = u["school_id"]
    b = await body(request)
    sj = subjects.require(sid, str(b.get("subject") or "").strip()[:20])
    subject = sj["name"]
    division = str(b.get("division") or "").strip()
    if division and division not in org.division_names(sid):
        raise ValueError("学部无效：本校没有开设该学部")
    div_id = org.ids_for(sid, division)["division_id"]
    raw_names = b.get("names") if isinstance(b.get("names"), list) else str(b.get("text") or b.get("name") or "").replace("，", "\n").replace("、", "\n").splitlines()
    added = 0
    now = db.now()
    for raw in raw_names[:200]:
        nm = str(raw or "").strip()[:40]
        if not nm:
            continue
        if not db.one("SELECT id FROM knowledge_points WHERE school_id=? AND division=? AND subject=? AND name=?", sid, division, subject, nm):
            db.insert("knowledge_points", school_id=sid, division=division, division_id=div_id, subject=subject, subject_id=sj["id"], name=nm, created_at=now)
            added += 1
    if added:
        sysconf.audit(request, "kp_update", subject, f"新增 {added} 个知识点")
    return ok({"added": added})


@auth.require("admin")
async def kp_delete(request: Request):
    u = me(request)
    cap = _require_manage(u)
    kid = pint(request)
    k = db.one("SELECT * FROM knowledge_points WHERE id=? AND school_id=?", kid, u["school_id"])
    if not k:
        raise LookupError("知识点不存在")
    if not cap["is_principal"]:
        kdiv = (k.get("division") or "").strip()
        if not kdiv or kdiv not in (cap.get("manage_divisions") or set()):
            raise PermissionError("只能删除本学部的知识点")
    db.run("DELETE FROM knowledge_points WHERE id=?", kid)
    sysconf.audit(request, "kp_update", k["subject"], f"删除 {k['name']}")
    return ok()


# ---------------------------------------------------------------- 9. 可打印错题本 PDF
@auth.require("student", "parent", "teacher", "admin")
async def wrong_book_pdf(request: Request):
    u = me(request)
    p = request.query_params
    if u["role"] == "student":
        st_id = auth.student_id_of(u["id"])
        if not st_id:
            raise LookupError("没有学生档案")
        st = auth.check_student(u, st_id)
    else:
        st_id = int(p.get("student_id") or 0)
        if not st_id:
            raise ValueError("缺少 student_id")
        st = auth.check_student(u, st_id)
    scope = auth.student_profile_scope(u, st)
    term_id = int(p["term_id"]) if p.get("term_id") else None
    prof = stats.student_profile(
        st["id"], published_only=scope["published_only"],
        subjects=scope["subjects"], owner_id=scope["owner_id"], term_id=term_id,
    )
    wrong = prof.get("wrong") or []
    subj = p.get("subject", "").strip()
    if subj:
        wrong = [w for w in wrong if w.get("subject") == subj]
    state = p.get("state", "todo")
    if state == "todo":
        wrong = [w for w in wrong if not w.get("mastered")]
    if not wrong:
        raise ValueError("当前筛选条件下没有可导出的错题")

    # 补充完整题干、标准答案与解析
    enriched = []
    for w in wrong[:80]:
        q = db.one("SELECT stem, answer, solution, thinking, pitfalls FROM questions WHERE exam_id=? AND qno=?", w["exam_id"], w["qno"]) or {}
        it = db.one("SELECT student_answer, feedback FROM items WHERE id=?", w["item_id"]) or {}
        enriched.append({
            **w,
            "stem": q.get("stem") or w.get("stem") or "",
            "answer": q.get("answer") or "",
            "solution": q.get("solution") or [],
            "thinking": q.get("thinking") or "",
            "pitfalls": q.get("pitfalls") or "",
            "student_answer": it.get("student_answer") or "",
            "feedback": it.get("feedback") or "",
        })

    with_answer = p.get("mode", "practice") == "answer"
    title = f"{st['name']} 错题本{'（含解析）' if with_answer else '（空白重做版）'}"
    sub = f"学号：{st['student_no']}  ·  学科：{subj or '全部'}  ·  共 {len(enriched)} 题"
    pdf = await run_in_threadpool(render.wrong_book_pdf, title, sub, enriched, with_answer)
    return Response(
        pdf, media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="wrong_book_{st["id"]}.pdf"'},
    )


routes = [
    Route("/api/school/terms", terms_list),
    Route("/api/school/terms", terms_create, methods=["POST"]),
    Route("/api/school/terms/{id:int}", terms_patch, methods=["PATCH"]),
    Route("/api/school/policy", school_policy_get),
    Route("/api/school/policy", school_policy_put, methods=["PUT"]),
    Route("/api/school/students/{id:int}/history", student_history),
    Route("/api/exam-groups", exam_groups_list),
    Route("/api/exam-groups", exam_groups_create, methods=["POST"]),
    Route("/api/exam-groups/{id:int}", exam_groups_patch, methods=["PATCH"]),
    Route("/api/score-rules", score_rules_list), Route("/api/score-rules", score_rules_create, methods=["POST"]),
    Route("/api/score-rules/{id:int}", score_rules_patch, methods=["PATCH"]),
    Route("/api/exam-groups/{id:int}/candidates", exam_group_candidates_get),
    Route("/api/exam-groups/{id:int}/candidates", exam_group_candidates_import, methods=["POST"]),
    Route("/api/exam-groups/{id:int}/candidates", exam_group_candidates_clear, methods=["DELETE"]),
    Route("/api/exam-groups/{id:int}", exam_groups_delete, methods=["DELETE"]),
    Route("/api/exam-groups/{id:int}/summary", exam_group_summary_get),
    Route("/api/exam-groups/{id:int}/scores.csv", exam_group_scores_csv),
    Route("/api/exams/{id:int}/graders", exam_graders_get),
    Route("/api/exams/{id:int}/graders", exam_graders_put, methods=["PUT"]),
    Route("/api/exams/{id:int}/by-question", exam_by_question),
    Route("/api/exams/{id:int}/items/{item_id:int}", exam_item_grade, methods=["PATCH"]),
    Route("/api/submissions/{id:int}/appeals", appeal_create, methods=["POST"]),
    Route("/api/appeals", appeals_list),
    Route("/api/appeals/{id:int}/handle", appeal_handle, methods=["POST"]),
    Route("/api/notifications", notifications_list),
    Route("/api/notifications/read", notifications_read, methods=["POST"]),
    Route("/api/knowledge-points", kp_list),
    Route("/api/knowledge-points", kp_create, methods=["POST"]),
    Route("/api/knowledge-points/{id:int}", kp_delete, methods=["DELETE"]),
    Route("/api/student/wrong.pdf", wrong_book_pdf),
]
