"""v1.0 成熟学校管理系统进阶功能全链路测试：
学年学期、学校合规策略（双减等级/隐藏排名）、学籍状态与班级历史、多科统考总分聚合、
按题流水复核与协同阅卷/匿名盲评、判分复核申诉、站内通知、知识点词库、可打印错题本 PDF、分数段与预警分析。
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
    port, data = _free_port(), tempfile.mkdtemp(prefix="hb_v10_")
    env = {
        **os.environ,
        "DATA_DIR": data,
        "SUPER_ADMIN_LOGIN": "root",
        "SUPER_ADMIN_PASSWORD": "root123",
        "MODELS_FILE": os.path.join(data, "none.json"),
    }
    p = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port), "--log-level", "warning"],
        cwd=ROOT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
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
    req = urllib.request.Request(
        base + path,
        data=json.dumps(data).encode() if data is not None else None,
        method=method, headers=h,
    )
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def raw_get(base, path, tok):
    req = urllib.request.Request(base + path, headers={"Authorization": "Bearer " + tok})
    try:
        with urllib.request.urlopen(req) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


@pytest.fixture(scope="module")
def env_world(srv):
    S = call(srv, "POST", "/api/auth/login", {"login": "root", "password": "root123"})[1]["token"]
    call(srv, "POST", "/api/platform/demo", {}, S)
    w = {
        "S": S,
        "A": call(srv, "POST", "/api/auth/login", {"login": "demo_admin", "password": "demo123"})[1]["token"],
        "T": call(srv, "POST", "/api/auth/login", {"login": "demo_teacher", "password": "demo123"})[1]["token"],
        "T2": call(srv, "POST", "/api/auth/login", {"login": "demo_teacher2", "password": "demo123"})[1]["token"],
        "ST": call(srv, "POST", "/api/auth/login", {"login": "s202602", "password": "demo123"})[1]["token"],
        "P": call(srv, "POST", "/api/auth/login", {"login": "demo_parent", "password": "demo123"})[1]["token"],
    }
    for _ in range(120):
        ex = call(srv, "GET", "/api/exams", None, w["T"])[1]
        if ex and all(e["ndone"] == e["nsub"] for e in ex) and all(e["npub"] == e["nsub"] for e in ex):
            break
        time.sleep(0.5)
    w["exams"] = ex
    return w


def test_terms_policy_and_enrollment_history(srv, env_world):
    A, T, ST = env_world["A"], env_world["T"], env_world["ST"]

    # 1. 学年学期管理
    terms = call(srv, "GET", "/api/school/terms", None, A)[1]
    assert len(terms) >= 1 and any(t["is_current"] for t in terms)
    cur_tid = next(t["id"] for t in terms if t["is_current"])
    s, new_t = call(srv, "POST", "/api/school/terms", {"name": "2026-2027学年第二学期", "start_date": "2027-02-20", "set_current": True}, A)
    assert s == 200
    assert call(srv, "PATCH", f"/api/school/terms/{new_t['id']}", {"archived": True}, A)[0] == 400  # 当前学期不能直接归档
    assert call(srv, "PATCH", f"/api/school/terms/{cur_tid}", {"set_current": True}, A)[0] == 200
    assert call(srv, "PATCH", f"/api/school/terms/{new_t['id']}", {"archived": True}, A)[0] == 200
    # 概览支持按学期筛选
    ov = call(srv, "GET", f"/api/school/overview?term_id={cur_tid}", None, A)[1]
    assert "terms" in ov and "policy" in ov

    # 2. 学校级合规策略（等级制 + 隐藏排名 + 隐藏班均）
    assert call(srv, "PUT", "/api/school/policy", {"score_display": "grade"}, T)[0] == 403
    s, pol = call(srv, "PUT", "/api/school/policy", {
        "score_display": "grade", "rank_visibility": "hide", "show_class_avg_to_family": False,
        "grade_thresholds": {"A": 0.85, "B": 0.70, "C": 0.60, "D": 0},
    }, A)
    assert s == 200 and pol["rank_visibility"] == "hide"
    home_hidden = call(srv, "GET", "/api/student/home", None, ST)[1]
    assert home_hidden["policy"]["score_display"] == "grade"
    assert home_hidden["exams"][0]["rank"].get("hidden") is True
    assert home_hidden["exams"][0]["class_avg"] is None
    assert home_hidden["exams"][0]["grade_level"] in ("A", "B", "C", "D")
    # 切换百分位模式
    call(srv, "PUT", "/api/school/policy", {"score_display": "both", "rank_visibility": "percentile", "show_class_avg_to_family": True}, A)
    home_pct = call(srv, "GET", "/api/student/home", None, ST)[1]
    assert home_pct["exams"][0]["rank"].get("percentile") is True and "前" in home_pct["exams"][0]["rank"]["label"] or "后" in home_pct["exams"][0]["rank"]["label"]
    # 还原默认策略
    call(srv, "PUT", "/api/school/policy", {"score_display": "exact", "rank_visibility": "exact", "show_class_avg_to_family": True, "allow_regrade_request": True}, A)

    # 3. 学籍状态与班级历史
    c_new = call(srv, "POST", "/api/school/classes", {"name": "v10转班目标班", "grade": "高三"}, A)[1]["id"]
    st_id = call(srv, "POST", "/api/school/students", {"student_no": "209988", "name": "学籍生", "class_id": c_new}, A)[1]["id"]
    # v1.0.2：学籍状态精简为 在读 / 退学 / 毕业
    assert call(srv, "PATCH", f"/api/school/students/{st_id}", {"enroll_status": "suspended"}, A)[0] == 400
    assert call(srv, "PATCH", f"/api/school/students/{st_id}", {"enroll_status": "withdrawn"}, A)[0] == 200
    rows = call(srv, "GET", "/api/school/students?enroll_status=withdrawn", None, A)[1]["rows"]
    assert any(r["id"] == st_id and r["enroll_status"] == "withdrawn" for r in rows)
    hist = call(srv, "GET", f"/api/school/students/{st_id}/history", None, A)[1]
    assert len(hist["history"]) >= 1 and hist["student"]["enroll_status"] == "withdrawn"


def test_exam_groups_and_score_bands_warnings(srv, env_world):
    A, T = env_world["A"], env_world["T"]
    e0, e1 = env_world["exams"][0]["id"], env_world["exams"][1]["id"]

    # 创建统考批次并将两场演示考试挂入
    s, grp = call(srv, "POST", "/api/exam-groups", {"title": "v10期中联考", "kind": "midterm", "division": "高中", "grade": "高三"}, A)
    assert s == 200
    gid = grp["id"]
    assert call(srv, "PATCH", f"/api/exams/{e0}", {"group_id": gid}, T)[0] == 200
    assert call(srv, "PATCH", f"/api/exams/{e1}", {"group_id": gid}, T)[0] == 200

    # 全科总分汇总与 CSV 导出
    summary = call(srv, "GET", f"/api/exam-groups/{gid}/summary", None, A)[1]
    assert len(summary["exams"]) == 2 and len(summary["students"]) >= 3 and len(summary["class_summary"]) >= 1
    assert summary["students"][0]["rank"] == 1
    st_csv, raw_csv = raw_get(srv, f"/api/exam-groups/{gid}/scores.csv", A)
    assert st_csv == 200 and "总排名,班排名,班级,学号,姓名" in raw_csv.decode("utf-8-sig")

    # 成绩分析新增分数段累计表与学情预警
    st_data = call(srv, "GET", f"/api/exams/{e0}/stats", None, T)[1]
    assert len(st_data.get("score_bands") or []) == 10
    assert st_data["score_bands"][-1]["cum_count"] == st_data["count"]
    assert "warnings" in st_data and {"borderline_pass", "borderline_excellent", "declining"} <= set(st_data["warnings"])


def test_co_grading_blind_review_appeals_notifications_kp_and_wrong_pdf(srv, env_world):
    A, T, T2, ST = env_world["A"], env_world["T"], env_world["T2"], env_world["ST"]
    e0 = env_world["exams"][0]["id"]
    t2_id = [t["id"] for t in call(srv, "GET", "/api/school/teachers", None, A)[1] if t["login"] == "demo_teacher2"][0]

    # 1. 分配 T2 仅协批第 1 题 + 开启匿名盲评
    assert call(srv, "PUT", f"/api/exams/{e0}/graders", {
        "blind_review": True,
        "graders": [{"user_id": t2_id, "scope_type": "questions", "scope_values": ["1"]}],
    }, T)[0] == 200
    # T2 收到协同阅卷通知
    nf_t2 = call(srv, "GET", "/api/notifications", None, T2)[1]
    assert nf_t2["unread"] >= 1 and any(n["kind"] == "co_grade" for n in nf_t2["rows"])

    # T2 进入按题复核页：仅见第 1 题且处于匿名盲评状态
    bq = call(srv, "GET", f"/api/exams/{e0}/by-question?qno=1", None, T2)[1]
    assert bq["blind"] is True and bq["can_grade"] is True
    assert [q["qno"] for q in bq["questions"]] == ["1"]
    assert all("匿名答卷" in it["student_label"] for it in bq["items"])
    # T2 修改第 1 题得分成功
    it1 = bq["items"][0]
    assert call(srv, "PATCH", f"/api/exams/{e0}/items/{it1['id']}", {"score": it1["max_score"], "feedback": "协批复核通过"}, T2)[0] == 200
    # T2 越权修改未分配的第 2 题应被拒绝 403
    bq_owner = call(srv, "GET", f"/api/exams/{e0}/by-question?qno=2", None, T)[1]
    it2 = bq_owner["items"][0]
    assert call(srv, "PATCH", f"/api/exams/{e0}/items/{it2['id']}", {"score": 0}, T2)[0] == 403

    # 2. 学生发起判分复核申诉 → 教师处理 → 双方收到通知
    home = call(srv, "GET", "/api/student/home", None, ST)[1]
    sub_id = home["exams"][0]["submission_id"]
    sub_detail = call(srv, "GET", f"/api/submissions/{sub_id}", None, ST)[1]
    target_item = sub_detail["items"][0]
    s_ap, d_ap = call(srv, "POST", f"/api/submissions/{sub_id}/appeals", {
        "item_id": target_item["id"], "reason": "我认为这题步骤完整，请老师复核",
    }, ST)
    assert s_ap == 200
    # 重复申诉拦截
    assert call(srv, "POST", f"/api/submissions/{sub_id}/appeals", {"item_id": target_item["id"], "reason": "重复"}, ST)[0] == 400
    # 教师看到申诉并处理采纳
    aps = call(srv, "GET", "/api/appeals?status=pending", None, T)[1]
    assert any(a["id"] == d_ap["id"] and a["can_handle"] for a in aps)
    assert call(srv, "POST", f"/api/appeals/{d_ap['id']}/handle", {
        "status": "approved", "score": target_item["max_score"], "reply": "核实无误，已补回满分",
    }, T)[0] == 200
    # 学生收到处理完成通知并标记全部已读
    nf_st = call(srv, "GET", "/api/notifications", None, ST)[1]
    assert any(n["kind"] == "appeal_done" for n in nf_st["rows"])
    assert call(srv, "POST", "/api/notifications/read", {"all": True}, ST)[0] == 200
    assert call(srv, "GET", "/api/notifications", None, ST)[1]["unread"] == 0

    # 3. 标准知识点词库
    s_kp, d_kp = call(srv, "POST", "/api/knowledge-points", {"subject": "数学", "division": "高中", "text": "导数应用\n立体几何"}, A)
    assert s_kp == 200 and d_kp["added"] == 2
    kps = call(srv, "GET", "/api/knowledge-points?subject=%E6%95%B0%E5%AD%A6", None, T)[1]
    assert {"导数应用", "立体几何"} <= {k["name"] for k in kps}

    # 4. 可打印错题本 PDF（空白重做版 & 含解析版）
    if home.get("wrong"):
        st_p1, pdf1 = raw_get(srv, "/api/student/wrong.pdf?mode=practice&state=all", ST)
        st_p2, pdf2 = raw_get(srv, "/api/student/wrong.pdf?mode=answer&state=all", ST)
        assert st_p1 == 200 and pdf1[:5] == b"%PDF-"
        assert st_p2 == 200 and pdf2[:5] == b"%PDF-"
