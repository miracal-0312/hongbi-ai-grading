"""学校组织：学部按配置开通、学制、数字化年级（v1.1 T1）。

- 年级统一用 grade_no 表示“第几年级”（1–12，按入学起算的绝对年级），显示名称由学制换算：
  六三制：1–6 小学、7–9 初中、10–12 高中；五四制：1–5 小学、6–9 初中、10–12 高中。
- 每所学校每个学段最多开一个学部（不做一校多部），所以学部文字名（小学 / 初中 / 高中）与 division_id 一一对应。
- 过渡期双写：classes / staff_roles / exam_groups / knowledge_points 仍保留文字 division、grade，
  同时写入 division_id、grade_no；权限判断暂时继续读文字字段，T5 再切换。
"""
from __future__ import annotations

import re

from . import db

STAGES = ("primary", "junior", "senior")
STAGE_NAMES = {"primary": "小学", "junior": "初中", "senior": "高中"}
NAME_STAGE = {v: k for k, v in STAGE_NAMES.items()}
EDU_SYSTEMS = {
    "63": {"primary": (1, 6), "junior": (7, 9), "senior": (10, 12)},
    "54": {"primary": (1, 5), "junior": (6, 9), "senior": (10, 12)},
}
EDU_SYSTEM_NAMES = {"63": "六三制", "54": "五四制"}

_CN = ["", "一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二"]
_CN_VAL = {v: i for i, v in enumerate(_CN) if v}


def edu_system(school_id: int) -> str:
    r = db.one("SELECT edu_system FROM schools WHERE id=?", school_id)
    es = (r or {}).get("edu_system") or "63"
    return es if es in EDU_SYSTEMS else "63"


def stage_of(grade_no: int, es: str = "63") -> str | None:
    for st, (lo, hi) in EDU_SYSTEMS.get(es, EDU_SYSTEMS["63"]).items():
        if lo <= grade_no <= hi:
            return st
    return None


# ---------------------------------------------------------------- 年级名称
def _style(text: str) -> str:
    t = (text or "").strip()
    if re.fullmatch(r"\d{1,2}年级", t):
        return "num"
    if t.endswith("年级"):
        return "cn"
    if t[:1] in ("小", "初", "高"):
        return "short"
    return ""


def grade_name(grade_no: int, es: str = "63", style: str = "") -> str:
    """数字年级 → 显示名称。默认：小学“一年级”，初中“初一”，高中“高一”；style 可沿用原有写法。"""
    if not grade_no or not 1 <= grade_no <= 12:
        return ""
    st = stage_of(grade_no, es)
    if style == "num":
        return f"{grade_no}年级"
    if style == "cn":
        return f"{_CN[grade_no]}年级"
    if st == "primary":
        return f"小{_CN[grade_no]}" if style == "short" else f"{_CN[grade_no]}年级"
    lo = EDU_SYSTEMS[es][st][0]
    return ("初" if st == "junior" else "高") + _CN[grade_no - lo + 1]


def parse_grade(text: str | None, es: str = "63") -> int | None:
    """年级文字 → 数字年级；认不出返回 None。"""
    t = str(text or "").strip().replace(" ", "")
    if not t:
        return None
    m = re.fullmatch(r"(\d{1,2})年级", t)
    if m:
        n = int(m.group(1))
        return n if 1 <= n <= 12 else None
    m = re.fullmatch(r"(十[一二]?|[一二三四五六七八九])年级", t)
    if m:
        return _CN_VAL.get(m.group(1))
    m = re.fullmatch(r"([小初高])([一二三四五六])", t)
    if m:
        k, n = m.group(1), _CN_VAL[m.group(2)]
        st = {"小": "primary", "初": "junior", "高": "senior"}[k]
        lo, hi = EDU_SYSTEMS[es][st]
        g = lo + n - 1
        return g if g <= hi else None
    return None


def grade_options(school_id: int) -> list[dict]:
    """本校已开通学部的全部年级（建班、设置职务时的下拉选项）。"""
    es = edu_system(school_id)
    out = []
    for d in divisions(school_id):
        for g in range(d["grade_min"], d["grade_max"] + 1):
            out.append({"grade_no": g, "name": grade_name(g, es), "division_id": d["id"], "division": d["name"]})
    return out


