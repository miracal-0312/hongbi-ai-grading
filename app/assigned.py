"""原始分与赋分（v1.1 T7）。

- 每次考试单独选择计分方式：原始分（raw）或赋分（assigned）；赋分只用于开设高中、且学科标为“再选科目”的考试。
- 赋分规则可以修改，按版本保存：考试选定规则时记下当时的版本，之后改规则不影响这场考试（重算也用原版本）；新考试用新版本。
- 赋分在“全体已发布答卷”中计算，结果单独保存（assigned_scores），不写回答卷。
  读取时比较“已发布答卷与分数”的签名，有变化（改分、补录、撤回、删除答卷）就自动重算并记录时间，不需要在每个修改入口挂钩子。
- 默认规则：新高考“3+1+2”省份通用的等级赋分——按原始分从高到低划分 A/B/C/D/E 五级（约 15%、35%、35%、13%、2%），
  分别等比例转换到 100～86、85～71、70～56、55～41、40～30，四舍五入取整。
"""
from __future__ import annotations

import hashlib
import json
import math

from . import db

DEFAULT_NAME = "新高考等级赋分（3+1+2 通用）"
DEFAULT_RULE = {"levels": [
    {"name": "A", "ratio": 0.15, "high": 100, "low": 86},
    {"name": "B", "ratio": 0.35, "high": 85, "low": 71},
    {"name": "C", "ratio": 0.35, "high": 70, "low": 56},
    {"name": "D", "ratio": 0.13, "high": 55, "low": 41},
    {"name": "E", "ratio": 0.02, "high": 40, "low": 30},
]}
SCORE_MODES = {"raw": "原始分", "assigned": "赋分"}


def migrate(conn) -> None:
    conn.execute("""CREATE TABLE IF NOT EXISTS score_rules (
        id INTEGER PRIMARY KEY AUTOINCREMENT, school_id INTEGER NOT NULL, name TEXT NOT NULL,
        rule TEXT NOT NULL, version INTEGER DEFAULT 1, archived INTEGER DEFAULT 0,
        created_at REAL, updated_at REAL, updated_by INTEGER)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS score_rule_versions (
        rule_id INTEGER NOT NULL, version INTEGER NOT NULL, rule TEXT NOT NULL, created_at REAL, created_by INTEGER,
        PRIMARY KEY (rule_id, version))""")
    conn.execute("""CREATE TABLE IF NOT EXISTS assigned_scores (
        exam_id INTEGER NOT NULL, student_id INTEGER NOT NULL, submission_id INTEGER,
        raw_score REAL, assigned_score REAL, level TEXT, rule_id INTEGER, rule_version INTEGER, computed_at REAL,
        PRIMARY KEY (exam_id, student_id))""")
    have = {r["name"] for r in conn.execute("PRAGMA table_info(exams)")}
    for c, ddl in (("score_mode", "TEXT DEFAULT 'raw'"), ("score_rule_id", "INTEGER"), ("score_rule_version", "INTEGER"),
                   ("assigned_sig", "TEXT DEFAULT ''"), ("assigned_at", "REAL DEFAULT 0")):
        if c not in have:
            conn.execute(f"ALTER TABLE exams ADD COLUMN {c} {ddl}")


# ---------------------------------------------------------------- 规则
def validate_rule(rule) -> dict:
    if isinstance(rule, str):
        try:
            rule = json.loads(rule)
        except ValueError:
            raise ValueError("赋分规则格式不正确")
    levels = (rule or {}).get("levels") if isinstance(rule, dict) else None
    if not isinstance(levels, list) or not 2 <= len(levels) <= 12:
        raise ValueError("赋分规则需要 2～12 个等级")
    out, total, prev_low = [], 0.0, None
    for i, lv in enumerate(levels):
        try:
            name = str(lv.get("name") or "").strip()[:4]
            ratio = float(lv.get("ratio"))
            high, low = float(lv.get("high")), float(lv.get("low"))
        except (TypeError, ValueError, AttributeError):
            raise ValueError(f"第 {i + 1} 个等级填写不完整")
        if ratio > 1:
            ratio /= 100.0
        if not name or ratio <= 0 or high < low or low < 0:
            raise ValueError(f"等级 {name or i + 1}：名称、比例或赋分区间不正确（区间上限不能低于下限）")
        if prev_low is not None and high >= prev_low:
            raise ValueError(f"等级 {name} 的赋分区间与上一级重叠，应从高到低排列")
        prev_low = low
        total += ratio
        out.append({"name": name, "ratio": round(ratio, 4), "high": high, "low": low})
    if abs(total - 1.0) > 0.005:
        raise ValueError(f"各等级人数比例加起来应为 100%，现在是 {total * 100:.1f}%")
    if len({x["name"] for x in out}) != len(out):
        raise ValueError("等级名称不能重复")
    return {"levels": out}


