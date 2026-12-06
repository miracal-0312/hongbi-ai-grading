"""全校统一学科表（v1.1 T15）。

- 每所学校一张学科表 `subjects`；开通学部时按学段补齐默认学科，学校可以增删、改名、排序、标记再选科目。
- 考试、备课组长职务、知识点、任教履历引用 `subject_id`，同时保留规范后的学科名（文字仍被权限判断、统计和 AI 提示词使用）。
  班级任课关系 `class_teachers.subject` 可以有多门学科，保存为规范学科名、用“、”分隔。
- 用户输入或存量数据里的别名（政治、思品、数学（理）……）通过 `subject_aliases` 和内置规则归到标准学科。
"""
from __future__ import annotations

import re

from . import db

DEFAULTS = [  # (学科, 适用学段, 是否再选科目)
    ("语文", ("primary", "junior", "senior"), 0),
    ("数学", ("primary", "junior", "senior"), 0),
    ("英语", ("primary", "junior", "senior"), 0),
    ("科学", ("primary",), 0),
    ("道德与法治", ("primary", "junior"), 0),
    ("物理", ("junior", "senior"), 0),
    ("化学", ("junior", "senior"), 1),
    ("生物", ("junior", "senior"), 1),
    ("历史", ("junior", "senior"), 0),
    ("地理", ("junior", "senior"), 1),
    ("思想政治", ("senior",), 1),
    ("信息技术", ("junior", "senior"), 0),
]
_ORDER = {n: i for i, (n, _, _) in enumerate(DEFAULTS)}

# 内置别名：键为去掉括号和空白后的写法
_ALIASES = {
    "英文": "英语", "外语": "英语", "english": "英语",
    "math": "数学", "maths": "数学", "chinese": "语文",
    "生物学": "生物", "物理学": "物理", "化学学": "化学",
    "思品": "道德与法治", "思想品德": "道德与法治", "道法": "道德与法治", "品德与社会": "道德与法治", "品德与生活": "道德与法治",
    "政治": "@政治", "思政": "@政治",
    "信息": "信息技术", "信息科技": "信息技术", "计算机": "信息技术",
}


def _clean(text: str | None) -> str:
    t = str(text or "").strip()
    t = re.sub(r"[（(][^）)]*[）)]", "", t)          # 数学（理）→ 数学
    return re.sub(r"\s+", "", t)


def _order(school_id: int) -> dict:
    """本校学科的排列顺序（任课学科多门时按这个顺序保存）。"""
    return {r["name"]: (r["sort"], r["id"]) for r in db.q("SELECT name, sort, id FROM subjects WHERE school_id=?", school_id)}


def _rows(school_id: int, enabled_only: bool = True) -> list[dict]:
    return db.q("SELECT * FROM subjects WHERE school_id=?" + (" AND enabled=1" if enabled_only else "") + " ORDER BY sort, id", school_id)


def resolve(school_id: int, text: str | None) -> dict | None:
    """学科文字 → 本校标准学科（停用的学科不匹配）；认不出返回 None。"""
    raw = str(text or "").strip()
    if not raw:
        return None
    r = db.one("SELECT * FROM subjects WHERE school_id=? AND name=? AND enabled=1", school_id, raw)
    if r:
        return r
    a = db.one("""SELECT s.* FROM subject_aliases a JOIN subjects s ON s.id=a.subject_id
                  WHERE a.school_id=? AND a.alias=? AND s.enabled=1""", school_id, raw)
    if a:
        return a
    c = _clean(raw)
    if c and c != raw:
        r = db.one("SELECT * FROM subjects WHERE school_id=? AND name=? AND enabled=1", school_id, c)
        if r:
            return r
    target = _ALIASES.get(c.lower()) or _ALIASES.get(c)
    if target == "@政治":     # 高中叫“思想政治”，义务教育叫“道德与法治”：优先本校已有的“思想政治”
        for name in ("思想政治", "道德与法治"):
            r = db.one("SELECT * FROM subjects WHERE school_id=? AND name=? AND enabled=1", school_id, name)
            if r:
                return r
        return None
    if target:
        return db.one("SELECT * FROM subjects WHERE school_id=? AND name=? AND enabled=1", school_id, target)
    return None


def require(school_id: int, text: str | None, allow_empty: bool = False) -> dict | None:
    if not str(text or "").strip():
        if allow_empty:
            return None
        raise ValueError("请选择学科")
    r = resolve(school_id, text)
    if not r:
        raise ValueError(f"学科“{str(text).strip()[:20]}”不在本校学科表中，请从下拉列表选择，或请学校管理员在「学科设置」中添加")
    return r


