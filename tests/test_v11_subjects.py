"""v1.1 T15：全校统一学科表——默认学科、别名归并、写入校验、改名 / 合并 / 删除、存量迁移。"""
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


def test_subject_table_flow(srv):  # noqa: F811
    S = _login(srv, "root", "root123")
    A = _school(srv, S, "T15-完全中学", ["junior", "senior"], "63")
    d = call(srv, "GET", "/api/school/subjects", None, A)[1]
    names = [s["name"] for s in d["subjects"]]
    # 初中 + 高中的默认学科：不含小学的“科学”；高中再选科目已标记
    assert names[:3] == ["语文", "数学", "英语"] and "科学" not in names and "思想政治" in names and "道德与法治" in names
    assert {s["name"] for s in d["subjects"] if s["is_elective"]} == {"化学", "生物", "地理", "思想政治"}
    assert d["can_edit"] and not d["report"]["needs_review"]

    cid = call(srv, "POST", "/api/school/classes", {"name": "高一1班", "grade_no": 10}, A)[1]["id"]
    # 任课学科：别名归到标准学科，多门用“、”保存；不认识的学科拒绝
    s, r = call(srv, "POST", "/api/school/teachers", {"login": "t15_t", "password": "Abc12345", "name": "李老师",
                                                       "classes": [{"class_id": cid, "subject": "数学，英文"}]}, A)
    assert s == 200, r
    tid = r["id"]
    cls = next(c for c in call(srv, "GET", "/api/school/classes", None, A)[1] if c["id"] == cid)
    assert cls["teachers"][0]["subject"] == "数学、英语"
    assert call(srv, "POST", "/api/school/teachers", {"login": "t15_x", "password": "Abc12345", "name": "x",
                                                      "classes": [{"class_id": cid, "subject": "书法"}]}, A)[0] == 400

    T = _login(srv, "t15_t", "Abc12345")
    s, e = call(srv, "POST", "/api/exams", {"title": "期中", "subject": "数学（理）", "kind": "B", "class_ids": [cid]}, T)
    assert s == 200, e
    ex = call(srv, "GET", f"/api/exams/{e['id']}", None, T)[1]
    assert ex["exam"]["subject"] == "数学" if "exam" in ex else ex["subject"] == "数学"
    assert call(srv, "POST", "/api/exams", {"title": "x", "subject": "书法", "kind": "B", "class_ids": [cid]}, T)[0] == 400
    s, e2 = call(srv, "POST", "/api/exams", {"title": "政治测验", "subject": "政治", "kind": "B", "class_ids": [cid]}, T)
    assert s == 200   # 本校有“思想政治”，“政治”归到它（教师不教这门课也能出卷的规则不在本测试范围）

    # 备课组长、知识点同样校验
    assert call(srv, "PUT", f"/api/school/staff/{tid}/roles", {"roles": [{"role_type": "subject_lead", "division": "高中", "grade": "高一", "subject": "Math"}]}, A)[0] == 200
    assert call(srv, "POST", "/api/knowledge-points", {"subject": "英文", "division": "高中", "names": ["定语从句"]}, A)[0] == 200
    assert call(srv, "POST", "/api/knowledge-points", {"subject": "书法", "names": ["楷书"]}, A)[0] == 400

    subs = {s["name"]: s for s in call(srv, "GET", "/api/school/subjects", None, A)[1]["subjects"]}
    assert subs["数学"]["usage"] == {"exams": 1, "teaching": 1, "staff_roles": 1, "knowledge_points": 0}
    assert subs["英语"]["usage"]["knowledge_points"] == 1

    # 教师不能改学科表
    assert call(srv, "POST", "/api/school/subjects", {"name": "书法"}, T)[0] == 403

    # 改名：所有引用同步，旧名记为别名、以后输入旧名仍能认出
    assert call(srv, "PATCH", f"/api/school/subjects/{subs['数学']['id']}", {"name": "数学学科"}, A)[0] == 200
    cls = next(c for c in call(srv, "GET", "/api/school/classes", None, A)[1] if c["id"] == cid)
    assert cls["teachers"][0]["subject"] == "数学学科、英语"
    lst = call(srv, "GET", "/api/exams", None, T)[1]
    assert {x["subject"] for x in lst} >= {"数学学科"}
    assert call(srv, "POST", "/api/exams", {"title": "旧名", "subject": "数学", "kind": "B", "class_ids": [cid]}, T)[0] == 200
    # 新增、合并、删除
    sid_new = call(srv, "POST", "/api/school/subjects", {"name": "书法", "stages": ["junior"]}, A)[1]["id"]
    assert call(srv, "POST", "/api/school/subjects", {"name": "书法"}, A)[0] == 400           # 重名
    assert call(srv, "POST", "/api/school/subjects", {"name": "数学"}, A)[0] == 400           # 已是别名
    assert call(srv, "POST", "/api/exams", {"title": "书法课", "subject": "书法", "kind": "B", "class_ids": [cid]}, T)[0] == 200
    assert call(srv, "DELETE", f"/api/school/subjects/{sid_new}", None, A)[0] == 400          # 使用中不能删
    assert call(srv, "POST", f"/api/school/subjects/{sid_new}/merge", {"into": subs["语文"]["id"]}, A)[0] == 200
    subs2 = {s["name"]: s for s in call(srv, "GET", "/api/school/subjects", None, A)[1]["subjects"]}
    assert "书法" not in subs2 and "书法" in subs2["语文"]["aliases"] and subs2["语文"]["usage"]["exams"] == 1
    # 停用后不能再选；未使用的学科可以删除
    assert call(srv, "PATCH", f"/api/school/subjects/{subs['信息技术']['id']}", {"enabled": False}, A)[0] == 200
    assert call(srv, "POST", "/api/exams", {"title": "x", "subject": "信息技术", "kind": "B", "class_ids": [cid]}, T)[0] == 400
    assert call(srv, "DELETE", f"/api/school/subjects/{subs['信息技术']['id']}", None, A)[0] == 200
    org = call(srv, "GET", "/api/school/org", None, T)[1]
    assert "信息技术" not in [s["name"] for s in org["subjects"]] and "数学学科" in [s["name"] for s in org["subjects"]]


