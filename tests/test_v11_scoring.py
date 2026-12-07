"""v1.1 T9：AI 不给主观题打分——参考分只存参考列，正式分只能由老师打；未打分不能发布；升级迁移；偏差报告。"""
import os
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import urllib.request

import pytest

from tests.test_roles import ROOT, call
from tests.test_v11_org import _school


def _run(data: str, script: str) -> str:
    r = subprocess.run([sys.executable, "-c", textwrap.dedent(script)], cwd=ROOT, env={**os.environ, "DATA_DIR": data},
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr[-2500:]
    return r.stdout


def test_migration_of_legacy_ai_scores():
    """升级前的数据：已发布的 AI 分数保留（ai_legacy），老师复核过的算老师打分，其余待确认（ai_pending）；可重复执行。"""
    data = tempfile.mkdtemp(prefix="hb_scm_")
    out = _run(data, """
        import sqlite3
        from app import db, scoring, pipeline
        c = db.conn()
        sid = db.insert("schools", name="迁移校", teacher_code="SCM001", created_at=0)
        e = db.insert("exams", school_id=sid, owner_id=1, title="旧考试", kind="B", created_at=0)
        for qno, qt in (("1", "choice"), ("2", "solve")):
            db.insert("questions", exam_id=e, qno=qno, qtype=qt, score=10, sort=int(qno))
        subs = {k: db.insert("submissions", exam_id=e, status="done", published=p, total=0, max_total=20, created_at=0)
                for k, p in (("pub", 1), ("rev", 0), ("raw", 0))}
        for k, s in subs.items():
            db.insert("items", submission_id=s, qno="1", score=10, max_score=10, correct=1)
            db.insert("items", submission_id=s, qno="2", score=6, max_score=10, reviewed=int(k == "rev"), feedback="AI 评语")
        # 模拟升级：清掉新列的值后重新迁移两次
        db.run("UPDATE items SET score_source='', subjective=0, ai_ref_score=NULL")
        scoring.migrate(c); scoring.migrate(c)
        src = {k: db.one("SELECT * FROM items WHERE submission_id=? AND qno='2'", s) for k, s in subs.items()}
        assert src["pub"]["score_source"] == "ai_legacy" and src["pub"]["score"] == 6
        assert src["rev"]["score_source"] == "teacher"
        assert src["raw"]["score_source"] == "ai_pending" and src["raw"]["ai_ref_score"] == 6 and src["raw"]["ai_ref_comment"] == "AI 评语"
        assert db.one("SELECT score_source FROM items WHERE submission_id=? AND qno='1'", subs["raw"])["score_source"] == "ai"
        assert db.one("SELECT grading_mode FROM exams WHERE id=?", e)["grading_mode"] in ("ai_assist", "teacher_only")
        # 待确认的不能发布，已发布的、老师复核过的不受影响
        assert scoring.pending_count(subs["raw"]) == 1 and scoring.pending_count(subs["pub"]) == 0 and scoring.pending_count(subs["rev"]) == 0
        try:
            scoring.check_publishable(subs["raw"]); raise SystemExit("应拒绝发布")
        except ValueError as x:
            assert "老师打分" in str(x)
        assert scoring.legacy_report(sid) == {"ai_legacy": 1, "ai_pending": 1}
        # 校长清空待确认：分数变空，参考分保留，统计总分只计客观题
        assert scoring.clear_legacy_pending(sid) == 1
        it = db.one("SELECT * FROM items WHERE submission_id=? AND qno='2'", subs["raw"])
        assert it["score"] is None and it["ai_ref_score"] == 6 and it["score_source"] == "cleared"
        assert db.one("SELECT total, needs_review FROM submissions WHERE id=?", subs["raw"]) == {"total": 10, "needs_review": 1}
        scoring.migrate(c)
        assert db.one("SELECT score_source FROM items WHERE id=?", it["id"])["score_source"] == "cleared"
        assert scoring.legacy_report(sid) == {"ai_legacy": 1, "ai_pending": 0}
        print("OK")
    """)
    assert "OK" in out


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


@pytest.fixture(scope="module")
def env():
    port, data = _free_port(), tempfile.mkdtemp(prefix="hb_sc_")
    e = {**os.environ, "DATA_DIR": data, "SUPER_ADMIN_LOGIN": "root", "SUPER_ADMIN_PASSWORD": "root123", "MODELS_FILE": os.path.join(data, "none.json")}
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "warning"],
                         cwd=ROOT, env=e, stdout=subprocess.DEVNULL, stderr=open(os.path.join(data, "server.log"), "w"))
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(base + "/healthz")
            break
        except Exception:
            time.sleep(0.1)
    yield base, data
    p.terminate()