def normalize_multi(school_id: int, text: str | None) -> str:
    """任课学科（可多门）→ 规范学科名，用“、”分隔；有认不出的学科时报错。"""
    from .auth import parse_subjects
    names = []
    for part in parse_subjects(text):
        n = require(school_id, part)["name"]
        if n not in names:
            names.append(n)
    od = _order(school_id)
    return "、".join(sorted(names, key=lambda x: od.get(x, (999, 0))))


def id_of(school_id: int, name: str | None) -> int | None:
    r = resolve(school_id, name) if name else None
    return r["id"] if r else None


def names(school_id: int) -> list[str]:
    return [r["name"] for r in _rows(school_id)]


def listing(school_id: int, with_usage: bool = False) -> list[dict]:
    out = []
    for r in _rows(school_id, enabled_only=False):
        d = {k: r[k] for k in ("id", "name", "sort", "enabled", "origin", "needs_review")}
        d["stages"] = [s for s in (r["stages"] or "").split(",") if s]
        d["is_elective"] = bool(r["is_elective"])
        d["aliases"] = [a["alias"] for a in db.q("SELECT alias FROM subject_aliases WHERE subject_id=? ORDER BY alias", r["id"])]
        if with_usage:
            d["usage"] = usage(school_id, r)
        out.append(d)
    return out


def usage(school_id: int, s: dict) -> dict:
    n = lambda sql, *a: db.one(sql, *a)["n"]  # noqa: E731
    return {
        "exams": n("SELECT COUNT(*) AS n FROM exams WHERE school_id=? AND subject_id=?", school_id, s["id"]),
        "teaching": n("""SELECT COUNT(*) AS n FROM class_teachers ct JOIN classes c ON c.id=ct.class_id
                         WHERE c.school_id=? AND ('、'||ct.subject||'、') LIKE ?""", school_id, f"%、{s['name']}、%"),
        "staff_roles": n("SELECT COUNT(*) AS n FROM staff_roles WHERE school_id=? AND subject_id=?", school_id, s["id"]),
        "knowledge_points": n("SELECT COUNT(*) AS n FROM knowledge_points WHERE school_id=? AND subject_id=?", school_id, s["id"]),
    }


# ---------------------------------------------------------------- 维护
def ensure_defaults(school_id: int) -> None:
    """按本校已开通的学段补齐默认学科（已有的学科只补充适用学段，不改名、不重新启用）。"""
    stages = {d["stage"] for d in db.q("SELECT stage FROM school_divisions WHERE school_id=? AND enabled=1", school_id)}
    for name, sts, elective in DEFAULTS:
        use = [s for s in sts if s in stages]
        if not use:
            continue
        r = db.one("SELECT * FROM subjects WHERE school_id=? AND name=?", school_id, name)
        if r:
            have = [s for s in (r["stages"] or "").split(",") if s]
            merged = [s for s in ("primary", "junior", "senior") if s in set(have) | set(use)]
            if merged != have:
                db.run("UPDATE subjects SET stages=? WHERE id=?", ",".join(merged), r["id"])
        else:
            db.insert("subjects", school_id=school_id, name=name, stages=",".join(use),
                      is_elective=elective if "senior" in use else 0, sort=_ORDER[name], enabled=1,
                      origin="default", needs_review=0, created_at=db.now())


def _check_name(school_id: int, name: str, exclude: int = 0) -> str:
    n = str(name or "").strip()[:20]
    if not n:
        raise ValueError("请填写学科名称")
    if re.search(r"[,，、/;；]", n):
        raise ValueError("学科名称不能包含逗号、顿号、斜杠或分号")
    if db.one("SELECT id FROM subjects WHERE school_id=? AND name=? AND id!=?", school_id, n, exclude):
        raise ValueError(f"已经有“{n}”这门学科")
    a = db.one("SELECT s.name FROM subject_aliases a JOIN subjects s ON s.id=a.subject_id WHERE a.school_id=? AND a.alias=? AND a.subject_id!=?",
               school_id, n, exclude)
    if a:
        raise ValueError(f"“{n}”已经是“{a['name']}”的别名")
    return n


def create(school_id: int, name: str, stages: list[str] | None = None, is_elective: bool = False) -> int:
    n = _check_name(school_id, name)
    mx = db.one("SELECT COALESCE(MAX(sort), 0) AS m FROM subjects WHERE school_id=?", school_id)["m"]
    sts = [s for s in ("primary", "junior", "senior") if s in set(stages or [])]
    return db.insert("subjects", school_id=school_id, name=n, stages=",".join(sts), is_elective=1 if is_elective else 0,
                     sort=mx + 1, enabled=1, origin="manual", needs_review=0, created_at=db.now())


