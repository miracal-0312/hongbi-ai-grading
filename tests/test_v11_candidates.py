"""v1.1 T6：考号名单——导入校验、识别时先按考号找学生；同一学生两次统考考号不同，成绩都归到同一个档案。"""
import os
import subprocess
import sys
import tempfile
import textwrap

from tests.test_roles import ROOT, call, srv  # noqa: F401
from tests.test_v11_org import _school


def _login(srv, login, pw="Abc12345"):
    s, d = call(srv, "POST", "/api/auth/login", {"login": login, "password": pw})
    assert s == 200, d
    return d["token"]


def test_candidate_import_api(srv):  # noqa: F811
    S = _login(srv, "root", "root123")
    A = _school(srv, S, "T6-考号", ["senior"], "63")
    c1 = call(srv, "POST", "/api/school/classes", {"name": "高三1班", "grade_no": 12}, A)[1]["id"]
    c2 = call(srv, "POST", "/api/school/classes", {"name": "高三2班", "grade_no": 12}, A)[1]["id"]
    call(srv, "POST", f"/api/school/classes/{c1}/students/import", {"text": "K001,甲\nK002,乙"}, A)
    call(srv, "POST", f"/api/school/classes/{c2}/students/import", {"text": "K003,丙"}, A)
    call(srv, "POST", "/api/school/teachers", {"login": "t6_own", "password": "Abc12345", "name": "出卷", "classes": [{"class_id": c1, "subject": "数学"}]}, A)
    call(srv, "POST", "/api/school/teachers", {"login": "t6_oth", "password": "Abc12345", "name": "其他", "classes": [{"class_id": c1, "subject": "物理"}]}, A)
    T, O = _login(srv, "t6_own"), _login(srv, "t6_oth")
    eid = call(srv, "POST", "/api/exams", {"title": "数学", "subject": "数学", "kind": "B", "class_ids": [c1]}, T)[1]["id"]

    # 校验：考号重复、学号不存在、学生不在本场考试的班级 → 整份不导入
    s, r = call(srv, "POST", f"/api/exams/{eid}/candidates", {"text": "考号,学号\n9001,K001\n9001,K002\n9003,NOPE\n9004,K003"}, T)
    assert s == 200 and r["imported"] == 0 and r["error_count"] == 3
    reasons = " ".join(x["reason"] for x in r["errors"])
    assert "重复" in reasons and "不存在" in reasons and "不在这场考试的班级里" in reasons
    assert call(srv, "GET", f"/api/exams/{eid}/candidates", None, T)[1]["rows"] == []
    s, r = call(srv, "POST", f"/api/exams/{eid}/candidates", {"text": "9001,K001,第1考场,01\n9002,K002,第1考场,02"}, T)
    assert s == 200 and r["imported"] == 2
    d = call(srv, "GET", f"/api/exams/{eid}/candidates", None, T)[1]
    assert d["source"] == "exam" and [(x["exam_no"], x["student_no"], x["room"]) for x in d["rows"]] == [("9001", "K001", "第1考场"), ("9002", "K002", "第1考场")]
    # 只读查看者能看，不能改；整份替换
    assert call(srv, "GET", f"/api/exams/{eid}/candidates", None, O)[1]["can_edit"] is False
    assert call(srv, "POST", f"/api/exams/{eid}/candidates", {"text": "1,K001"}, O)[0] == 403
    assert call(srv, "POST", f"/api/exams/{eid}/candidates", {"text": "7001,K001"}, T)[1]["imported"] == 1
    assert len(call(srv, "GET", f"/api/exams/{eid}/candidates", None, T)[1]["rows"]) == 1

    # 统考批次：管理员导入，各科共用；本场考试没有单独名单时显示批次的名单
    gid = call(srv, "POST", "/api/exam-groups", {"title": "期中", "kind": "midterm", "division": "高中", "grade": "高三"}, A)[1]["id"]
    assert call(srv, "POST", f"/api/exam-groups/{gid}/candidates", {"text": "3001,K001\n3002,K002\n3003,K003"}, A)[1]["imported"] == 3
    assert call(srv, "POST", f"/api/exam-groups/{gid}/candidates", {"text": "1,K001"}, T)[0] == 403
    assert call(srv, "DELETE", f"/api/exams/{eid}/candidates", None, T)[0] == 200
    assert call(srv, "PATCH", f"/api/exams/{eid}", {"group_id": gid}, T)[0] == 200
    d = call(srv, "GET", f"/api/exams/{eid}/candidates", None, O)[1]
    assert d["source"] == "group" and {x["exam_no"] for x in d["rows"]} == {"3001", "3002"}   # 只看得到本年级可见班级（这里两班都可见）或本场考试班级
    assert {x["exam_no"] for x in call(srv, "GET", f"/api/exam-groups/{gid}/candidates", None, A)[1]["rows"]} == {"3001", "3002", "3003"}


