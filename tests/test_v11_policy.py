"""v1.1 T2 策略逐级继承 + T3 能力矩阵。"""
import os
import subprocess
import sys
import tempfile
import textwrap

from tests.test_roles import ROOT, call, srv  # noqa: F401
from tests.test_v11_org import _school


def _login(srv, login, pw):
    s, d = call(srv, "POST", "/api/auth/login", {"login": login, "password": pw})
    assert s == 200, d
    return d["token"]


def test_policy_inheritance_api(srv):  # noqa: F811
    S = _login(srv, "root", "root123")
    A = _school(srv, S, "T2-一贯制", ["primary", "junior", "senior"], "63")
    o = call(srv, "GET", "/api/school/org", None, A)[1]
    div = {d["stage"]: d["id"] for d in o["divisions"]}
    assert o["capabilities"]["multi_division"] and o["capabilities"]["assigned_scores"]

    # 新开通的小学学部默认：只显示等级、不显示排名；初中沿用全校默认
    v = call(srv, "GET", f"/api/school/policy?division_id={div['primary']}", None, A)[1]
    assert v["effective"]["score_display"] == "grade" and v["effective"]["rank_visibility"] == "hide"
    assert v["source"]["score_display"] == "division" and v["source"]["show_class_avg_to_family"] == "default"
    v = call(srv, "GET", f"/api/school/policy?division_id={div['junior']}&grade_no=8", None, A)[1]
    assert v["effective"]["score_display"] == "exact" and v["own"] == {}

    # 全校改为“分数+等级”：初中、高中跟着变，小学有自己的设置不变
    assert call(srv, "PUT", "/api/school/policy", {"score_display": "both", "grade_thresholds": {"A": 90, "B": 80, "C": 60}}, A)[0] == 200
    assert call(srv, "GET", f"/api/school/policy?division_id={div['junior']}&grade_no=8", None, A)[1]["effective"]["score_display"] == "both"
    v = call(srv, "GET", f"/api/school/policy?division_id={div['primary']}&grade_no=3", None, A)[1]
    assert v["effective"]["score_display"] == "grade" and v["source"]["score_display"] == "division"
    assert v["effective"]["grade_thresholds"]["A"] == 0.9 and v["source"]["grade_thresholds"] == "school"

    # 初三单独显示百分段，再改回沿用
    s, v = call(srv, "PUT", "/api/school/policy", {"division_id": div["junior"], "grade_no": 9, "rank_visibility": "percentile", "detail": 1}, A)
    assert s == 200 and v["own"] == {"rank_visibility": "percentile"} and v["source"]["rank_visibility"] == "grade"
    assert {(x["division_id"], x["grade_no"]) for x in v["overrides"]} >= {(div["primary"], 0), (div["junior"], 9)}
    s, v = call(srv, "PUT", "/api/school/policy", {"division_id": div["junior"], "grade_no": 9, "reset": ["rank_visibility"], "detail": 1}, A)
    assert v["own"] == {} and v["effective"]["rank_visibility"] == "exact"
    # 校验：等级线顺序、年级不属于学部
    assert call(srv, "PUT", "/api/school/policy", {"division_id": div["senior"], "grade_thresholds": {"A": 50, "B": 80}}, A)[0] == 400
    assert call(srv, "PUT", "/api/school/policy", {"division_id": div["senior"], "grade_no": 3, "rank_visibility": "hide"}, A)[0] == 400

    # 权限：学部负责人只能改本学部（含其年级），不能改全校和其他学部
    tid = call(srv, "POST", "/api/school/teachers", {"login": "t2_dh", "password": "Abc12345", "name": "初中部 张主任"}, A)[1]["id"]
    assert call(srv, "PUT", f"/api/school/staff/{tid}/roles", {"roles": [{"role_type": "division_head", "division": "初中"}]}, A)[0] == 200
    DH = _login(srv, "t2_dh", "Abc12345")
    assert call(srv, "PUT", "/api/school/policy", {"division_id": div["junior"], "grade_no": 7, "rank_visibility": "hide"}, DH)[0] == 200
    assert call(srv, "PUT", "/api/school/policy", {"rank_visibility": "hide"}, DH)[0] == 403
    assert call(srv, "PUT", "/api/school/policy", {"division_id": div["senior"], "rank_visibility": "hide"}, DH)[0] == 403
    # 旧接口（不带参数）仍返回全校生效策略
    assert call(srv, "GET", "/api/school/policy", None, A)[1]["score_display"] == "both"