def _replace_text(school_id: int, old: str, new: str | None) -> None:
    """把班级任课关系里的学科名 old 换成 new（new=None 表示删除）。"""
    from .auth import parse_subjects
    for r in db.q("""SELECT ct.class_id, ct.user_id, ct.subject FROM class_teachers ct JOIN classes c ON c.id=ct.class_id
                     WHERE c.school_id=? AND ('、'||ct.subject||'、') LIKE ?""", school_id, f"%{old}%"):
        parts = parse_subjects(r["subject"])
        if old not in parts:
            continue
        parts.discard(old)
        if new:
            parts.add(new)
        od = _order(school_id)
        db.run("UPDATE class_teachers SET subject=? WHERE class_id=? AND user_id=?",
               "、".join(sorted(parts, key=lambda x: od.get(x, (999, 0)))), r["class_id"], r["user_id"])


def rename(school_id: int, sid_: int, new_name: str) -> dict:
    s = db.one("SELECT * FROM subjects WHERE id=? AND school_id=?", sid_, school_id)
    if not s:
        raise LookupError("学科不存在")
    n = _check_name(school_id, new_name, s["id"])
    if n == s["name"]:
        return s
    with db.tx():
        db.run("DELETE FROM subject_aliases WHERE school_id=? AND alias=?", school_id, n)
        db.run("UPDATE subjects SET name=? WHERE id=?", n, s["id"])
        for t in ("exams", "staff_roles", "knowledge_points", "teacher_positions"):
            db.run(f"UPDATE {t} SET subject=? WHERE school_id=? AND subject_id=?", n, school_id, s["id"])
        _replace_text(school_id, s["name"], n)
        db.run("INSERT OR IGNORE INTO subject_aliases (school_id, alias, subject_id, source, created_at) VALUES (?,?,?,?,?)",
               school_id, s["name"], s["id"], "rename", db.now())
    return db.one("SELECT * FROM subjects WHERE id=?", s["id"])


def merge(school_id: int, src_id: int, dst_id: int) -> dict:
    """把 src 合并进 dst：所有引用改为 dst，src 的名称和别名都变成 dst 的别名，然后删除 src。"""
    src = db.one("SELECT * FROM subjects WHERE id=? AND school_id=?", src_id, school_id)
    dst = db.one("SELECT * FROM subjects WHERE id=? AND school_id=?", dst_id, school_id)
    if not src or not dst:
        raise LookupError("学科不存在")
    if src["id"] == dst["id"]:
        raise ValueError("不能合并到自己")
    with db.tx():
        for t in ("exams", "staff_roles", "teacher_positions"):
            db.run(f"UPDATE {t} SET subject=?, subject_id=? WHERE school_id=? AND subject_id=?", dst["name"], dst["id"], school_id, src["id"])
        # 知识点：同学部下 dst 已有同名知识点的，保留 dst 的那条
        for k in db.q("SELECT * FROM knowledge_points WHERE school_id=? AND subject_id=?", school_id, src["id"]):
            if db.one("SELECT id FROM knowledge_points WHERE school_id=? AND division=? AND subject=? AND name=?",
                      school_id, k["division"], dst["name"], k["name"]):
                db.run("DELETE FROM knowledge_points WHERE id=?", k["id"])
            else:
                db.run("UPDATE knowledge_points SET subject=?, subject_id=? WHERE id=?", dst["name"], dst["id"], k["id"])
        _replace_text(school_id, src["name"], dst["name"])
        db.run("UPDATE subject_aliases SET subject_id=? WHERE subject_id=?", dst["id"], src["id"])
        db.run("INSERT OR IGNORE INTO subject_aliases (school_id, alias, subject_id, source, created_at) VALUES (?,?,?,?,?)",
               school_id, src["name"], dst["id"], "merge", db.now())
        sts = sorted(set((src["stages"] or "").split(",")) | set((dst["stages"] or "").split(",")) - {""},
                     key=lambda x: ("primary", "junior", "senior").index(x))
        db.run("UPDATE subjects SET stages=? WHERE id=?", ",".join(sts), dst["id"])
        db.run("DELETE FROM subjects WHERE id=?", src["id"])
    return db.one("SELECT * FROM subjects WHERE id=?", dst["id"])


def delete(school_id: int, sid_: int) -> None:
    s = db.one("SELECT * FROM subjects WHERE id=? AND school_id=?", sid_, school_id)
    if not s:
        raise LookupError("学科不存在")
    u = usage(school_id, s)
    if any(u.values()):
        raise ValueError(f"“{s['name']}”还在使用中（考试 {u['exams']}、任课 {u['teaching']}、职务 {u['staff_roles']}、知识点 {u['knowledge_points']}），"
                         "可以停用，或合并到另一门学科")
    with db.tx():
        db.run("DELETE FROM subject_aliases WHERE subject_id=?", s["id"])
        db.run("UPDATE teacher_positions SET subject_id=NULL WHERE subject_id=?", s["id"])
        db.run("DELETE FROM subjects WHERE id=?", s["id"])


