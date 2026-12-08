"""v1.1 T19 / T20：按份数平均分配、收回重新分配、进度看板；问题卷的标记、通知、发布拦截与处理。"""
from tests.test_roles import call
from tests.test_v11_org import _school
from tests.test_v11_scoring import _run, env  # noqa: F401


def test_split_reclaim_progress_and_problems(env):  # noqa: F811
    base, data = env
    S = call(base, "POST", "/api/auth/login", {"login": "root", "password": "root123"})[1]["token"]
    A = _school(base, S, "T19-协作", ["junior"], "63")
    cid = call(base, "POST", "/api/school/classes", {"name": "初二1班", "grade_no": 8}, A)[1]["id"]
    tok = {}
    for lg, nm in (("t19_o", "出卷老师"), ("t19_a", "甲老师"), ("t19_b", "乙老师"), ("t19_c", "丙老师"), ("t19_l", "数学组长")):
        s, d = call(base, "POST", "/api/school/teachers", {"login": lg, "password": "Abc12345", "name": nm, "classes": [{"class_id": cid, "subject": "数学"}] if lg == "t19_o" else []}, A)
        assert s == 200, d
        tok[lg] = call(base, "POST", "/api/auth/login", {"login": lg, "password": "Abc12345"})[1]["token"]
    O, TA, TB, TC, TL = tok["t19_o"], tok["t19_a"], tok["t19_b"], tok["t19_c"], tok["t19_l"]
    lid = [t["id"] for t in call(base, "GET", "/api/school/teachers", None, A)[1] if t["login"] == "t19_l"][0]
    assert call(base, "PUT", f"/api/school/staff/{lid}/roles", {"roles": [{"role_type": "subject_lead", "grade": "初二", "subject": "数学"}]}, A)[0] == 200
    eid = call(base, "POST", "/api/exams", {"title": "期中数学", "subject": "数学", "kind": "B", "class_ids": [cid]}, O)[1]["id"]
    out = _run(data, f"""
        from app import db, pipeline
        eid = {eid}
        db.insert("questions", exam_id=eid, qno="1", qtype="choice", score=4, answer="A", sort=1)
        db.insert("questions", exam_id=eid, qno="5", qtype="solve", score=10, sort=2)
        school = db.one("SELECT school_id FROM exams WHERE id=?", eid)["school_id"]
        cls = db.one("SELECT class_ids FROM exams WHERE id=?", eid)["class_ids"][0]
        items = []
        for n in range(9):
            st = db.insert("students", school_id=school, class_id=cls, student_no=f"G{{n}}", name=f"学生{{n}}", bind_code=f"GB{{n}}")
            s = db.insert("submissions", exam_id=eid, student_id=st, status="done", max_total=14, created_at=db.now())
            db.insert("items", submission_id=s, qno="1", score=4, max_score=4, correct=1, score_source="omr")
            items.append(db.insert("items", submission_id=s, qno="5", score=None, max_score=10, subjective=1, needs_review=1))
            pipeline.recompute_total(s)
        ids = {{r["login"]: r["id"] for r in db.q("SELECT id, login FROM users WHERE login LIKE 't19_%'")}}
        print(items, ids)
    """).strip().splitlines()[-1]
    items, ids = out.split("] ", 1)
    items, ids = eval(items + "]"), eval(ids)
    # 第 5 题平均分给 3 位老师，每人 3 份
    s, r = call(base, "POST", f"/api/exams/{eid}/assignments", {"qno": "5", "grader_ids": [ids["t19_a"], ids["t19_b"], ids["t19_c"]]}, O)
    assert s == 200 and sorted(r["assigned"].values()) == [3, 3, 3]
    seen = {}
    for k, t in (("a", TA), ("b", TB), ("c", TC)):
        bq = call(base, "GET", f"/api/exams/{eid}/by-question?qno=5", None, t)[1]
        seen[k] = {x["id"] for x in bq["items"]}
        assert len(seen[k]) == 3
    assert seen["a"].isdisjoint(seen["b"]) and len(seen["a"] | seen["b"] | seen["c"]) == 9
    # 甲不能给乙的答卷打分
    other = next(iter(seen["b"]))
    assert call(base, "PATCH", f"/api/exams/{eid}/items/{other}", {"score": 5}, TA)[0] == 403
    mine = sorted(seen["a"])
    for i in mine[:2]:
        assert call(base, "PATCH", f"/api/exams/{eid}/items/{i}", {"score": 8}, TA)[0] == 200
    pg = call(base, "GET", f"/api/exams/{eid}/progress", None, O)[1]
    q5 = next(q for q in pg["questions"] if q["qno"] == "5")
    assert (q5["done"], q5["total"], q5["ungraded"]) == (2, 9, 7) and q5["split"]
    ga = next(g for g in pg["graders"] if g["grader_id"] == ids["t19_a"])
    assert (ga["done"], ga["total"]) == (2, 3)
    assert call(base, "GET", f"/api/exams/{eid}/progress", None, TA)[1]["scope"] == "mine"
    assert call(base, "GET", f"/api/exams/{eid}/progress", None, A)[1]["scope"] == "all"       # 校长只读看整场
    assert call(base, "POST", f"/api/exams/{eid}/assignments", {"qno": "5", "grader_ids": [ids["t19_a"]]}, TA)[0] == 403
    # 每份试卷只分配一次：出卷人、校长都不能再分配、收回、取消；只有学科组长可以
    for tk in (O, A):
        st_, d_ = call(base, "POST", f"/api/exams/{eid}/assignments", {"qno": "5", "grader_ids": [ids["t19_a"]]}, tk)
        assert st_ == 403 and "学科组长" in d_["detail"]
        assert call(base, "POST", f"/api/exams/{eid}/assignments", {"qno": "5", "grader_ids": [ids["t19_a"]], "reassign": True}, tk)[0] == 403
        assert call(base, "POST", f"/api/exams/{eid}/assignments/reclaim", {"qno": "5", "from_id": ids["t19_a"], "to_ids": [ids["t19_b"]]}, tk)[0] == 403
        assert call(base, "DELETE", f"/api/exams/{eid}/assignments?qno=5", None, tk)[0] == 403
    pl = call(base, "GET", f"/api/exams/{eid}/progress", None, TL)[1]
    assert pl["can_reassign"] and not call(base, "GET", f"/api/exams/{eid}/progress", None, O)[1]["can_reassign"]
    assert next(q for q in pl["questions"] if q["qno"] == "5")["unassigned"] == 0
    # 学科组长收回甲没完成的 1 份，给乙；甲已打的 2 份保留
    r = call(base, "POST", f"/api/exams/{eid}/assignments/reclaim", {"qno": "5", "from_id": ids["t19_a"], "to_ids": [ids["t19_b"]]}, TL)[1]
    assert r == {"moved": 1, "kept": 2, "to": {str(ids["t19_b"]): 1}} or (r["moved"], r["kept"]) == (1, 2)
    assert len(call(base, "GET", f"/api/exams/{eid}/by-question?qno=5", None, TA)[1]["items"]) == 2
    assert len(call(base, "GET", f"/api/exams/{eid}/by-question?qno=5", None, TB)[1]["items"]) == 4
    assert call(base, "PATCH", f"/api/exams/{eid}/items/{mine[0]}", {"score": 8}, TA)[0] == 200      # 已打的分数仍归甲
    pg = call(base, "GET", f"/api/exams/{eid}/progress", None, O)[1]
    assert sum(g["total"] for g in pg["graders"]) == 9 and sum(g["done"] for g in pg["graders"]) == 2

    # 问题卷：乙标记，出卷老师收到消息；未处理时不能发布
    pi = sorted(seen["b"])[0]
    assert call(base, "POST", f"/api/exams/{eid}/problems", {"item_id": pi, "reason": "other"}, TB)[0] == 400       # “其他”要写说明
    assert call(base, "POST", f"/api/exams/{eid}/problems", {"item_id": pi, "reason": "blurry", "note": "字迹看不清"}, TB)[0] == 200
    assert call(base, "POST", f"/api/exams/{eid}/problems", {"item_id": pi, "reason": "blurry"}, TB)[0] == 400       # 不重复标记
    notes = call(base, "GET", "/api/notifications", None, O)[1]
    notes = notes["rows"]
    assert any("问题卷" in n["title"] for n in notes)
    sub_id = next(x for x in call(base, "GET", f"/api/exams/{eid}/by-question?qno=5", None, O)[1]["items"] if x["id"] == pi)["submission_id"]
    assert call(base, "PATCH", f"/api/exams/{eid}/items/{pi}", {"score": 6}, TB)[0] == 200
    st, d = call(base, "PATCH", f"/api/submissions/{sub_id}", {"published": True}, O)
    assert st == 400 and "问题卷" in d["detail"]
    pr = call(base, "GET", f"/api/exams/{eid}/problems", None, O)[1]
    assert pr["can_handle"] and pr["problems"][0]["status"] == "open"
    assert call(base, "GET", f"/api/exams/{eid}/problems", None, TB)[1]["can_handle"] is False
    pid = pr["problems"][0]["id"]
    assert call(base, "POST", f"/api/problems/{pid}/resolve", {"action": "closed"}, TB)[0] == 403
    assert call(base, "POST", f"/api/problems/{pid}/resolve", {"action": "closed"}, O)[0] == 400                   # 关闭要写原因
    assert call(base, "POST", f"/api/problems/{pid}/resolve", {"action": "graded", "note": "已按原卷打分"}, O)[0] == 200
    assert call(base, "PATCH", f"/api/submissions/{sub_id}", {"published": True}, O)[0] == 200
    logs = _run(data, """
        from app import db
        print(sorted({r["action"] for r in db.q("SELECT action FROM audit_logs WHERE action LIKE 'problem_%' OR action LIKE 'grading_%'")}))
    """)
    assert "problem_mark" in logs and "problem_resolve" in logs and "grading_assign" in logs and "grading_reclaim" in logs


