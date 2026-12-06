"""学校管理进阶领域逻辑：学年学期、学校级合规策略、学籍历史、联考总分聚合、协同阅卷、通知中心与深度学情分析。"""
from __future__ import annotations

import logging
import statistics
import time
from collections import defaultdict

from . import db

log = logging.getLogger("hongbi.campus")

# 学籍状态：在读 / 退学 / 毕业。班主任、本学部负责人、校长可以随时修改。
#   在读：正常使用，计入考试应交名单和班级人数；
#   退学：学生账号停用（不能登录、已登录的立即下线），不计入应交名单，历史成绩保留；
#   毕业：可以登录查看历史成绩，不计入应交名单。
ENROLL_STATUSES = {
    "active": "在读",
    "withdrawn": "退学",
    "graduated": "毕业",
}

EXAM_GROUP_KINDS = {
    "monthly": "月考",
    "midterm": "期中考试",
    "final": "期末考试",
    "mock": "模拟考试",
    "quiz": "阶段联考",
}

SCHOOL_POLICY_DEFAULTS = {
    "score_display": "exact",          # exact / grade / both
    "grade_thresholds": {"A": 0.85, "B": 0.75, "C": 0.60, "D": 0.0},
    "rank_visibility": "exact",        # exact / percentile / hide
    "show_class_avg_to_family": True,
    "allow_regrade_request": True,
}


# ---------------------------------------------------------------- 学年学期
def default_term_name() -> str:
    yr = int(time.strftime("%Y"))
    mon = int(time.strftime("%m"))
    return f"{yr}-{yr + 1}学年第一学期" if mon >= 8 else f"{yr - 1}-{yr}学年第二学期"


def ensure_current_term(school_id: int) -> dict:
    row = db.one("SELECT * FROM terms WHERE school_id=? ORDER BY is_current DESC, archived ASC, id DESC LIMIT 1", school_id)
    if row:
        if not row.get("is_current"):
            db.run("UPDATE terms SET is_current=1 WHERE id=?", row["id"])
            row["is_current"] = 1
        return row
    tid = db.insert(
        "terms", school_id=school_id, name=default_term_name(),
        start_date="", end_date="", is_current=1, archived=0, created_at=db.now(),
    )
    return db.one("SELECT * FROM terms WHERE id=?", tid)


def current_term_id(school_id: int | None) -> int | None:
    if not school_id:
        return None
    return ensure_current_term(school_id)["id"]


def list_terms(school_id: int) -> list[dict]:
    ensure_current_term(school_id)
    return db.q(
        """SELECT t.*, (SELECT COUNT(*) FROM exams e WHERE e.term_id=t.id) AS exams
           FROM terms t WHERE t.school_id=? ORDER BY t.is_current DESC, t.archived ASC, t.id DESC""",
        school_id,
    )


# ---------------------------------------------------------------- 学校级合规与展示策略
def school_policy(school_id: int | None) -> dict:
    base = {
        **SCHOOL_POLICY_DEFAULTS,
        "grade_thresholds": dict(SCHOOL_POLICY_DEFAULTS["grade_thresholds"]),
    }
    if not school_id:
        return base
    row = db.one("SELECT config FROM school_settings WHERE school_id=?", school_id)
    cfg = (row.get("config") if row and isinstance(row.get("config"), dict) else {})
    for k in ("score_display", "rank_visibility", "show_class_avg_to_family", "allow_regrade_request"):
        if k in cfg:
            base[k] = cfg[k]
    if isinstance(cfg.get("grade_thresholds"), dict):
        th = dict(base["grade_thresholds"])
        for g in ("A", "B", "C", "D"):
            if g in cfg["grade_thresholds"]:
                try:
                    th[g] = max(0.0, min(1.0, float(cfg["grade_thresholds"][g])))
                except (TypeError, ValueError):
                    pass
        base["grade_thresholds"] = th
    return base


