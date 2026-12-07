"""v1.1 T7：原始分与赋分——计算公式（已知结果的样例）、规则按版本保存、自动重算、展示与权限。"""
import os
import subprocess
import sys
import tempfile
import textwrap

import pytest

from tests.test_roles import ROOT, call, srv  # noqa: F401
from tests.test_v11_org import _school
from app import assigned


def test_compute_known_sample():
    # 20 人，原始分 100、99、…、81 各一人
    raws = {i: 100 - i for i in range(20)}
    res = assigned.compute(raws, assigned.DEFAULT_RULE)
    by_raw = {raws[k]: v for k, v in res.items()}
    # A：前 15%（3 人，原始分 98～100）→ 86～100
    assert by_raw[100] == (100, "A") and by_raw[99] == (93, "A") and by_raw[98] == (86, "A")
    # B：接下来 35%（7 人，91～97）→ 71～85；95 → 71 + 4×14/6 = 80.33 → 80；96 → 82.67 → 83
    assert by_raw[97] == (85, "B") and by_raw[96] == (83, "B") and by_raw[95] == (80, "B") and by_raw[91] == (71, "B")
    # C：7 人（84～90）→ 56～70；D：2 人（82、83）→ 41～55；E：1 人 → 区间上限 40
    assert by_raw[90] == (70, "C") and by_raw[87] == (63, "C") and by_raw[84] == (56, "C")
    assert by_raw[83] == (55, "D") and by_raw[82] == (41, "D") and by_raw[81] == (40, "E")
    # 同分同等级：20 人里第 3、4 名同分，第 3 名在前 15% 内，第 4 名同分也进 A（按并列名次的第一个位置划线）
    tie = {i: 100 - i for i in range(20)}
    tie[3] = tie[2]
    r2 = assigned.compute(tie, assigned.DEFAULT_RULE)
    assert r2[2][1] == r2[3][1] == "A" and r2[2][0] == r2[3][0]
    # 人数很少时按“名次 ÷ 人数”划线：6 人中第 1 名是前 16.7%，超过 A 的 15%，所以从 B 开始（赋分适合全年级等大样本）
    assert assigned.compute({i: 90 - i for i in range(6)}, assigned.DEFAULT_RULE)[0][1] == "B"
    # 排序不变：原始分高的赋分不低于原始分低的
    vals = [res[k][0] for k in sorted(res, key=lambda k: -raws[k])]
    assert vals == sorted(vals, reverse=True)


def test_rule_validation():
    with pytest.raises(ValueError, match="100%"):
        assigned.validate_rule({"levels": [{"name": "A", "ratio": 50, "high": 100, "low": 80}, {"name": "B", "ratio": 40, "high": 79, "low": 60}]})
    with pytest.raises(ValueError, match="重叠"):
        assigned.validate_rule({"levels": [{"name": "A", "ratio": 50, "high": 100, "low": 80}, {"name": "B", "ratio": 50, "high": 85, "low": 60}]})
    ok = assigned.validate_rule({"levels": [{"name": "A", "ratio": 50, "high": 100, "low": 80}, {"name": "B", "ratio": 50, "high": 79, "low": 60}]})
    assert ok["levels"][0]["ratio"] == 0.5


def test_versions_recompute_and_display():
    data = tempfile.mkdtemp(prefix="hb_asg_")
    script = textwrap.dedent("""
        from app import db, org, subjects, assigned, stats, campus
        db.conn()
        sid = db.insert("schools", name="赋分校", teacher_code="ASG001", created_at=0)
        org.configure(sid, ["senior"], "63")
        c = db.insert("classes", school_id=sid, name="高三1班", invite_code="A1", created_at=0, **org.class_fields(sid, grade_no=12))
        st = [db.insert("students", school_id=sid, class_id=c, student_no=f"N{i:02d}", name=f"生{i}", bind_code=f"B{i}") for i in range(20)]
        chem = subjects.resolve(sid, "化学")
        rule = assigned.rules(sid)[0]
        g = db.insert("exam_groups", school_id=sid, title="期中", kind="midterm", created_at=0)
        def mk_exam(title):
            ex = {"school_id": sid, "subject": "化学", "subject_id": chem["id"]}
            mf = assigned.mode_fields(ex, {"score_mode": "assigned"})
            return db.insert("exams", owner_id=1, class_ids=[c], title=title, kind="B", group_id=g, created_at=0, **ex, **mf)
        e1 = mk_exam("期中化学")
        subs = {}
        for i, s in enumerate(st):
            subs[s] = db.insert("submissions", exam_id=e1, student_id=s, class_id_snapshot=c, status="done", total=100 - i, max_total=100,
                                published=1, created_at=db.now())
        ex1 = lambda: db.one("SELECT * FROM exams WHERE id=?", e1)
        r = assigned.ensure(ex1())
        assert r[st[0]]["assigned"] == 100 and r[st[4]]["assigned"] == 83 and r[st[19]]["level"] == "E"
        t1 = ex1()["assigned_at"]
        # 再读不重算
        assigned.ensure(ex1()); assert ex1()["assigned_at"] == t1
        # 改分 → 自动重算：第 20 名改成满分，变成并列第一
        db.run("UPDATE submissions SET total=100 WHERE id=?", subs[st[19]])
        r = assigned.ensure(ex1())
        assert r[st[19]]["assigned"] == 100 and r[st[19]]["level"] == "A" and ex1()["assigned_at"] >= t1
        # 撤回发布 → 不参与计算
        db.run("UPDATE submissions SET published=0 WHERE id=?", subs[st[19]])
        r = assigned.ensure(ex1())
        assert st[19] not in r and len(r) == 19
        before = {k: v["assigned"] for k, v in r.items()}

        # 修改规则（A 改成 20%）→ 生成第 2 版；已选第 1 版的考试结果不变，新考试用新版本
        new_rule = {"levels": [dict(lv) for lv in assigned.DEFAULT_RULE["levels"]]}
        new_rule["levels"][0]["ratio"], new_rule["levels"][1]["ratio"] = 0.20, 0.30
        rr = assigned.update_rule(sid, rule["id"], None, new_rule, None)
        assert rr["version"] == 2
        db.run("UPDATE submissions SET total=total WHERE exam_id=?", e1)
        assert {k: v["assigned"] for k, v in assigned.ensure(ex1()).items()} == before
        assert ex1()["score_rule_version"] == 1
        e2 = mk_exam("期末化学")
        assert db.one("SELECT score_rule_version FROM exams WHERE id=?", e2)["score_rule_version"] == 2

        # 展示：学生档案同时有原始分和赋分；统考总分按赋分
        # （撤回 1 份后 19 人参考：第 3 名已是前 15.8%，A 级只有前 2 名；B 级为第 3～9 名、原始分 92～98，
        #   96 分 → 71 + 4×14/6 = 80.3 → 80）
        prof = stats.student_profile(st[4])
        x = prof["exams"][0]
        assert (x["total"], x["assigned"], x["assigned_level"], x["score_mode"]) == (96, 80.0, "B", "assigned"), x
        summ = campus.exam_group_summary(g)
        row = next(s for s in summ["students"] if s["student_id"] == st[4])
        v = row["scores"][str(e1)]
        assert v["total"] == 80.0 and v["raw_total"] == 96 and row["max_total"] == 100
        # 只显示等级的策略下，学生端不显示赋分分数
        from app import policy
        policy.save(sid, 0, 0, {"score_display": "grade"}, [], None)
        fam = campus.apply_family_policy(stats.student_profile(st[4], published_only=True), sid, st[4])
        assert fam["exams"][0]["assigned"] is None
        # 非再选科目、没开高中的学校不能用赋分
        math = subjects.resolve(sid, "数学")
        try:
            assigned.mode_fields({"school_id": sid, "subject": "数学", "subject_id": math["id"]}, {"score_mode": "assigned"}); raise SystemExit("应拒绝")
        except ValueError as e:
            assert "再选科目" in str(e)
        print("OK")
    """)
    r = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env={**os.environ, "DATA_DIR": data},
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout, r.stderr[-2500:]


