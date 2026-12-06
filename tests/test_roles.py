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


def call(base, method, path, data=None, tok=None):
    h = {"Content-Type": "application/json"}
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
