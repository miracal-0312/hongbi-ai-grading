"""阅卷任务入口与阅卷安排权限：老师看到自己要打分的题；校长、学部负责人、年级主任可以给本范围的考试分配阅卷，范围外不行。"""
from tests.test_roles import call
from tests.test_v11_org import _school
from tests.test_v11_scoring import _run, env  # noqa: F401


def test_tasks_and_manager_assign(env):  # noqa: F811
    base, data = env
    S = call(base, "POST", "/api/auth/login", {"login": "root", "password": "root123"})[1]["token"]
    P = _school(base, S, "阅卷安排校", ["junior", "senior"], "63")
    cj = call(base, "POST", "/api/school/classes", {"name": "初二5班", "grade_no": 8}, P)[1]["id"]
    cs = call(base, "POST", "/api/school/classes", {"name": "高二5班", "grade_no": 11}, P)[1]["id"]
    tok, ids = {}, {}
    for lg, cls in (("gt_o", cj), ("gt_b", None), ("gt_jh", None), ("gt_sh", None), ("gt_gh", None)):
        s, d = call(base, "POST", "/api/school/teachers", {"login": lg, "password": "Abc12345", "name": lg,
                                                          "classes": [{"class_id": cls, "subject": "数学"}] if cls else []}, P)
        ids[lg] = d["id"]
        tok[lg] = None
    call(base, "PUT", f"/api/school/staff/{ids['gt_jh']}/roles", {"roles": [{"role_type": "division_head", "division": "初中"}]}, P)
    call(base, "PUT", f"/api/school/staff/{ids['gt_sh']}/roles", {"roles": [{"role_type": "division_head", "division": "高中"}]}, P)
    call(base, "PUT", f"/api/school/staff/{ids['gt_gh']}/roles", {"roles": [{"role_type": "grade_head", "grade": "初二"}]}, P)
    for lg in tok:
        tok[lg] = call(base, "POST", "/api/auth/login", {"login": lg, "password": "Abc12345"})[1]["token"]
    eid = call(base, "POST", "/api/exams", {"title": "初二期中", "subject": "数学", "kind": "B", "class_ids": [cj]}, tok["gt_o"])[1]["id"]
    _run(data, f"""
        from app import db, pipeline
        eid = {eid}
        db.insert("questions", exam_id=eid, qno="1", qtype="choice", score=4, answer="A", sort=1)
        db.insert("questions", exam_id=eid, qno="7", qtype="solve", score=10, sort=2)
        school = db.one("SELECT school_id FROM classes WHERE id={cj}")["school_id"]
        for n in range(4):
            st = db.insert("students", school_id=school, class_id={cj}, student_no=f"T{{n}}", name=f"生{{n}}", bind_code=f"TB{{n}}")
            s = db.insert("submissions", exam_id=eid, student_id=st, status="done", max_total=14, created_at=db.now())
            db.insert("items", submission_id=s, qno="1", score=4, max_score=4, correct=1, score_source="omr")
            db.insert("items", submission_id=s, qno="7", score=None, max_score=10, subjective=1, needs_review=1)
            pipeline.recompute_total(s)
    """)
    # 出卷人：阅卷任务里看到第 7 题 4 份待打分；考试详情 can_assign
    t = call(base, "GET", "/api/grading/tasks", None, tok["gt_o"])[1]
    x = next(m for m in t["mine"] if m["id"] == eid)
    assert x["ungraded"] == 4 and x["questions"] == [{"qno": "7", "ungraded": 4, "review": 0}] and x["can_assign"]
    assert call(base, "GET", f"/api/exams/{eid}", None, tok["gt_o"])[1]["can_assign"]
    # 普通老师、高中部负责人不能安排；校长、初中部负责人、初二年级主任可以
    for lg in ("gt_b", "gt_sh"):
        assert call(base, "POST", f"/api/exams/{eid}/assignments", {"qno": "7", "grader_ids": [ids["gt_b"]]}, tok[lg])[0] == 403
        assert call(base, "PUT", f"/api/exams/{eid}/graders", {"graders": [{"user_id": ids["gt_b"], "scope_type": "all"}]}, tok[lg])[0] == 403
    assert not any(m["id"] == eid for m in call(base, "GET", "/api/grading/tasks", None, tok["gt_sh"])[1]["manage"])
    for lg in ("gt_jh", "gt_gh"):
        tt = call(base, "GET", "/api/grading/tasks", None, tok[lg])[1]
        assert any(m["id"] == eid for m in tt["manage"]), (lg, tt)
    s, r = call(base, "POST", f"/api/exams/{eid}/assignments", {"qno": "7", "grader_ids": [ids["gt_o"], ids["gt_b"]]}, tok["gt_gh"])
    assert s == 200 and sorted(r["assigned"].values()) == [2, 2]
    assert call(base, "GET", f"/api/exams/{eid}/progress", None, P)[1]["can_assign"]
    # 被分配的老师在“阅卷任务”里看到自己的 2 份，并收到通知
    t = call(base, "GET", "/api/grading/tasks", None, tok["gt_b"])[1]
    x = next(m for m in t["mine"] if m["id"] == eid)
    assert x["role"] == "协批" and x["ungraded"] == 2
    assert any("阅卷任务" in n["title"] for n in call(base, "GET", "/api/notifications", None, tok["gt_b"])[1]["rows"])
    assert next(m for m in call(base, "GET", "/api/grading/tasks", None, tok["gt_o"])[1]["mine"] if m["id"] == eid)["ungraded"] == 4  # 出卷人仍看全部
    # 校长按题 × 班级安排协同阅卷
    assert call(base, "PUT", f"/api/exams/{eid}/graders", {"graders": [{"user_id": ids["gt_b"], "scope_type": "questions", "scope_values": ["7"]}]}, P)[0] == 200
