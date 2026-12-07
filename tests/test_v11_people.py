"""v1.1 T4 学生证件与唯一标识 + T16 各角色字段（届别、类别、曾用学号、工号、离职、家长主联系人、职务履历）。"""
import json
import os
import subprocess
import sys
import tempfile
import textwrap

import pytest

from tests.test_roles import ROOT, call, srv  # noqa: F401
from tests.test_v11_org import _school
from app import people


def _idno(prefix17: str) -> str:
    w = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
    return prefix17 + "10X98765432"[sum(int(a) * b for a, b in zip(prefix17, w)) % 11]


ID1, ID2, ID3 = _idno("11010520100101123"), _idno("11010520100202456"), _idno("44030520090303789")


def _login(srv, login, pw):
    s, d = call(srv, "POST", "/api/auth/login", {"login": login, "password": pw})
    assert s == 200, d
    return d["token"]


def test_id_validation():
    assert people.normalize_id("id_card", ID1.lower()[:-1] + ID1[-1].lower()) == ("id_card", ID1)
    with pytest.raises(ValueError, match="校验位"):
        people.normalize_id("id_card", ID1[:-1] + ("0" if ID1[-1] != "0" else "1"))
    with pytest.raises(ValueError):
        people.normalize_id("id_card", "12345")
    assert people.normalize_id("passport", "e 1234 5678") == ("passport", "E12345678")
    assert people.normalize_id("hk_mo_tw", "A123456（7）") == ("hk_mo_tw", "A123456(7)")
    with pytest.raises(ValueError):
        people.normalize_id("driver", "123456")