# ---------------------------------------------------------------- 学部
def divisions(school_id: int) -> list[dict]:
    return db.q("SELECT * FROM school_divisions WHERE school_id=? AND enabled=1 ORDER BY grade_min", school_id)


def division_by_name(school_id: int, name: str | None) -> dict | None:
    st = NAME_STAGE.get(str(name or "").strip())
    if not st:
        return None
    return db.one("SELECT * FROM school_divisions WHERE school_id=? AND stage=? AND enabled=1", school_id, st)


def division_id_of_classes(class_ids) -> int | None:
    """一组班级所属的学部（v1.1 T14）：取第一个有学部的班级。"""
    ids = [int(c) for c in (class_ids or []) if c]
    if not ids:
        return None
    r = db.one(f"SELECT division_id FROM classes WHERE id IN ({','.join('?' * len(ids))}) AND division_id IS NOT NULL ORDER BY id LIMIT 1", *ids)
    return r["division_id"] if r else None


def division_of_grade(school_id: int, grade_no: int) -> dict | None:
    if not grade_no:
        return None
    return db.one("SELECT * FROM school_divisions WHERE school_id=? AND enabled=1 AND ?>=grade_min AND ?<=grade_max",
                  school_id, grade_no, grade_no)


def division_names(school_id: int) -> list[str]:
    return [d["name"] for d in divisions(school_id)]


def configure(school_id: int, stages: list[str], es: str = "63") -> list[dict]:
    """开通学部（平台管理员）。关闭仍有在读班级的学部、或改学制导致在读班级换学部时拒绝。"""
    if es not in EDU_SYSTEMS:
        raise ValueError("学制只能是六三制或五四制")
    want = [s for s in STAGES if s in set(stages or [])]
    if not want:
        raise ValueError("至少开通一个学部")
    cur = {d["stage"]: d for d in db.q("SELECT * FROM school_divisions WHERE school_id=?", school_id)}
    old_es = edu_system(school_id)
    active = db.q("SELECT id, name, grade_no, division_id FROM classes WHERE school_id=? AND COALESCE(archived,0)=0", school_id)
    for st, d in cur.items():
        if d["enabled"] and st not in want:
            n = sum(1 for c in active if c["division_id"] == d["id"])
            if n:
                raise ValueError(f"{d['name']}还有 {n} 个在读班级，不能关闭该学部")
    if es != old_es:
        moved = [c["name"] for c in active if c["grade_no"] and stage_of(c["grade_no"], es) != stage_of(c["grade_no"], old_es)]
        if moved:
            raise ValueError(f"改为{EDU_SYSTEM_NAMES[es]}后，{len(moved)} 个在读班级会换到另一个学部（如 {moved[0]}），请先处理这些班级")
    with db.tx():
        db.run("UPDATE schools SET edu_system=? WHERE id=?", es, school_id)
        for i, st in enumerate(STAGES):
            lo, hi = EDU_SYSTEMS[es][st]
            if st in cur:
                db.update("school_divisions", "id=?", (cur[st]["id"],), enabled=1 if st in want else 0,
                          grade_min=lo, grade_max=hi, sort=i)
            elif st in want:
                did = db.insert("school_divisions", school_id=school_id, stage=st, name=STAGE_NAMES[st],
                                grade_min=lo, grade_max=hi, sort=i, enabled=1, created_at=db.now())
                from . import policy
                policy.apply_stage_defaults(school_id, did, st)   # 小学默认只显示等级、不显示排名
        for c in active:   # 学制变化后刷新年级显示名称（年级数字不变）
            if c["grade_no"]:
                db.run("UPDATE classes SET grade=? WHERE id=?", grade_name(c["grade_no"], es), c["id"])
        from . import subjects
        subjects.ensure_defaults(school_id)   # 新开通学段的默认学科
    return divisions(school_id)


def capabilities(school_id: int) -> dict:
    """按学校组织形态折叠界面（v1.1 T3）：单学部学校隐藏学部筛选与学部负责人岗位；赋分只在开设高中时出现。"""
    divs = divisions(school_id)
    stages = {d["stage"] for d in divs}
    multi = len(divs) > 1
    return {"multi_division": multi, "single_division": divs[0]["name"] if len(divs) == 1 else "",
            "division_head_role": multi, "has_senior": "senior" in stages, "assigned_scores": "senior" in stages,
            "stages": [d["stage"] for d in divs]}


