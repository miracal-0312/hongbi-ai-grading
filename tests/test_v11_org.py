"""v1.1 T1：学部按配置开通、数字化年级、按学部最高年级结转（含直升）、存量迁移。"""
import os
import subprocess
import sys
import tempfile
import textwrap

import pytest

from tests.test_roles import ROOT, call, srv  # noqa: F401  (srv 为模块级 fixture：独立服务进程)
from app import org


def test_grade_parse_and_names():
    assert [org.parse_grade(t, "63") for t in ("一年级", "六年级", "初一", "初三", "七年级", "9年级", "高一", "十二年级", "小三")] \
        == [1, 6, 7, 9, 7, 9, 10, 12, 3]
    # 五四制：初一是第 6 年级，初四是第 9 年级；“初四”在六三制里不存在
    assert [org.parse_grade(t, "54") for t in ("初一", "初四", "五年级", "高一")] == [6, 9, 5, 10]
    assert org.parse_grade("初四", "63") is None and org.parse_grade("高四", "63") is None and org.parse_grade("毕业", "63") is None
    assert [org.grade_name(g, "63") for g in (1, 6, 7, 9, 10, 12)] == ["一年级", "六年级", "初一", "初三", "高一", "高三"]
    assert [org.grade_name(g, "54") for g in (5, 6, 9)] == ["五年级", "初一", "初四"]
    assert org.grade_name(8, "63", "cn") == "八年级" and org.grade_name(8, "63", "num") == "8年级"


def _school(srv, S, name, stages, es):
    login = "a" + str(abs(hash(name)) % 10**8)
    s, d = call(srv, "POST", "/api/platform/schools",
                {"name": name, "admin_login": login, "admin_password": "Abc12345", "admin_name": "管理员", "stages": stages, "edu_system": es}, S)
    assert s == 200, d
    s, d = call(srv, "POST", "/api/auth/login", {"login": login, "password": "Abc12345"})
    assert s == 200, d
    return d["token"]


def _classes(srv, A):
    return {c["name"]: c for c in call(srv, "GET", "/api/school/classes?archived=all", None, A)[1]}


@pytest.mark.parametrize("label,stages,es,cont,expect", [
    # 纯小学：1–5 升级，六年级毕业
    ("纯小学", ["primary"], "63", False, {1: ("promote", 2), 5: ("promote", 6), 6: ("archive", 6)}),
    # 纯高中：高一、高二升级，高三毕业
    ("纯高中", ["senior"], "63", False, {10: ("promote", 11), 11: ("promote", 12), 12: ("archive", 12)}),
    # 十二年一贯制，勾选直升：六年级 → 初一、初三 → 高一，高三毕业
    ("一贯制", ["primary", "junior", "senior"], "63", True,
     {6: ("advance", 7), 7: ("promote", 8), 9: ("advance", 10), 12: ("archive", 12)}),
    # 五四制，不勾选直升：五年级、初四毕业
    ("五四制", ["primary", "junior", "senior"], "54", False, {5: ("archive", 5), 6: ("promote", 7), 9: ("archive", 9), 10: ("promote", 11)}),
])
def test_four_school_types_promotion(srv, label, stages, es, cont, expect):  # noqa: F811
    S = call(srv, "POST", "/api/auth/login", {"login": "root", "password": "root123"})[1]["token"]
    A = _school(srv, S, f"T1-{label}", stages, es)
    o = call(srv, "GET", "/api/school/org", None, A)[1]
    assert [d["stage"] for d in o["divisions"]] == stages and o["edu_system"] == es
    ids = {}
    for g in expect:
        name = org.grade_name(g, es)
        s, d = call(srv, "POST", "/api/school/classes", {"name": f"{name}（1）班", "grade_no": g}, A)
        assert s == 200, d
        ids[g] = d["id"]
    before = _classes(srv, A)
    for g, cid in ids.items():
        c = next(c for c in before.values() if c["id"] == cid)
        assert c["grade_no"] == g and c["grade"] == org.grade_name(g, es) and c["division"] == org.STAGE_NAMES[org.stage_of(g, es)]
    s, d = call(srv, "POST", "/api/school/classes/promote", {"continue_next": cont, "grad_year": "2027"}, A)
    assert s == 200, d
    acts = {p["id"]: p["action"] for p in d["plan"]}
    after = {c["id"]: c for c in _classes(srv, A).values()}
    for g, (act, new_g) in expect.items():
        c = after[ids[g]]
        assert acts[ids[g]] == act, (label, g, acts[ids[g]])
        assert c["grade_no"] == new_g
        if act == "archive":
            assert c["archived"] == 1 and c["name"].startswith("2027届")
        else:
            assert c["archived"] == 0 and c["grade"] == org.grade_name(new_g, es)
            assert c["division"] == org.STAGE_NAMES[org.stage_of(new_g, es)]
            assert org.grade_name(new_g, es) in c["name"]
    # 撤销：年级数字、学部、名称全部恢复
    assert call(srv, "POST", "/api/school/classes/promote/undo", {}, A)[0] == 200
    back = {c["id"]: c for c in _classes(srv, A).values()}
    for g, cid in ids.items():
        assert back[cid]["grade_no"] == g and back[cid]["archived"] == 0 and back[cid]["name"] == before_name(before, cid)