def update_school_policy(school_id: int, changes: dict, user_id: int) -> dict:
    cur = school_policy(school_id)
    if "score_display" in changes:
        sd = str(changes["score_display"] or "").strip()
        if sd not in ("exact", "grade", "both"):
            raise ValueError("成绩展示模式仅支持 exact / grade / both")
        cur["score_display"] = sd
    if "rank_visibility" in changes:
        rv = str(changes["rank_visibility"] or "").strip()
        if rv not in ("exact", "percentile", "hide"):
            raise ValueError("排名展示策略仅支持 exact / percentile / hide")
        cur["rank_visibility"] = rv
    if "show_class_avg_to_family" in changes:
        cur["show_class_avg_to_family"] = bool(changes["show_class_avg_to_family"])
    if "allow_regrade_request" in changes:
        cur["allow_regrade_request"] = bool(changes["allow_regrade_request"])
    if isinstance(changes.get("grade_thresholds"), dict):
        raw_th = changes["grade_thresholds"]
        th = dict(cur["grade_thresholds"])
        for g in ("A", "B", "C", "D"):
            if g in raw_th and raw_th[g] not in ("", None):
                val = float(raw_th[g])
                if val > 1.0:
                    val = val / 100.0
                if not (0.0 <= val <= 1.0):
                    raise ValueError(f"等级 {g} 分数线必须在 0~100% 之间")
                th[g] = round(val, 4)
        if not (th["A"] >= th["B"] >= th["C"] >= th["D"]):
            raise ValueError("等级分数线必须满足 A ≥ B ≥ C ≥ D")
        cur["grade_thresholds"] = th
    db.run(
        "INSERT INTO school_settings (school_id, config, updated_at, updated_by) VALUES (?,?,?,?) "
        "ON CONFLICT(school_id) DO UPDATE SET config=excluded.config, updated_at=excluded.updated_at, updated_by=excluded.updated_by",
        school_id, cur, db.now(), user_id,
    )
    return cur


def rate_to_grade(rate: float | None, policy: dict) -> str:
    if rate is None:
        return ""
    th = policy.get("grade_thresholds") or SCHOOL_POLICY_DEFAULTS["grade_thresholds"]
    for g in ("A", "B", "C", "D"):
        if rate >= float(th.get(g, 0.0)) - 1e-9:
            return g
    return "D"


def _percentile_label(rank: int | None, of: int) -> str:
    if not rank or not of:
        return ""
    ratio = rank / of
    if ratio <= 0.10:
        return "前 10%"
    if ratio <= 0.25:
        return "前 25%"
    if ratio <= 0.50:
        return "前 50%"
    if ratio <= 0.75:
        return "前 75%"
    return "后 25%"


def apply_family_policy(prof: dict, school_id: int | None) -> dict:
    """按学校级合规策略对学生/家长端学情数据进行展示过滤（等级制、隐藏排名、隐藏班均分）。"""
    pol = school_policy(school_id)
    prof["policy"] = pol
    rv = pol["rank_visibility"]
    show_avg = pol["show_class_avg_to_family"]
    for e in prof.get("exams") or []:
        rate = (float(e["total"]) / float(e["max_total"])) if e.get("max_total") and e.get("total") is not None else None
        e["grade_level"] = rate_to_grade(rate, pol)
        rk = e.get("rank") or {"rank": None, "of": 0}
        if rv == "hide":
            e["rank"] = {"rank": None, "of": 0, "hidden": True, "label": ""}
        elif rv == "percentile":
            e["rank"] = {"rank": None, "of": rk.get("of") or 0, "percentile": True, "label": _percentile_label(rk.get("rank"), rk.get("of") or 0)}
        if not show_avg:
            e["class_avg"] = None
    lat = prof.get("latest_summary")
    if isinstance(lat, dict):
        rate = (float(lat["total"]) / float(lat["max_total"])) if lat.get("max_total") and lat.get("total") is not None else None
        lat["grade_level"] = rate_to_grade(rate, pol)
        rk = lat.get("rank") or {"rank": None, "of": 0}
        if rv == "hide":
            lat["rank"] = {"rank": None, "of": 0, "hidden": True, "label": ""}
        elif rv == "percentile":
            lat["rank"] = {"rank": None, "of": rk.get("of") or 0, "percentile": True, "label": _percentile_label(rk.get("rank"), rk.get("of") or 0)}
        if not show_avg:
            lat["class_avg"] = None
            lat["vs_avg"] = None
    return prof