def test_student_id_and_fields(srv):  # noqa: F811
    S = _login(srv, "root", "root123")
    A = _school(srv, S, "T4-高中", ["senior"], "63")
    cid = call(srv, "POST", "/api/school/classes", {"name": "高一（1）班", "grade_no": 10}, A)[1]["id"]
    cls = next(c for c in call(srv, "GET", "/api/school/classes", None, A)[1] if c["id"] == cid)
    assert cls["cohort"] and cls["class_no"] == 1
    head = call(srv, "POST", "/api/school/teachers", {"login": "t4_head", "password": "Abc12345", "name": "班主任",
                                                      "classes": [{"class_id": cid, "subject": "数学", "is_head": True}]}, A)[1]["id"]
    call(srv, "POST", "/api/school/teachers", {"login": "t4_sub", "password": "Abc12345", "name": "物理老师",
                                               "classes": [{"class_id": cid, "subject": "物理"}]}, A)
    H, T = _login(srv, "t4_head", "Abc12345"), _login(srv, "t4_sub", "Abc12345")

    # 班主任新增学生，带证件号；届别默认按班级推算（高一 → 3 年后毕业）
    s, d = call(srv, "POST", f"/api/classes/{cid}/students", {"student_no": "T4001", "name": "王小明", "id_type": "id_card", "id_no": ID1}, H)
    assert s == 200, d
    st1 = d["id"]
    s, d = call(srv, "POST", f"/api/classes/{cid}/students", {"student_no": "T4002", "name": "王小明二", "id_no": ID1}, H)
    assert s == 400 and "该证件已有档案" in d["detail"] and "T4001" in d["detail"] and ID1 not in d["detail"]
    assert call(srv, "POST", f"/api/classes/{cid}/students", {"student_no": "T4003", "name": "错号", "id_no": ID1[:-1] + "Y"}, H)[0] == 400

    rows = {r["student_no"]: r for r in call(srv, "GET", f"/api/classes/{cid}", None, H)[1]["students"]}
    assert rows["T4001"]["id_masked"] == "****" + ID1[-4:] and rows["T4001"]["cohort"] == cls["cohort"]
    sub_rows = {r["student_no"]: r for r in call(srv, "GET", f"/api/classes/{cid}", None, T)[1]["students"]}
    assert sub_rows["T4001"]["has_id_no"] and "id_masked" not in sub_rows["T4001"] and "id_type" not in sub_rows["T4001"]
    assert ID1 not in json.dumps(call(srv, "GET", f"/api/classes/{cid}", None, T)[1], ensure_ascii=False)

    # 查看完整号码：班主任可以，科任老师不行；日志里没有证件号
    s, d = call(srv, "GET", f"/api/classes/{cid}/students/{st1}/id-no", None, H)
    assert s == 200 and d["id_no"] == ID1
    assert call(srv, "GET", f"/api/classes/{cid}/students/{st1}/id-no", None, T)[0] == 403

    # 导入：学号,姓名,证件号,证件类型；证件号重复的行跳过，提示里不出现证件号
    text = f"T4010,李雷,{ID2}\nT4011,韩梅梅,E1234567,护照\nT4012,重复,{ID1}\nT4013,无证件\n"
    s, r = call(srv, "POST", f"/api/school/classes/{cid}/students/import", {"text": text}, A)
    assert s == 200 and r["added"] == 3 and len(r["bad"]) == 1 and "T4012" in r["bad"][0] and ID1 not in r["bad"][0]

    # 管理端：届别、类别、证件更换；改学号保留曾用学号且不能复用
    srow = {x["student_no"]: x for x in call(srv, "GET", "/api/school/students", None, A)[1]["rows"]}
    sid10 = srow["T4010"]["id"]
    assert srow["T4011"]["id_type"] == "passport" and srow["T4011"]["id_masked"] == "****4567"
    assert call(srv, "PATCH", f"/api/school/students/{sid10}", {"cohort": cls["cohort"] + 1, "category": "repeat", "id_no": ID3}, A)[0] == 200
    assert call(srv, "PATCH", f"/api/school/students/{sid10}", {"student_no": "T4099"}, A)[0] == 200
    srow = {x["student_no"]: x for x in call(srv, "GET", "/api/school/students", None, A)[1]["rows"]}
    x = srow["T4099"]
    assert x["cohort"] == cls["cohort"] + 1 and x["category"] == "repeat" and x["id_masked"] == "****" + ID3[-4:] and x["former_nos"] == ["T4010"]
    assert call(srv, "PATCH", f"/api/school/students/{srow['T4013']['id']}", {"student_no": "T4010"}, A)[0] == 400
    assert call(srv, "PATCH", f"/api/school/students/{sid10}", {"category": "vip"}, A)[0] == 400
    # 退学：记录退学时间；恢复在读清空
    assert call(srv, "PATCH", f"/api/classes/{cid}/students/{st1}", {"enroll_status": "withdrawn"}, H)[0] == 200
    assert next(r for r in call(srv, "GET", f"/api/classes/{cid}", None, H)[1]["students"] if r["id"] == st1)["withdrawn_at"] > 0
    assert call(srv, "PATCH", f"/api/classes/{cid}/students/{st1}", {"enroll_status": "active"}, H)[0] == 200
    assert next(r for r in call(srv, "GET", f"/api/classes/{cid}", None, H)[1]["students"] if r["id"] == st1)["withdrawn_at"] == 0

    # 导出：默认只有后 4 位；include_id=1 导出完整号码并留痕
    import urllib.request
    def get_csv(q):
        req = urllib.request.Request(srv + "/api/school/students.csv" + q, headers={"Authorization": "Bearer " + A})
        return urllib.request.urlopen(req).read().decode("utf-8-sig")
    plain, full = get_csv(""), get_csv("?include_id=1")
    assert ID1 not in plain and "****" + ID1[-4:] in plain and ID1 in full
    logs = json.dumps(call(srv, "GET", "/api/school/audit?size=200", None, A)[1], ensure_ascii=False)
    assert "查看完整证件号" in logs and "含完整证件号" in logs
    for v in (ID1, ID2, ID3):
        assert v not in logs


