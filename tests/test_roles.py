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
        ex = call(srv, "GET", "/api/exams", None, w["T"])[1]
        if ex and all(e["ndone"] == e["nsub"] for e in ex) and all(e["npub"] == e["nsub"] for e in ex):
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
    assert len(call(srv, "GET", "/api/exams", None, world["A"])[1]) == 2
    assert call(srv, "GET", "/api/school/overview", None, world["T"])[0] == 403


def test_co_teacher_is_read_only(srv, world):
    eid = world["exams"][0]["id"]
    s, d = call(srv, "GET", f"/api/exams/{eid}", None, world["T2"])
    assert s == 200 and d["can_edit"] is False
    assert call(srv, "PATCH", f"/api/exams/{eid}", {"title": "x"}, world["T2"])[0] == 403
    assert call(srv, "GET", f"/api/exams/{eid}", None, world["T"])[1]["can_edit"] is True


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
    assert call(srv, "POST", "/api/teacher/classes/join", {"code": cls["invite_code"], "subject": "化学"}, NT)[0] == 200
    assert len(call(srv, "GET", "/api/exams", None, NT)[1]) == 2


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
    assert m["headers"] == {"User-Agent": "custom-ua"}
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
    TT = call(srv, "POST", "/api/auth/login", {"login": "t_cls", "password": "123456"})[1]["token"]
    cid = _cls(srv, A, "教师维护班")
    code = [c for c in call(srv, "GET", "/api/school/classes", None, A)[1] if c["id"] == cid][0]["invite_code"]
    call(srv, "POST", "/api/teacher/classes/join", {"code": code, "subject": "数学"}, TT)
    call(srv, "POST", f"/api/classes/{cid}/students/import", {"text": "206601,误导入"}, TT)
    st = [x for x in call(srv, "GET", f"/api/classes/{cid}", None, TT)[1]["students"] if x["student_no"] == "206601"][0]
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
    assert call(srv, "POST", f"/api/teacher/classes/{cid}/leave", None, TT)[0] == 200
    assert call(srv, "GET", f"/api/classes/{cid}", None, TT)[0] == 403


def test_exam_stats_per_class(srv, world):
    T = world["T"]
    ea = [e for e in world["exams"] if e["kind"] == "A"][0]
    s = call(srv, "GET", f"/api/exams/{ea['id']}/stats", None, T)[1]
    assert "classes" in s and s["classes"] and "excellent_rate" in s
    cid = s["classes"][0]["class_id"]
    s2 = call(srv, "GET", f"/api/exams/{ea['id']}/stats?class_id={cid}", None, T)[1]
    assert s2["class_id"] == cid and s2["count"] <= s["count"]