# ---------------------------------------------------------------- 学籍与班级历史
def record_class_history(student_id: int, school_id: int, class_id: int | None, student_no: str, reason: str = "") -> int:
    cname = ""
    if class_id:
        c = db.one("SELECT name FROM classes WHERE id=?", class_id)
        cname = c["name"] if c else ""
    tid = current_term_id(school_id)
    return db.insert(
        "student_class_history",
        student_id=student_id, term_id=tid, class_id=class_id,
        class_name=cname, student_no=student_no, reason=str(reason or "")[:100], created_at=db.now(),
    )


# ---------------------------------------------------------------- 协同阅卷权限
def grader_scopes(user_id: int, exam_id: int) -> list[dict]:
    return db.q("SELECT scope_type, scope_values FROM exam_graders WHERE exam_id=? AND user_id=?", exam_id, user_id)


def is_exam_grader(u: dict, exam: dict) -> bool:
    if not u or not exam or u.get("acting_super"):
        return False
    if exam.get("school_id") != u.get("school_id") or u.get("role") not in ("teacher", "admin"):
        return False
    return bool(db.one("SELECT 1 AS x FROM exam_graders WHERE exam_id=? AND user_id=?", exam["id"], u["id"]))


def grader_filter(u: dict, exam: dict) -> tuple[set[str] | None, set[int] | None]:
    """返回协批教师被分配的 (允许题号集合或 None, 允许班级集合或 None)。出卷人返回 (None, None)。"""
    if not u.get("acting_super") and exam.get("owner_id") == u.get("id"):
        return None, None
    rows = grader_scopes(u["id"], exam["id"])
    if not rows:
        return set(), set()
    qnos: set[str] = set()
    cids: set[int] = set()
    all_q = False
    all_c = False
    for r in rows:
        st = r.get("scope_type") or "all"
        vals = r.get("scope_values") or []
        if st == "all":
            return None, None
        if st == "questions":
            all_c = True
            qnos.update(str(v) for v in vals if str(v).strip())
        elif st == "classes":
            all_q = True
            for v in vals:
                try:
                    cids.add(int(v))
                except (TypeError, ValueError):
                    pass
    return (None if all_q else qnos), (None if all_c else cids)


# ---------------------------------------------------------------- 站内通知
def notify(user_ids, kind: str, title: str, body: str = "", link: str = "", school_id: int | None = None) -> None:
    if isinstance(user_ids, int):
        uids = [user_ids]
    else:
        uids = sorted({int(x) for x in (user_ids or []) if x})
    if not uids:
        return
    now = db.now()
    try:
        for uid in uids:
            db.insert(
                "notifications", user_id=uid, school_id=school_id, kind=kind[:30],
                title=str(title)[:120], body=str(body)[:500], link=str(link)[:200], read_at=0, created_at=now,
            )
    except Exception as e:  # pragma: no cover
        log.warning("写入站内通知失败：%s", e)