def before_name(before, cid):
    return next(c["name"] for c in before.values() if c["id"] == cid)


def test_division_rules(srv):  # noqa: F811
    S = call(srv, "POST", "/api/auth/login", {"login": "root", "password": "root123"})[1]["token"]
    A = _school(srv, S, "T1-规则", ["junior", "senior"], "63")
    # 没开小学：不能建小学班级；文字年级同样校验
    assert call(srv, "POST", "/api/school/classes", {"name": "x1", "grade_no": 3}, A)[0] == 400
    assert call(srv, "POST", "/api/school/classes", {"name": "x2", "grade": "三年级"}, A)[0] == 400
    # 年级与学部不一致
    assert call(srv, "POST", "/api/school/classes", {"name": "x3", "grade_no": 8, "division": "高中"}, A)[0] == 400
    s, d = call(srv, "POST", "/api/school/classes", {"name": "初二1班", "grade": "八年级"}, A)
    assert s == 200
    c = next(c for c in call(srv, "GET", "/api/school/classes", None, A)[1] if c["id"] == d["id"])
    assert (c["grade_no"], c["division"], c["grade"]) == (8, "初中", "八年级")   # 保留原写法“八年级”
    # 平台：关闭仍有在读班级的学部被拒绝；开通小学成功
    sid = call(srv, "GET", "/api/platform/schools", None, S)[1][0]["id"]
    assert call(srv, "PUT", f"/api/platform/schools/{sid}/divisions", {"stages": ["senior"]}, S)[0] == 400
    s, o = call(srv, "PUT", f"/api/platform/schools/{sid}/divisions", {"stages": ["primary", "junior", "senior"]}, S)
    assert s == 200 and [x["name"] for x in o["divisions"]] == ["小学", "初中", "高中"]
    assert call(srv, "POST", "/api/school/classes", {"name": "三年级1班", "grade_no": 3}, A)[0] == 200
    # 改五四制会让八年级之外的在读班级换学部？八年级在两种学制里都属初中、三年级都属小学 → 允许，并刷新显示名称
    s, o = call(srv, "PUT", f"/api/platform/schools/{sid}/divisions", {"stages": ["primary", "junior", "senior"], "edu_system": "54"}, S)
    assert s == 200 and o["edu_system"] == "54"
    assert call(srv, "POST", "/api/school/classes", {"name": "六年级1班", "grade_no": 6}, A)[0] == 200
    # 再改回六三制：六年级会从初中换到小学 → 拒绝
    assert call(srv, "PUT", f"/api/platform/schools/{sid}/divisions", {"stages": ["primary", "junior", "senior"], "edu_system": "63"}, S)[0] == 400
    # 学校管理员不能调用平台的学部配置
    assert call(srv, "PUT", f"/api/platform/schools/{sid}/divisions", {"stages": ["primary"]}, A)[0] == 403


def test_migration_from_text_divisions():
    """存量学校：按班级上已有的学部、年级生成学部，回填 grade_no / division_id；可重复执行。"""
    data = tempfile.mkdtemp(prefix="hb_mig_")
    script = textwrap.dedent("""
        from app import db, org
        c = db.conn()
        sid = db.insert("schools", name="旧校", teacher_code="OLD001", created_at=0)
        db.run("DELETE FROM school_divisions WHERE school_id=?", sid)
        for name, grade, div in (("高三1班", "高三", "高中"), ("初二1班", "初二", "初中"), ("兴趣班", "", "初中"), ("毕业班", "2025届毕业", "高中")):
            db.insert("classes", school_id=sid, name=name, grade=grade, division=div, invite_code=name, created_at=0)
        db.insert("staff_roles", school_id=sid, user_id=1, role_type="grade_head", division="高中", grade="高三", created_at=0)
        db.insert("knowledge_points", school_id=sid, division="初中", subject="数学", name="一次函数", created_at=0)
        org.migrate(c); org.migrate(c)
        divs = {d["name"]: d["id"] for d in org.divisions(sid)}
        assert sorted(divs) == ["初中", "高中"], divs
        cls = {r["name"]: r for r in db.q("SELECT * FROM classes WHERE school_id=?", sid)}
        assert (cls["高三1班"]["grade_no"], cls["高三1班"]["division_id"]) == (12, divs["高中"])
        assert (cls["初二1班"]["grade_no"], cls["初二1班"]["division_id"]) == (8, divs["初中"])
        assert (cls["兴趣班"]["grade_no"], cls["兴趣班"]["division_id"]) == (0, divs["初中"])
        assert (cls["毕业班"]["grade_no"], cls["毕业班"]["division_id"]) == (0, divs["高中"])
        assert all(r["division"] == n for n, r in (("高中", cls["高三1班"]), ("初中", cls["初二1班"])))
        sr = db.one("SELECT * FROM staff_roles WHERE school_id=?", sid)
        assert (sr["grade_no"], sr["division_id"]) == (12, divs["高中"])
        assert db.one("SELECT division_id FROM knowledge_points WHERE school_id=?", sid)["division_id"] == divs["初中"]
        assert len(db.q("SELECT * FROM school_divisions WHERE school_id=?", sid)) == 2
        print("OK")
    """)
    r = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env={**os.environ, "DATA_DIR": data},
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout, r.stderr[-2000:]