def _load(v):
    return json.loads(v) if isinstance(v, str) else v


def rules(school_id: int) -> list[dict]:
    """本校的赋分规则；还没有时建一条默认规则。"""
    if not db.one("SELECT id FROM score_rules WHERE school_id=?", school_id):
        create_rule(school_id, DEFAULT_NAME, DEFAULT_RULE, None)
    out = []
    for r in db.q("SELECT * FROM score_rules WHERE school_id=? AND archived=0 ORDER BY id", school_id):
        r["rule"] = _load(r["rule"])
        r["exams"] = db.one("SELECT COUNT(*) AS n FROM exams WHERE score_rule_id=?", r["id"])["n"]
        out.append(r)
    return out


def create_rule(school_id: int, name: str, rule, user_id: int | None) -> int:
    nm = str(name or "").strip()[:40]
    if not nm:
        raise ValueError("请填写规则名称")
    rv = validate_rule(rule)
    now = db.now()
    rid = db.insert("score_rules", school_id=school_id, name=nm, rule=json.dumps(rv, ensure_ascii=False), version=1,
                    archived=0, created_at=now, updated_at=now, updated_by=user_id)
    db.insert("score_rule_versions", rule_id=rid, version=1, rule=json.dumps(rv, ensure_ascii=False), created_at=now, created_by=user_id)
    return rid


def update_rule(school_id: int, rule_id: int, name: str | None, rule, user_id: int | None) -> dict:
    """修改规则：等级或区间变了就生成新版本；已选用旧版本的考试不受影响。"""
    r = db.one("SELECT * FROM score_rules WHERE id=? AND school_id=?", rule_id, school_id)
    if not r:
        raise LookupError("赋分规则不存在")
    fields = {"updated_at": db.now(), "updated_by": user_id}
    if name is not None and str(name).strip():
        fields["name"] = str(name).strip()[:40]
    if rule is not None:
        rv = validate_rule(rule)
        if rv != _load(r["rule"]):
            ver = int(r["version"]) + 1
            fields.update(rule=json.dumps(rv, ensure_ascii=False), version=ver)
            db.insert("score_rule_versions", rule_id=r["id"], version=ver, rule=json.dumps(rv, ensure_ascii=False),
                      created_at=db.now(), created_by=user_id)
    db.update("score_rules", "id=?", (r["id"],), **fields)
    return db.one("SELECT * FROM score_rules WHERE id=?", r["id"])


def rule_version(rule_id: int, version: int) -> dict | None:
    r = db.one("SELECT rule FROM score_rule_versions WHERE rule_id=? AND version=?", rule_id, version)
    return _load(r["rule"]) if r else None


# ---------------------------------------------------------------- 计算
def _round_half_up(x: float) -> int:
    return int(math.floor(x + 0.5 + 1e-9))


def compute(raws: dict[int, float], rule: dict) -> dict[int, tuple[float, str]]:
    """raws：学生 → 原始分。返回 学生 → (赋分, 等级)。

    1. 按原始分从高到低排序，按各等级的人数比例累计划线；同分的学生落在同一等级（按并列名次的第一个位置判断）。
    2. 等级内等比例转换：T = T1 + (Y − Y1) × (T2 − T1) / (Y2 − Y1)，Y1、Y2 为该等级原始分的下限和上限，T1、T2 为赋分区间；
       等级内所有人原始分相同时取区间上限。结果四舍五入取整。
    """
    n = len(raws)
    if not n:
        return {}
    levels = rule["levels"]
    order = sorted(raws.items(), key=lambda kv: -kv[1])
    cum, cuts = 0.0, []
    for lv in levels:
        cum += lv["ratio"]
        cuts.append(cum)
    first_pos: dict[float, int] = {}
    for i, (_, y) in enumerate(order, start=1):
        first_pos.setdefault(y, i)
    lvl_of: dict[int, int] = {}
    for stid, y in order:
        pct = first_pos[y] / n
        k = next((j for j, c in enumerate(cuts) if pct <= c + 1e-9), len(levels) - 1)
        lvl_of[stid] = k
    out = {}
    for k, lv in enumerate(levels):
        members = [raws[s] for s, kk in lvl_of.items() if kk == k]
        if not members:
            continue
        y1, y2 = min(members), max(members)
        for s, kk in lvl_of.items():
            if kk != k:
                continue
            y = raws[s]
            t = lv["high"] if y2 == y1 else lv["low"] + (y - y1) * (lv["high"] - lv["low"]) / (y2 - y1)
            out[s] = (float(_round_half_up(t)), lv["name"])
    return out