def test_same_student_different_exam_numbers():
    data = tempfile.mkdtemp(prefix="hb_cand_")
    script = textwrap.dedent("""
        from app import db, org, candidates, pipeline, stats
        db.conn()
        sid = db.insert("schools", name="考号校", teacher_code="CND001", created_at=0)
        org.configure(sid, ["senior"], "63")
        c = db.insert("classes", school_id=sid, name="高三1班", invite_code="C1", created_at=0, **org.class_fields(sid, grade_no=12))
        a = db.insert("students", school_id=sid, class_id=c, student_no="2024001", name="甲", bind_code="B1")
        b = db.insert("students", school_id=sid, class_id=c, student_no="2024002", name="乙", bind_code="B2")
        g1 = db.insert("exam_groups", school_id=sid, title="期中", kind="midterm", created_at=0)
        g2 = db.insert("exam_groups", school_id=sid, title="期末", kind="final", created_at=0)
        e1 = db.insert("exams", school_id=sid, owner_id=1, class_ids=[c], title="期中数学", subject="数学", kind="A", group_id=g1, created_at=0)
        e2 = db.insert("exams", school_id=sid, owner_id=1, class_ids=[c], title="期末数学", subject="数学", kind="A", group_id=g2, created_at=0)
        e3 = db.insert("exams", school_id=sid, owner_id=1, class_ids=[c], title="周测", subject="数学", kind="A", created_at=0)
        # 期中甲是 1101、乙是 1102；期末两人的考号对调，且甲的期末考号恰好是乙的学号后四位之外的另一个号
        assert candidates.import_text(sid, "group_id", g1, "1101,2024001\\n1102,2024002", None)["imported"] == 2
        assert candidates.import_text(sid, "group_id", g2, "1102,2024001\\n1101,2024002", None)["imported"] == 2
        ex = lambda i: db.one("SELECT * FROM exams WHERE id=?", i)
        assert pipeline._identify(ex(e1), "", "1101", "x.jpg") == (a, "omr_exam_no")
        assert pipeline._identify(ex(e2), "", "1101", "x.jpg") == (b, "omr_exam_no")
        assert pipeline._identify(ex(e2), "1102", "", "x.jpg") == (a, "qr_exam_no")
        # 没有考号名单的考试仍按学号识别；考号名单里没有的号码也退回按学号识别
        assert pipeline._identify(ex(e3), "", "2024002", "x.jpg") == (b, "omr")
        assert pipeline._identify(ex(e1), "", "2024002", "x.jpg") == (b, "omr")
        assert pipeline._identify(ex(e1), "", "1?01", "x.jpg") == (None, "")
        # 两次统考的成绩都归到甲的档案
        for e, total in ((e1, 80), (e2, 90)):
            stid, _ = pipeline._identify(ex(e), "", "1101" if e == e1 else "1102", "x.jpg")
            db.insert("submissions", exam_id=e, student_id=stid, class_id_snapshot=c, status="done", total=total, max_total=100, created_at=db.now())
        prof = stats.student_profile(a)
        assert sorted(x["total"] for x in prof["exams"]) == [80, 90], prof["exams"]
        print("OK")
    """)
    r = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env={**os.environ, "DATA_DIR": data},
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout, r.stderr[-2500:]