def test_staff_fields_and_role_history(srv):  # noqa: F811
    S = _login(srv, "root", "root123")
    A = _school(srv, S, "T16-初中", ["junior"], "63")
    s, d = call(srv, "POST", "/api/school/teachers", {"login": "t16_a", "password": "Abc12345", "name": "甲", "employee_no": "E001", "email": "a@x.cn"}, A)
    assert s == 200
    ta = d["id"]
    assert call(srv, "POST", "/api/school/teachers", {"login": "t16_b", "password": "Abc12345", "name": "乙", "employee_no": "E001"}, A)[0] == 400
    assert call(srv, "POST", "/api/school/teachers", {"login": "t16_c", "password": "Abc12345", "name": "丙", "email": "bad"}, A)[0] == 400
    s, r = call(srv, "POST", "/api/school/teachers/import", {"text": "t16_d,丁,,,E002,d@x.cn\nt16_e,戊,,,E001,\n"}, A)
    assert s == 200 and r["added"] == 1 and "E001" in r["bad"][0]["reason"]
    tl = {t["login"]: t for t in call(srv, "GET", "/api/school/teachers", None, A)[1]}
    assert tl["t16_a"]["employee_no"] == "E001" and tl["t16_d"]["email"] == "d@x.cn"
    assert call(srv, "PATCH", f"/api/school/teachers/{ta}", {"employee_no": "E009"}, A)[0] == 200

    # 职务履历：任命年级负责人 → 撤销 → 能查到任期
    assert call(srv, "PUT", f"/api/school/staff/{ta}/roles", {"roles": [{"role_type": "grade_head", "grade": "初三"}]}, A)[0] == 200
    assert call(srv, "PUT", f"/api/school/staff/{ta}/roles", {"roles": [{"role_type": "subject_lead", "subject": "数学"}]}, A)[0] == 200
    h = call(srv, "GET", f"/api/school/teachers/{ta}/positions", None, A)[1]["role_history"]
    gh = next(x for x in h if x["role_type"] == "grade_head")
    assert gh["grade"] == "初三" and gh["end_ts"] > 0 and gh["start_ts"] <= gh["end_ts"] and gh["appointed_by_name"]
    assert next(x for x in h if x["role_type"] == "subject_lead")["end_ts"] == 0
    # 办理离职：记录离职时间、原因，职务任期结束；复职清空离职信息
    assert call(srv, "POST", f"/api/school/teachers/{ta}/offboard", {"reason": "调往外校"}, A)[0] == 200
    t = next(x for x in call(srv, "GET", "/api/school/teachers", None, A)[1] if x["id"] == ta)
    assert t["left_at"] > 0 and t["left_reason"] == "调往外校"
    h = call(srv, "GET", f"/api/school/teachers/{ta}/positions", None, A)[1]["role_history"]
    assert all(x["end_ts"] > 0 for x in h) and any("调往外校" in x["end_reason"] for x in h)
    assert call(srv, "PATCH", f"/api/school/teachers/{ta}", {"status": "active"}, A)[0] == 200
    t = next(x for x in call(srv, "GET", "/api/school/teachers", None, A)[1] if x["id"] == ta)
    assert t["left_at"] == 0 and t["left_reason"] == ""