def _published(exam_id: int) -> list[dict]:
    rows = db.q("""SELECT id, student_id, total FROM submissions WHERE exam_id=? AND status='done' AND published=1
                   AND student_id IS NOT NULL ORDER BY id""", exam_id)
    latest = {}
    for r in rows:
        latest[r["student_id"]] = r
    return list(latest.values())


def ensure(exam: dict) -> dict[int, dict]:
    """赋分考试：返回 学生 → {assigned, level, raw}；已发布答卷或规则有变化时先重算。原始分考试返回 {}。"""
    if (exam.get("score_mode") or "raw") != "assigned" or not exam.get("score_rule_id"):
        return {}
    subs = _published(exam["id"])
    sig = hashlib.sha1((f"{exam['score_rule_id']}:{exam.get('score_rule_version')}|" +
                        ";".join(f"{r['student_id']}:{r['id']}:{float(r['total'] or 0):g}" for r in subs)).encode()).hexdigest()
    cur = db.one("SELECT assigned_sig FROM exams WHERE id=?", exam["id"])
    if not cur or cur["assigned_sig"] != sig:
        rule = rule_version(exam["score_rule_id"], exam.get("score_rule_version") or 1) or DEFAULT_RULE
        res = compute({r["student_id"]: float(r["total"] or 0) for r in subs}, rule)
        now = db.now()
        with db.tx():
            db.run("DELETE FROM assigned_scores WHERE exam_id=?", exam["id"])
            for r in subs:
                a, lv = res[r["student_id"]]
                db.insert("assigned_scores", exam_id=exam["id"], student_id=r["student_id"], submission_id=r["id"],
                          raw_score=float(r["total"] or 0), assigned_score=a, level=lv, rule_id=exam["score_rule_id"],
                          rule_version=exam.get("score_rule_version") or 1, computed_at=now)
            db.run("UPDATE exams SET assigned_sig=?, assigned_at=? WHERE id=?", sig, now, exam["id"])
    return {r["student_id"]: {"assigned": r["assigned_score"], "level": r["level"], "raw": r["raw_score"], "computed_at": r["computed_at"]}
            for r in db.q("SELECT * FROM assigned_scores WHERE exam_id=?", exam["id"])}


def ensure_by_id(exam_id: int) -> dict[int, dict]:
    e = db.one("SELECT id, score_mode, score_rule_id, score_rule_version FROM exams WHERE id=?", exam_id)
    return ensure(e) if e else {}


def full_mark(exam: dict) -> float | None:
    """赋分考试的满分（规则最高等级的上限）。"""
    if (exam.get("score_mode") or "raw") != "assigned" or not exam.get("score_rule_id"):
        return None
    rule = rule_version(exam["score_rule_id"], exam.get("score_rule_version") or 1) or DEFAULT_RULE
    return float(rule["levels"][0]["high"])


def mode_fields(exam: dict, b: dict) -> dict:
    """新建 / 编辑考试时的计分方式字段。赋分只能用于开设高中的学校、标为再选科目的学科。"""
    from . import org
    if "score_mode" not in b and "score_rule_id" not in b:
        return {}
    mode = str(b.get("score_mode") or exam.get("score_mode") or "raw")
    if mode not in SCORE_MODES:
        raise ValueError("计分方式只能是原始分或赋分")
    if mode == "raw":
        return {"score_mode": "raw"}
    sid = exam["school_id"]
    if not org.capabilities(sid)["assigned_scores"]:
        raise ValueError("本校没有开设高中，不能使用赋分")
    sj = db.one("SELECT is_elective FROM subjects WHERE id=?", exam.get("subject_id")) if exam.get("subject_id") else None
    if not sj or not sj["is_elective"]:
        raise ValueError(f"“{exam.get('subject') or ''}”不是再选科目，不能使用赋分（可以在「学科设置」里标记再选科目）")
    rid = int(b.get("score_rule_id") or exam.get("score_rule_id") or 0) or rules(sid)[0]["id"]
    r = db.one("SELECT * FROM score_rules WHERE id=? AND school_id=? AND archived=0", rid, sid)
    if not r:
        raise ValueError("赋分规则不存在")
    out = {"score_mode": "assigned", "score_rule_id": r["id"]}
    # 改选规则或第一次设为赋分时锁定当前版本；其他编辑不改版本（规则后来修改不影响本场考试）
    if exam.get("score_mode") != "assigned" or exam.get("score_rule_id") != r["id"] or b.get("refresh_rule_version"):
        out["score_rule_version"] = r["version"]
    return out
