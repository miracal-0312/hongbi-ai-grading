"""v1.1 T10：毕业满一年自动归档（同届退学一并归档）、归档后登录被拒与家长不可见、手动归档与删除、个人数据下载包。"""
import io
import urllib.request
import zipfile

from tests.test_roles import call
from tests.test_v11_org import _school
from tests.test_v11_scoring import _run, env  # noqa: F401


def test_archive_and_pack(env):  # noqa: F811
    base, data = env
    S = call(base, "POST", "/api/auth/login", {"login": "root", "password": "root123"})[1]["token"]
    P = _school(base, S, "T10-归档", ["junior", "senior"], "63")
    j = call(base, "POST", "/api/school/classes", {"name": "初三9班", "grade_no": 9}, P)[1]["id"]
    s = call(base, "POST", "/api/school/classes", {"name": "高一9班", "grade_no": 10}, P)[1]["id"]
    out = _run(data, f"""
        from app import db, auth, render
        from PIL import Image
        school = db.one("SELECT school_id FROM classes WHERE id={j}")["school_id"]
        now = db.now()
        year = 365 * 86400
        ids = {{}}
        def stu(key, cls, status, grad_at=0, cohort="2026"):
            uid = auth.create_user("student", f"t10_{{key}}", "Abc12345", key, school_id=school)
            sid = db.insert("students", school_id=school, class_id=cls, student_no=f"A{{key}}", name=key, bind_code=f"AB{{key}}",
                            user_id=uid, enroll_status=status, graduated_at=grad_at, cohort=cohort)
            ids[key] = sid
            return sid
        stu("old_grad", {j}, "graduated", now - year - 86400)         # 毕业满一年
        stu("new_grad", {j}, "graduated", now - 86400 * 30)           # 毕业不满一年
        stu("drop_same", {j}, "withdrawn", 0, "2026")                 # 同届退学
        stu("drop_other", {j}, "withdrawn", 0, "2027")                # 其他届退学
        stu("senior", {s}, "active", 0, "2029")
        pid = auth.create_user("parent", "t10_parent", "Abc12345", "家长")
        db.insert("parent_links", parent_id=pid, student_id=ids["old_grad"], relation="母亲", created_at=0)
        db.insert("parent_links", parent_id=pid, student_id=ids["new_grad"], relation="母亲", created_at=0)
        # 一份已发布的答卷（有图片），用于下载包
        p, rel = db.new_file("pages", "jpg"); Image.new("RGB", (420, 594), "white").save(p)
        e = db.insert("exams", school_id=school, owner_id=1, title="中考模拟", subject="数学", kind="B", class_ids=[{j}], created_at=now)
        db.insert("questions", exam_id=e, qno="1", qtype="fill", score=5, answer="3", sort=1, stem="1+2=?")
        sub = db.insert("submissions", exam_id=e, student_id=ids["new_grad"], status="done", published=1, total=0, max_total=5,
                        pages=[{{"page_no": 1, "image": rel}}], created_at=now)
        db.insert("items", submission_id=sub, qno="1", score=0, max_score=5, correct=0, student_answer="4", marks=[])
        print(ids)
    """)
    ids = eval(out.strip().splitlines()[-1])
    PA = call(base, "POST", "/api/auth/login", {"login": "t10_parent", "password": "Abc12345"})[1]["token"]
    assert len(call(base, "GET", "/api/parent/children", None, PA)[1]) == 2
    # 调整时间模拟“毕业满一年”：运行每日任务
    r = _run(data, "from app import archive; print(archive.auto_archive())")
    assert "'graduated': 1" in r and "'withdrawn': 1" in r
    arch = _run(data, "from app import db; print(sorted(r['name'] for r in db.q('SELECT name FROM students WHERE archived_at>0')))")
    assert "['drop_same', 'old_grad']" in arch
    st, d = call(base, "POST", "/api/auth/login", {"login": "t10_old_grad", "password": "Abc12345"})
    assert st == 401 and "归档" in d["detail"]
    kids = call(base, "GET", "/api/parent/children", None, PA)[1]
    assert [k["name"] for k in kids] == ["new_grad"]
    assert call(base, "GET", f"/api/students/{ids['old_grad']}/profile", None, PA)[0] in (403, 404)
    # 校长可以看到已归档名单；学部负责人只能处理本学部
    rows = call(base, "GET", "/api/school/students?archived=1", None, P)[1]["rows"]
    assert {x["name"] for x in rows} == {"old_grad", "drop_same"}
    uid = call(base, "POST", "/api/school/teachers", {"login": "t10_sh", "password": "Abc12345", "name": "高中部", "classes": []}, P)[1]["id"]
    call(base, "PUT", f"/api/school/staff/{uid}/roles", {"roles": [{"role_type": "division_head", "division": "高中"}]}, P)
    SH = call(base, "POST", "/api/auth/login", {"login": "t10_sh", "password": "Abc12345"})[1]["token"]
    assert call(base, "POST", f"/api/school/students/{ids['old_grad']}/purge", {"confirm_name": "old_grad"}, SH)[0] == 403
    assert call(base, "POST", f"/api/school/students/{ids['senior']}/archive", {}, SH)[0] == 200
    assert call(base, "POST", f"/api/school/students/{ids['senior']}/archive", {"archive": False}, SH)[0] == 200
    assert call(base, "POST", f"/api/school/students/{ids['new_grad']}/purge", {"confirm_name": "new_grad"}, P)[0] == 400   # 未归档不能删
    assert call(base, "POST", f"/api/school/students/{ids['old_grad']}/purge", {"confirm_name": "错名"}, P)[0] == 400
    assert call(base, "POST", f"/api/school/students/{ids['old_grad']}/purge", {"confirm_name": "old_grad"}, P)[0] == 200
    assert "0" in _run(data, f"from app import db; print(db.one('SELECT COUNT(*) AS n FROM students WHERE id={ids['old_grad']}')['n'])")

    # 个人数据下载包：家长为孩子申请，后台生成，通知，带令牌下载
    assert call(base, "POST", "/api/exports", {"student_id": ids["drop_same"]}, PA)[0] == 403
    assert call(base, "POST", "/api/exports", {"student_id": ids["new_grad"]}, PA)[0] == 200
    import time
    for _ in range(100):
        jobs = call(base, "GET", "/api/exports", None, PA)[1]
        if jobs[0]["status"] in ("done", "error"):
            break
        time.sleep(0.1)
    job = jobs[0]
    assert job["status"] == "done", job
    req = urllib.request.Request(base + f"/api/exports/{job['id']}/download?token=bad", headers={"Authorization": "Bearer " + PA})
    try:
        urllib.request.urlopen(req)
        raise AssertionError("错误令牌应被拒绝")
    except urllib.error.HTTPError as e:
        assert e.code == 403
    req = urllib.request.Request(base + f"/api/exports/{job['id']}/download?token={job['token']}", headers={"Authorization": "Bearer " + PA})
    z = zipfile.ZipFile(io.BytesIO(urllib.request.urlopen(req).read()))
    names = z.namelist()
    assert "成绩单.csv" in names and any(n.startswith("批改试卷/") and n.endswith(".pdf") for n in names) and "错题本（含解析）.pdf" in names
    assert "中考模拟" in z.read("成绩单.csv").decode("utf-8-sig")
    assert any("下载包已生成" in n["title"] for n in call(base, "GET", "/api/notifications", None, PA)[1]["rows"])