def summary(school_id: int) -> dict:
    es = edu_system(school_id)
    return {"edu_system": es, "edu_system_name": EDU_SYSTEM_NAMES[es], "capabilities": capabilities(school_id),
            "divisions": [{"id": d["id"], "stage": d["stage"], "name": d["name"], "grade_min": d["grade_min"],
                           "grade_max": d["grade_max"]} for d in divisions(school_id)],
            "grades": grade_options(school_id),
            "subjects": [{"id": s["id"], "name": s["name"], "stages": [x for x in (s["stages"] or "").split(",") if x],
                          "is_elective": bool(s["is_elective"])}
                         for s in db.q("SELECT * FROM subjects WHERE school_id=? AND enabled=1 ORDER BY sort, id", school_id)]}


# ---------------------------------------------------------------- 班级字段换算（双写）
def class_fields(school_id: int, *, grade: str | None = None, grade_no=None, division: str | None = None,
                 check_enabled: bool = True) -> dict:
    """根据传入的数字年级或年级文字，算出要写入 classes 的 grade / grade_no / division / division_id。

    - 优先使用 grade_no；只给文字时尝试解析，解析不了则只保存文字（grade_no=0）。
    - 年级能确定学部时，学部以年级为准；同时传入的学部与年级不符时报错。
    """
    es = edu_system(school_id)
    gno = 0
    if grade_no not in (None, "", 0, "0"):
        try:
            gno = int(grade_no)
        except (TypeError, ValueError):
            raise ValueError("年级不正确")
        if not 1 <= gno <= 12:
            raise ValueError("年级只能是 1～12 年级")
        text = grade_name(gno, es)
    else:
        text = str(grade or "").strip()[:20]
        gno = parse_grade(text, es) or 0
    out = {"grade": text, "grade_no": gno}
    d = division_of_grade(school_id, gno) if gno else None
    if gno and not d:
        if check_enabled:
            st = stage_of(gno, es)
            raise ValueError(f"本校没有开设{STAGE_NAMES.get(st, '')}学部，不能设置{text}")
    if d:
        if division and str(division).strip() and str(division).strip() != d["name"]:
            raise ValueError(f"{text}属于{d['name']}，与所选学部“{division}”不一致")
        out.update(division=d["name"], division_id=d["id"])
    elif division is not None:
        dd = division_by_name(school_id, division)
        out.update(division=dd["name"] if dd else str(division or "").strip(), division_id=dd["id"] if dd else None)
    return out


def ids_for_name(school_id: int, grade: str | None) -> str:
    """年级文字所属学部的名称（按本校学制判断，如五四制的“初一”属于初中）；认不出返回空字符串。"""
    g = parse_grade(grade, edu_system(school_id))
    d = division_of_grade(school_id, g) if g else None
    return d["name"] if d else ""


def ids_for(school_id: int, division: str | None, grade: str | None = None) -> dict:
    """职务、统考、知识点等文字学部 / 年级对应的 division_id、grade_no（双写用）。"""
    d = division_by_name(school_id, division)
    gno = parse_grade(grade, edu_system(school_id)) or 0 if grade else 0
    if not d and gno:
        d = division_of_grade(school_id, gno)
    return {"division_id": d["id"] if d else None, "grade_no": gno}


# ---------------------------------------------------------------- 升学结转
def next_step(school_id: int, cls: dict, continue_next: bool = False) -> dict:
    """一个班级在结转中的去向：promote / advance（直升下一学部）/ graduate / skip。"""
    es = edu_system(school_id)
    gno = int(cls.get("grade_no") or 0)
    if not gno:
        return {"action": "skip"}
    d = division_of_grade(school_id, gno)
    if not d:
        return {"action": "skip"}
    style = _style(cls.get("grade") or "")
    if gno < d["grade_max"]:
        return {"action": "promote", "grade_no": gno + 1, "grade": grade_name(gno + 1, es, style),
                "division": d["name"], "division_id": d["id"]}
    nd = division_of_grade(school_id, gno + 1) if continue_next else None
    if nd:
        return {"action": "advance", "grade_no": gno + 1, "grade": grade_name(gno + 1, es),
                "division": nd["name"], "division_id": nd["id"]}
    return {"action": "graduate"}


