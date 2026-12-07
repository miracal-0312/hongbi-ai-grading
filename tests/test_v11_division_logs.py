"""v1.1 T14：操作日志、模型用量按学部归属；学部负责人只看本学部，无法归属的只有校长可见。"""
from tests.test_roles import call
from tests.test_v11_org import _school
from tests.test_v11_scoring import _run, env  # noqa: F401


def test_division_scoped_logs_and_usage(env):  # noqa: F811
    base, data = env
    S = call(base, "POST", "/api/auth/login", {"login": "root", "password": "root123"})[1]["token"]
    P = _school(base, S, "T14-两学部", ["junior", "senior"], "63")
    j = call(base, "POST", "/api/school/classes", {"name": "初一1班", "grade_no": 7}, P)[1]["id"]
    s = call(base, "POST", "/api/school/classes", {"name": "高一1班", "grade_no": 10}, P)[1]["id"]
    call(base, "POST", "/api/school/students", {"class_id": j, "student_no": "J001", "name": "初中生"}, P)
    call(base, "POST", "/api/school/students", {"class_id": s, "student_no": "S001", "name": "高中生"}, P)
    heads = {}
    for lg, dv in (("t14_jh", "初中"), ("t14_sh", "高中")):
        uid = call(base, "POST", "/api/school/teachers", {"login": lg, "password": "Abc12345", "name": lg, "classes": []}, P)[1]["id"]
        assert call(base, "PUT", f"/api/school/staff/{uid}/roles", {"roles": [{"role_type": "division_head", "division": dv}]}, P)[0] == 200
        heads[dv] = call(base, "POST", "/api/auth/login", {"login": lg, "password": "Abc12345"})[1]["token"]
    # 学部负责人在本学部新增学生，也写入学部
    assert call(base, "POST", "/api/school/students", {"class_id": j, "student_no": "J002", "name": "初中生二"}, heads["初中"])[0] == 200

    def targets(tok):
        st, d = call(base, "GET", "/api/school/audit?action=student_create", None, tok)
        assert st == 200, d
        return {r["target"] for r in d["rows"]}, d
    jt, d = targets(heads["初中"])
    assert d["division_only"] and jt == {"初中生（J001）", "初中生二（J002）"}
    st_, _ = targets(heads["高中"])
    assert st_ == {"高中生（S001）"}
    allp, d = targets(P)
    assert len(allp) == 3 and not d["division_only"]
    # 无法归属学部的记录（如重置教师邀请码）只有校长可见
    call(base, "POST", "/api/school/teacher-code/reset", {}, P)
    assert not any(r["action"] == "teacher_code_reset" for r in call(base, "GET", "/api/school/audit", None, heads["初中"])[1]["rows"])
    # 模型用量
    _run(data, f"""
        from app import db
        sch = db.one("SELECT school_id FROM classes WHERE id={j}")["school_id"]
        dj = db.one("SELECT division_id FROM classes WHERE id={j}")["division_id"]
        ds = db.one("SELECT division_id FROM classes WHERE id={s}")["division_id"]
        for div, n in ((dj, 2), (ds, 3), (None, 1)):
            for _ in range(n):
                db.insert("llm_calls", ts=db.now(), school_id=sch, task="grade", model_name="m", model="m", ok=1, latency_ms=1,
                          input_tokens=1, output_tokens=1, cost=0, error="", region="domestic", division_id=div)
    """)
    calls = lambda tok: sum(r["calls"] for r in call(base, "GET", "/api/models/usage", None, tok)[1]["by_task"])
    assert calls(heads["初中"]) == 2 and calls(heads["高中"]) == 3 and calls(P) == 6