def test_assigned_api(srv):  # noqa: F811
    S = call(srv, "POST", "/api/auth/login", {"login": "root", "password": "root123"})[1]["token"]
    A = _school(srv, S, "T7-赋分", ["senior"], "63")
    J = _school(srv, S, "T7-初中", ["junior"], "63")
    d = call(srv, "GET", "/api/score-rules", None, A)[1]
    assert d["available"] and d["can_edit"] and d["rules"][0]["name"].startswith("新高考")
    assert call(srv, "GET", "/api/score-rules", None, J)[1]["available"] is False
    assert call(srv, "POST", "/api/score-rules", {"name": "x", "rule": assigned.DEFAULT_RULE}, J)[0] == 400
    bad = {"levels": [{"name": "A", "ratio": 60, "high": 100, "low": 80}]}
    assert call(srv, "POST", "/api/score-rules", {"name": "坏规则", "rule": bad}, A)[0] == 400
    rid = d["rules"][0]["id"]
    cid = call(srv, "POST", "/api/school/classes", {"name": "高三1班", "grade_no": 12}, A)[1]["id"]
    call(srv, "POST", "/api/school/teachers", {"login": "t7_t", "password": "Abc12345", "name": "化学老师", "classes": [{"class_id": cid, "subject": "化学"}]}, A)
    T = call(srv, "POST", "/api/auth/login", {"login": "t7_t", "password": "Abc12345"})[1]["token"]
    assert call(srv, "POST", "/api/score-rules", {"name": "x", "rule": assigned.DEFAULT_RULE}, T)[0] == 403
    assert call(srv, "POST", "/api/exams", {"title": "数学", "subject": "数学", "kind": "B", "class_ids": [cid], "score_mode": "assigned"}, T)[0] == 400
    s, e = call(srv, "POST", "/api/exams", {"title": "化学", "subject": "化学", "kind": "B", "class_ids": [cid], "score_mode": "assigned"}, T)
    assert s == 200
    ex = call(srv, "GET", f"/api/exams/{e['id']}", None, T)[1]
    assert ex["score_mode"] == "assigned" and ex["score_rule_id"] == rid and ex["score_rule_version"] == 1 and not ex["score_rule_outdated"]
    # 校长改规则 → 本场考试提示有新版本；老师选择“改用最新版本”后更新
    rule2 = {"levels": [dict(x) for x in assigned.DEFAULT_RULE["levels"]]}
    rule2["levels"][4]["low"] = 20
    assert call(srv, "PATCH", f"/api/score-rules/{rid}", {"rule": rule2}, A)[1]["version"] == 2
    assert call(srv, "GET", f"/api/exams/{e['id']}", None, T)[1]["score_rule_outdated"] is True
    assert call(srv, "PATCH", f"/api/exams/{e['id']}", {"score_mode": "assigned", "refresh_rule_version": True}, T)[0] == 200
    assert call(srv, "GET", f"/api/exams/{e['id']}", None, T)[1]["score_rule_version"] == 2
    assert call(srv, "PATCH", f"/api/exams/{e['id']}", {"score_mode": "raw"}, T)[0] == 200
    assert call(srv, "GET", f"/api/exams/{e['id']}", None, T)[1]["score_mode"] == "raw"
    # 至少保留一条规则
    assert call(srv, "PATCH", f"/api/score-rules/{rid}", {"archive": True}, A)[0] == 400
