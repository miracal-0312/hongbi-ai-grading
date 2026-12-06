"""成绩展示与合规策略的逐级继承（v1.1 T2）。

学校 → 学部 → 年级三级：每一级只保存自己覆写的项目，没写的项目沿用上一级；学校级没写的用系统默认值。
学生、家长看到的成绩展示按“学生所在班级的学部和年级”解析；统考汇总按统考批次所属的学部和年级解析。
"""
from __future__ import annotations

import json

from . import db

DEFAULTS = {
    "score_display": "exact",          # exact 分数 / grade 等级 / both 分数+等级
    "grade_thresholds": {"A": 0.85, "B": 0.75, "C": 0.60, "D": 0.0},
    "rank_visibility": "exact",        # exact 精确名次 / percentile 百分段 / hide 不显示
    "show_class_avg_to_family": True,
    "allow_regrade_request": True,
}
KEYS = tuple(DEFAULTS)
LABELS = {"score_display": "成绩展示", "grade_thresholds": "等级分数线", "rank_visibility": "排名展示",
          "show_class_avg_to_family": "向学生家长显示班均", "allow_regrade_request": "允许申请判分复核"}
# 新开通的小学学部默认只显示等级、不显示排名（学校可以再改）
STAGE_DEFAULTS = {"primary": {"score_display": "grade", "rank_visibility": "hide"}}


def _copy(d: dict) -> dict:
    return json.loads(json.dumps(d))


def _row(school_id: int, division_id: int, grade_no: int) -> dict:
    r = db.one("SELECT config FROM policy_configs WHERE school_id=? AND division_id=? AND grade_no=?",
               school_id, division_id or 0, grade_no or 0)
    cfg = r["config"] if r else {}
    if isinstance(cfg, str):
        try:
            cfg = json.loads(cfg or "{}")
        except ValueError:
            cfg = {}
    return {k: v for k, v in (cfg or {}).items() if k in KEYS}


def _levels(school_id: int, division_id: int | None, grade_no: int | None) -> list[tuple[str, dict]]:
    out = [("school", _row(school_id, 0, 0))]
    if division_id:
        out.append(("division", _row(school_id, division_id, 0)))
        if grade_no:
            out.append(("grade", _row(school_id, division_id, grade_no)))
    return out


def resolve(school_id: int | None, division_id: int | None = None, grade_no: int | None = None) -> dict:
    pol = _copy(DEFAULTS)
    if not school_id:
        return pol
    for _, cfg in _levels(school_id, division_id, grade_no):
        pol.update(_copy(cfg))
    return pol


def for_class(class_id: int | None) -> dict:
    c = db.one("SELECT school_id, division_id, grade_no FROM classes WHERE id=?", class_id) if class_id else None
    return resolve(c["school_id"], c["division_id"], c["grade_no"]) if c else resolve(None)


def for_student(student_id: int | None) -> dict:
    st = db.one("SELECT school_id, class_id FROM students WHERE id=?", student_id) if student_id else None
    if not st:
        return resolve(None)
    if st["class_id"]:
        return for_class(st["class_id"])
    return resolve(st["school_id"])


def for_group(g: dict) -> dict:
    return resolve(g["school_id"], g.get("division_id"), g.get("grade_no"))


def scope_view(school_id: int, division_id: int | None = None, grade_no: int | None = None) -> dict:
    """某一级的设置页：生效值、本级覆写的项目、每项来自哪一级。"""
    levels = _levels(school_id, division_id, grade_no)
    src = {k: "default" for k in KEYS}
    eff = _copy(DEFAULTS)
    for name, cfg in levels:
        for k, v in cfg.items():
            eff[k] = _copy(v)
            src[k] = name
    own = levels[-1][1]
    parent = _copy(DEFAULTS)
    for _, cfg in levels[:-1]:
        parent.update(_copy(cfg))
    return {"effective": eff, "own": own, "source": src, "parent": parent,
            "level": levels[-1][0], "division_id": division_id or 0, "grade_no": grade_no or 0}