# ---------------------------------------------------------------- 多科统考 / 联考总分聚合
def exam_group_summary(group_id: int, allowed_class_ids: list[int] | None = None,
                       student_id: int | None = None, published_only: bool = False,
                       exam_access: dict[int, list[int] | None] | None = None) -> dict:
    """exam_access：{考试ID: 可见班级列表 或 None（不限）}，按每场考试的查看权限分别过滤（科任只看本学科，H1）。"""
    grp = db.one("SELECT * FROM exam_groups WHERE id=?", group_id)
    if not grp:
        raise LookupError("统考批次不存在")
    exams = db.q(
        "SELECT id, title, subject, class_ids, created_at FROM exams WHERE group_id=? ORDER BY id",
        group_id,
    )
    if allowed_class_ids is not None:
        allow_set = set(allowed_class_ids)
        exams = [e for e in exams if set(e.get("class_ids") or []) & allow_set]
    if exam_access is not None:
        exams = [e for e in exams if e["id"] in exam_access]
    exam_ids = [e["id"] for e in exams]
    if not exam_ids:
        return {"group": grp, "exams": [], "students": [], "class_summary": []}

    marks = ",".join("?" * len(exam_ids))
    conds = [f"s.exam_id IN ({marks})", "s.status='done'", "s.student_id IS NOT NULL"]
    args: list = list(exam_ids)
    if published_only:
        conds.append("s.published=1")
    if student_id is not None:
        conds.append("s.student_id=?")
        args.append(student_id)
    if allowed_class_ids is not None:
        if not allowed_class_ids:
            return {"group": grp, "exams": exams, "students": [], "class_summary": []}
        conds.append(f"st.class_id IN ({','.join('?' * len(allowed_class_ids))})")
        args.extend(allowed_class_ids)

    raw_subs = db.q(
        f"""SELECT s.id, s.exam_id, s.student_id, s.total, s.max_total,
                   st.name, st.student_no, st.class_id, COALESCE(c.name, '未分班') AS class_name
            FROM submissions s
            JOIN students st ON st.id=s.student_id
            LEFT JOIN classes c ON c.id=st.class_id
            WHERE {' AND '.join(conds)}
            ORDER BY s.id""",
        *args,
    )
    if exam_access is not None:
        raw_subs = [r for r in raw_subs if exam_access.get(r["exam_id"]) is None or r["class_id"] in exam_access[r["exam_id"]]]
    # 同一学生同一科目只取最新一份答卷
    latest: dict[tuple[int, int], dict] = {}
    for r in raw_subs:
        latest[(r["student_id"], r["exam_id"])] = r

    stu_map: dict[int, dict] = {}
    for (_, eid), r in latest.items():
        sid = r["student_id"]
        entry = stu_map.setdefault(sid, {
            "student_id": sid, "name": r["name"], "student_no": r["student_no"],
            "class_id": r["class_id"], "class_name": r["class_name"],
            "scores": {}, "total": 0.0, "max_total": 0.0, "subjects_taken": 0,
        })
        sc = float(r["total"] or 0)
        mx = float(r["max_total"] or 0)
        entry["scores"][str(eid)] = {
            "submission_id": r["id"], "total": round(sc, 2), "max_total": round(mx, 2),
            "rate": round(sc / mx, 3) if mx > 0 else 0.0,
        }
        entry["total"] += sc
        entry["max_total"] += mx
        entry["subjects_taken"] += 1

    pol = school_policy(grp["school_id"])
    exam_subj = {str(e["id"]): (e["subject"] or e["title"]) for e in exams}
    students_out = []
    for entry in stu_map.values():
        entry["total"] = round(entry["total"], 2)
        entry["max_total"] = round(entry["max_total"], 2)
        entry["rate"] = round(entry["total"] / entry["max_total"], 3) if entry["max_total"] > 0 else 0.0
        entry["grade_level"] = rate_to_grade(entry["rate"], pol)
        # 偏科诊断：某科得分率低于本人均率 12% 以上
        weak = []
        if len(entry["scores"]) >= 2:
            for eid_s, info in entry["scores"].items():
                if entry["rate"] - info["rate"] >= 0.12:
                    weak.append(exam_subj.get(eid_s, eid_s))
        entry["weak_subjects"] = weak
        students_out.append(entry)

    students_out.sort(key=lambda x: (-x["total"], x["student_no"]))
    # 计算总排名与班排名
    cls_buckets: dict[int | None, list[dict]] = defaultdict(list)
    for idx, st in enumerate(students_out, start=1):
        st["rank"] = idx
        cls_buckets[st["class_id"]].append(st)
    for bucket in cls_buckets.values():
        for idx, st in enumerate(bucket, start=1):
            st["class_rank"] = idx

    class_summary = []
    for cid, bucket in cls_buckets.items():
        totals = [x["total"] for x in bucket]
        rates = [x["rate"] for x in bucket]
        class_summary.append({
            "class_id": cid, "class_name": bucket[0]["class_name"], "count": len(bucket),
            "avg_total": round(statistics.mean(totals), 2),
            "max_total": max(totals), "min_total": min(totals),
            "avg_rate": round(statistics.mean(rates), 3),
            "pass_rate": round(sum(1 for r in rates if r >= 0.6) / len(rates), 3),
            "excellent_rate": round(sum(1 for r in rates if r >= 0.85) / len(rates), 3),
        })
    class_summary.sort(key=lambda x: x["class_name"])

    return {
        "group": grp,
        "exams": [{"id": e["id"], "title": e["title"], "subject": e["subject"]} for e in exams],
        "students": students_out,
        "class_summary": class_summary,
    }