def test_subject_migration():
    """存量数据：别名归到标准学科、回填 subject_id、任课文字规范化、重名知识点合并、认不出的建成待确认学科。"""
    data = tempfile.mkdtemp(prefix="hb_submig_")
    script = textwrap.dedent("""
        from app import db, org, subjects
        c = db.conn()
        sid = db.insert("schools", name="旧校", teacher_code="OLD002", created_at=0)
        org.configure(sid, ["senior"], "63")
        db.run("DELETE FROM subjects WHERE school_id=?", sid)
        cls = db.insert("classes", school_id=sid, name="高一1班", grade="高一", division="高中", invite_code="C1", created_at=0)
        for t, s in (("期中", "数学（理）"), ("月考", "政治"), ("周测", "Math"), ("书法比赛", "书法"), ("无学科", "")):
            db.insert("exams", school_id=sid, owner_id=1, class_ids=[cls], title=t, subject=s, kind="B", created_at=0)
        db.insert("class_teachers", class_id=cls, user_id=7, subject="数学，物理学", is_head=0)
        db.insert("staff_roles", school_id=sid, user_id=7, role_type="subject_lead", division="高中", subject="生物学", created_at=0)
        db.insert("knowledge_points", school_id=sid, division="高中", subject="数学", name="函数", created_at=0)
        db.insert("knowledge_points", school_id=sid, division="高中", subject="数学（理）", name="函数", created_at=0)
        db.insert("knowledge_points", school_id=sid, division="高中", subject="数学（理）", name="数列", created_at=0)
        subjects.migrate(c); subjects.migrate(c)
        ex = {r["title"]: r for r in db.q("SELECT * FROM exams WHERE school_id=?", sid)}
        S = {r["name"]: r["id"] for r in db.q("SELECT * FROM subjects WHERE school_id=?", sid)}
        assert (ex["期中"]["subject"], ex["期中"]["subject_id"]) == ("数学", S["数学"])
        assert ex["月考"]["subject"] == "思想政治" and ex["周测"]["subject"] == "数学"
        assert ex["书法比赛"]["subject_id"] == S["书法"] and ex["无学科"]["subject_id"] is None
        assert db.one("SELECT subject FROM class_teachers WHERE class_id=?", cls)["subject"] == "数学、物理"
        assert db.one("SELECT subject, subject_id FROM staff_roles WHERE school_id=?", sid) == {"subject": "生物", "subject_id": S["生物"]}
        kps = sorted((r["subject"], r["name"]) for r in db.q("SELECT * FROM knowledge_points WHERE school_id=?", sid))
        assert kps == [("数学", "函数"), ("数学", "数列")], kps
        rep = subjects.migration_report(sid)
        assert [x["name"] for x in rep["needs_review"]] == ["书法"]
        assert {(a["alias"], a["subject"]) for a in rep["aliases"]} >= {("数学（理）", "数学"), ("政治", "思想政治"), ("Math", "数学"), ("生物学", "生物")}
        assert subjects.resolve(sid, "数学（理）")["name"] == "数学"
        print("OK")
    """)
    r = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env={**os.environ, "DATA_DIR": data},
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout, r.stderr[-2500:]