def _validate(changes: dict, base: dict) -> dict:
    out = {}
    if "score_display" in changes:
        v = str(changes["score_display"] or "").strip()
        if v not in ("exact", "grade", "both"):
            raise ValueError("成绩展示只能是：分数 / 等级 / 分数加等级")
        out["score_display"] = v
    if "rank_visibility" in changes:
        v = str(changes["rank_visibility"] or "").strip()
        if v not in ("exact", "percentile", "hide"):
            raise ValueError("排名展示只能是：精确名次 / 百分段 / 不显示")
        out["rank_visibility"] = v
    for k in ("show_class_avg_to_family", "allow_regrade_request"):
        if k in changes:
            out[k] = bool(changes[k])
    if isinstance(changes.get("grade_thresholds"), dict):
        th = dict(base["grade_thresholds"])
        for g in ("A", "B", "C", "D"):
            raw = changes["grade_thresholds"].get(g)
            if raw in ("", None):
                continue
            try:
                val = float(raw)
            except (TypeError, ValueError):
                raise ValueError(f"等级 {g} 分数线不正确")
            if val > 1.0:
                val /= 100.0
            if not 0.0 <= val <= 1.0:
                raise ValueError(f"等级 {g} 分数线必须在 0~100% 之间")
            th[g] = round(val, 4)
        if not th["A"] >= th["B"] >= th["C"] >= th["D"]:
            raise ValueError("等级分数线必须满足 A ≥ B ≥ C ≥ D")
        out["grade_thresholds"] = th
    return out


def save(school_id: int, division_id: int | None, grade_no: int | None, changes: dict, reset: list | None, user_id: int | None) -> dict:
    """保存某一级的覆写。reset 中的项目删除本级覆写、改为沿用上一级。学校级不支持 reset 之外的“沿用”。"""
    division_id, grade_no = division_id or 0, grade_no or 0
    if grade_no and not division_id:
        raise ValueError("年级策略必须属于某个学部")
    view = scope_view(school_id, division_id, grade_no)
    own = dict(view["own"])
    own.update(_validate(changes or {}, view["effective"]))
    for k in reset or []:
        own.pop(k, None)
    db.run("INSERT INTO policy_configs (school_id, division_id, grade_no, config, updated_at, updated_by) VALUES (?,?,?,?,?,?) "
           "ON CONFLICT(school_id, division_id, grade_no) DO UPDATE SET config=excluded.config, updated_at=excluded.updated_at, "
           "updated_by=excluded.updated_by", school_id, division_id, grade_no, json.dumps(own, ensure_ascii=False), db.now(), user_id)
    return scope_view(school_id, division_id or None, grade_no or None)


def overrides(school_id: int) -> list[dict]:
    """本校所有学部、年级的覆写一览（设置页左侧树用）。"""
    return [{"division_id": r["division_id"], "grade_no": r["grade_no"],
             "keys": sorted(k for k in (json.loads(r["config"] or "{}") if isinstance(r["config"], str) else r["config"] or {}) if k in KEYS)}
            for r in db.q("SELECT * FROM policy_configs WHERE school_id=? AND (division_id>0 OR grade_no>0)", school_id)]


def apply_stage_defaults(school_id: int, division_id: int, stage: str) -> None:
    """新开通学部时写入该学段的默认覆写（已有覆写的不动）。"""
    d = STAGE_DEFAULTS.get(stage)
    if d and not db.one("SELECT 1 AS x FROM policy_configs WHERE school_id=? AND division_id=? AND grade_no=0", school_id, division_id):
        db.run("INSERT INTO policy_configs (school_id, division_id, grade_no, config, updated_at, updated_by) VALUES (?,?,0,?,?,NULL)",
               school_id, division_id, json.dumps(d, ensure_ascii=False), db.now())


def migrate(conn) -> None:
    """旧的 school_settings 迁移为学校级策略（只执行一次；不给存量学校自动加小学默认覆写，避免升级后展示突然变化）。"""
    for r in conn.execute("SELECT school_id, config FROM school_settings").fetchall():
        if conn.execute("SELECT 1 FROM policy_configs WHERE school_id=? AND division_id=0 AND grade_no=0", (r["school_id"],)).fetchone():
            continue
        try:
            cfg = json.loads(r["config"] or "{}")
        except ValueError:
            cfg = {}
        cfg = {k: v for k, v in cfg.items() if k in KEYS}
        conn.execute("INSERT INTO policy_configs (school_id, division_id, grade_no, config, updated_at) VALUES (?,0,0,?,?)",
                     (r["school_id"], json.dumps(cfg, ensure_ascii=False), db.now()))