# ---------------------------------------------------------------- 分数段累计表 & 临界生/下滑预警
def score_bands(totals: list[float], mx: float) -> list[dict]:
    """按得分率 10% 一段（高分在前）计算分段人数、累计人数与累计占比。"""
    n = len(totals)
    if not n or mx <= 0:
        return []
    bins = [0] * 10
    for t in totals:
        idx = min(9, max(0, int(t / mx * 10)))
        bins[idx] += 1
    out = []
    cum = 0
    for i in range(9, -1, -1):
        cnt = bins[i]
        cum += cnt
        lo = round(mx * i / 10, 1)
        hi = round(mx * (i + 1) / 10, 1)
        out.append({
            "label": f"{lo:g}–{hi:g}分 ({i * 10}%–{(i + 1) * 10}%)",
            "count": cnt,
            "cum_count": cum,
            "cum_rate": round(cum / n, 3),
        })
    return out


def exam_early_warnings(exam_id: int, subs: list[dict], mx: float) -> dict:
    """识别本场考试的临界生（及格/优秀临界）以及较上次同科考试下滑 ≥10% 的退步预警学生。"""
    exam = db.one("SELECT school_id, subject, created_at FROM exams WHERE id=?", exam_id)
    border_pass, border_exc, declining = [], [], []
    if not exam or mx <= 0:
        return {"borderline_pass": [], "borderline_excellent": [], "declining": []}

    for s in subs:
        if not s.get("student_id") or s.get("total") is None:
            continue
        tot = float(s["total"])
        rate = tot / mx
        base = {
            "student_id": s["student_id"], "submission_id": s["id"],
            "name": s.get("name") or "未识别", "student_no": s.get("student_no") or "",
            "class_name": s.get("class_name") or "", "total": tot, "rate": round(rate, 3),
        }
        if 0.55 <= rate < 0.65:
            border_pass.append(base)
        elif 0.80 <= rate < 0.88:
            border_exc.append(base)
        # 查找该生同科上一次已批改考试对比进退步
        prev = db.one(
            """SELECT s.total, s.max_total, e.title FROM submissions s
               JOIN exams e ON e.id=s.exam_id
               WHERE s.student_id=? AND s.status='done' AND e.subject=? AND e.id!=?
                 AND (e.created_at < ? OR (e.created_at = ? AND e.id < ?))
               ORDER BY e.created_at DESC, s.id DESC LIMIT 1""",
            s["student_id"], exam["subject"], exam_id,
            exam["created_at"] or 0, exam["created_at"] or 0, exam_id,
        )
        if prev and prev.get("max_total"):
            prev_rate = float(prev["total"] or 0) / float(prev["max_total"])
            drop = round((prev_rate - rate) * 100, 1)
            if drop >= 10.0:
                declining.append({**base, "prev_title": prev["title"], "prev_rate": round(prev_rate, 3), "drop_pct": drop})

    border_pass.sort(key=lambda x: x["rate"])
    border_exc.sort(key=lambda x: x["rate"])
    declining.sort(key=lambda x: -x["drop_pct"])
    return {
        "borderline_pass": border_pass[:30],
        "borderline_excellent": border_exc[:30],
        "declining": declining[:30],
    }
