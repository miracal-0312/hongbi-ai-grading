"""v1.1 T5 权限矩阵：科任、班主任、年级主任、学部负责人、校长 × 查看 / 修改 / 敏感字段。

规则（docs/架构演进规划-v1.1.md 第 4 节）：
- 老师按“负责年级”只读查看：任教的任一班级所在年级的全部班级、全部学科；看不到其他年级。
- 修改学生：本班班主任、本年级负责人、本学部负责人、校长。
- 敏感字段（证件号、家长手机号、绑定码、激活码）：班主任及以上。
- 写考试（改题、改分、发布）仍只属于出卷人与受邀协批老师。
"""
from tests.test_roles import call, srv  # noqa: F401
from tests.test_v11_org import _school
from tests.test_v11_people import ID1


def _login(srv, login, pw="Abc12345"):
    s, d = call(srv, "POST", "/api/auth/login", {"login": login, "password": pw})
    assert s == 200, d
    return d["token"]


def test_permission_matrix(srv):  # noqa: F811
    S = _login(srv, "root", "root123")
    P = _school(srv, S, "T5-矩阵", ["junior", "senior"], "63")
    cls = {}
    for name, g in (("高一1班", 10), ("高一2班", 10), ("高二1班", 11), ("初一1班", 7)):
        cls[name] = call(srv, "POST", "/api/school/classes", {"name": name, "grade_no": g}, P)[1]["id"]
    c11, c12, c21, j1 = cls["高一1班"], cls["高一2班"], cls["高二1班"], cls["初一1班"]
    stu = {}
    for cid, no in ((c11, "M11"), (c12, "M12"), (c21, "M21"), (j1, "MJ1")):
        stu[cid] = call(srv, "POST", "/api/school/students", {"class_id": cid, "student_no": no, "name": "生" + no,
                                                              **({"id_no": ID1} if cid == c12 else {})}, P)[1]["id"]

    def teacher(login, classes):
        r = call(srv, "POST", "/api/school/teachers", {"login": login, "password": "Abc12345", "name": login, "classes": classes}, P)
        assert r[0] == 200, r
        return r[1]["id"]
    teacher("m_sub", [{"class_id": c11, "subject": "数学"}])                        # 科任：高一1班数学
    teacher("m_head", [{"class_id": c12, "subject": "物理", "is_head": True}])      # 班主任：高一2班
    teacher("m_g2", [{"class_id": c21, "subject": "物理"}])                         # 高二物理老师（出卷用）
    gh = teacher("m_gh", [])
    dh = teacher("m_dh", [])
    assert call(srv, "PUT", f"/api/school/staff/{gh}/roles", {"roles": [{"role_type": "grade_head", "grade": "高一"}]}, P)[0] == 200
    assert call(srv, "PUT", f"/api/school/staff/{dh}/roles", {"roles": [{"role_type": "division_head", "division": "高中"}]}, P)[0] == 200
    tok = {k: _login(srv, "m_" + k) for k in ("sub", "head", "g2", "gh", "dh")}
    tok["p"] = P

    e11 = call(srv, "POST", "/api/exams", {"title": "高一1数学", "subject": "数学", "kind": "B", "class_ids": [c11]}, tok["sub"])[1]["id"]
    e12 = call(srv, "POST", "/api/exams", {"title": "高一2物理", "subject": "物理", "kind": "B", "class_ids": [c12]}, tok["head"])[1]["id"]
    e21 = call(srv, "POST", "/api/exams", {"title": "高二1物理", "subject": "物理", "kind": "B", "class_ids": [c21]}, tok["g2"])[1]["id"]

    def st(method, path, who, body=None):
        return call(srv, method, path, body, tok[who])[0]

    # ---------------------------------------------------------------- 查看
    #             同年级其他班、其他学科的考试 / 其他年级的考试 / 同年级学生档案 / 其他年级学生档案
    view = {
        "sub":  (200, 403, 200, 403),
        "head": (200, 403, 200, 403),
        "gh":   (200, 403, 200, 403),
        "dh":   (200, 200, 200, 200),
        "p":    (200, 200, 200, 200),
    }
    for who, (same_g, other_g, prof_same, prof_other) in view.items():
        exam_same = e12 if who != "head" else e11
        assert st("GET", f"/api/exams/{exam_same}", who) == same_g, (who, "同年级考试")
        assert st("GET", f"/api/exams/{e21}", who) == other_g, (who, "其他年级考试")
        assert st("GET", f"/api/students/{stu[c12 if who != 'head' else c11]}/profile", who) == prof_same, (who, "同年级档案")
        assert st("GET", f"/api/students/{stu[c21]}/profile", who) == prof_other, (who, "其他年级档案")
    # 同年级老师看到的是全科档案（只读）
    prof = call(srv, "GET", f"/api/students/{stu[c12]}/profile", None, tok["sub"])[1]
    assert prof["scope_subjects"] is None and "只读" in prof["scope_label"]
    # 初中老师（学部负责人是高中的）看不到初中
    assert st("GET", f"/api/students/{stu[j1]}/profile", "dh") == 403

    # ---------------------------------------------------------------- 修改
    # 写考试：只有出卷人
    for who in ("sub", "gh", "dh"):
        assert st("PATCH", f"/api/exams/{e12}", who, {"title": "x"}) == 403, who
    assert st("PATCH", f"/api/exams/{e12}", "head", {"title": "高一2物理（改）"}) == 200
    # 修改本班 / 本年级学生（班级页接口）：科任不行；班主任、年级主任、学部负责人、校长可以
    edit = {"sub": 403, "head": 200, "gh": 200, "dh": 200, "p": 200}
    for who, code in edit.items():
        assert st("PATCH", f"/api/classes/{c12}/students/{stu[c12]}", who, {"name": f"生M12-{who}"}) == code, (who, "改本年级学生")
    # 其他年级：班主任、年级主任都不行
    for who in ("head", "gh"):
        assert st("PATCH", f"/api/classes/{c21}/students/{stu[c21]}", who, {"name": "x"}) == 403, who
    # 学校管理端：年级主任可以新增 / 修改本年级学生，不能动其他年级；不能建班
    assert st("POST", "/api/school/students", "gh", {"class_id": c11, "student_no": "M11b", "name": "新生"}) == 200
    assert st("POST", "/api/school/students", "gh", {"class_id": c21, "student_no": "M21b", "name": "新生"}) == 403
    assert st("PATCH", f"/api/school/students/{stu[c11]}", "gh", {"enroll_status": "withdrawn"}) == 200
    assert st("PATCH", f"/api/school/students/{stu[c11]}", "gh", {"class_id": c21}) == 403      # 不能转到其他年级
    assert st("PATCH", f"/api/school/students/{stu[c11]}", "gh", {"class_id": c12, "enroll_status": "active"}) == 200
    assert st("POST", "/api/school/classes", "gh", {"name": "x", "grade_no": 10}) == 403

    # ---------------------------------------------------------------- 敏感字段
    sens = {"sub": False, "head": True, "gh": True, "dh": True, "p": True}
    for who, ok_ in sens.items():
        d = call(srv, "GET", f"/api/classes/{c12}", None, tok[who])[1]
        row = next(r for r in d["students"] if r["id"] == stu[c12])
        assert bool(row["bind_code"]) is ok_, (who, "绑定码")
        assert ("id_masked" in row) is ok_, (who, "证件后 4 位")
        assert st("GET", f"/api/classes/{c12}/students/{stu[c12]}/id-no", who) == (200 if ok_ else 403), (who, "完整证件号")
    # 年级主任看不到其他年级的敏感字段
    assert st("GET", f"/api/classes/{c21}", "gh") == 403
