"""四类身份（+平台管理员）的账号、邀请码与权限隔离测试。

启动一个真实的服务进程（独立的临时数据目录），通过 HTTP 调用接口。
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def srv():
    port, data = _free_port(), tempfile.mkdtemp(prefix="hb_roles_")
    env = {**os.environ, "DATA_DIR": data, "SUPER_ADMIN_LOGIN": "root", "SUPER_ADMIN_PASSWORD": "root123", "MODELS_FILE": os.path.join(data, "none.json")}
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "warning"],
                         cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            urllib.request.urlopen(base + "/healthz")
            break
        except Exception:
            time.sleep(0.1)
    yield base
    p.terminate()
    p.wait(5)


def call(base, method, path, data=None, tok=None, extra=None):
    h = {"Content-Type": "application/json", **(extra or {})}
    if tok:
        h["Authorization"] = "Bearer " + tok
    req = urllib.request.Request(base + path, data=json.dumps(data).encode() if data is not None else None, method=method, headers=h)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


@pytest.fixture(scope="module")
def world(srv):
    """平台管理员开通演示学校，等待演示答卷批改完成，返回各身份的 token。"""
    def login(l, p="demo123"):
        s, d = call(srv, "POST", "/api/auth/login", {"login": l, "password": p})
        assert s == 200, (l, d)
        return d["token"]
    S = login("root", "root123")
    s, d = call(srv, "POST", "/api/platform/demo", {}, S)
    assert s == 200 and d["password"] == "demo123"
    w = {"S": S, "T": login("demo_teacher"), "T2": login("demo_teacher2"), "A": login("demo_admin"),
         "ST": login("s202602"), "P": login("demo_parent"), "P2": login("demo_parent2")}
    for _ in range(120):
        allx = call(srv, "GET", "/api/exams", None, w["T"])[1]
        ex = [e for e in allx if "待阅卷" not in e["title"]]       # 演示的“待阅卷”考试不自动发布
        if ex and all(e["ndone"] == e["nsub"] for e in allx) and all(e["npub"] == e["nsub"] for e in ex):
            break
        time.sleep(0.5)
    w["exams"] = ex
    return w


def test_wrong_password_and_unauthenticated(srv):
    assert call(srv, "POST", "/api/auth/login", {"login": "root", "password": "nope"})[0] in (400, 401, 403)
    assert call(srv, "GET", "/api/exams")[0] == 401


def test_platform_only_for_super(srv, world):
    assert call(srv, "GET", "/api/platform/schools", None, world["S"])[0] == 200
    for k in ("A", "T", "ST", "P"):
        assert call(srv, "GET", "/api/platform/schools", None, world[k])[0] == 403
    assert call(srv, "GET", "/api/models", None, world["T"])[0] == 403


def test_admin_reads_but_cannot_create_exams(srv, world):
    assert call(srv, "GET", "/api/school/overview", None, world["A"])[0] == 200
    assert call(srv, "POST", "/api/exams", {"kind": "A", "title": "x"}, world["A"])[0] == 403
    assert len(call(srv, "GET", "/api/exams", None, world["A"])[1]) == 3
    assert call(srv, "GET", "/api/school/overview", None, world["T"])[0] == 403


def test_co_teacher_is_read_only(srv, world):
    eid = world["exams"][0]["id"]
    # v1.1 T5：T2（物理科任，非班主任）可以只读查看同年级的数学考试，但不能修改
    s, d = call(srv, "GET", f"/api/exams/{eid}", None, world["T2"])
    assert s == 200 and d["can_edit"] is False
    assert call(srv, "PATCH", f"/api/exams/{eid}", {"title": "x"}, world["T2"])[0] == 403
    assert call(srv, "GET", f"/api/exams/{eid}", None, world["T"])[1]["can_edit"] is True
    # 班主任 T（数学+班主任）查看同班物理老师 T2 创建的考试时为只读（全科可见）
    cid = call(srv, "GET", "/api/teacher/classes", None, world["T"])[1][0]["id"]
    s, pe = call(srv, "POST", "/api/exams", {"title": "高三物理测验", "subject": "物理", "kind": "A", "class_ids": [cid]}, world["T2"])
    assert s == 200
    s, d = call(srv, "GET", f"/api/exams/{pe['id']}", None, world["T"])
    assert s == 200 and d["can_edit"] is False
    assert call(srv, "PATCH", f"/api/exams/{pe['id']}", {"title": "改名"}, world["T"])[0] == 403
    call(srv, "DELETE", f"/api/exams/{pe['id']}", None, world["T2"])


def test_student_sees_only_own_published(srv, world):
    home = call(srv, "GET", "/api/student/home", None, world["ST"])[1]
    assert home["exams"] and all("class_avg" in e and e["rank"]["of"] >= 1 for e in home["exams"])
    subs = call(srv, "GET", f"/api/exams/{world['exams'][0]['id']}/submissions", None, world["T"])[1]
    mine = [s for s in subs if s["name"] == "王芳"][0]
    other = [s for s in subs if s["name"] != "王芳"][0]
    s, d = call(srv, "GET", f"/api/submissions/{mine['id']}", None, world["ST"])
    assert s == 200 and "raw" not in d["items"][0]
    assert call(srv, "GET", f"/api/submissions/{other['id']}", None, world["ST"])[0] == 403
    assert call(srv, "GET", "/api/exams", None, world["ST"])[0] == 403


def test_parent_isolation(srv, world):
    kids = call(srv, "GET", "/api/parent/children", None, world["P"])[1]
    assert sorted(k["name"] for k in kids) == ["李明", "王芳"]
    lm = [k for k in kids if k["name"] == "李明"][0]["id"]
    assert call(srv, "GET", f"/api/students/{lm}/profile", None, world["P"])[0] == 200
    assert call(srv, "GET", f"/api/students/{lm}/profile", None, world["P2"])[0] == 403


def test_invite_flows(srv, world):
    T, A = world["T"], world["A"]
    cls = call(srv, "GET", "/api/teacher/classes", None, T)[1][0]
    # 名单导入 → 学生用班级码认领 → 家长用绑定码绑定
    assert call(srv, "POST", f"/api/classes/{cls['id']}/students/import", {"text": "202607,周杰"}, T)[1]["added"] == 1
    s, d = call(srv, "POST", "/api/auth/register", {"role": "student", "code": cls["invite_code"], "student_no": "202607", "name": "周杰", "login": "zhoujie", "password": "123456"})
    assert s == 200
    bc = d["user"]["bind_code"]
    assert call(srv, "POST", "/api/auth/register", {"role": "student", "code": "WRONG1", "student_no": "1", "name": "x", "login": "x9", "password": "123456"})[0] == 400
    s, d = call(srv, "POST", "/api/auth/register", {"role": "parent", "login": "pzhou", "password": "123456", "name": "周爸爸"})
    PZ = d["token"]
    assert call(srv, "POST", "/api/parent/bind", {"code": bc, "relation": "父亲"}, PZ)[0] == 200
    assert call(srv, "POST", "/api/parent/bind", {"code": bc}, PZ)[0] == 400
    # 教师用学校码注册 → 用班级码加入班级后才能看到该班考试
    code = call(srv, "GET", "/api/school/overview", None, A)[1]["school"]["teacher_code"]
    s, d = call(srv, "POST", "/api/auth/register", {"role": "teacher", "code": code, "login": "newt", "password": "123456", "name": "新老师"})
    NT = d["token"]
    assert call(srv, "GET", "/api/exams", None, NT)[1] == []
    # v1.0.3：老师不能凭班级邀请码自行加入、也不能自行退出，任教班级由学校管理员分配
    assert call(srv, "POST", "/api/teacher/classes/join", {"code": cls["invite_code"], "subject": "化学"}, NT)[0] == 403
    nt_id = call(srv, "GET", "/api/auth/me", None, NT)[1]["id"]
    assert call(srv, "PATCH", f"/api/school/teachers/{nt_id}", {"classes": [{"class_id": cls["id"], "subject": "化学"}]}, A)[0] == 200
    # v1.1 T5：化学科任可以只读查看本年级的数学考试，但不能编辑
    nt_exams = call(srv, "GET", "/api/exams", None, NT)[1]
    assert nt_exams and all(call(srv, "GET", f"/api/exams/{x['id']}", None, NT)[1]["can_edit"] is False for x in nt_exams)
    assert all(call(srv, "PATCH", f"/api/exams/{x['id']}", {"title": "x"}, NT)[0] == 403 for x in nt_exams)
    assert call(srv, "POST", f"/api/teacher/classes/{cls['id']}/leave", None, NT)[0] == 403
    assert call(srv, "PATCH", f"/api/school/teachers/{nt_id}", {"classes": [{"class_id": cls["id"], "subject": "数学"}]}, A)[0] == 200
    assert len(call(srv, "GET", "/api/exams", None, NT)[1]) == 3          # 同科数学老师可只读看到本班数学考试（含演示的待阅卷考试）


def test_password_change_invalidates_old_token(srv, world):
    s, d = call(srv, "POST", "/api/auth/register", {"role": "parent", "login": "pw_t", "password": "123456", "name": "x"})
    tok = d["token"]
    s, d = call(srv, "POST", "/api/auth/password", {"old": "123456", "new": "654321"}, tok)
    assert s == 200
    assert call(srv, "GET", "/api/auth/me", None, tok)[0] == 401
    assert call(srv, "GET", "/api/auth/me", None, d["token"])[0] == 200


def test_disabled_school_cannot_login(srv, world):
    s, d = call(srv, "POST", "/api/platform/schools", {"name": "停用测试学校", "admin_login": "dis_admin", "admin_password": "123456", "admin_name": "x"}, world["S"])
    assert s == 200
    s2, d2 = call(srv, "POST", "/api/auth/login", {"login": "dis_admin", "password": "123456"})
    assert s2 == 200 and call(srv, "GET", "/api/school/overview", None, d2["token"])[0] == 200
    call(srv, "PATCH", f"/api/platform/schools/{d['id']}", {"status": "disabled"}, world["S"])
    assert call(srv, "POST", "/api/auth/login", {"login": "dis_admin", "password": "123456"})[0] == 401
    assert call(srv, "GET", "/api/school/overview", None, d2["token"])[0] == 401   # 已登录的会话同样失效


# ---------------------------------------------------------------- 平台管理员（最高权限）
def test_super_can_act_as_any_school_admin(srv, world):
    S = world["S"]
    sid = call(srv, "GET", "/api/platform/schools", None, world["S"])[1][-1]["id"]

    def as_school(method, path, data=None):
        h = {"Content-Type": "application/json", "Authorization": "Bearer " + S, "X-School": str(sid)}
        req = urllib.request.Request(srv + path, data=json.dumps(data).encode() if data is not None else None, method=method, headers=h)
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    assert call(srv, "GET", "/api/school/overview", None, S)[0] == 403          # 不带学校时不能用学校接口
    s, d = as_school("GET", "/api/school/overview")
    assert s == 200 and d["school"]["id"] == sid
    assert as_school("GET", "/api/exams")[0] == 200
    s, d = as_school("POST", "/api/school/classes", {"name": "平台代建班", "grade": "高一"})
    assert s == 200
    logs = call(srv, "GET", "/api/platform/audit?action=school_enter", None, S)[1]
    assert "rows" in logs
    # 学校管理员带别校的 X-School 头无效
    req = urllib.request.Request(srv + "/api/school/overview", headers={"Authorization": "Bearer " + world["A"], "X-School": "999"})
    with urllib.request.urlopen(req) as r:
        assert json.loads(r.read())["school"]["id"] != 999


def test_super_user_management(srv, world):
    S = world["S"]
    rows = call(srv, "GET", "/api/platform/users?role=parent", None, S)[1]["rows"]
    p = [r for r in rows if r["login"] == "demo_parent2"][0]
    assert call(srv, "PATCH", f"/api/platform/users/{p['id']}", {"status": "disabled"}, S)[0] == 200
    assert call(srv, "GET", "/api/parent/children", None, world["P2"])[0] == 401      # 停用后立即下线
    assert call(srv, "POST", "/api/auth/login", {"login": "demo_parent2", "password": "demo123"})[0] == 401
    call(srv, "PATCH", f"/api/platform/users/{p['id']}", {"status": "active"}, S)
    assert call(srv, "POST", f"/api/platform/users/{p['id']}/password", {"password": "abc12345"}, S)[0] == 200
    assert call(srv, "POST", "/api/auth/login", {"login": "demo_parent2", "password": "abc12345"})[0] == 200
    me = call(srv, "GET", "/api/auth/me", None, S)[1]
    assert call(srv, "PATCH", f"/api/platform/users/{me['id']}", {"status": "disabled"}, S)[0] == 400
    assert call(srv, "POST", "/api/platform/supers", {"login": "root2", "password": "root222", "name": "副管理员"}, S)[0] == 200
    assert call(srv, "GET", "/api/platform/users", None, world["A"])[0] == 403


def test_web_model_config(srv, world):
    S = world["S"]
    assert len(call(srv, "GET", "/api/platform/providers", None, S)[1]) >= 10
    assert call(srv, "PUT", "/api/models/config/models/qwen", {"provider": "qwen", "model": "qwen-vl-max", "api_key": "sk-abcdefghijklmnop1234"}, S)[0] == 200
    c = call(srv, "GET", "/api/models/config", None, S)[1]
    assert c["stored"] and c["routes"]["grade"] == ["qwen"]
    m = c["models"][0]
    assert m["api_key"] == "sk-a…1234" and "abcdefgh" not in json.dumps(c)              # 密钥不回传明文
    # 留空 api_key 表示保留原密钥
    call(srv, "PUT", "/api/models/config/models/qwen", {"provider": "qwen", "model": "qwen-vl-plus", "api_key": ""}, S)
    assert call(srv, "GET", "/api/models/config", None, S)[1]["models"][0]["has_key"]
    call(srv, "PUT", "/api/models/config/models/ds", {"provider": "deepseek", "model": "deepseek-chat", "api_key": "${DEEPSEEK_API_KEY}", "vision": False}, S)
    assert call(srv, "PUT", "/api/models/config/routes", {"solve": ["ds", "qwen"], "grade": ["qwen"]}, S)[0] == 200
    assert call(srv, "GET", "/api/config")[1]["models"]["solve"] == ["ds", "qwen"]
    assert call(srv, "PUT", "/api/models/config/routes", {"solve": ["nope"]}, S)[0] == 400
    call(srv, "DELETE", "/api/models/config/models/ds", None, S)
    assert call(srv, "GET", "/api/models/config", None, S)[1]["routes"]["solve"] == ["qwen"]
    assert call(srv, "PUT", "/api/models/config/models/x", {"provider": "qwen"}, world["A"])[0] == 403
    # 清空，回到离线模式，避免影响其他测试
    call(srv, "DELETE", "/api/models/config/models/qwen", None, S)
    assert call(srv, "GET", "/api/config")[1]["ai"] is False


def test_system_settings_and_audit(srv, world):
    S = world["S"]
    s, d = call(srv, "PUT", "/api/platform/system", {"allow_register_teacher": False, "site_name": "测试站"}, S)
    assert s == 200 and d["allow_register_teacher"] is False
    cfg = call(srv, "GET", "/api/config")[1]
    assert cfg["site_name"] == "测试站" and cfg["register"]["teacher"] is False
    assert call(srv, "POST", "/api/auth/register", {"role": "teacher", "code": "X", "login": "tt9", "password": "123456", "name": "x"})[0] == 400
    call(srv, "PUT", "/api/platform/system", {"allow_register_teacher": True}, S)
    logs = call(srv, "GET", "/api/platform/audit", None, S)[1]
    acts = {r["action"] for r in logs["rows"]}
    assert {"system_update", "model_save", "user_update"} <= acts
    assert call(srv, "GET", "/api/platform/audit?failed=1", None, S)[1]["total"] >= 1   # 登录失败有记录
    st = call(srv, "GET", "/api/platform/status", None, S)[1]
    assert st["db_bytes"] > 0 and "queue" in st
    assert call(srv, "GET", "/api/platform/status", None, world["T"])[0] == 403


# ---------------------------------------------------------------- 学校管理员端
def _cls(srv, A, name, grade="高一"):
    s, d = call(srv, "POST", "/api/school/classes", {"name": name, "grade": grade}, A)
    assert s == 200, d
    return d["id"]


def test_class_name_unique_and_grade_clearable(srv, world):
    A = world["A"]
    cid = _cls(srv, A, "唯一测试班")
    assert call(srv, "POST", "/api/school/classes", {"name": " 唯一测试班 "}, A)[0] == 400
    assert call(srv, "PATCH", f"/api/school/classes/{cid}", {"grade": ""}, A)[0] == 200
    c = [x for x in call(srv, "GET", "/api/school/classes", None, A)[1] if x["id"] == cid][0]
    assert c["grade"] == ""


def test_import_does_not_steal_students_from_other_class(srv, world):
    A, T = world["A"], world["T"]
    other = _cls(srv, A, "导入冲突班")
    mine = call(srv, "GET", "/api/teacher/classes", None, T)[1][0]["id"]
    # 202601 李明 属于演示班；教师导入到演示班之外不可能，这里用管理员导入到另一个班
    r = call(srv, "POST", f"/api/school/classes/{other}/students/import", {"text": "202601,李明\n209901,新同学"}, A)[1]
    assert r["added"] == 1 and r["moved"] == 0 and r["conflicts"][0]["student_no"] == "202601"
    st = call(srv, "GET", "/api/school/students?q=202601", None, A)[1]["rows"][0]
    assert st["class_id"] == mine                                   # 没有被转走
    r = call(srv, "POST", f"/api/school/classes/{other}/students/import", {"text": "202601,李明", "move": True}, A)[1]
    assert r["moved"] == 1
    call(srv, "PATCH", f"/api/school/students/{st['id']}", {"class_id": mine}, A)  # 还原
    # 教师导入时即使传 move 也不会转班
    r = call(srv, "POST", f"/api/classes/{mine}/students/import", {"text": "209901,新同学", "move": True}, T)[1]
    assert r["moved"] == 0 and len(r["conflicts"]) == 1


def test_delete_class_requires_moving_students(srv, world):
    A = world["A"]
    src, dst = _cls(srv, A, "待删除班"), _cls(srv, A, "接收班")
    call(srv, "POST", f"/api/school/classes/{src}/students/import", {"text": "208801,甲\n208802,乙"}, A)
    s, d = call(srv, "DELETE", f"/api/school/classes/{src}", None, A)
    assert s == 400 and "2 名学生" in d["detail"]
    s, d = call(srv, "DELETE", f"/api/school/classes/{src}", {"move_to": dst}, A)
    assert s == 200 and d["moved"] == 2
    rows = call(srv, "GET", f"/api/school/students?class_id={dst}", None, A)[1]["rows"]
    assert {r["student_no"] for r in rows} >= {"208801", "208802"}


def test_student_management(srv, world):
    A = world["A"]
    cid = _cls(srv, A, "学生管理班")
    s, d = call(srv, "POST", "/api/school/students", {"student_no": "207701", "name": "丙", "class_id": cid}, A)
    assert s == 200
    stid = d["id"]
    assert call(srv, "POST", "/api/school/students", {"student_no": "207701", "name": "丁", "class_id": cid}, A)[0] == 400
    assert call(srv, "PATCH", f"/api/school/students/{stid}", {"name": "丙二", "student_no": "207702"}, A)[0] == 200
    row = call(srv, "GET", "/api/school/students?q=207702", None, A)[1]["rows"][0]
    assert row["name"] == "丙二"
    assert call(srv, "DELETE", f"/api/school/students/{stid}", None, A)[0] == 200
    # 有答卷的学生不能删除；可以停用账号
    lm = call(srv, "GET", "/api/school/students?q=202603", None, A)[1]["rows"][0]
    assert call(srv, "DELETE", f"/api/school/students/{lm['id']}", None, A)[0] == 400
    assert call(srv, "PATCH", f"/api/school/students/{lm['id']}", {"account_status": "disabled"}, A)[0] == 200
    assert call(srv, "POST", "/api/auth/login", {"login": lm["login"], "password": "demo123"})[0] == 401
    call(srv, "PATCH", f"/api/school/students/{lm['id']}", {"account_status": "active"}, A)
    assert call(srv, "POST", f"/api/school/users/{lm['user_id']}/password", {"password": "stu12345"}, A)[0] == 200
    assert call(srv, "POST", "/api/auth/login", {"login": lm["login"], "password": "stu12345"})[0] == 200
    assert call(srv, "GET", "/api/school/students", None, world["T"])[0] == 403


def test_teacher_create_and_transfer_exams(srv, world):
    A = world["A"]
    s, d = call(srv, "POST", "/api/school/teachers", {"login": "t_new_admin", "password": "123456", "name": "钱老师", "phone": "13800000000"}, A)
    assert s == 200
    new_id = d["id"]
    teachers = call(srv, "GET", "/api/school/teachers", None, A)[1]
    owner = [t for t in teachers if t["login"] == "demo_teacher"][0]
    n = owner["exams"]
    assert n >= 1
    exams = call(srv, "GET", f"/api/school/teachers/{owner['id']}/exams", None, A)[1]
    assert call(srv, "POST", f"/api/school/teachers/{owner['id']}/transfer", {"to": owner["id"]}, A)[0] == 400
    s, d = call(srv, "POST", f"/api/school/teachers/{owner['id']}/transfer", {"to": new_id, "exam_ids": [exams[0]["id"]]}, A)
    assert s == 200 and d["moved"] == 1
    NT = call(srv, "POST", "/api/auth/login", {"login": "t_new_admin", "password": "123456"})[1]["token"]
    assert call(srv, "GET", f"/api/exams/{exams[0]['id']}", None, NT)[1]["can_edit"] is True
    call(srv, "POST", f"/api/school/teachers/{new_id}/transfer", {"to": owner["id"]}, A)       # 还原
    # 分配班级去重
    cid = call(srv, "GET", "/api/school/classes", None, A)[1][0]["id"]
    call(srv, "PATCH", f"/api/school/teachers/{new_id}", {"classes": [{"class_id": cid, "subject": "化学"}, {"class_id": cid, "subject": "x"}]}, A)
    t = [x for x in call(srv, "GET", "/api/school/teachers", None, A)[1] if x["id"] == new_id][0]
    assert len(t["classes"]) == 1


def test_overview_weighted_and_school_audit(srv, world):
    A = world["A"]
    d = call(srv, "GET", "/api/school/overview", None, A)[1]
    assert "todo" in d and d["graded"] >= 1 and 0 <= (d["avg_rate"] or 0) <= 1
    assert call(srv, "GET", "/api/school/overview?days=30&subject=%E6%95%B0%E5%AD%A6", None, A)[0] == 200
    logs = call(srv, "GET", "/api/school/audit", None, A)[1]
    assert logs["total"] >= 1 and all(r["school_id"] == d["school"]["id"] for r in logs["rows"])


def test_security_patches_audit_isolation_and_usage_scope(srv, world):
    S, A = world["S"], world["A"]
    sid = call(srv, "GET", "/api/school/overview", None, A)[1]["school"]["id"]
    # 平台管理员进入学校会产生 school_enter 日志，但学校管理员不能看到平台侧操作日志
    assert call(srv, "POST", f"/api/platform/schools/{sid}/enter", {}, S)[0] == 200
    logs = call(srv, "GET", "/api/school/audit", None, A)[1]
    assert all(r["action"] != "school_enter" for r in logs["rows"])
    filtered = call(srv, "GET", "/api/school/audit?action=school_enter", None, A)[1]
    assert filtered["total"] == 0 and filtered["rows"] == []
    # 平台管理员带 X-School 代管学校查看模型用量时，应按该校视角返回（不含全平台 by_school）
    u_act = call(srv, "GET", "/api/models/usage?days=30", None, S, {"X-School": str(sid)})[1]
    assert u_act["by_school"] == []


def test_security_patches_model_config_headers_ssrf_and_key_exfil(srv, world):
    S = world["S"]
    # 拒绝非法协议与云元数据地址
    assert call(srv, "PUT", "/api/models/config/models/bad1",
                {"provider": "openai", "model": "gpt-4o", "base_url": "file:///etc/passwd", "api_key": "sk-test"}, S)[0] == 400
    assert call(srv, "PUT", "/api/models/config/models/bad2",
                {"provider": "openai", "model": "gpt-4o", "base_url": "http://169.254.169.254/latest", "api_key": "sk-test"}, S)[0] == 400
    # 保存带 headers 的模型后，不传 headers 再次编辑应保留原有 headers
    assert call(srv, "PUT", "/api/models/config/models/sec-m",
                {"provider": "openai", "model": "gpt-4o", "base_url": "https://api.example.com/v1",
                 "api_key": "sk-secret-1234567890", "headers": {"User-Agent": "custom-ua"}}, S)[0] == 200
    assert call(srv, "PUT", "/api/models/config/models/sec-m",
                {"provider": "openai", "model": "gpt-4o", "base_url": "https://api.example.com/v1", "note": "updated"}, S)[0] == 200
    cfg = call(srv, "GET", "/api/models/config", None, S)[1]
    m = [x for x in cfg["models"] if x["name"] == "sec-m"][0]
    # v0.9.1：请求头的值加密保存，接口只返回“已加密保存”占位，不回传原文
    assert list(m["headers"]) == ["User-Agent"] and "custom-ua" not in json.dumps(cfg)
    # 修改 base_url 且留空 api_key 时拒绝复用旧密钥（防止草稿测试或编辑将加密密钥外带）
    assert call(srv, "POST", "/api/models/test",
                {"draft": {"name": "sec-m", "provider": "openai", "model": "gpt-4o", "base_url": "https://evil.example.com/v1"}}, S)[0] == 400
    assert call(srv, "PUT", "/api/models/config/models/sec-m",
                {"provider": "openai", "model": "gpt-4o", "base_url": "https://evil.example.com/v1"}, S)[0] == 400
    call(srv, "DELETE", "/api/models/config/models/sec-m", None, S)


def test_security_patches_transfer_import_sync_and_login_ratelimit(srv, world):
    A = world["A"]
    teachers = call(srv, "GET", "/api/school/teachers", None, A)[1]
    owner = [t for t in teachers if t["login"] == "demo_teacher"][0]
    other = [t for t in teachers if t["role"] == "teacher" and t["id"] != owner["id"]][0]
    # exam_ids 为空列表或字符串必须报错，不能把全部考试误移交
    assert call(srv, "POST", f"/api/school/teachers/{owner['id']}/transfer", {"to": other["id"], "exam_ids": []}, A)[0] == 400
    assert call(srv, "POST", f"/api/school/teachers/{owner['id']}/transfer", {"to": other["id"], "exam_ids": "12"}, A)[0] == 400
    # students/move 传非列表报错
    cid = call(srv, "GET", "/api/school/classes", None, A)[1][0]["id"]
    assert call(srv, "POST", "/api/school/students/move", {"class_id": cid, "ids": "12"}, A)[0] == 400
    # 导入更新已注册学生姓名时，同步更新 users.name
    st = call(srv, "GET", "/api/school/students?q=202601", None, A)[1]["rows"][0]
    old_name = st["name"]
    assert call(srv, "POST", f"/api/school/classes/{st['class_id']}/students/import", {"text": f"202601,{old_name}改"}, A)[0] == 200
    st_tok = call(srv, "POST", "/api/auth/login", {"login": st["login"], "password": "demo123"})[1]["token"]
    assert call(srv, "GET", "/api/auth/me", None, st_tok)[1]["name"] == f"{old_name}改"
    call(srv, "POST", f"/api/school/classes/{st['class_id']}/students/import", {"text": f"202601,{old_name}"}, A)  # 还原
    # 登录失败次数超限触发 429
    for _ in range(10):
        assert call(srv, "POST", "/api/auth/login", {"login": "ratelimit_user", "password": "wrong"})[0] == 401
    assert call(srv, "POST", "/api/auth/login", {"login": "ratelimit_user", "password": "wrong"})[0] == 429

# ---------------------------------------------------------------- 教师端
def _subs(srv, tok, eid):
    return call(srv, "GET", f"/api/exams/{eid}/submissions", None, tok)[1]


def _multipart(srv, tok, path, files, fields=None):
    import uuid
    bd = uuid.uuid4().hex
    chunks = []
    for k, v in (fields or {}).items():
        chunks.append(f'--{bd}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    for name, data in files:
        chunks.append(f'--{bd}\r\nContent-Disposition: form-data; name="files"; filename="{name}"\r\nContent-Type: application/pdf\r\n\r\n'.encode() + data + b"\r\n")
    chunks.append(f"--{bd}--\r\n".encode())
    req = urllib.request.Request(srv + path, data=b"".join(chunks), method="POST",
                                 headers={"Authorization": "Bearer " + tok, "Content-Type": f"multipart/form-data; boundary={bd}"})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def _pdf(n):
    import io
    from PIL import Image
    pages = [Image.new("RGB", (400, 560), "white") for _ in range(n)]
    buf = io.BytesIO()
    pages[0].save(buf, "PDF", save_all=True, append_images=pages[1:])
    return buf.getvalue()


def test_review_step_scores_feedback_and_marks(srv, world):
    T = world["T"]
    eb = [e for e in world["exams"] if e["kind"] == "B"][0]
    sub = [s for s in _subs(srv, T, eb["id"]) if s["status"] == "done"][0]
    p = call(srv, "GET", f"/api/submissions/{sub['id']}", None, T)[1]
    qmap = {q["qno"]: q for q in p["questions"]}
    it = next(i for i in p["items"] if qmap[i["qno"]]["qtype"] == "solve" and qmap[i["qno"]].get("rubric"))
    rub = qmap[it["qno"]]["rubric"]
    steps = [0] * len(rub)
    r = call(srv, "PATCH", f"/api/submissions/{sub['id']}", {"items": [{"id": it["id"], "step_scores": steps, "feedback": "第一步就错了"}]}, T)
    assert r[0] == 200, r
    p2 = call(srv, "GET", f"/api/submissions/{sub['id']}", None, T)[1]
    it2 = next(i for i in p2["items"] if i["id"] == it["id"])
    assert it2["score"] == 0 and it2["feedback"] == "第一步就错了" and it2["reviewed"]
    assert not any(m["type"] == "check" for m in it2["marks"])                 # 卷面不再有对勾
    assert any(m["type"] == "score" and m["text"] == "0" for m in it2["marks"])
    full = [r_["score"] for r_ in rub]
    call(srv, "PATCH", f"/api/submissions/{sub['id']}", {"items": [{"id": it["id"], "step_scores": full}]}, T)
    it3 = next(i for i in call(srv, "GET", f"/api/submissions/{sub['id']}", None, T)[1]["items"] if i["id"] == it["id"])
    assert it3["correct"] and not any(m["type"] in ("cross", "half", "wave") for m in it3["marks"])
    assert call(srv, "PATCH", f"/api/submissions/{sub['id']}", {"items": [{"id": it["id"], "step_scores": [1]}]}, T)[0] in (200, 400)
    # 家长视角能看到评语
    assert call(srv, "PATCH", f"/api/submissions/{sub['id']}", {"items": [{"id": it["id"], "feedback": "很好"}]}, world["T2"])[0] == 403


def test_duplicates_coverage_and_stats_dedupe(srv, world):
    T = world["T"]
    ea = [e for e in world["exams"] if e["kind"] == "A"][0]
    subs = [s for s in _subs(srv, T, ea["id"]) if s["status"] == "done" and s["student_id"]]
    a, b = subs[0], subs[1]
    before = call(srv, "GET", f"/api/exams/{ea['id']}/stats", None, T)[1]["count"]
    r = call(srv, "PATCH", f"/api/submissions/{b['id']}", {"student_id": a["student_id"]}, T)[1]
    assert r.get("duplicates") == [a["id"]]
    cov = call(srv, "GET", f"/api/exams/{ea['id']}/coverage", None, T)[1]
    assert cov["duplicates"] and cov["expected"] >= cov["submitted"]
    assert any(m["id"] == b["student_id"] for m in cov["missing"])
    flags = {s["id"]: s for s in _subs(srv, T, ea["id"])}
    assert flags[a["id"]]["dup"] and flags[a["id"]]["dup_old"] and not flags[b["id"]]["dup_old"]
    assert call(srv, "GET", f"/api/exams/{ea['id']}/stats", None, T)[1]["count"] == before - 1   # 重复的只计一份
    call(srv, "PATCH", f"/api/submissions/{b['id']}", {"student_id": b["student_id"]}, T)        # 还原


def test_batch_publish_unpublish_and_retry(srv, world):
    T = world["T"]
    ea = [e for e in world["exams"] if e["kind"] == "A"][0]
    ids = [s["id"] for s in _subs(srv, T, ea["id"]) if s["status"] == "done"][:2]
    r = call(srv, "POST", f"/api/exams/{ea['id']}/publish", {"ids": ids, "unpublish": True}, T)[1]
    assert r["unpublished"] >= 1
    assert all(not s["published"] for s in _subs(srv, T, ea["id"]) if s["id"] in ids)
    call(srv, "POST", f"/api/exams/{ea['id']}/publish", {"ids": ids}, T)
    assert all(s["published"] for s in _subs(srv, T, ea["id"]) if s["id"] in ids and s["student_id"])
    assert call(srv, "POST", f"/api/exams/{ea['id']}/regrade", {"scope": "failed"}, T)[1]["queued"] == 0
    assert call(srv, "POST", f"/api/exams/{ea['id']}/regrade", {"scope": "all"}, world["T2"])[0] == 403


def test_exam_edit_split_and_sheet_checks(srv, world):
    T = world["T"]
    cls = call(srv, "GET", "/api/teacher/classes", None, T)[1][0]
    s, d = call(srv, "POST", "/api/exams", {"title": "拆页测试", "subject": "信息技术", "kind": "A", "class_ids": [cls["id"]],
                                          "layout": {"choice": 4, "multi": 0, "fill": 0, "solve": [230, 230, 230]}}, T)
    assert s == 200
    eid = d["id"]
    e = call(srv, "GET", f"/api/exams/{eid}", None, T)[1]
    assert e["subject"] == "信息技术"
    n = len(e["pages"])
    assert n >= 2
    s, d = _multipart(srv, T, f"/api/exams/{eid}/submissions", [("多扫一页.pdf", _pdf(n * 2 + 1))])
    assert s == 400 and "不能整除" in d["detail"]
    s, d = _multipart(srv, T, f"/api/exams/{eid}/submissions", [("整份.pdf", _pdf(n + 1))], {"split": "single"})
    assert s == 200 and len(d["created"]) == 1
    s, d = _multipart(srv, T, f"/api/exams/{eid}/submissions", [("两人.pdf", _pdf(n * 2))])
    assert s == 200 and len(d["created"]) == 2
    assert call(srv, "PATCH", f"/api/exams/{eid}", {"title": "拆页测试（改）"}, T)[0] == 200
    assert call(srv, "GET", f"/api/exams/{eid}", None, T)[1]["title"] == "拆页测试（改）"
    assert call(srv, "DELETE", f"/api/exams/{eid}", None, T)[0] == 200


def test_teacher_class_maintenance(srv, world):
    A = world["A"]
    s, d = call(srv, "POST", "/api/school/teachers", {"login": "t_cls", "password": "123456", "name": "孙老师"}, A)
    tid = d["id"]
    TT = call(srv, "POST", "/api/auth/login", {"login": "t_cls", "password": "123456"})[1]["token"]
    cid = _cls(srv, A, "教师维护班")
    code = [c for c in call(srv, "GET", "/api/school/classes", None, A)[1] if c["id"] == cid][0]["invite_code"]
    call(srv, "PATCH", f"/api/school/teachers/{tid}", {"classes": [{"class_id": cid, "subject": "数学"}]}, A)
    # 科任老师，不能导入或修改名单
    assert call(srv, "POST", f"/api/classes/{cid}/students/import", {"text": "206601,误导入"}, TT)[0] == 403
    # 管理员设为班主任后可管理名单
    assert call(srv, "PATCH", f"/api/school/classes/{cid}", {"head_teacher_id": tid}, A)[0] == 200
    assert call(srv, "POST", f"/api/classes/{cid}/students/import", {"text": "206601,误导入"}, TT)[0] == 200
    st = [x for x in call(srv, "GET", f"/api/classes/{cid}", None, TT)[1]["students"] if x["student_no"] == "206601"][0]
    assert st["bind_code"]
    assert call(srv, "PATCH", f"/api/classes/{cid}/students/{st['id']}", {"name": "改名后"}, TT)[0] == 200
    assert call(srv, "DELETE", f"/api/classes/{cid}/students/{st['id']}", None, TT)[0] == 200
    # 无名单时下载“每人一份”答题卡给出明确提示
    s, d = call(srv, "POST", "/api/exams", {"title": "空班考试", "kind": "A", "class_ids": [cid]}, TT)
    req = urllib.request.Request(srv + f"/api/exams/{d['id']}/sheet.pdf?students=1", headers={"Authorization": "Bearer " + TT})
    try:
        urllib.request.urlopen(req)
        assert False, "应该报错"
    except urllib.error.HTTPError as e:
        assert e.code == 400 and "名单" in json.loads(e.read())["detail"]
    # v1.0.3：老师不能自行退出班级；管理员取消班主任后他仍是数学任课，调离后才失去访问
    assert call(srv, "POST", f"/api/teacher/classes/{cid}/leave", None, TT)[0] == 403
    assert call(srv, "PATCH", f"/api/school/classes/{cid}", {"head_teacher_id": None}, A)[0] == 200
    assert call(srv, "GET", f"/api/classes/{cid}", None, TT)[0] == 200
    assert call(srv, "PATCH", f"/api/school/teachers/{tid}", {"classes": []}, A)[0] == 200
    assert call(srv, "GET", f"/api/classes/{cid}", None, TT)[0] == 403


def test_teacher_multi_role_head_vs_subject_and_joint_exam(srv, world):
    """同一教师在 A 班为班主任+数学，在 B 班为数学科任：验证唯一班主任、名单/绑定码隔离、学科/全科视图与联考跨班隔离。"""
    A = world["A"]
    c1, c2 = _cls(srv, A, "多重身份1班"), _cls(srv, A, "多重身份2班")
    call(srv, "POST", f"/api/school/classes/{c1}/students/import", {"text": "205101,一班甲"}, A)
    call(srv, "POST", f"/api/school/classes/{c2}/students/import", {"text": "205201,二班乙"}, A)
    st1 = call(srv, "GET", "/api/school/students?q=205101", None, A)[1]["rows"][0]
    st2 = call(srv, "GET", "/api/school/students?q=205201", None, A)[1]["rows"][0]

    # 创建两位教师：tm1（c1 班主任+数学，c2 数学科任）、tp1（c1/c2 物理科任）
    t1_id = call(srv, "POST", "/api/school/teachers", {
        "login": "t_multi1", "password": "123456", "name": "周数学",
        "classes": [{"class_id": c1, "subject": "数学", "is_head": True}, {"class_id": c2, "subject": "数学", "is_head": False}],
    }, A)[1]["id"]
    t2_id = call(srv, "POST", "/api/school/teachers", {
        "login": "t_multi2", "password": "123456", "name": "吴物理",
        "classes": [{"class_id": c1, "subject": "物理", "is_head": False}, {"class_id": c2, "subject": "物理", "is_head": False}],
    }, A)[1]["id"]
    T1 = call(srv, "POST", "/api/auth/login", {"login": "t_multi1", "password": "123456"})[1]["token"]
    T2 = call(srv, "POST", "/api/auth/login", {"login": "t_multi2", "password": "123456"})[1]["token"]

    # 每班最多 1 位班主任：把 c1 班主任改指给 t2 再改回 t1，确认原班主任被自动替换
    assert call(srv, "PATCH", f"/api/school/classes/{c1}", {"head_teacher_id": t2_id}, A)[0] == 200
    c1_info = [x for x in call(srv, "GET", "/api/school/classes", None, A)[1] if x["id"] == c1][0]
    assert c1_info["head_teacher"]["id"] == t2_id
    assert sum(1 for x in c1_info["teachers"] if x["is_head"]) == 1
    assert call(srv, "PATCH", f"/api/school/classes/{c1}", {"head_teacher_id": t1_id}, A)[0] == 200

    # 名单与家长绑定码隔离：T1 在 c1（班主任）可见且可重置，在 c2（科任）看不到且不可重置
    d1 = call(srv, "GET", f"/api/classes/{c1}", None, T1)[1]
    d2 = call(srv, "GET", f"/api/classes/{c2}", None, T1)[1]
    assert d1["can_manage"] is True and d1["is_head"] is True and d1["students"][0]["bind_code"]
    assert d2["can_manage"] is False and d2["is_head"] is False and d2["students"][0]["bind_code"] == ""
    assert call(srv, "POST", f"/api/students/{st1['id']}/bind-code/reset", None, T1)[0] == 200
    assert call(srv, "POST", f"/api/students/{st2['id']}/bind-code/reset", None, T1)[0] == 403

    # 跨班物理联考（T2 出卷，覆盖 c1 + c2）与 c2 单独物理考试
    pe_joint = call(srv, "POST", "/api/exams", {"title": "物理联考", "subject": "物理", "kind": "A", "class_ids": [c1, c2]}, T2)[1]["id"]
    pe_c2 = call(srv, "POST", "/api/exams", {"title": "二班物理", "subject": "物理", "kind": "A", "class_ids": [c2]}, T2)[1]["id"]
    # v1.1 T5：T1 在 c2 是数学科任，c2 在他的负责年级内：c2 物理考试、物理联考都能只读查看（全科），但不能改
    d_c2 = call(srv, "GET", f"/api/exams/{pe_c2}", None, T1)
    assert d_c2[0] == 200 and d_c2[1]["can_edit"] is False
    assert call(srv, "PATCH", f"/api/exams/{pe_c2}", {"title": "x"}, T1)[0] == 403
    assert call(srv, "GET", f"/api/exams/{pe_joint}", None, T1)[0] == 200
    roster = call(srv, "GET", f"/api/exams/{pe_joint}/roster", None, T1)[1]
    assert {r["student_no"] for r in roster} >= {"205101"}
    # 学生学情档案范围：T1 看 c1 学生（班主任）、c2 学生（同年级）都是全科；只有班主任视角可管理
    p1 = call(srv, "GET", f"/api/students/{st1['id']}/profile", None, T1)[1]
    p2 = call(srv, "GET", f"/api/students/{st2['id']}/profile", None, T1)[1]
    assert p1["is_head"] is True and p1["scope_subjects"] is None
    assert p2["is_head"] is False and p2["scope_subjects"] is None and "只读" in p2["scope_label"]
    # 同班同科老师可读：新增 c2 另一位数学老师 T3，可读 T1 在 c2 出的数学考试；空学科老师 T4 不可读
    me_c2 = call(srv, "POST", "/api/exams", {"title": "二班数学", "subject": "数学", "kind": "A", "class_ids": [c2]}, T1)[1]["id"]
    call(srv, "POST", "/api/school/teachers", {
        "login": "t_math_co", "password": "123456", "name": "郑数学",
        "classes": [{"class_id": c2, "subject": "数学", "is_head": False}],
    }, A)
    call(srv, "POST", "/api/school/teachers", {
        "login": "t_nosubj", "password": "123456", "name": "空学科",
        "classes": [{"class_id": c2, "subject": "", "is_head": False}],
    }, A)
    T3 = call(srv, "POST", "/api/auth/login", {"login": "t_math_co", "password": "123456"})[1]["token"]
    T4 = call(srv, "POST", "/api/auth/login", {"login": "t_nosubj", "password": "123456"})[1]["token"]
    # v1.1 T5：在 c2 任教的老师（不论学科，没填学科也一样）都能只读查看 c2 的全部考试
    assert call(srv, "GET", f"/api/exams/{me_c2}", None, T3)[0] == 200
    assert call(srv, "GET", f"/api/exams/{pe_c2}", None, T3)[0] == 200
    assert call(srv, "GET", f"/api/exams/{me_c2}", None, T4)[0] == 200
    assert call(srv, "PATCH", f"/api/exams/{me_c2}", {"title": "x"}, T4)[0] == 403


def test_exam_stats_per_class(srv, world):
    T = world["T"]
    ea = [e for e in world["exams"] if e["kind"] == "A"][0]
    s = call(srv, "GET", f"/api/exams/{ea['id']}/stats", None, T)[1]
    assert "classes" in s and s["classes"] and "excellent_rate" in s
    cid = s["classes"][0]["class_id"]
    s2 = call(srv, "GET", f"/api/exams/{ea['id']}/stats?class_id={cid}", None, T)[1]
    assert s2["class_id"] == cid and s2["count"] <= s["count"]


# ---------------------------------------------------------------- v0.7 组织架构与多岗位 RBAC
def test_v07_school_hierarchy_and_division_grade_subject_lead(srv, world):
    """验证学部自动推断、校长/学部负责人/年级负责人/备课组长四层隔离及跨年级联考过滤。"""
    A = world["A"]
    # 1. 创建跨越高中（高三、高二）与初中（初二）的班级，验证学部自动推断
    s, c_g3 = call(srv, "POST", "/api/school/classes", {"name": "v07高三A班", "grade": "高三"}, A)
    s2, c_g2 = call(srv, "POST", "/api/school/classes", {"name": "v07高二A班", "grade": "高二"}, A)
    s3, c_j2 = call(srv, "POST", "/api/school/classes", {"name": "v07初二A班", "grade": "初二"}, A)
    s4, c_p5 = call(srv, "POST", "/api/school/classes", {"name": "v07五年级A班", "grade": "五年级"}, A)
    assert (s, s2, s3, s4) == (200, 200, 200, 200)
    cls_map = {c["id"]: c for c in call(srv, "GET", "/api/school/classes", None, A)[1]}
    assert cls_map[c_g3["id"]]["division"] == "高中"
    assert cls_map[c_g2["id"]]["division"] == "高中"
    assert cls_map[c_j2["id"]]["division"] == "初中"
    assert cls_map[c_p5["id"]]["division"] == "小学"

    # 导入各班学生
    call(srv, "POST", f"/api/school/classes/{c_g3['id']}/students/import", {"text": "207301,高三生"}, A)
    call(srv, "POST", f"/api/school/classes/{c_g2['id']}/students/import", {"text": "207201,高二生"}, A)
    call(srv, "POST", f"/api/school/classes/{c_j2['id']}/students/import", {"text": "207101,初二生"}, A)
    st_g3 = call(srv, "GET", "/api/school/students?q=207301", None, A)[1]["rows"][0]
    st_j2 = call(srv, "GET", "/api/school/students?q=207101", None, A)[1]["rows"][0]

    # 创建一名普通出卷教师（带高三、高二、初二）并分别创建数学/物理及跨年级联考
    t_ex_id = call(srv, "POST", "/api/school/teachers", {
        "login": "v07_ex_t", "password": "123456", "name": "出卷师",
        "classes": [
            {"class_id": c_g3["id"], "subject": "数学"},
            {"class_id": c_g2["id"], "subject": "数学"},
            {"class_id": c_j2["id"], "subject": "数学"},
        ],
    }, A)[1]["id"]
    TE = call(srv, "POST", "/api/auth/login", {"login": "v07_ex_t", "password": "123456"})[1]["token"]
    ex_g3_math = call(srv, "POST", "/api/exams", {"title": "v07高三数学", "subject": "数学", "kind": "A", "class_ids": [c_g3["id"]]}, TE)[1]["id"]
    ex_g3_phys = call(srv, "POST", "/api/exams", {"title": "v07高三物理", "subject": "物理", "kind": "A", "class_ids": [c_g3["id"]]}, TE)[1]["id"]
    ex_g2_math = call(srv, "POST", "/api/exams", {"title": "v07高二数学", "subject": "数学", "kind": "A", "class_ids": [c_g2["id"]]}, TE)[1]["id"]
    ex_j2_math = call(srv, "POST", "/api/exams", {"title": "v07初二数学", "subject": "数学", "kind": "A", "class_ids": [c_j2["id"]]}, TE)[1]["id"]
    ex_joint = call(srv, "POST", "/api/exams", {
        "title": "v07跨学部年级联考", "subject": "数学", "kind": "A",
        "class_ids": [c_g3["id"], c_g2["id"], c_j2["id"]],
    }, TE)[1]["id"]

    # 2. 创建并任命三位负责人（通过教师账号提拔，暂不分配任教班级以测试纯管理视角）
    div_uid = call(srv, "POST", "/api/school/teachers", {"login": "v07_div_hs", "password": "123456", "name": "高中部主任"}, A)[1]["id"]
    gr_uid = call(srv, "POST", "/api/school/teachers", {"login": "v07_gr_g3", "password": "123456", "name": "高三年级长"}, A)[1]["id"]
    sl_uid = call(srv, "POST", "/api/school/teachers", {"login": "v07_sl_g3m", "password": "123456", "name": "高三数学备课组长"}, A)[1]["id"]
    assert call(srv, "PUT", f"/api/school/staff/{div_uid}/roles", {"roles": [{"role_type": "division_head", "division": "高中"}]}, A)[0] == 200
    assert call(srv, "PUT", f"/api/school/staff/{gr_uid}/roles", {"roles": [{"role_type": "grade_head", "division": "高中", "grade": "高三"}]}, A)[0] == 200
    assert call(srv, "PUT", f"/api/school/staff/{sl_uid}/roles", {"roles": [{"role_type": "subject_lead", "division": "高中", "grade": "高三", "subject": "数学"}]}, A)[0] == 200

    DIV = call(srv, "POST", "/api/auth/login", {"login": "v07_div_hs", "password": "123456"})[1]["token"]
    GR = call(srv, "POST", "/api/auth/login", {"login": "v07_gr_g3", "password": "123456"})[1]["token"]
    SL = call(srv, "POST", "/api/auth/login", {"login": "v07_sl_g3m", "password": "123456"})[1]["token"]

    # 3. 验证高中部负责人（division_head）
    ov_div = call(srv, "GET", "/api/school/overview", None, DIV)[1]
    assert ov_div["school"]["teacher_code"] == "" and ov_div["can_manage_classes"] is True
    assert call(srv, "POST", "/api/school/teacher-code/reset", {}, DIV)[0] == 403
    st_, du = call(srv, "GET", "/api/models/usage", None, DIV)          # v1.1 T14：学部负责人只看本学部用量
    assert st_ == 200 and du["division_only"]
    # 只能管理高中班级，不可建初中班或修改初中学生
    assert call(srv, "POST", "/api/school/classes", {"name": "v07高中部自建班", "grade": "高一"}, DIV)[0] == 200
    assert call(srv, "POST", "/api/school/classes", {"name": "v07越权初中班", "grade": "初一", "division": "初中"}, DIV)[0] == 403
    assert call(srv, "PATCH", f"/api/school/classes/{c_j2['id']}", {"name": "越权改名"}, DIV)[0] == 403
    assert call(srv, "PATCH", f"/api/school/students/{st_j2['id']}", {"name": "越权改生"}, DIV)[0] == 403
    # 可任命本学部下的年级负责人，但不可任命初中或校长/学部负责人
    assert call(srv, "PUT", f"/api/school/staff/{gr_uid}/roles", {"roles": [{"role_type": "grade_head", "division": "高中", "grade": "高三"}]}, DIV)[0] == 200
    assert call(srv, "PUT", f"/api/school/staff/{gr_uid}/roles", {"roles": [{"role_type": "grade_head", "division": "初中", "grade": "初二"}]}, DIV)[0] == 403
    assert call(srv, "PUT", f"/api/school/staff/{gr_uid}/roles", {"roles": [{"role_type": "division_head", "division": "高中"}]}, DIV)[0] == 403
    assert call(srv, "PUT", f"/api/school/staff/{gr_uid}/roles", {"roles": [{"role_type": "principal"}]}, DIV)[0] == 403
    # 联考花名册只见高中（高三+高二），不见初二；不可查看初二单考
    assert call(srv, "GET", f"/api/exams/{ex_j2_math}", None, DIV)[0] == 403
    assert call(srv, "GET", f"/api/exams/{ex_g3_phys}", None, DIV)[0] == 200
    div_roster = call(srv, "GET", f"/api/exams/{ex_joint}/roster", None, DIV)[1]
    assert {r["student_no"] for r in div_roster} == {"207301", "207201"}

    # 4. 验证高三年级负责人（v1.1 T5：班级、职务只读；可以修改本年级学生，能看本年级敏感字段）
    ov_gr = call(srv, "GET", "/api/school/overview", None, GR)[1]
    assert ov_gr["can_manage_classes"] is False and ov_gr["school"]["teacher_code"] == ""
    gr_classes = call(srv, "GET", "/api/school/classes", None, GR)[1]
    assert all(c["grade"] == "高三" and c["invite_code"] == "" for c in gr_classes)
    gr_students = call(srv, "GET", "/api/school/students", None, GR)[1]["rows"]
    assert gr_students and all(s_["bind_code"] for s_ in gr_students)
    # 班级、职务、日志、模型用量的写操作一律 403；本年级新增学生可以，其他年级不行
    assert call(srv, "POST", "/api/school/classes", {"name": "年级长违规建班", "grade": "高三"}, GR)[0] == 403
    assert call(srv, "POST", "/api/school/students", {"student_no": "207999", "name": "x", "class_id": c_g3["id"]}, GR)[0] == 200
    assert call(srv, "POST", "/api/school/students", {"student_no": "207998", "name": "x", "class_id": c_g2["id"]}, GR)[0] == 403
    assert call(srv, "PUT", f"/api/school/staff/{sl_uid}/roles", {"roles": []}, GR)[0] == 403
    assert call(srv, "GET", "/api/school/audit", None, GR)[0] == 403
    assert call(srv, "GET", "/api/models/usage", None, GR)[0] == 403
    # 考试视角：看高三全科（数学+物理），不可看高二/初二；联考只见高三生
    assert call(srv, "GET", f"/api/exams/{ex_g3_math}", None, GR)[0] == 200
    assert call(srv, "GET", f"/api/exams/{ex_g3_phys}", None, GR)[0] == 200
    assert call(srv, "GET", f"/api/exams/{ex_g2_math}", None, GR)[0] == 403
    assert call(srv, "GET", f"/api/exams/{ex_j2_math}", None, GR)[0] == 403
    gr_roster = call(srv, "GET", f"/api/exams/{ex_joint}/roster", None, GR)[1]
    assert {r["student_no"] for r in gr_roster} == {"207301", "207999"}   # 207999 是上面年级负责人新增的高三学生
    p_gr = call(srv, "GET", f"/api/students/{st_g3['id']}/profile", None, GR)[1]
    assert p_gr["scope_subjects"] is None and "年级" in p_gr["scope_label"]

    # 5. 验证高三数学备课组长（subject_lead：本年级本学科只读）
    assert call(srv, "GET", f"/api/exams/{ex_g3_math}", None, SL)[0] == 200
    assert call(srv, "GET", f"/api/exams/{ex_g3_phys}", None, SL)[0] == 403
    assert call(srv, "GET", f"/api/exams/{ex_g2_math}", None, SL)[0] == 403
    sl_roster = call(srv, "GET", f"/api/exams/{ex_joint}/roster", None, SL)[1]
    assert {r["student_no"] for r in sl_roster} == {"207301", "207999"}
    p_sl = call(srv, "GET", f"/api/students/{st_g3['id']}/profile", None, SL)[1]
    assert p_sl["scope_subjects"] == ["数学"]
    assert call(srv, "POST", "/api/school/classes", {"name": "组长违规建班", "grade": "高三"}, SL)[0] == 403
    assert call(srv, "GET", "/api/school/audit", None, SL)[0] == 403


def test_v07_leader_concurrent_teaching_and_principal_guard(srv, world):
    """验证负责人兼任教师（管理∪教学权限并集，可出卷可管理）及学校至少保留 1 名启用的校长保护。"""
    A = world["A"]
    c_g3 = _cls(srv, A, "兼任测试高三班", "高三")
    c_g2 = _cls(srv, A, "兼任测试高二班", "高二")
    call(srv, "POST", f"/api/school/classes/{c_g3}/students/import", {"text": "208301,兼高三生"}, A)
    call(srv, "POST", f"/api/school/classes/{c_g2}/students/import", {"text": "208201,兼高二生"}, A)
    st_g2 = call(srv, "GET", "/api/school/students?q=208201", None, A)[1]["rows"][0]

    # 1. 创建一位高二其他学科老师（物理），出高二物理考试
    tp_id = call(srv, "POST", "/api/school/teachers", {
        "login": "v07_g2_phys", "password": "123456", "name": "高二物理师",
        "classes": [{"class_id": c_g2, "subject": "物理"}],
    }, A)[1]["id"]
    TP = call(srv, "POST", "/api/auth/login", {"login": "v07_g2_phys", "password": "123456"})[1]["token"]
    ex_g2_phys = call(srv, "POST", "/api/exams", {"title": "高二物理测试", "subject": "物理", "kind": "A", "class_ids": [c_g2]}, TP)[1]["id"]

    # 2. 创建一位老师任高二数学，同时任命为高三年级负责人（管理高三全科 ∪ 教学高二数学）
    combo_id = call(srv, "POST", "/api/school/teachers", {
        "login": "v07_combo", "password": "123456", "name": "高三年级长兼高二数学",
        "classes": [{"class_id": c_g2, "subject": "数学"}],
    }, A)[1]["id"]
    assert call(srv, "PUT", f"/api/school/staff/{combo_id}/roles", {
        "roles": [{"role_type": "grade_head", "division": "高中", "grade": "高三"}],
    }, A)[0] == 200
    COMBO = call(srv, "POST", "/api/auth/login", {"login": "v07_combo", "password": "123456"})[1]["token"]
    me_combo = call(srv, "GET", "/api/auth/me", None, COMBO)[1]
    assert me_combo["has_school_panel"] is True and me_combo["can_teach"] is True

    # 可看学校管理概览（高三范围）
    assert call(srv, "GET", "/api/school/overview", None, COMBO)[0] == 200
    # 也可作为教师创建、编辑、删除自己的高二数学考试
    s, my_ex = call(srv, "POST", "/api/exams", {"title": "兼任高二数学考", "subject": "数学", "kind": "A", "class_ids": [c_g2]}, COMBO)
    assert s == 200
    assert call(srv, "GET", f"/api/exams/{my_ex['id']}", None, COMBO)[1]["can_edit"] is True
    assert call(srv, "PATCH", f"/api/exams/{my_ex['id']}", {"title": "兼任高二数学考（改）"}, COMBO)[0] == 200
    # v1.1 T5：在高二任教数学，高二是他的负责年级：高二物理考试只读可见、不能改；高二学生档案全科只读
    s, d = call(srv, "GET", f"/api/exams/{ex_g2_phys}", None, COMBO)
    assert s == 200 and d["can_edit"] is False
    assert call(srv, "PATCH", f"/api/exams/{ex_g2_phys}", {"title": "x"}, COMBO)[0] == 403
    p_g2 = call(srv, "GET", f"/api/students/{st_g2['id']}/profile", None, COMBO)[1]
    assert p_g2["scope_subjects"] is None and "只读" in p_g2["scope_label"]
    assert call(srv, "DELETE", f"/api/exams/{my_ex['id']}", None, COMBO)[0] == 200

    # 3. 校长本人开启兼任教师权限（can_teach=True）后也可直接建卷批改；关闭后恢复只读
    me_a = call(srv, "GET", "/api/auth/me", None, A)[1]
    assert me_a["can_teach"] is False
    assert call(srv, "POST", "/api/exams", {"title": "校长未开教学权限", "kind": "A", "class_ids": [c_g3]}, A)[0] == 403
    assert call(srv, "PUT", f"/api/school/staff/{me_a['id']}/roles", {
        "roles": [{"role_type": "principal"}], "can_teach": True,
    }, A)[0] == 200
    assert call(srv, "PATCH", f"/api/school/teachers/{me_a['id']}", {
        "classes": [{"class_id": c_g3, "subject": "数学"}],
    }, A)[0] == 200
    assert call(srv, "GET", "/api/auth/me", None, A)[1]["can_teach"] is True
    s, p_ex = call(srv, "POST", "/api/exams", {"title": "校长兼任出卷", "subject": "数学", "kind": "A", "class_ids": [c_g3]}, A)
    assert s == 200 and call(srv, "GET", f"/api/exams/{p_ex['id']}", None, A)[1]["can_edit"] is True
    assert call(srv, "DELETE", f"/api/exams/{p_ex['id']}", None, A)[0] == 200
    # 关闭兼任教师权限，恢复原状
    assert call(srv, "PUT", f"/api/school/staff/{me_a['id']}/roles", {
        "roles": [{"role_type": "principal"}], "can_teach": False,
    }, A)[0] == 200
    assert call(srv, "POST", "/api/exams", {"title": "关闭后不可建卷", "kind": "A", "class_ids": [c_g3]}, A)[0] == 403

    # 4. 保护：不能撤销唯一启用校长的校长职务
    s_rm, d_rm = call(srv, "PUT", f"/api/school/staff/{me_a['id']}/roles", {"roles": []}, A)
    assert s_rm == 400 and "至少" in d_rm["detail"]
    # 任命第二位校长后可停用或撤销第二位校长，但始终保底至少 1 名
    assert call(srv, "PUT", f"/api/school/staff/{combo_id}/roles", {"roles": [{"role_type": "principal"}]}, A)[0] == 200
    assert call(srv, "PUT", f"/api/school/staff/{combo_id}/roles", {"roles": [{"role_type": "grade_head", "division": "高中", "grade": "高三"}]}, A)[0] == 200


# ---------------------------------------------------------------- v0.8 安全闭环与学生/家长端升级
def _raw_get(base, path, tok=None, extra=None):
    h = {**(extra or {})}
    if tok:
        h["Authorization"] = "Bearer " + tok
    req = urllib.request.Request(base + path, method="GET", headers=h)
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def test_v08_security_file_auth_query_token_and_reg_guards(srv, world):
    """验证 C-1 图片鉴权、X-1 禁止普通 API ?token=、S-1 注册校验、P-1 停用学校拦截家长、P-2 家长注册错码报错。"""
    S, A, T, T2, ST, P = world["S"], world["A"], world["T"], world["T2"], world["ST"], world["P"]

    # X-1：普通 API 不再接受 ?token=
    assert call(srv, "GET", f"/api/auth/me?token={T}")[0] == 401
    assert call(srv, "GET", "/api/auth/me", None, T)[0] == 200

    # C-1：/files/ 图片鉴权
    subs = call(srv, "GET", f"/api/exams/{world['exams'][0]['id']}/submissions", None, T)[1]
    mine = [s for s in subs if s["name"] == "王芳"][0]
    other = [s for s in subs if s["name"] != "王芳"][0]
    p_mine = call(srv, "GET", f"/api/submissions/{mine['id']}", None, ST)[1]
    p_other = call(srv, "GET", f"/api/submissions/{other['id']}", None, T)[1]
    img_mine = "/" + p_mine["submission"]["pages"][0]["image"]
    img_other = "/" + p_other["submission"]["pages"][0]["image"]
    assert _raw_get(srv, img_mine)[0] == 401                                            # 未登录拒绝
    assert _raw_get(srv, img_mine, ST)[0] == 200                                        # 本人已发布可读
    assert _raw_get(srv, img_mine, None, {"Cookie": f"hb_token={ST}"})[0] == 200        # 浏览器 Cookie 可读
    assert _raw_get(srv, img_other, ST)[0] == 403                                       # 他人答卷图片拒绝
    assert _raw_get(srv, img_mine, T2)[0] == 200                                        # v1.1 T5：同年级其他学科老师只读可看
    assert _raw_get(srv, img_mine, T)[0] == 200                                         # 出卷/班主任可读
    assert _raw_get(srv, img_mine, P)[0] == 200                                         # 已绑定家长可读

    # S-1 ②：学生不能拿 B 班邀请码认领 A 班已有学号档案
    c_a = _cls(srv, A, "v08注册校验A班", "高一")
    c_b = _cls(srv, A, "v08注册校验B班", "高一")
    call(srv, "POST", f"/api/school/classes/{c_a}/students/import", {"text": "208901,跨班生"}, A)
    code_b = [c for c in call(srv, "GET", "/api/school/classes", None, A)[1] if c["id"] == c_b][0]["invite_code"]
    s_bad, d_bad = call(srv, "POST", "/api/auth/register", {
        "role": "student", "code": code_b, "student_no": "208901", "name": "跨班生", "login": "cross_stu", "password": "123456",
    })
    assert s_bad == 400 and "不一致" in d_bad["detail"]          # v0.9.1：统一报错，不透露学号属于哪个班

    # P-2：家长注册传错绑定码直接报错 400（不静默建号）
    s_pbad, d_pbad = call(srv, "POST", "/api/auth/register", {
        "role": "parent", "code": "NOPE9999", "login": "p_badcode", "password": "123456", "name": "错码家长",
    })
    assert s_pbad == 400 and "绑定码" in d_pbad["detail"]
    assert call(srv, "POST", "/api/auth/login", {"login": "p_badcode", "password": "123456"})[0] == 401

    # S-1 ① & P-1：停用学校拦截学生注册与家长访问/绑定
    s_sc, sc = call(srv, "POST", "/api/platform/schools", {
        "name": "v08停校隔离校", "admin_login": "v08_dis_adm", "admin_password": "123456", "admin_name": "停校管",
    }, S)
    assert s_sc == 200
    adm_tok = call(srv, "POST", "/api/auth/login", {"login": "v08_dis_adm", "password": "123456"})[1]["token"]
    dis_cid = call(srv, "POST", "/api/school/classes", {"name": "停校1班", "grade": "高一"}, adm_tok)[1]["id"]
    dis_code = call(srv, "GET", "/api/school/classes", None, adm_tok)[1][0]["invite_code"]
    dis_sid = call(srv, "POST", "/api/school/students", {"student_no": "9001", "name": "停校生", "class_id": dis_cid}, adm_tok)[1]["id"]
    dis_bc = call(srv, "GET", "/api/school/students?q=9001", None, adm_tok)[1]["rows"][0]["bind_code"]
    # 停校前先绑定一位家长
    p_tok = call(srv, "POST", "/api/auth/register", {
        "role": "parent", "code": dis_bc, "login": "v08_dis_parent", "password": "123456", "name": "停校家长",
    })[1]["token"]
    assert len(call(srv, "GET", "/api/parent/children", None, p_tok)[1]) == 1
    assert call(srv, "GET", f"/api/students/{dis_sid}/profile", None, p_tok)[0] == 200
    # 平台停用该校
    assert call(srv, "PATCH", f"/api/platform/schools/{sc['id']}", {"status": "disabled"}, S)[0] == 200
    # 停校后：学生不能注册；原家长看不到孩子、看档案 403；新家长不能绑定
    assert call(srv, "POST", "/api/auth/register", {
        "role": "student", "code": dis_code, "student_no": "9002", "name": "新停校生", "login": "v08_dis_s2", "password": "123456",
    })[0] == 400
    assert call(srv, "GET", "/api/parent/children", None, p_tok)[1] == []
    assert call(srv, "GET", f"/api/students/{dis_sid}/profile", None, p_tok)[0] == 403
    assert call(srv, "POST", "/api/auth/register", {
        "role": "parent", "code": dis_bc, "login": "v08_dis_p2", "password": "123456", "name": "新停校家长",
    })[0] == 400


def test_v08_student_parent_closed_loop_and_file_cleanup(srv, world):
    """验证 S-2 本班已发布均分排名、S-3 自助重置码与上限、S-4 错题掌握、S-5 区域联动、S-7 未读、P-3 签字与摘要、P-5 改关系、C-5 清理图片。"""
    A, T, ST, P = world["A"], world["T"], world["ST"], world["P"]

    # S-7 & S-5 & S-4：未读消红点、试卷含 regions、错题掌握状态切换
    home0 = call(srv, "GET", "/api/student/home", None, ST)[1]
    assert home0["exams"] and "latest_summary" in home0 and home0["latest_summary"] is not None
    first_sub_id = home0["exams"][0]["submission_id"]
    sub_detail = call(srv, "GET", f"/api/submissions/{first_sub_id}", None, ST)[1]
    assert isinstance(sub_detail.get("regions"), list)
    home1 = call(srv, "GET", "/api/student/home", None, ST)[1]
    assert next(e for e in home1["exams"] if e["submission_id"] == first_sub_id)["unread"] is False
    if home1["wrong"]:
        wid = home1["wrong"][0]["item_id"]
        assert call(srv, "POST", f"/api/student/wrong/{wid}/mastery", {"mastered": True}, ST)[1]["mastered"] is True
        home2 = call(srv, "GET", "/api/student/home", None, ST)[1]
        assert next(w for w in home2["wrong"] if w["item_id"] == wid)["mastered"] is True
        assert call(srv, "POST", f"/api/student/wrong/{wid}/mastery", {"mastered": False}, ST)[1]["mastered"] is False

    # S-3：学生自助重置绑定码 + 单个学生最多绑定 6 位家长
    old_bc = home1["bind_code"]
    r_rst = call(srv, "POST", "/api/student/bind-code/reset", {}, ST)
    assert r_rst[0] == 200 and r_rst[1]["bind_code"] != old_bc
    new_bc = r_rst[1]["bind_code"]
    assert call(srv, "POST", "/api/auth/register", {
        "role": "parent", "code": old_bc, "login": "v08_oldbc_p", "password": "123456", "name": "旧码",
    })[0] == 400
    # 用单独一名新学生验证 6 人上限
    cid_lim = _cls(srv, A, "v08绑定上限班", "高一")
    call(srv, "POST", "/api/school/students", {"student_no": "208601", "name": "上限生", "class_id": cid_lim}, A)
    for i in range(6):
        # v0.9.1：绑定码用后即换，每位家长都要用最新的码
        bc_lim = call(srv, "GET", "/api/school/students?q=208601", None, A)[1]["rows"][0]["bind_code"]
        assert call(srv, "POST", "/api/auth/register", {
            "role": "parent", "code": bc_lim, "login": f"v08_plim_{i}", "password": "123456", "name": f"家长{i}",
        })[0] == 200
    bc_lim = call(srv, "GET", "/api/school/students?q=208601", None, A)[1]["rows"][0]["bind_code"]
    assert call(srv, "POST", "/api/auth/register", {
        "role": "parent", "code": bc_lim, "login": "v08_plim_7", "password": "123456", "name": "第七人",
    })[0] == 400

    # P-3 & P-5：家长改关系无需解绑 + 家长已阅签字 + 教师端可见已阅回执
    kids = call(srv, "GET", "/api/parent/children", None, P)[1]
    wf = [k for k in kids if k["name"] == "王芳"][0]
    assert wf["latest"] is not None
    assert call(srv, "PATCH", f"/api/parent/children/{wf['id']}", {"relation": "父亲"}, P)[0] == 200
    assert [k for k in call(srv, "GET", "/api/parent/children", None, P)[1] if k["id"] == wf["id"]][0]["relation"] == "父亲"
    s_ack, d_ack = call(srv, "POST", f"/api/parent/submissions/{first_sub_id}/ack", {"note": "已陪孩子订正错题"}, P)
    assert s_ack == 200 and d_ack["parent_ack_at"] > 0 and "父亲" in d_ack["parent_ack_by"]
    t_subs = call(srv, "GET", f"/api/exams/{home0['exams'][0]['exam_id']}/submissions", None, T)[1]
    t_row = [x for x in t_subs if x["id"] == first_sub_id][0]
    assert t_row["parent_ack_at"] > 0 and t_row["parent_ack_note"] == "已陪孩子订正错题"

    # S-2：撤回同班另一名学生答卷后，学生端 rank.of 与 class_avg 立即剔除未发布答卷
    eid = home0["exams"][0]["exam_id"]
    other_sub = [x for x in t_subs if x["student_id"] and x["id"] != first_sub_id and x["published"]][0]
    before_of = call(srv, "GET", "/api/student/home", None, ST)[1]["exams"][0]["rank"]["of"]
    call(srv, "POST", f"/api/exams/{eid}/publish", {"ids": [other_sub["id"]], "unpublish": True}, T)
    after_of = call(srv, "GET", "/api/student/home", None, ST)[1]["exams"][0]["rank"]["of"]
    assert after_of == before_of - 1
    call(srv, "POST", f"/api/exams/{eid}/publish", {"ids": [other_sub["id"]]}, T)  # 还原

    # C-5：删除考试同步清理磁盘模板图片
    t_cid = call(srv, "GET", "/api/teacher/classes", None, T)[1][0]["id"]
    tmp_eid = call(srv, "POST", "/api/exams", {"title": "v08删图测试", "subject": "数学", "kind": "A", "class_ids": [t_cid]}, T)[1]["id"]
    tmp_exam = call(srv, "GET", f"/api/exams/{tmp_eid}", None, T)[1]
    tpl_img = "/" + tmp_exam["pages"][0]["image"]
    assert _raw_get(srv, tpl_img, T)[0] == 200
    assert call(srv, "DELETE", f"/api/exams/{tmp_eid}", None, T)[0] == 200
    assert _raw_get(srv, tpl_img, T)[0] == 404


# ---------------------------------------------------------------- v0.9 校长与校务进阶
def test_v09_staff_import_strict_roster_csv_and_promotion(srv, world):
    """验证批量导入教职工、严格名单注册开关（S-1③）、全校对比与成绩 CSV、学年升学结转、模型按任务统计及新 IP 提醒（X-3）。"""
    S, A = world["S"], world["A"]

    # 1. 批量导入教职工（含表头、正常行、重复行、错误行）
    s_imp, r_imp = call(srv, "POST", "/api/school/teachers/import", {
        "default_password": "init1234",
        "text": "登录名,姓名\nv09_t1,刘老师,,13811112222\nv09_t2,周老师,custom99\ndemo_teacher,重复老师\nonlyonecol\n",
    }, A)
    assert s_imp == 200 and r_imp["added"] == 2 and len(r_imp["skipped"]) == 1 and len(r_imp["bad"]) == 1
    assert call(srv, "POST", "/api/auth/login", {"login": "v09_t1", "password": "init1234"})[0] == 200
    assert call(srv, "POST", "/api/auth/login", {"login": "v09_t2", "password": "custom99"})[0] == 200

    # 2. 班级严格名单注册开关（S-1 ③）
    s_sc, sc_cls = call(srv, "POST", "/api/school/classes", {"name": "v09严审班", "grade": "高一", "strict_roster": True}, A)
    assert s_sc == 200
    cls_info = [c for c in call(srv, "GET", "/api/school/classes", None, A)[1] if c["id"] == sc_cls["id"]][0]
    assert cls_info["strict_roster"] == 1
    # 名单外学号被拒
    s_rej, d_rej = call(srv, "POST", "/api/auth/register", {
        "role": "student", "code": cls_info["invite_code"], "student_no": "209999", "name": "陌生人", "login": "v09_stranger", "password": "123456",
    })
    assert s_rej == 400 and "不一致" in d_rej["detail"]
    # 预导入名单后，还需要老师单独发给学生的注册激活码才能认领（v0.9.1，防止同学冒领）
    call(srv, "POST", f"/api/school/classes/{sc_cls['id']}/students/import", {"text": "209001,名单内生"}, A)
    reg = {"role": "student", "code": cls_info["invite_code"], "student_no": "209001", "name": "名单内生", "login": "v09_valid_stu", "password": "123456"}
    assert call(srv, "POST", "/api/auth/register", reg)[0] == 400
    act = call(srv, "GET", "/api/school/students?q=209001", None, A)[1]["rows"][0]["activation_code"]
    assert len(act) == 6
    assert call(srv, "POST", "/api/auth/register", {**reg, "activation_code": "WRONG1"})[0] == 400
    assert call(srv, "POST", "/api/auth/register", {**reg, "activation_code": act.lower()})[0] == 200
    assert call(srv, "GET", "/api/school/students?q=209001", None, A)[1]["rows"][0]["activation_code"] == ""   # 用后作废

    # 3. 校长概览学部/年级对比 + 全校成绩汇总 CSV + 模型用量 by_task
    ov = call(srv, "GET", "/api/school/overview", None, A)[1]
    assert "by_division" in ov and "by_grade" in ov and "archived_classes" in ov
    st_csv, raw_csv = _raw_get(srv, "/api/school/scores.csv", A)
    assert st_csv == 200
    csv_txt = raw_csv.decode("utf-8-sig")
    assert "学部,年级,班级,学号,姓名" in csv_txt and "王芳" in csv_txt
    usage = call(srv, "GET", "/api/models/usage?days=30", None, A)[1]
    assert "by_task" in usage

    # 4. 独立新校测试学年升学结转（高一→高二→高三→毕业归档，零重名冲突）
    s_new, nsch = call(srv, "POST", "/api/platform/schools", {
        "name": "v09升学测试校", "admin_login": "v09_prom_adm", "admin_password": "123456", "admin_name": "升学校长",
    }, S)
    assert s_new == 200
    PA = call(srv, "POST", "/api/auth/login", {"login": "v09_prom_adm", "password": "123456"})[1]["token"]
    c1 = call(srv, "POST", "/api/school/classes", {"name": "高一（1）班", "grade": "高一"}, PA)[1]["id"]
    c2 = call(srv, "POST", "/api/school/classes", {"name": "高二（1）班", "grade": "高二"}, PA)[1]["id"]
    c3 = call(srv, "POST", "/api/school/classes", {"name": "高三（1）班", "grade": "高三"}, PA)[1]["id"]
    call(srv, "POST", "/api/school/students", {"student_no": "3001", "name": "高三毕业生", "class_id": c3}, PA)
    c3_code = [c for c in call(srv, "GET", "/api/school/classes", None, PA)[1] if c["id"] == c3][0]["invite_code"]
    # 预览模式不改库
    s_dry, r_dry = call(srv, "POST", "/api/school/classes/promote", {"dry_run": True, "grad_year": "2026"}, PA)
    assert s_dry == 200 and r_dry["promoted"] == 2 and r_dry["archived"] == 1
    assert len(call(srv, "GET", "/api/school/classes?archived=0", None, PA)[1]) == 3
    # 正式执行结转
    s_run, r_run = call(srv, "POST", "/api/school/classes/promote", {"dry_run": False, "grad_year": "2026"}, PA)
    assert s_run == 200 and r_run["promoted"] == 2 and r_run["archived"] == 1
    active_cls = {c["id"]: c for c in call(srv, "GET", "/api/school/classes?archived=0", None, PA)[1]}
    arch_cls = {c["id"]: c for c in call(srv, "GET", "/api/school/classes?archived=1", None, PA)[1]}
    assert active_cls[c1]["grade"] == "高二" and active_cls[c1]["name"] == "高二（1）班"
    assert active_cls[c2]["grade"] == "高三" and active_cls[c2]["name"] == "高三（1）班"
    assert c3 in arch_cls and arch_cls[c3]["archived"] == 1 and "2026届" in arch_cls[c3]["name"]
    # 归档班级禁止新学生注册
    assert call(srv, "POST", "/api/auth/register", {
        "role": "student", "code": c3_code, "student_no": "3099", "name": "毕业班新注册", "login": "v09_grad_reg", "password": "123456",
    })[0] == 400

    # 5. X-3：平台管理员从不同 IP 登录触发安全提醒
    # （测试服务直连 127.0.0.1，uvicorn 默认信任本机代理，所以这里可以用 X-Forwarded-For 模拟不同来源）
    tok1 = call(srv, "POST", "/api/auth/login", {"login": "root", "password": "root123"}, None, {"X-Forwarded-For": "10.1.1.1"})[1]["token"]
    s_ip2, d_ip2 = call(srv, "POST", "/api/auth/login", {"login": "root", "password": "root123"}, None, {"X-Forwarded-For": "10.2.2.2"})
    assert s_ip2 == 200 and d_ip2["ip_changed"] is True and d_ip2["prev_ip"] == "10.1.1.1"
    # v0.9.1：提醒显示给本人原来的会话，而不是触发提醒的那次登录（否则冒用者看到提醒、本人却看不到）
    assert "login_alert" not in call(srv, "GET", "/api/auth/me", None, d_ip2["token"])[1]
    me_alert = call(srv, "GET", "/api/auth/me", None, tok1)[1]
    assert me_alert["login_alert"]["ip"] == "10.2.2.2" and me_alert["login_alert"]["prev_ip"] == "10.1.1.1"
    assert call(srv, "POST", "/api/auth/login-alert/dismiss", {}, tok1)[0] == 200
    assert "login_alert" not in call(srv, "GET", "/api/auth/me", None, tok1)[1]





# ---------------------------------------------------------------- v0.9.1 修复回归
def _xff(srv, login, pw, ip):
    return call(srv, "POST", "/api/auth/login", {"login": login, "password": pw}, None, {"X-Forwarded-For": ip})


def _staff_tok(srv, login, pw="123456"):
    """新建或被重置密码的账号需要先改密码；测试里帮它改成同样强度的新密码后返回令牌。"""
    s, d = call(srv, "POST", "/api/auth/login", {"login": login, "password": pw})
    assert s == 200, d
    if d["user"].get("must_change_password"):
        d = call(srv, "POST", "/api/auth/password", {"old": pw, "new": pw + "x"}, d["token"])[1]
    return d["token"]


def test_v091_division_head_cannot_manage_other_divisions(srv, world):
    A = world["A"]
    c_j = _cls(srv, A, "v091初一（1）班", "初一")
    c_h = _cls(srv, A, "v091高一（9）班", "高一")
    ids = {}
    for lg, nm in (("v091_div", "初中主任"), ("v091_tj", "初中老师"), ("v091_th", "高中老师"), ("v091_both", "跨学部老师"), ("v091_new", "新老师")):
        ids[lg] = call(srv, "POST", "/api/school/teachers", {"login": lg, "password": "123456", "name": nm}, A)[1]["id"]
    call(srv, "PUT", f"/api/school/staff/{ids['v091_div']}/roles", {"roles": [{"role_type": "division_head", "division": "初中"}]}, A)
    call(srv, "PATCH", f"/api/school/teachers/{ids['v091_tj']}", {"classes": [{"class_id": c_j, "subject": "数学"}]}, A)
    call(srv, "PATCH", f"/api/school/teachers/{ids['v091_th']}", {"classes": [{"class_id": c_h, "subject": "数学"}]}, A)
    call(srv, "PATCH", f"/api/school/teachers/{ids['v091_both']}", {"classes": [{"class_id": c_j, "subject": "物理"}, {"class_id": c_h, "subject": "物理"}]}, A)
    D = _staff_tok(srv, "v091_div")
    # 其他学部的教师：账号操作全部拒绝
    assert call(srv, "POST", f"/api/school/users/{ids['v091_th']}/password", {"password": "hacked1"}, D)[0] == 403
    assert call(srv, "PATCH", f"/api/school/teachers/{ids['v091_th']}", {"status": "disabled"}, D)[0] == 403
    assert call(srv, "POST", f"/api/school/teachers/{ids['v091_th']}/transfer", {"to": ids["v091_tj"]}, D)[0] == 403
    assert call(srv, "GET", f"/api/school/teachers/{ids['v091_th']}/exams", None, D)[0] == 403
    # 本学部教师、未分配的新教师：可以管理
    assert call(srv, "POST", f"/api/school/users/{ids['v091_tj']}/password", {"password": "reset123"}, D)[0] == 200
    assert call(srv, "PATCH", f"/api/school/teachers/{ids['v091_new']}", {"name": "新老师甲"}, D)[0] == 200
    # 跨学部任课的教师：只能调整本学部内的任课，不能改账号
    assert call(srv, "PATCH", f"/api/school/teachers/{ids['v091_both']}", {"status": "disabled"}, D)[0] == 403
    assert call(srv, "PATCH", f"/api/school/teachers/{ids['v091_both']}", {"classes": [{"class_id": c_j, "subject": "化学"}]}, D)[0] == 200
    both = [t for t in call(srv, "GET", "/api/school/teachers", None, A)[1] if t["id"] == ids["v091_both"]][0]
    assert {c["id"] for c in both["classes"]} == {c_j, c_h}                 # 高中的任课没有被删
    # 本校操作日志：校长看全部，学部负责人看本学部
    st_, da = call(srv, "GET", "/api/school/audit", None, D)             # v1.1 T14：学部负责人只看本学部日志
    assert st_ == 200 and da["division_only"]
    assert call(srv, "GET", "/api/school/audit", None, A)[0] == 200


def test_v091_promotion_guard_and_undo(srv, world):
    S = world["S"]
    call(srv, "POST", "/api/platform/schools", {"name": "v091结转校", "admin_login": "v091_pa", "admin_password": "123456", "admin_name": "校长"}, S)
    PA = _staff_tok(srv, "v091_pa")
    c1 = call(srv, "POST", "/api/school/classes", {"name": "初一（1）班", "grade": "初一"}, PA)[1]["id"]
    s, r = call(srv, "POST", "/api/school/classes/promote", {"grad_year": "2031"}, PA)
    assert s == 200 and r["promoted"] == 1
    # 同一学年再执行：预览给出警告，正式执行被拒
    s, r = call(srv, "POST", "/api/school/classes/promote", {"grad_year": "2031", "dry_run": True}, PA)
    assert s == 200 and r["warning"]
    s, r = call(srv, "POST", "/api/school/classes/promote", {"grad_year": "2031"}, PA)
    assert s == 400 and "撤销" in r["detail"]
    cls = {c["id"]: c for c in call(srv, "GET", "/api/school/classes?archived=all", None, PA)[1]}
    assert cls[c1]["grade"] == "初二"
    # 撤销后恢复原名，可以重新执行
    s, r = call(srv, "POST", "/api/school/classes/promote/undo", {}, PA)
    assert s == 200 and r["restored"] == 1
    cls = {c["id"]: c for c in call(srv, "GET", "/api/school/classes?archived=all", None, PA)[1]}
    assert cls[c1]["grade"] == "初一" and cls[c1]["name"] == "初一（1）班"
    assert call(srv, "POST", "/api/school/classes/promote/undo", {}, PA)[0] == 404
    assert call(srv, "POST", "/api/school/classes/promote", {"grad_year": "2031"}, PA)[0] == 200
    # 强制执行
    assert call(srv, "POST", "/api/school/classes/promote", {"grad_year": "2031", "force": True}, PA)[0] == 200


def test_v091_cookie_session_with_csrf_guard(srv, world):
    """合并 3cf20da 后：会话改为 HttpOnly Cookie，读请求可用 Cookie，跨站写请求被拦截。"""
    ck = {"Cookie": "hb_token=" + world["A"]}
    with urllib.request.urlopen(urllib.request.Request(srv + "/api/school/overview", headers=ck)) as r:
        assert r.status == 200
    for extra in ({"Origin": "https://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
        req = urllib.request.Request(srv + "/api/auth/profile", method="PATCH", data=b'{"name":"x"}',
                                     headers={**ck, "Content-Type": "application/json", **extra})
        try:
            urllib.request.urlopen(req)
            assert False, "跨站写请求应被拒绝"
        except urllib.error.HTTPError as e:
            assert e.code == 403
    req = urllib.request.Request(srv + "/api/auth/login-alert/dismiss", method="POST", data=b"{}",
                                 headers={**ck, "Content-Type": "application/json", "Origin": srv})
    with urllib.request.urlopen(req) as r:
        assert r.status == 200

def test_v091_login_limits_per_account_and_not_school_wide(srv, world):
    A = world["A"]
    call(srv, "POST", "/api/school/teachers", {"login": "v091_victim", "password": "123456", "name": "被猜密码"}, A)
    call(srv, "POST", "/api/school/teachers", {"login": "v091_bystander", "password": "123456", "name": "同校老师"}, A)
    # 换 30 个 IP 猜同一个账号：第 31 次起，即使换新 IP、甚至密码正确也被临时锁定
    codes = [_xff(srv, "v091_victim", "wrong", f"10.9.{i // 200}.{i % 200}")[0] for i in range(30)]
    assert all(c == 401 for c in codes)
    assert _xff(srv, "v091_victim", "123456", "10.8.8.8")[0] == 429
    # 同一出口 IP 下，别人反复输错 10 次只会锁住“这个 IP + 这个账号”，同校其他人照常登录
    for _ in range(10):
        _xff(srv, "v091_bystander", "wrong", "10.7.7.7")
    assert _xff(srv, "v091_bystander", "123456", "10.7.7.7")[0] == 429
    assert _xff(srv, "demo_admin", "demo123", "10.7.7.7")[0] == 200


def test_v091_must_change_password_and_random_initial_passwords(srv, world):
    A = world["A"]
    r = call(srv, "POST", "/api/school/teachers/import", {"text": "v091_imp1,导入甲\nv091_imp2,导入乙"}, A)[1]
    assert r["added"] == 2 and len(r["accounts"]) == 2
    pws = {a["login"]: a["password"] for a in r["accounts"]}
    assert pws["v091_imp1"] != pws["v091_imp2"] and len(pws["v091_imp1"]) >= 8      # 每人随机，不再是 123456
    s, d = call(srv, "POST", "/api/auth/login", {"login": "v091_imp1", "password": pws["v091_imp1"]})
    assert s == 200 and d["user"]["must_change_password"] is True
    tok = d["token"]
    s, d2 = call(srv, "GET", "/api/teacher/classes", None, tok)
    assert s == 403 and d2.get("code") == "must_change_password"
    assert call(srv, "GET", "/api/auth/me", None, tok)[0] == 200
    assert call(srv, "POST", "/api/auth/password", {"old": pws["v091_imp1"], "new": pws["v091_imp1"]}, tok)[0] == 400
    new = call(srv, "POST", "/api/auth/password", {"old": pws["v091_imp1"], "new": "Mine2026"}, tok)[1]["token"]
    assert call(srv, "GET", "/api/teacher/classes", None, new)[0] == 200
    # 管理员重置密码后同样要求修改
    uid = [t for t in call(srv, "GET", "/api/school/teachers", None, A)[1] if t["login"] == "v091_imp2"][0]["id"]
    call(srv, "POST", f"/api/school/users/{uid}/password", {"password": "reset999"}, A)
    assert call(srv, "POST", "/api/auth/login", {"login": "v091_imp2", "password": "reset999"})[1]["user"]["must_change_password"] is True


def test_v091_parent_binding_rotation_and_class_unlink(srv, world):
    T = world["T"]                      # demo_teacher 是演示班班主任
    cls = call(srv, "GET", "/api/teacher/classes", None, T)[1][0]
    d = call(srv, "GET", f"/api/classes/{cls['id']}", None, T)[1]
    st = [x for x in d["students"] if x["student_no"] == "202605"][0]
    old = st["bind_code"]
    s, r = call(srv, "POST", "/api/auth/register", {"role": "parent", "code": old, "login": "v091_par", "password": "123456", "name": "陌生人"})
    assert s == 200
    d = call(srv, "GET", f"/api/classes/{cls['id']}", None, T)[1]
    st2 = [x for x in d["students"] if x["id"] == st["id"]][0]
    assert st2["bind_code"] != old                                   # 用后即换
    assert any(p["name"] == "陌生人" for p in st2["parent_list"])
    # 旧码不能再用
    assert call(srv, "POST", "/api/auth/register", {"role": "parent", "code": old, "login": "v091_par2", "password": "123456", "name": "x"})[0] == 400
    pid = [p for p in st2["parent_list"] if p["name"] == "陌生人"][0]["id"]
    # 非班主任的科任老师不能解绑；班主任可以
    assert call(srv, "POST", f"/api/classes/{cls['id']}/parent-links/delete", {"student_id": st["id"], "parent_id": pid}, world["T2"])[0] == 403
    assert call(srv, "POST", f"/api/classes/{cls['id']}/parent-links/delete", {"student_id": st["id"], "parent_id": pid}, T)[0] == 200
    PT = call(srv, "POST", "/api/auth/login", {"login": "v091_par", "password": "123456"})[1]["token"]
    assert call(srv, "GET", "/api/parent/children", None, PT)[1] == []
    logs = call(srv, "GET", "/api/school/audit?action=parent_bind", None, world["A"])[1]
    assert logs["total"] >= 1


def test_v091_headers_encrypted_at_rest_and_masked(srv, world):
    S = world["S"]
    assert call(srv, "PUT", "/api/models/config/models/hdr", {"provider": "http", "model": "x", "base_url": "https://gw.example.com/v1",
                                                              "headers": {"Authorization": "Bearer sk-TOPSECRET-999", "X-Env": "${GW_TOKEN}"}}, S)[0] == 200
    cfg = call(srv, "GET", "/api/models/config", None, S)[1]
    assert "TOPSECRET" not in json.dumps(cfg)
    h = [m for m in cfg["models"] if m["name"] == "hdr"][0]["headers"]
    assert h["X-Env"] == "${GW_TOKEN}" and h["Authorization"].startswith("已加密保存")
    # 再次保存时回传脱敏占位符，原值保留
    assert call(srv, "PUT", "/api/models/config/models/hdr", {"provider": "http", "model": "x", "base_url": "https://gw.example.com/v1", "headers": h}, S)[0] == 200
    call(srv, "DELETE", "/api/models/config/models/hdr", None, S)


def test_v091_file_refs_and_regrade_cleanup(srv, world):
    T = world["T"]
    eb = [e for e in world["exams"] if e["kind"] == "B"][0]
    sub = [s for s in _subs(srv, T, eb["id"]) if s["status"] == "done"][0]
    old_page = call(srv, "GET", f"/api/submissions/{sub['id']}", None, T)[1]["submission"]["pages"][0]["image"]
    assert _raw_get(srv, "/" + old_page, T)[0] == 200
    call(srv, "POST", f"/api/submissions/{sub['id']}/regrade", None, T)
    for _ in range(60):
        cur = call(srv, "GET", f"/api/submissions/{sub['id']}", None, T)[1]["submission"]
        if cur["status"] == "done":
            break
        time.sleep(0.3)
    new_page = cur["pages"][0]["image"]
    assert new_page != old_page
    assert _raw_get(srv, "/" + new_page, T)[0] == 200
    assert _raw_get(srv, "/" + old_page, T)[0] in (403, 404)              # 旧图已清理
    call(srv, "POST", f"/api/exams/{eb['id']}/publish", {"ids": [sub["id"]]}, T)


def test_v102_enroll_status_and_head_teacher_add_student(srv, world):
    """学籍状态 在读/退学/毕业：班主任可随时修改；班主任可新增学生（新生入学、插班）并开通账号。"""
    T, T2, A = world["T"], world["T2"], world["A"]
    cid = 1   # 演示学校 高三（1）班，班主任为 demo_teacher
    # 1. 班主任新增插班生并开通账号：初始密码只返回一次，首次登录须改密
    s, r = call(srv, "POST", f"/api/classes/{cid}/students",
                {"student_no": "218801", "name": "插班生", "kind": "transfer", "remark": "外校转入", "create_account": True}, T)
    assert s == 200 and r["account"]["login"] == "s218801", r
    stid, pw = r["id"], r["account"]["password"]
    s, d = call(srv, "POST", "/api/auth/login", {"login": "s218801", "password": pw})
    assert s == 200
    stok = d["token"]
    assert call(srv, "GET", "/api/student/home", None, stok)[1].get("code") == "must_change_password"
    s, d = call(srv, "POST", "/api/auth/password", {"old": pw, "new": "newpass1"}, stok)
    assert s == 200
    stok = d["token"]
    assert call(srv, "GET", "/api/student/home", None, stok)[0] == 200
    # 重复学号被拒；科任老师（非班主任）不能新增、不能改学籍
    assert call(srv, "POST", f"/api/classes/{cid}/students", {"student_no": "218801", "name": "x"}, T)[0] == 400
    assert call(srv, "POST", f"/api/classes/{cid}/students", {"student_no": "218802", "name": "x"}, T2)[0] == 403
    assert call(srv, "PATCH", f"/api/classes/{cid}/students/{stid}", {"enroll_status": "withdrawn"}, T2)[0] == 403
    # 班级名单里能看到学籍状态；考试应交名单包含在读学生
    eid = world["exams"][0]["id"]
    roster = lambda: {r["id"] for r in call(srv, "GET", f"/api/exams/{eid}/roster", None, T)[1]}
    assert stid in roster()
    # 2. 改为退学：账号立即下线、不能登录、不计入应交名单；写入学籍履历
    s, r = call(srv, "PATCH", f"/api/classes/{cid}/students/{stid}", {"enroll_status": "withdrawn", "remark": "随家长迁居"}, T)
    assert s == 200 and r["enroll_status"] == "withdrawn"
    assert call(srv, "GET", "/api/auth/me", None, stok)[0] == 401
    s, d = call(srv, "POST", "/api/auth/login", {"login": "s218801", "password": "newpass1"})
    assert s == 401 and "退学" in d["detail"]
    assert stid not in roster()
    cls = {x["id"]: x for x in call(srv, "GET", f"/api/classes/{cid}", None, T)[1]["students"]}
    assert cls[stid]["enroll_status"] == "withdrawn"
    hist = [h["reason"] for h in call(srv, "GET", f"/api/school/students/{stid}/history", None, A)[1]["history"]]
    assert any("退学" in h and "随家长迁居" in h for h in hist) and any("插班" in h for h in hist)
    # 3. 改回在读可以登录；改为毕业：能登录看历史，不计入应交名单
    assert call(srv, "PATCH", f"/api/classes/{cid}/students/{stid}", {"enroll_status": "active"}, T)[0] == 200
    assert call(srv, "POST", "/api/auth/login", {"login": "s218801", "password": "newpass1"})[0] == 200
    assert call(srv, "PATCH", f"/api/classes/{cid}/students/{stid}", {"enroll_status": "graduated"}, T)[0] == 200
    assert call(srv, "POST", "/api/auth/login", {"login": "s218801", "password": "newpass1"})[0] == 200
    assert stid not in roster()
    assert call(srv, "PATCH", f"/api/classes/{cid}/students/{stid}", {"enroll_status": "suspended"}, T)[0] == 400
    # 4. 不开通账号的新生：只建档，可以凭激活码 / 学号自助注册
    s, r = call(srv, "POST", f"/api/classes/{cid}/students", {"student_no": "218803", "name": "新生乙"}, T)
    assert s == 200 and r["account"] is None
    # 5. 退学 / 毕业的学生档案不能被自助注册认领
    call(srv, "PATCH", f"/api/classes/{cid}/students/{r['id']}", {"enroll_status": "withdrawn"}, T)
    code = call(srv, "GET", f"/api/classes/{cid}", None, T)[1]["class"]["invite_code"]
    s, d = call(srv, "POST", "/api/auth/register", {"role": "student", "code": code, "student_no": "218803", "name": "新生乙",
                                                    "activation_code": cls.get(r["id"], {}).get("activation_code", ""),
                                                    "login": "s218803x", "password": "123456"})
    assert s == 400 and "学籍" in d["detail"]


def test_v102_promotion_undo_restores_enroll_status(srv, world):
    S = world["S"]
    call(srv, "POST", "/api/platform/schools", {"name": "v102毕业校", "admin_login": "v102_pa", "admin_password": "123456", "admin_name": "校长"}, S)
    PA = _staff_tok(srv, "v102_pa")
    c = call(srv, "POST", "/api/school/classes", {"name": "高三（9）班", "grade": "高三", "division": "高中"}, PA)[1]["id"]
    sid = call(srv, "POST", "/api/school/students", {"class_id": c, "student_no": "309901", "name": "毕业生甲"}, PA)[1]["id"]
    assert call(srv, "POST", "/api/school/classes/promote", {"grad_year": "2032"}, PA)[0] == 200
    st = lambda: {x["id"]: x for x in call(srv, "GET", "/api/school/students?archived=all", None, PA)[1]["rows"]}[sid]
    assert st()["enroll_status"] == "graduated"
    hist = lambda: [h["reason"] for h in call(srv, "GET", f"/api/school/students/{sid}/history", None, PA)[1]["history"]]
    assert "毕业" in hist()
    assert call(srv, "POST", "/api/school/classes/promote/undo", {}, PA)[0] == 200
    assert st()["enroll_status"] == "active"
    assert "毕业" not in hist() and any("入学建档" in h for h in hist())


def test_v103_positions_follow_post_not_person(srv, world):
    """权限跟岗位走：更换班主任、调离班级、办理离职后，原任者什么权限都带不走；考试随岗位移交并留下任教履历。"""
    A, T, T2 = world["A"], world["T"], world["T2"]
    tid = call(srv, "GET", "/api/auth/me", None, T)[1]["id"]
    t2id = call(srv, "GET", "/api/auth/me", None, T2)[1]["id"]
    exams = [e["id"] for e in call(srv, "GET", "/api/exams", None, T)[1] if e["owner_id"] == tid and e["class_ids"] == [1]]
    assert exams
    # 1. 更换班主任：王老师（班主任+数学）→ 赵老师；王老师保留数学任课，但失去班主任权限
    assert call(srv, "PATCH", "/api/school/classes/1", {"head_teacher_id": t2id}, A)[0] == 200
    assert call(srv, "POST", "/api/classes/1/students/import", {"text": "277701,测试生"}, T)[0] == 403
    assert call(srv, "POST", "/api/classes/1/students/import", {"text": "277701,测试生"}, T2)[0] == 200
    assert call(srv, "GET", "/api/classes/1", None, T)[0] == 200           # 仍是数学任课
    # 已离职或不存在的老师不能当班主任（下面办理离职后验证）
    # 先把前面测试分配到 1 班的其他数学老师调走，确保 1 班数学岗位只有王老师
    for h in call(srv, "GET", "/api/school/classes/1/positions", None, A)[1]:
        if h["subject"] == "数学" and not h["end_ts"] and h["user_id"] != tid:
            call(srv, "PATCH", f"/api/school/teachers/{h['user_id']}", {"classes": []}, A)
    # 2. 调离班级：王老师完全离开 1 班 → 只考 1 班的数学考试变为待接手，他再也打不开
    assert call(srv, "PATCH", f"/api/school/teachers/{tid}", {"classes": [], "reason": "调往初中部"}, A)[0] == 200
    for eid in exams:
        assert call(srv, "GET", f"/api/exams/{eid}/submissions", None, T)[0] == 403
        assert call(srv, "GET", f"/api/exams/{eid}/roster", None, T)[0] == 403
    assert call(srv, "GET", "/api/classes/1", None, T)[0] == 403
    assert call(srv, "GET", "/api/school/overview", None, A)[1]["todo"]["orphan_exams"] >= len(exams)
    # 3. 新数学老师接手 1 班数学岗位 → 待接手的考试自动交给他，可以处理答卷
    s, d = call(srv, "POST", "/api/school/teachers", {"login": "v103_math", "password": "123456", "name": "钱老师"}, A)
    mid = d["id"]
    M = _staff_tok(srv, "v103_math")
    assert call(srv, "PATCH", f"/api/school/teachers/{mid}", {"classes": [{"class_id": 1, "subject": "数学"}]}, A)[0] == 200
    mine = {e["id"]: e for e in call(srv, "GET", "/api/exams", None, M)[1]}
    assert all(mine[eid]["owner_id"] == mid for eid in exams)
    assert call(srv, "GET", f"/api/exams/{exams[0]}/submissions", None, M)[0] == 200
    assert call(srv, "POST", f"/api/exams/{exams[0]}/publish", {}, M)[0] == 200
    # 4. 任教履历：王老师的两段岗位都已结束并记录原因
    hist = call(srv, "GET", f"/api/school/teachers/{tid}/positions", None, A)[1]["history"]
    ended = [h for h in hist if h["class_id"] == 1 and h["end_ts"]]
    assert {h["position"] for h in ended} == {"head", "subject"}
    assert any(h["end_reason"] == "调往初中部" for h in ended)
    assert any(h["position"] == "head" and h["teacher_name"] for h in call(srv, "GET", "/api/school/classes/1/positions", None, A)[1])
    # 5. 办理离职：钱老师的数学岗位交给王老师（重新分配回 1 班需先在职），考试随岗位移交，钱老师下线且不能登录
    s, r = call(srv, "POST", f"/api/school/teachers/{mid}/offboard", {"successors": {"1:数学": tid}, "reason": "合同到期"}, A)
    assert s == 200, r
    assert call(srv, "GET", "/api/auth/me", None, M)[0] == 401
    assert call(srv, "POST", "/api/auth/login", {"login": "v103_math", "password": "123456x"})[0] == 401
    assert all(e["owner_id"] == tid for e in call(srv, "GET", "/api/exams", None, T)[1] if e["id"] in exams)
    assert call(srv, "GET", f"/api/exams/{exams[0]}/submissions", None, T)[0] == 200
    # 离职老师不能被指派为班主任或任课
    assert call(srv, "PATCH", "/api/school/classes/1", {"head_teacher_id": mid}, A)[0] == 400
    assert call(srv, "PATCH", f"/api/school/teachers/{mid}", {"classes": [{"class_id": 1, "subject": "数学"}]}, A)[0] == 400
    # 校长不能给自己办理离职；老师不能自行加入或退出班级
    me_id = call(srv, "GET", "/api/auth/me", None, A)[1]["id"]
    assert call(srv, "POST", f"/api/school/teachers/{me_id}/offboard", {}, A)[0] in (400, 403)
    assert call(srv, "POST", "/api/teacher/classes/1/leave", None, T)[0] == 403


def test_v103_cross_class_exam_split_by_post(srv, world):
    """跨班考试：出卷人调离其中一个班后，只保留仍在任教的班；该班答卷交给该班现任数学老师。"""
    A = world["A"]
    c1, c2 = _cls(srv, A, "跨班岗位1班"), _cls(srv, A, "跨班岗位2班")
    call(srv, "POST", f"/api/school/classes/{c1}/students/import", {"text": "288801,一班生"}, A)
    call(srv, "POST", f"/api/school/classes/{c2}/students/import", {"text": "288802,二班生"}, A)
    x = call(srv, "POST", "/api/school/teachers", {"login": "v103_x", "password": "123456", "name": "孔老师",
                                                  "classes": [{"class_id": c1, "subject": "数学"}, {"class_id": c2, "subject": "数学"}]}, A)[1]["id"]
    y = call(srv, "POST", "/api/school/teachers", {"login": "v103_y", "password": "123456", "name": "孟老师"}, A)[1]["id"]
    X, Y = _staff_tok(srv, "v103_x"), _staff_tok(srv, "v103_y")
    eid = call(srv, "POST", "/api/exams", {"title": "跨班数学", "kind": "A", "subject": "数学", "class_ids": [c1, c2]}, X)[1]["id"]
    assert {r["student_no"] for r in call(srv, "GET", f"/api/exams/{eid}/roster", None, X)[1]} == {"288801", "288802"}
    # 孟老师接 2 班数学，孔老师调离 2 班
    call(srv, "PATCH", f"/api/school/teachers/{y}", {"classes": [{"class_id": c2, "subject": "数学"}]}, A)
    call(srv, "PATCH", f"/api/school/teachers/{x}", {"classes": [{"class_id": c1, "subject": "数学"}]}, A)
    # v1.1 T5：两个班同属高一，孔老师仍在高一任教，所以 2 班学生仍只读可见；但 2 班的答卷交给孟老师，孔老师不能再改
    assert {r["student_no"] for r in call(srv, "GET", f"/api/exams/{eid}/roster", None, X)[1]} == {"288801", "288802"}
    assert {r["student_no"] for r in call(srv, "GET", f"/api/exams/{eid}/roster", None, Y)[1]} == {"288801", "288802"}
    from app import auth as _auth
    assert _auth.owner_excluded_ids({"owner_exclude": call(srv, "GET", f"/api/exams/{eid}", None, X)[1]["owner_exclude"]}) == {c2}
    g = call(srv, "GET", f"/api/exams/{eid}/graders", None, X)[1]["graders"]
    assert any(r["user_id"] == y and r["scope_type"] == "classes" and r["scope_values"] == [c2] for r in g)


def test_v104_malformed_fields_return_4xx_not_500(srv, world):
    """非字符串的姓名、登录名、密码不应导致服务器 500。"""
    A, S = world["A"], world["S"]
    assert call(srv, "PATCH", "/api/auth/profile", {"name": 5}, A)[0] < 500
    assert call(srv, "POST", "/api/school/teachers", {"login": 5, "password": 5, "name": 5}, A)[0] == 400
    assert call(srv, "POST", "/api/platform/supers", {"login": 5, "password": 5, "name": 5}, S)[0] == 400
