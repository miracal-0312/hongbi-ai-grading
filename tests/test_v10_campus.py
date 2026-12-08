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
        allx = call(srv, "GET", "/api/exams", None, w["T"])[1]
        ex = [e for e in allx if "待阅卷" not in e["title"]]       # 演示的“待阅卷”考试不自动发布
        if ex and all(e["ndone"] == e["nsub"] for e in allx) and all(e["npub"] == e["nsub"] for e in ex):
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
    # v1.0.5（H3）：已发布的成绩协批老师不能直接改；出卷人撤回发布后可以改，改完再发布
    it1 = bq["items"][0]
    assert it1["published"]
    assert call(srv, "PATCH", f"/api/exams/{e0}/items/{it1['id']}", {"score": it1["max_score"]}, T2)[0] == 403
    assert call(srv, "PATCH", f"/api/submissions/{it1['submission_id']}", {"published": False}, T)[0] == 200
    assert call(srv, "PATCH", f"/api/exams/{e0}/items/{it1['id']}", {"score": it1["max_score"], "feedback": "协批复核通过"}, T2)[0] == 200
    assert call(srv, "PATCH", f"/api/submissions/{it1['submission_id']}", {"published": True}, T)[0] == 200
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


def test_v105_group_summary_blind_review_and_grade_audit(srv, env_world):
    """修复风险报告 H1、H2、H3、M1、M2、M4、L4。"""
    S, A, T, T2, ST, P = (env_world[k] for k in ("S", "A", "T", "T2", "ST", "P"))
    e0, e1 = env_world["exams"][0]["id"], env_world["exams"][1]["id"]
    t2_id = [t["id"] for t in call(srv, "GET", "/api/school/teachers", None, A)[1] if t["login"] == "demo_teacher2"][0]
    gid = call(srv, "POST", "/api/exam-groups", {"title": "v105期中", "kind": "midterm", "division": "高中"}, A)[1]["id"]
    for eid in (e0, e1):
        assert call(srv, "PATCH", f"/api/exams/{eid}", {"group_id": gid}, T)[0] == 200

    # M2：考试的班级不属于统考批次的学部 / 年级时不能挂入
    g_jr = call(srv, "POST", "/api/exam-groups", {"title": "初中月考", "kind": "monthly", "division": "初中"}, A)[1]["id"]
    s, d = call(srv, "PATCH", f"/api/exams/{e0}", {"group_id": g_jr}, T)
    assert s == 400 and "初中" in d["detail"]
    g_g1 = call(srv, "POST", "/api/exam-groups", {"title": "高一联考", "kind": "monthly", "division": "高中", "grade": "高一"}, A)[1]["id"]
    assert call(srv, "PATCH", f"/api/exams/{e0}", {"group_id": g_g1}, T)[0] == 400
    assert call(srv, "PATCH", f"/api/exams/{e0}", {"group_id": gid}, T)[0] == 200

    # v1.1 T5：物理老师（科任）与班主任同在本年级，统考汇总全科只读可见；仍不能改数学考试
    assert call(srv, "GET", f"/api/exams/{e0}/submissions", None, T2)[0] == 200
    assert call(srv, "PATCH", f"/api/exams/{e0}", {"title": "x"}, T2)[0] == 403
    s2 = call(srv, "GET", f"/api/exam-groups/{gid}/summary", None, T2)
    s1 = call(srv, "GET", f"/api/exam-groups/{gid}/summary", None, T)[1]
    assert s2[0] == 200 and len(s2[1]["exams"]) == len(s1["exams"]) == 2 and s1["students"]
    full_n = len(s1["students"])

    # M1：学生只看到本人一行，排名在全体参考学生中计算（不是永远第 1）
    me_st = call(srv, "GET", "/api/student/home", None, ST)[1]["student"]
    s_st = call(srv, "GET", f"/api/exam-groups/{gid}/summary", None, ST)[1]
    assert len(s_st["students"]) == 1 and s_st["students"][0]["student_id"] == me_st["id"]
    expected = next(x["rank"] for x in s1["students"] if x["student_id"] == me_st["id"])
    assert s_st["students"][0]["rank"] == expected and s_st["students"][0]["rank_of"] == full_n
    assert len(s_st["class_summary"]) <= 1 and "max_total" not in (s_st["class_summary"] or [{}])[0]
    # M4：学校策略在统考汇总里同样生效（百分位 / 隐藏排名 / 只显示等级 / 不显示班均）
    call(srv, "PUT", "/api/school/policy", {"rank_visibility": "percentile", "score_display": "grade", "show_class_avg_to_family": False}, A)
    s_pol = call(srv, "GET", f"/api/exam-groups/{gid}/summary", None, ST)[1]
    row = s_pol["students"][0]
    assert row["rank"] is None and row["rank_label"] and "total" not in row and s_pol["class_summary"] == []
    assert all("total" not in v and v["grade_level"] for v in row["scores"].values())
    call(srv, "PUT", "/api/school/policy", {"rank_visibility": "hide", "score_display": "exact", "show_class_avg_to_family": True}, A)
    assert call(srv, "GET", f"/api/exam-groups/{gid}/summary", None, ST)[1]["students"][0]["rank"] is None
    call(srv, "PUT", "/api/school/policy", {"rank_visibility": "exact"}, A)
    # L4：学生只看到包含本班考试的统考批次
    assert {g["id"] for g in call(srv, "GET", "/api/exam-groups", None, ST)[1]} == {gid}

    # H2（v1.1 T5 后）：盲评只保证“阅卷界面不显示姓名”。同年级老师（T2）本来就能在其他页面看到学生身份；
    # 不在本年级任教的协批老师（FAR）仍然不能通过答卷列表、答卷详情、整页图片看到姓名，切题小图可以看
    far_id = call(srv, "POST", "/api/school/teachers", {"login": "v105_far", "password": "123456", "name": "外年级老师"}, A)[1]["id"]
    FAR = call(srv, "POST", "/api/auth/login", {"login": "v105_far", "password": "123456"})[1]["token"]
    assert call(srv, "PUT", f"/api/exams/{e0}/graders", {"blind_review": True,
                "graders": [{"user_id": t2_id, "scope_type": "questions", "scope_values": ["1"]},
                            {"user_id": far_id, "scope_type": "questions", "scope_values": ["2"]}]}, T)[0] == 200   # 每份试卷只分配一次：FAR 分第 2 题
    bqs = {}
    for tok, qn in ((T2, "1"), (FAR, "2")):
        bq = bqs[qn] = call(srv, "GET", f"/api/exams/{e0}/by-question?qno={qn}", None, tok)[1]
        assert bq["blind"] and bq["items"] and all("匿名答卷" in it["student_label"] for it in bq["items"])
    it = bq["items"][0]
    assert call(srv, "GET", f"/api/exams/{e0}/submissions", None, T2)[0] == 200
    assert call(srv, "GET", f"/api/exams/{e0}/submissions", None, FAR)[0] == 403
    assert call(srv, "GET", f"/api/submissions/{it['submission_id']}", None, FAR)[0] == 403
    assert call(srv, "GET", f"/api/exams/{e0}/roster", None, FAR)[0] == 403
    assert it["crop"], "演示答卷应有切题小图"
    assert raw_get(srv, "/" + it["crop"], FAR)[0] == 200
    page = call(srv, "GET", f"/api/submissions/{it['submission_id']}", None, T)[1]["submission"]["pages"][0]["image"]
    assert raw_get(srv, "/" + page, FAR)[0] == 403

    # H3：已发布的成绩协批老师不能改；出卷人改已发布成绩写入操作日志并通知学生和家长
    it = bqs["1"]["items"][0]                      # T2 负责第 1 题
    assert it["published"]
    assert call(srv, "PATCH", f"/api/exams/{e0}/items/{it['id']}", {"score": 0}, T2)[0] == 403
    st_sub = next(e for e in call(srv, "GET", "/api/student/home", None, ST)[1]["exams"] if e["exam_id"] == e0)["submission_id"]
    item = call(srv, "GET", f"/api/submissions/{st_sub}", None, T)[1]["items"][0]
    new_score = 0 if item["score"] else item["max_score"]
    assert call(srv, "PATCH", f"/api/exams/{e0}/items/{item['id']}", {"score": new_score}, T)[0] == 200
    logs = call(srv, "GET", "/api/school/audit?action=item_score_change", None, A)[1]
    rows = logs["rows"] if isinstance(logs, dict) else logs
    assert any(r["action"] == "item_score_change" and f"→ {new_score:g} 分" in r["detail"] for r in rows)
    assert any(n["kind"] == "score_change" for n in call(srv, "GET", "/api/notifications", None, ST)[1]["rows"])
    assert any(n["kind"] == "score_change" for n in call(srv, "GET", "/api/notifications", None, P)[1]["rows"])
    # 未发布时协批老师可以改，同样留痕
    assert call(srv, "PATCH", f"/api/submissions/{it['submission_id']}", {"published": False}, T)[0] == 200
    assert call(srv, "PATCH", f"/api/exams/{e0}/items/{it['id']}", {"score": 0}, T2)[0] == 200
    call(srv, "PATCH", f"/api/submissions/{it['submission_id']}", {"published": True}, T)