def test_single_division_capabilities(srv):  # noqa: F811
    S = _login(srv, "root", "root123")
    A = _school(srv, S, "T3-纯初中", ["junior"], "63")
    cap = call(srv, "GET", "/api/auth/me", None, A)[1]["capabilities"]
    assert cap == {"multi_division": False, "single_division": "初中", "division_head_role": False,
                   "has_senior": False, "assigned_scores": False, "stages": ["junior"]}
    # 不设年级的班级也自动归到唯一的学部
    s, d = call(srv, "POST", "/api/school/classes", {"name": "兴趣班", "grade": ""}, A)
    assert s == 200
    c = next(x for x in call(srv, "GET", "/api/school/classes", None, A)[1] if x["id"] == d["id"])
    assert c["division"] == "初中"
    # 单学部学校不设学部负责人
    tid = call(srv, "POST", "/api/school/teachers", {"login": "t3_x", "password": "Abc12345", "name": "x"}, A)[1]["id"]
    assert call(srv, "PUT", f"/api/school/staff/{tid}/roles", {"roles": [{"role_type": "division_head", "division": "初中"}]}, A)[0] == 400
    assert call(srv, "PUT", f"/api/school/staff/{tid}/roles", {"roles": [{"role_type": "grade_head", "grade": "初二"}]}, A)[0] == 200
    # 开通高中后：多学部、可设学部负责人、出现赋分
    sid = call(srv, "GET", "/api/platform/schools", None, S)[1][0]["id"]
    assert call(srv, "PUT", f"/api/platform/schools/{sid}/divisions", {"stages": ["junior", "senior"]}, S)[0] == 200
    cap = call(srv, "GET", "/api/school/org", None, A)[1]["capabilities"]
    assert cap["multi_division"] and cap["division_head_role"] and cap["assigned_scores"]


def test_family_policy_follows_student_division():
    """同一家长的两个孩子：小学的只看到等级、看不到排名；高中的看到精确分和名次。"""
    data = tempfile.mkdtemp(prefix="hb_pol_")
    script = textwrap.dedent("""
        from app import db, org, campus, policy
        db.conn()
        sid = db.insert("schools", name="一贯制", teacher_code="POL001", created_at=0)
        org.configure(sid, ["primary", "senior"], "63")
        def mk(name, g):
            cid = db.insert("classes", school_id=sid, name=name, invite_code=name, created_at=0, **org.class_fields(sid, grade_no=g))
            return db.insert("students", school_id=sid, class_id=cid, student_no=name, name=name, bind_code=name)
        s_pri, s_sen = mk("P1", 3), mk("S1", 11)
        def prof():
            return {"exams": [{"total": 92, "max_total": 100, "rank": {"rank": 5, "of": 40}, "class_avg": 80}]}
        p1 = campus.apply_family_policy(prof(), sid, s_pri)
        p2 = campus.apply_family_policy(prof(), sid, s_sen)
        assert p1["policy"]["score_display"] == "grade" and p1["exams"][0]["rank"]["hidden"] and p1["exams"][0]["grade_level"] == "A"
        assert p2["policy"]["score_display"] == "exact" and p2["exams"][0]["rank"] == {"rank": 5, "of": 40}
        # 年级覆写优先于学部：高二单独隐藏班均
        did = org.division_by_name(sid, "高中")["id"]
        policy.save(sid, did, 11, {"show_class_avg_to_family": False}, [], None)
        assert campus.apply_family_policy(prof(), sid, s_sen)["exams"][0]["class_avg"] is None
        # 旧 school_settings 迁移为学校级策略
        sid2 = db.insert("schools", name="旧校", teacher_code="POL002", created_at=0)
        db.run("INSERT INTO school_settings (school_id, config) VALUES (?, ?)", sid2, '{"rank_visibility": "percentile"}')
        policy.migrate(db.conn()); policy.migrate(db.conn())
        assert policy.resolve(sid2)["rank_visibility"] == "percentile"
        assert len(db.q("SELECT * FROM policy_configs WHERE school_id=?", sid2)) == 1
        print("OK")
    """)
    r = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env={**os.environ, "DATA_DIR": data},
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout, r.stderr[-2500:]