def test_teacher_scores_and_publish_gate(env):
    base, data = env
    S = call(base, "POST", "/api/auth/login", {"login": "root", "password": "root123"})[1]["token"]
    A = _school(base, S, "T9-阅卷", ["junior"], "63")
    cid = call(base, "POST", "/api/school/classes", {"name": "初一1班", "grade_no": 7}, A)[1]["id"]
    call(base, "POST", "/api/school/teachers", {"login": "t9_t", "password": "Abc12345", "name": "数学老师", "classes": [{"class_id": cid, "subject": "数学"}]}, A)
    T = call(base, "POST", "/api/auth/login", {"login": "t9_t", "password": "Abc12345"})[1]["token"]
    s, ex = call(base, "POST", "/api/exams", {"title": "周测", "subject": "数学", "kind": "B", "class_ids": [cid]}, T)
    assert s == 200
    eid = ex["id"]
    assert call(base, "GET", f"/api/exams/{eid}", None, T)[1]["grading_mode"] == "teacher_only"     # 新考试默认不调用 AI
    assert call(base, "PATCH", f"/api/exams/{eid}", {"grading_mode": "ai_only"}, T)[0] == 400       # 没有“AI 打分”这个选项
    assert call(base, "PATCH", f"/api/exams/{eid}", {"grading_mode": "ai_assist"}, T)[0] == 200
    # 模拟流水线（双评）的结果：客观题已判分；主观题只有 AI 参考分
    ids = _run(data, f"""
        from app import db, pipeline
        eid = {eid}
        db.insert("questions", exam_id=eid, qno="1", qtype="choice", score=4, answer="A", sort=1)
        db.insert("questions", exam_id=eid, qno="2", qtype="solve", score=10, sort=2,
                  rubric=[{{"point": "列式", "score": 4}}, {{"point": "计算", "score": 6}}])
        cls = db.one("SELECT class_ids FROM exams WHERE id=?", eid)["class_ids"][0]
        school = db.one("SELECT school_id FROM classes WHERE id=?", cls)["school_id"]
        out = []
        for n in range(2):
            st = db.insert("students", school_id=school, class_id=cls, student_no=f"S{{n}}", name=f"学生{{n}}", bind_code=f"BC{{n}}")
            s = db.insert("submissions", exam_id=eid, student_id=st, status="done", max_total=14, created_at=db.now())
            db.insert("items", submission_id=s, qno="1", score=4, max_score=4, correct=1, score_source="omr", subjective=0)
            i2 = db.insert("items", submission_id=s, qno="2", score=None, max_score=10, subjective=1, needs_review=1,
                           ai_ref_score=7, ai_ref_steps=[3, 4], ai_ref_comment="计算有误", pending_marks=[], marks=[])
            pipeline.recompute_total(s)
            out.append((s, i2))
        print(out)
    """)
    (s1, i1), (s2, i2) = eval(ids.strip().splitlines()[-1])
    sub = call(base, "GET", f"/api/submissions/{s1}", None, T)[1]
    assert sub["submission"]["total"] == 4                       # AI 参考分不计入总分
    it = next(x for x in sub["items"] if x["id"] == i1)
    assert it["score"] is None and it["ungraded"] and it["ai_ref_score"] == 7
    lst = call(base, "GET", f"/api/exams/{eid}/submissions", None, T)[1]
    rows = lst if isinstance(lst, list) else lst.get("submissions", lst.get("items", []))
    assert {r["id"]: r["ungraded"] for r in rows} == {s1: 1, s2: 1}
    # 不能发布：单份发布、“确认并发布”、批量发布
    st, d = call(base, "PATCH", f"/api/submissions/{s1}", {"review_all": True, "published": True}, T)
    assert st == 400 and "老师打分" in d["detail"]
    r = call(base, "POST", f"/api/exams/{eid}/publish", {}, T)[1]
    assert r["published"] == 0 and r["skipped_ungraded"] == 2
    # 单纯“确认”不能代替打分
    st, d = call(base, "PATCH", f"/api/submissions/{s1}", {"items": [{"id": i1, "confirm": True}]}, T)
    assert st == 400
    assert call(base, "GET", f"/api/submissions/{s1}", None, T)[1]["submission"]["total"] == 4
    # 老师打分（复核页，分步）→ 记为老师打分，可以发布
    assert call(base, "PATCH", f"/api/submissions/{s1}", {"items": [{"id": i1, "step_scores": [4, 2]}]}, T)[0] == 200
    sub = call(base, "GET", f"/api/submissions/{s1}", None, T)[1]
    it = next(x for x in sub["items"] if x["id"] == i1)
    assert it["score"] == 6 and it["score_source"] == "teacher" and not it["ungraded"] and sub["submission"]["total"] == 10
    assert call(base, "PATCH", f"/api/submissions/{s1}", {"published": True}, T)[0] == 200
    # 按题复核页打分同样记为老师打分
    assert call(base, "PATCH", f"/api/exams/{eid}/items/{i2}", {"score": 7}, T)[0] == 200
    bq = call(base, "GET", f"/api/exams/{eid}/by-question?qno=2&only_ungraded=1", None, T)[1]
    assert bq["items"] == []
    assert call(base, "POST", f"/api/exams/{eid}/publish", {}, T)[1]["skipped_ungraded"] == 0
    # 偏差报告：AI 7 vs 老师 6、7
    dv = call(base, "GET", f"/api/exams/{eid}/ai-deviation", None, T)[1]
    assert dv["overall"]["n"] == 2 and dv["overall"]["agree_rate"] == 0.5 and dv["overall"]["bias"] == 0.5
    rep = call(base, "GET", "/api/school/scoring", None, A)[1]
    assert rep["deviation"]["overall"]["n"] == 2 and rep["deviation"]["by_subject_type"][0]["qtype"] == "solve"
    assert call(base, "GET", "/api/school/scoring", None, T)[0] == 403
    # 学生 / 家长看不到 AI 参考分
    _run(data, f"""
        from app import db, auth
        st = db.one("SELECT student_id FROM submissions WHERE id={s1}")["student_id"]
        uid = auth.create_user("student", "t9_stu", "Abc12345", "学生0", school_id=db.one("SELECT school_id FROM students WHERE id=?", st)["school_id"])
        db.run("UPDATE students SET user_id=? WHERE id=?", uid, st)
    """)
    ST = call(base, "POST", "/api/auth/login", {"login": "t9_stu", "password": "Abc12345"})[1]["token"]
    st, d = call(base, "GET", f"/api/submissions/{s1}", None, ST)
    assert st == 200
    assert all("ai_ref_score" not in x and "score_source" not in x for x in d["items"])