# ---------------------------------------------------------------- 迁移
def migrate(conn) -> None:
    """启动时执行：建默认学科表，把各处的学科文字归到标准学科并回填 subject_id；认不出的建成“待确认”学科。可重复执行。"""
    def cols(t):
        return {r["name"] for r in conn.execute(f"PRAGMA table_info({t})")}

    for t in ("exams", "staff_roles", "knowledge_points", "teacher_positions"):
        if "subject_id" not in cols(t):
            conn.execute(f"ALTER TABLE {t} ADD COLUMN subject_id INTEGER")
    from .auth import parse_subjects
    for sch in conn.execute("SELECT id FROM schools").fetchall():
        sid = sch["id"]
        ensure_defaults(sid)
        raws: dict[str, int] = {}
        for t in ("exams", "staff_roles", "knowledge_points", "teacher_positions"):
            for r in conn.execute(f"SELECT subject, COUNT(*) AS n FROM {t} WHERE school_id=? AND subject_id IS NULL "
                                  "AND COALESCE(subject,'')!='' GROUP BY subject", (sid,)).fetchall():
                raws[r["subject"]] = raws.get(r["subject"], 0) + r["n"]
        ct_rows = conn.execute("""SELECT ct.class_id, ct.user_id, ct.subject FROM class_teachers ct JOIN classes c ON c.id=ct.class_id
                                  WHERE c.school_id=? AND COALESCE(ct.subject,'')!=''""", (sid,)).fetchall()
        for r in ct_rows:
            for p in parse_subjects(r["subject"]):
                raws[p] = raws.get(p, 0) + 1
        mapping: dict[str, dict] = {}
        for raw, cnt in sorted(raws.items()):
            s = resolve(sid, raw)
            if not s:
                clean = _clean(raw)[:20] or raw[:20]
                s = db.one("SELECT * FROM subjects WHERE school_id=? AND name=?", sid, clean)
                if not s:
                    mx = db.one("SELECT COALESCE(MAX(sort), 0) AS m FROM subjects WHERE school_id=?", sid)["m"]
                    new_id = db.insert("subjects", school_id=sid, name=clean, stages="", is_elective=0, sort=mx + 1, enabled=1,
                                       origin="migrate", needs_review=1, created_at=db.now())
                    s = db.one("SELECT * FROM subjects WHERE id=?", new_id)
            if raw != s["name"]:
                conn.execute("INSERT OR IGNORE INTO subject_aliases (school_id, alias, subject_id, source, created_at) VALUES (?,?,?,?,?)",
                             (sid, raw, s["id"], "migrate", db.now()))
            mapping[raw] = s
        for raw, s in mapping.items():
            for t in ("exams", "staff_roles", "knowledge_points", "teacher_positions"):
                if t == "knowledge_points":   # 规范化后可能与已有知识点重名：重名的旧记录并入
                    for k in conn.execute("SELECT id, division, name FROM knowledge_points WHERE school_id=? AND subject=? AND subject_id IS NULL",
                                          (sid, raw)).fetchall():
                        dup = conn.execute("SELECT id FROM knowledge_points WHERE school_id=? AND division=? AND subject=? AND name=? AND id!=?",
                                           (sid, k["division"], s["name"], k["name"], k["id"])).fetchone()
                        if dup and raw != s["name"]:
                            conn.execute("DELETE FROM knowledge_points WHERE id=?", (k["id"],))
                        else:
                            conn.execute("UPDATE knowledge_points SET subject=?, subject_id=? WHERE id=?", (s["name"], s["id"], k["id"]))
                    continue
                conn.execute(f"UPDATE {t} SET subject=?, subject_id=? WHERE school_id=? AND subject=? AND subject_id IS NULL",
                             (s["name"], s["id"], sid, raw))
        for r in ct_rows:
            parts = []
            for p in parse_subjects(r["subject"]):
                n = mapping[p]["name"] if p in mapping else p
                if n not in parts:
                    parts.append(n)
            od = _order(sid)
            new = "、".join(sorted(parts, key=lambda x: od.get(x, (999, 0))))
            if new != r["subject"]:
                conn.execute("UPDATE class_teachers SET subject=? WHERE class_id=? AND user_id=?", (new, r["class_id"], r["user_id"]))


def migration_report(school_id: int) -> dict:
    return {
        "aliases": db.q("""SELECT a.alias, s.name AS subject, a.source FROM subject_aliases a JOIN subjects s ON s.id=a.subject_id
                           WHERE a.school_id=? AND a.source='migrate' ORDER BY s.sort, a.alias""", school_id),
        "needs_review": [{"id": r["id"], "name": r["name"], "usage": usage(school_id, r)}
                         for r in db.q("SELECT * FROM subjects WHERE school_id=? AND needs_review=1 ORDER BY id", school_id)],
    }