def test_parent_primary_contact(srv):  # noqa: F811
    S = _login(srv, "root", "root123")
    A = _school(srv, S, "T16-家长", ["primary"], "63")
    cid = call(srv, "POST", "/api/school/classes", {"name": "三年级1班", "grade_no": 3}, A)[1]["id"]
    st = call(srv, "POST", "/api/school/students", {"class_id": cid, "student_no": "P001", "name": "小红"}, A)[1]["id"]
    pids = []
    for i, login in enumerate(("t16_mom", "t16_dad")):
        code = next(x for x in call(srv, "GET", "/api/school/students", None, A)[1]["rows"] if x["id"] == st)["bind_code"]
        s, d = call(srv, "POST", "/api/auth/register", {"role": "parent", "login": login, "password": "Abc12345", "name": login, "code": code,
                                                         "relation": "妈妈" if i == 0 else "爸爸"})
        assert s == 200, d
        pids.append(d["user"]["id"] if "user" in d else d["id"])
    plist = next(x for x in call(srv, "GET", "/api/school/students", None, A)[1]["rows"] if x["id"] == st)["parents"]
    assert [(p["relation"], p["is_primary"], p["bind_method"]) for p in plist] == [("妈妈", 1, "register"), ("爸爸", 0, "register")]
    # 管理端改主联系人
    assert call(srv, "POST", "/api/school/parent-links/primary", {"student_id": st, "parent_id": pids[1]}, A)[0] == 200
    plist = next(x for x in call(srv, "GET", "/api/school/students", None, A)[1]["rows"] if x["id"] == st)["parents"]
    assert plist[0]["relation"] == "爸爸" and plist[0]["is_primary"] == 1 and plist[1]["is_primary"] == 0
    # 主联系人解绑后，另一位自动成为主联系人；家长可以把自己设为主联系人
    D = _login(srv, "t16_dad", "Abc12345")
    assert call(srv, "DELETE", f"/api/parent/children/{st}", None, D)[0] == 200
    plist = next(x for x in call(srv, "GET", "/api/school/students", None, A)[1]["rows"] if x["id"] == st)["parents"]
    assert len(plist) == 1 and plist[0]["is_primary"] == 1
    M = _login(srv, "t16_mom", "Abc12345")
    assert call(srv, "PATCH", f"/api/parent/children/{st}", {"is_primary": True}, M)[0] == 200
    assert call(srv, "GET", "/api/parent/children", None, M)[1][0]["is_primary"] == 1


def test_people_migration():
    data = tempfile.mkdtemp(prefix="hb_people_")
    script = textwrap.dedent("""
        from app import db, org, people
        db.conn()
        sid = db.insert("schools", name="旧校", teacher_code="PPL001", created_at=0)
        org.configure(sid, ["senior"], "63")
        cid = db.insert("classes", school_id=sid, name="高二（3）班", invite_code="X1", created_at=0, **org.class_fields(sid, grade_no=11))
        st = db.insert("students", school_id=sid, class_id=cid, student_no="M1", name="甲", bind_code="B1")
        db.insert("students", school_id=sid, class_id=cid, student_no="M2", name="乙", bind_code="B2", enroll_status="withdrawn")
        db.insert("parent_links", parent_id=91, student_id=st, relation="爸爸", created_at=5)
        db.insert("parent_links", parent_id=92, student_id=st, relation="妈妈", created_at=3)
        db.insert("staff_roles", school_id=sid, user_id=7, role_type="grade_head", division="高中", grade="高二", created_at=100)
        for _ in range(2):
            db.run("UPDATE classes SET cohort=0, class_no=0 WHERE id=?", cid) if _ == 0 else None
            people.migrate(db.conn())
        c = db.one("SELECT * FROM classes WHERE id=?", cid)
        assert c["class_no"] == 3 and c["cohort"] == people.school_year_end() + 1
        assert db.one("SELECT cohort FROM students WHERE id=?", st)["cohort"] == c["cohort"]
        assert db.one("SELECT withdrawn_at FROM students WHERE student_no='M2'")["withdrawn_at"] > 0
        prim = db.q("SELECT parent_id FROM parent_links WHERE student_id=? AND is_primary=1", st)
        assert [p["parent_id"] for p in prim] == [92], prim
        h = db.q("SELECT * FROM staff_role_history WHERE school_id=?", sid)
        assert len(h) == 1 and h[0]["start_ts"] == 100 and h[0]["end_ts"] == 0
        print("OK")
    """)
    r = subprocess.run([sys.executable, "-c", script], cwd=ROOT, env={**os.environ, "DATA_DIR": data},
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0 and "OK" in r.stdout, r.stderr[-2500:]
