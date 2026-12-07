"""v1.1 T22：家长已读回执、班主任“成绩查看情况”与每日一次提醒、查看人水印、成绩导出标注与日志。"""
from tests.test_roles import call
from tests.test_v11_org import _school
from tests.test_v11_scoring import _run, env  # noqa: F401
import urllib.request


def _get_raw(base, path, tok):
    req = urllib.request.Request(base + path, headers={"Authorization": "Bearer " + tok})
    with urllib.request.urlopen(req) as r:
        return r.read()


def test_score_views_and_marks(env):  # noqa: F811
    base, data = env
    S = call(base, "POST", "/api/auth/login", {"login": "root", "password": "root123"})[1]["token"]
    A = _school(base, S, "T22-回执", ["junior"], "63")
    cid = call(base, "POST", "/api/school/classes", {"name": "初三1班", "grade_no": 9}, A)[1]["id"]
    call(base, "POST", "/api/school/teachers", {"login": "t22_h", "password": "Abc12345", "name": "班主任", "classes": [{"class_id": cid, "subject": "语文", "is_head": True}]}, A)
    call(base, "POST", "/api/school/teachers", {"login": "t22_s", "password": "Abc12345", "name": "数学老师", "classes": [{"class_id": cid, "subject": "数学"}]}, A)
    H = call(base, "POST", "/api/auth/login", {"login": "t22_h", "password": "Abc12345"})[1]["token"]
    T = call(base, "POST", "/api/auth/login", {"login": "t22_s", "password": "Abc12345"})[1]["token"]
    eid = call(base, "POST", "/api/exams", {"title": "期末数学", "subject": "数学", "kind": "B", "class_ids": [cid]}, T)[1]["id"]
    out = _run(data, f"""
        from app import db, auth
        school = db.one("SELECT school_id FROM classes WHERE id={cid}")["school_id"]
        subs = []
        for n in range(2):
            uid = auth.create_user("student", f"t22_st{{n}}", "Abc12345", f"学生{{n}}", school_id=school)
            st = db.insert("students", school_id=school, class_id={cid}, student_no=f"V{{n}}", name=f"学生{{n}}", bind_code=f"VB{{n}}", user_id=uid)
            pid = auth.create_user("parent", f"t22_pa{{n}}", "Abc12345", f"家长{{n}}")
            db.insert("parent_links", parent_id=pid, student_id=st, relation="母亲", created_at=0)
            subs.append(db.insert("submissions", exam_id={eid}, student_id=st, status="done", published=1, total=80, max_total=100,
                                  pages=[], created_at=db.now()))
        print(subs)
    """)
    s0, s1 = eval(out.strip().splitlines()[-1])
    assert call(base, "GET", f"/api/classes/{cid}/score-views", None, T)[0] == 403        # 科任老师不能看
    d = call(base, "GET", f"/api/classes/{cid}/score-views", None, H)[1]
    assert d["exam_id"] == eid and d["summary"] == {"published": 2, "student_read": 0, "parent_read": 0, "parent_ack": 0}
    P0 = call(base, "POST", "/api/auth/login", {"login": "t22_pa0", "password": "Abc12345"})[1]["token"]
    assert call(base, "GET", f"/api/submissions/{s0}", None, P0)[0] == 200
    d = call(base, "GET", f"/api/classes/{cid}/score-views", None, H)[1]
    assert d["summary"]["parent_read"] == 1 and d["summary"]["student_read"] == 0
    r = call(base, "POST", f"/api/classes/{cid}/score-views/remind", {"exam_id": eid}, H)
    assert r[0] == 200 and r[1]["sent"] == 3          # 两名学生 + 一位未读的家长
    assert call(base, "POST", f"/api/classes/{cid}/score-views/remind", {"exam_id": eid}, H)[0] == 400   # 每天一次
    P1 = call(base, "POST", "/api/auth/login", {"login": "t22_pa1", "password": "Abc12345"})[1]["token"]
    assert any("请查看" in n["title"] for n in call(base, "GET", "/api/notifications", None, P1)[1]["rows"])
    # 成绩导出：表头表尾标注，写操作日志
    csv = _get_raw(base, f"/api/exams/{eid}/scores.csv", T).decode("utf-8-sig")
    lines = [x for x in csv.splitlines() if x]
    assert lines[0].startswith("内部资料，禁止公开") and lines[-1].startswith("内部资料，禁止公开") and lines[1].startswith("学号")
    logs = _run(data, """
        from app import db
        print([r["action"] for r in db.q("SELECT action FROM audit_logs WHERE action IN ('score_export','score_remind')")])
    """)
    assert "score_export" in logs and "score_remind" in logs


def test_pdf_watermark():
    from PIL import Image
    from app import render
    im = Image.new("RGB", (800, 1100), "white")
    out = render.watermark(im, "家长 2026-12-07")
    assert out.size == im.size and min(out.convert("L").getdata()) < 250       # 有半透明水印像素
    assert render.watermark(im, "") is im