def test_redistribute_before_any_grading():
    """每份答卷只分配一次；补传的可以追加分配；学科组长重新分配时旧分配要全部清掉，不能撞唯一约束（2026-12-08）。"""
    import os
    import subprocess
    import sys
    import tempfile
    import textwrap
    from tests.test_roles import ROOT
    script = textwrap.dedent("""
        from app import db, gradework, auth
        db.conn()
        sch = db.insert("schools", name="x", teacher_code="RD0001", created_at=0)
        t1 = auth.create_user("teacher", "rd1", "Abc12345", "a", school_id=sch)
        t2 = auth.create_user("teacher", "rd2", "Abc12345", "b", school_id=sch)
        e = db.insert("exams", school_id=sch, owner_id=t1, title="e", kind="B", created_at=0)
        db.insert("questions", exam_id=e, qno="5", qtype="solve", score=10, sort=1)
        for n in range(4):
            s = db.insert("submissions", exam_id=e, status="done", created_at=0)
            db.insert("items", submission_id=s, qno="5", score=None, max_score=10, subjective=1, needs_review=1)
        ex = db.one("SELECT * FROM exams WHERE id=?", e)
        assert gradework.distribute(ex, "5", [t1, t2], t1) == {t1: 2, t2: 2}
        try:
            gradework.distribute(ex, "5", [t2], t1); raise SystemExit("已分配的答卷应锁定")
        except PermissionError:
            pass
        # 补传的答卷可以继续分配；已分配的不动
        s = db.insert("submissions", exam_id=e, status="done", created_at=0)
        db.insert("items", submission_id=s, qno="5", score=None, max_score=10, subjective=1, needs_review=1)
        assert gradework.distribute(ex, "5", [t2], t1) == {t2: 1}
        # 学科组长重新分配：全部重新平均，不撞唯一约束
        assert gradework.distribute(ex, "5", [t2], t1, reassign=True) == {t2: 5}
        assert db.one("SELECT COUNT(*) AS n FROM grading_assignments WHERE exam_id=?", e)["n"] == 5
        print("OK")
    """)
    r = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env={**os.environ, "DATA_DIR": tempfile.mkdtemp()}, capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout, r.stderr[-2000:]