# ---------------------------------------------------------------- 迁移
def migrate(conn) -> None:
    """启动时执行：建学部、回填 grade_no / division_id。可重复执行。"""
    def cols(t):
        return {r["name"] for r in conn.execute(f"PRAGMA table_info({t})")}

    if "edu_system" not in cols("schools"):
        conn.execute("ALTER TABLE schools ADD COLUMN edu_system TEXT DEFAULT '63'")
    for t, specs in (
        ("classes", (("grade_no", "INTEGER DEFAULT 0"), ("division_id", "INTEGER"))),
        ("staff_roles", (("grade_no", "INTEGER DEFAULT 0"), ("division_id", "INTEGER"))),
        ("exam_groups", (("grade_no", "INTEGER DEFAULT 0"), ("division_id", "INTEGER"))),
        ("knowledge_points", (("division_id", "INTEGER"),)),
        ("promotions", (("division_id", "INTEGER"),)),
    ):
        have = cols(t)
        for c, ddl in specs:
            if c not in have:
                conn.execute(f"ALTER TABLE {t} ADD COLUMN {c} {ddl}")

    for sch in conn.execute("SELECT id, COALESCE(edu_system,'63') AS es FROM schools").fetchall():
        sid, es = sch["id"], sch["es"] if sch["es"] in EDU_SYSTEMS else "63"
        if not conn.execute("SELECT 1 FROM school_divisions WHERE school_id=?", (sid,)).fetchone():
            used = set()
            for t in ("classes", "staff_roles", "exam_groups", "knowledge_points"):
                used |= {r[0] for r in conn.execute(f"SELECT DISTINCT division FROM {t} WHERE school_id=?", (sid,)).fetchall()}
            for r in conn.execute("SELECT grade FROM classes WHERE school_id=?", (sid,)).fetchall():
                g = parse_grade(r[0], es)
                if g:
                    used.add(STAGE_NAMES[stage_of(g, es)])
            stages = [s for s in STAGES if STAGE_NAMES[s] in used] or list(STAGES)
            for i, st in enumerate(stages):
                lo, hi = EDU_SYSTEMS[es][st]
                conn.execute("INSERT INTO school_divisions (school_id, stage, name, grade_min, grade_max, sort, enabled, created_at) "
                             "VALUES (?,?,?,?,?,?,1,?)", (sid, st, STAGE_NAMES[st], lo, hi, STAGES.index(st), db.now()))
        divs = {r["name"]: r for r in conn.execute("SELECT * FROM school_divisions WHERE school_id=?", (sid,)).fetchall()}

        def div_for(gno, text):
            if gno:
                for r in divs.values():
                    if r["grade_min"] <= gno <= r["grade_max"]:
                        return r
            return divs.get(text or "")

        for c in conn.execute("SELECT id, grade, division FROM classes WHERE school_id=? AND division_id IS NULL", (sid,)).fetchall():
            gno = parse_grade(c["grade"], es) or 0
            d = div_for(gno, c["division"])
            conn.execute("UPDATE classes SET grade_no=?, division_id=? WHERE id=?", (gno, d["id"] if d else None, c["id"]))
        for t in ("staff_roles", "exam_groups"):
            for r in conn.execute(f"SELECT id, grade, division FROM {t} WHERE school_id=? AND division_id IS NULL AND (COALESCE(division,'')!='' OR COALESCE(grade,'')!='')", (sid,)).fetchall():
                gno = parse_grade(r["grade"], es) or 0
                d = divs.get(r["division"] or "") or div_for(gno, "")
                conn.execute(f"UPDATE {t} SET grade_no=?, division_id=? WHERE id=?", (gno, d["id"] if d else None, r["id"]))
        for r in conn.execute("SELECT id, division FROM knowledge_points WHERE school_id=? AND division_id IS NULL AND COALESCE(division,'')!=''", (sid,)).fetchall():
            d = divs.get(r["division"])
            if d:
                conn.execute("UPDATE knowledge_points SET division_id=? WHERE id=?", (d["id"], r["id"]))
